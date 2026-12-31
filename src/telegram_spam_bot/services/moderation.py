"""Per-group Telegram moderation with persisted restart recovery."""

import asyncio
import html
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)

from telegram_spam_bot.repositories import (
    GroupRepository,
    ModerationAttempt,
    ModerationRepository,
    UserRepository,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UserDisplay:
    """In-memory profile fields used to mention a user in group notices."""

    username: str | None
    first_name: str | None
    last_name: str | None


class TelegramBotProtocol(Protocol):
    async def ban_chat_member(
        self, chat_id: int, user_id: int, revoke_messages: bool = True
    ) -> object: ...

    async def send_message(
        self, chat_id: int, text: str, parse_mode: str | None = None
    ) -> object: ...

    async def get_chat(self, chat_id: int) -> object: ...

    async def unban_chat_member(
        self, chat_id: int, user_id: int, only_if_banned: bool = False
    ) -> object: ...


@dataclass(frozen=True)
class UnbanResult:
    """How many groups an unban reached and how many it could not."""

    unbanned: int
    failed: int


@dataclass(frozen=True)
class _Failure:
    status: str
    error_code: str
    retryable: bool


class ModerationService:
    def __init__(
        self,
        bot: TelegramBotProtocol,
        groups: GroupRepository,
        users: UserRepository,
        attempts: ModerationRepository,
        *,
        sleep_func: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._bot = bot
        self._groups = groups
        self._users = users
        self._attempts = attempts
        self._sleep = sleep_func

    async def ban_everywhere(
        self,
        user_id: int,
        spam_probability: float,
        *,
        category: str | None = None,
        display: UserDisplay | None = None,
    ) -> None:
        """Persist a spam detection and process one attempt per active group."""
        active_groups = await self._groups.list_active()
        await self._attempts.record_spam_detection(
            user_id, spam_probability, category, active_groups
        )
        active_chat_ids = {group.chat_id for group in active_groups}

        pending = await self._attempts.list_pending()
        for attempt in pending:
            if attempt.user_id == user_id and attempt.chat_id in active_chat_ids:
                await self._process_attempt(attempt, display)

    async def ban_in_group(
        self,
        user_id: int,
        chat_id: int,
        *,
        category: str | None = None,
        display: UserDisplay | None = None,
        message_deleted: bool = True,
    ) -> None:
        """Ban an already detected spammer from a group not yet processed."""
        await self._attempts.ensure_attempt(user_id, chat_id, category)
        for attempt in await self._attempts.list_pending():
            if attempt.user_id == user_id and attempt.chat_id == chat_id:
                await self._process_attempt(attempt, display, message_deleted)

    async def unban_everywhere(self, user_id: int) -> UnbanResult:
        """Lift the bans recorded for a user and drop their pending work.

        Groups where Telegram rejects the unban are kept, closed to further
        retries, so that running the unban again reaches them.
        """
        unbanned = failed = 0
        for chat_id in await self._attempts.chat_ids_for(user_id):
            failure = await _call_with_one_retry(
                lambda: self._bot.unban_chat_member(
                    chat_id=chat_id, user_id=user_id, only_if_banned=True
                ),
                self._sleep,
            )
            if failure is None:
                unbanned += 1
                await self._attempts.delete_attempt(user_id, chat_id)
            else:
                failed += 1
                await self._attempts.set_ban_status(
                    user_id, chat_id, "banned", failure.error_code
                )
                await self._attempts.set_notice_status(
                    user_id, chat_id, "sent", failure.error_code
                )
        return UnbanResult(unbanned, failed)

    async def spam_category_for(self, user_id: int) -> str | None:
        """Return the spam category stored with the user's detection."""
        return await self._attempts.spam_category_for(user_id)

    async def resume_pending(self) -> None:
        """Resume pending ban and notice work, ignoring inactive groups."""
        active_chat_ids = {
            group.chat_id for group in await self._groups.list_active()
        }
        for attempt in await self._attempts.list_pending():
            if attempt.chat_id in active_chat_ids:
                await self._process_attempt(attempt)

    async def _process_attempt(
        self,
        attempt: ModerationAttempt,
        display: UserDisplay | None = None,
        message_deleted: bool = True,
    ) -> None:
        ban_status = attempt.ban_status
        last_error = attempt.last_error

        if ban_status in {"pending", "retryable_error"}:
            failure = await _call_with_one_retry(
                lambda: self._bot.ban_chat_member(
                    chat_id=attempt.chat_id,
                    user_id=attempt.user_id,
                    revoke_messages=True,
                ),
                self._sleep,
            )
            if failure is None:
                ban_status = "banned"
                last_error = None
            else:
                ban_status = failure.status
                last_error = failure.error_code
            await self._attempts.set_ban_status(
                attempt.user_id, attempt.chat_id, ban_status, last_error
            )

        if attempt.notice_status in {"pending", "failed"}:
            if display is None:
                display = await self._fetch_display(attempt.user_id)
            text = _notice_text(attempt, ban_status, display, message_deleted)
            failure = await _call_with_one_retry(
                lambda: self._bot.send_message(
                    chat_id=attempt.chat_id, text=text, parse_mode="HTML"
                ),
                self._sleep,
            )
            if failure is None:
                await self._attempts.set_notice_status(
                    attempt.user_id, attempt.chat_id, "sent", last_error
                )
            else:
                await self._attempts.set_notice_status(
                    attempt.user_id,
                    attempt.chat_id,
                    "failed" if failure.retryable else "terminal_failed",
                    failure.error_code,
                )

    async def _fetch_display(self, user_id: int) -> UserDisplay | None:
        """Read the user's profile for notices sent outside the triggering run."""
        try:
            chat = await self._bot.get_chat(user_id)
        except Exception as error:
            logger.warning(
                "chat lookup failed user_id=%s (%s)", user_id, type(error).__name__
            )
            return None
        return UserDisplay(
            username=getattr(chat, "username", None),
            first_name=getattr(chat, "first_name", None),
            last_name=getattr(chat, "last_name", None),
        )


async def _call_with_one_retry(
    operation: Callable[[], Awaitable[object]],
    sleep_func: Callable[[float], Awaitable[None]],
) -> _Failure | None:
    for attempt in range(2):
        try:
            await operation()
            return None
        except Exception as error:
            failure = _classify_error(error)
            if not failure.retryable or attempt == 1:
                return failure
            if isinstance(error, TelegramRetryAfter):
                await sleep_func(error.retry_after)
    return _Failure("retryable_error", "unknown_error", True)


def _classify_error(error: Exception) -> _Failure:
    if isinstance(error, TelegramForbiddenError):
        return _Failure(
            "permissions_insufficient", "telegram_permissions_insufficient", False
        )
    if isinstance(error, TelegramRetryAfter):
        return _Failure("retryable_error", "telegram_rate_limited", True)
    if isinstance(error, TelegramNetworkError):
        return _Failure("retryable_error", "telegram_network_error", True)
    if isinstance(error, TelegramServerError):
        return _Failure("retryable_error", "telegram_retryable_error", True)
    if isinstance(error, TimeoutError):
        return _Failure("retryable_error", "telegram_timeout", True)
    if isinstance(error, TelegramBadRequest):
        if _is_missing_moderation_rights(error):
            return _Failure(
                "permissions_insufficient",
                "telegram_permissions_insufficient",
                False,
            )
        return _Failure("terminal_error", "telegram_terminal_error", False)
    if isinstance(error, TelegramAPIError):
        return _Failure("terminal_error", "telegram_api_error", False)
    return _Failure("terminal_error", "unknown_error", False)


def _is_missing_moderation_rights(error: TelegramBadRequest) -> bool:
    message = str(error).lower()
    return any(
        marker in message
        for marker in (
            "not enough rights",
            "chat_admin_required",
            "need administrator rights",
            "not an administrator",
        )
    )


def is_permission_error(error: Exception) -> bool:
    """Whether a Telegram error means the bot lacks the required admin rights."""
    return _classify_error(error).status == "permissions_insufficient"


def _notice_text(
    attempt: ModerationAttempt,
    ban_status: str,
    display: UserDisplay | None,
    message_deleted: bool = True,
) -> str:
    mention = _mention(attempt.user_id, display)
    if ban_status == "banned":
        label = _category_label(attempt.spam_category)
        if not message_deleted:
            return f"El usuario {mention} fue expulsado por {label}."
        return (
            f"El usuario {mention} fue expulsado y eliminado su mensaje por {label}."
        )
    if ban_status == "permissions_insufficient":
        return (
            f"No se pudo expulsar al usuario {mention} por falta de permisos de "
            f"moderación."
        )
    return (
        f"No se pudo completar la moderación del usuario {mention} en este grupo."
    )


def _mention(user_id: int, display: UserDisplay | None) -> str:
    if display is not None and display.username:
        return f"@{display.username}"
    name = ""
    if display is not None:
        name = " ".join(
            part.strip()
            for part in (display.first_name, display.last_name)
            if part and part.strip()
        )
    if name:
        return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'
    return f'<a href="tg://user?id={user_id}">{user_id}</a>'


_CATEGORY_LABELS = {
    "spam_estafa": "estafa",
    "spam_publicidad": "publicidad",
    "otro": "contenido sospechoso",
    "no_spam": "spam",
}


def _category_label(category: str | None) -> str:
    return _CATEGORY_LABELS.get(category, "spam")
