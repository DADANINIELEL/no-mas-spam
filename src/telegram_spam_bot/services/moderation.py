"""Per-group Telegram moderation with persisted restart recovery."""

import asyncio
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


class TelegramBotProtocol(Protocol):
    async def ban_chat_member(
        self, chat_id: int, user_id: int, revoke_messages: bool = True
    ) -> object: ...

    async def send_message(self, chat_id: int, text: str) -> object: ...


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

    async def ban_everywhere(self, user_id: int, spam_probability: float) -> None:
        """Persist a spam detection and process one attempt per active group."""
        active_groups = await self._groups.list_active()
        await self._attempts.record_spam_detection(
            user_id, spam_probability, active_groups
        )
        active_chat_ids = {group.chat_id for group in active_groups}

        pending = await self._attempts.list_pending()
        for attempt in pending:
            if attempt.user_id == user_id and attempt.chat_id in active_chat_ids:
                await self._process_attempt(attempt)

    async def resume_pending(self) -> None:
        """Resume pending ban and notice work, ignoring inactive groups."""
        active_chat_ids = {
            group.chat_id for group in await self._groups.list_active()
        }
        for attempt in await self._attempts.list_pending():
            if attempt.chat_id in active_chat_ids:
                await self._process_attempt(attempt)

    async def _process_attempt(self, attempt: ModerationAttempt) -> None:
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
            text = _notice_text(attempt.user_id, ban_status)
            failure = await _call_with_one_retry(
                lambda: self._bot.send_message(chat_id=attempt.chat_id, text=text),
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


def _notice_text(user_id: int, ban_status: str) -> str:
    profile = f"Perfil del usuario: tg://user?id={user_id}."
    if ban_status == "banned":
        return (
            f"El usuario {user_id} fue expulsado. La revocación de mensajes puede "
            f"estar limitada al historial reciente (hasta 48 horas). {profile}"
        )
    if ban_status == "permissions_insufficient":
        return (
            f"No se pudo expulsar al usuario {user_id} por falta de permisos de "
            f"moderación. {profile}"
        )
    return (
        f"No se pudo completar la moderación del usuario {user_id} en este grupo. "
        f"{profile}"
    )
