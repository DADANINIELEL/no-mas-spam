"""Message eligibility, Jev classification, and spam moderation policy."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
import math
from typing import AsyncIterator, Callable, Literal, Protocol

from telegram_spam_bot.config import Settings
from telegram_spam_bot.repositories import GroupRepository, UserRepository
from telegram_spam_bot.services.blacklist import matches_blacklist
from telegram_spam_bot.services.classification import (
    Classification,
    is_actionable_spam,
)
from telegram_spam_bot.services.moderation import UnbanResult, UserDisplay


logger = logging.getLogger(__name__)

ProcessStatus = Literal[
    "ignored_limit",
    "jevs_error",
    "not_spam",
    "exempt_ad",
    "spam_detected",
    "trusted",
]


@dataclass(frozen=True)
class ProcessResult:
    status: ProcessStatus
    probability: float | None = None
    classified_this_call: bool = False
    category: str | None = None

    @property
    def classified(self) -> bool:
        """Whether Jev returned a validated probability for this result."""
        return self.classified_this_call


class Classifier(Protocol):
    async def classify(self, text: str) -> Classification: ...


class Moderation(Protocol):
    async def ban_everywhere(
        self,
        user_id: int,
        spam_probability: float,
        *,
        category: str | None = None,
        display: UserDisplay | None = None,
    ) -> None: ...

    async def spam_category_for(self, user_id: int) -> str | None: ...

    async def ban_in_group(
        self,
        user_id: int,
        chat_id: int,
        *,
        category: str | None = None,
        display: UserDisplay | None = None,
        message_deleted: bool = True,
    ) -> None: ...

    async def unban_everywhere(self, user_id: int) -> UnbanResult: ...


@dataclass
class _LockEntry:
    lock: asyncio.Lock
    references: int = 0


class _UserLockPool:
    """Maintain one in-process serialization lock per currently active user."""

    def __init__(self) -> None:
        self._entries: dict[int, _LockEntry] = {}

    @asynccontextmanager
    async def hold(self, user_id: int) -> AsyncIterator[None]:
        entry = self._entries.get(user_id)
        if entry is None:
            entry = _LockEntry(asyncio.Lock())
            self._entries[user_id] = entry
        entry.references += 1

        acquired = False
        try:
            await entry.lock.acquire()
            acquired = True
            yield
        finally:
            if acquired:
                entry.lock.release()
            entry.references -= 1
            if entry.references == 0 and self._entries.get(user_id) is entry:
                del self._entries[user_id]


class MessageProcessor:
    """Apply the global first-successful-analyses policy for each user."""

    def __init__(
        self,
        users: UserRepository,
        groups: GroupRepository,
        classifier: Classifier,
        moderation: Moderation,
        settings: Settings,
        blacklist_matcher: Callable[[str], bool] = matches_blacklist,
    ) -> None:
        self._users = users
        self._groups = groups
        self._classifier = classifier
        self._moderation = moderation
        self._settings = settings
        self._blacklist_matcher = blacklist_matcher
        self._user_locks = _UserLockPool()

    async def process(
        self,
        chat_id: int,
        chat_type: str,
        title: str | None,
        user_id: int,
        text: str,
        display: UserDisplay | None = None,
    ) -> ProcessResult:
        """Classify one handler-validated group message without retaining its text."""
        if chat_type not in {"group", "supergroup"}:
            raise ValueError("chat_type must be 'group' or 'supergroup'")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be non-empty")

        async with self._user_locks.hold(user_id):
            result = await self._process_locked(
                chat_id, chat_type, title, user_id, text, display
            )

        logger.info(
            "message analyzed user_id=%s chat_id=%s status=%s category=%s probability=%s",
            user_id,
            chat_id,
            result.status,
            result.category,
            result.probability,
        )
        return result

    async def is_flagged(self, user_id: int) -> bool:
        """Whether the user was already detected as a spammer."""
        existing = await self._users.get(user_id)
        return existing is not None and existing.spam_detected_at is not None

    async def ban_if_flagged(
        self,
        chat_id: int,
        chat_type: str,
        title: str | None,
        user_id: int,
        display: UserDisplay | None = None,
        *,
        message_deleted: bool = True,
    ) -> bool:
        """Ban a known spammer without classifying anything."""
        async with self._user_locks.hold(user_id):
            if not await self.is_flagged(user_id):
                return False
            await self._groups.upsert_observed(chat_id, title, chat_type)
            await self._moderation.ban_in_group(
                user_id,
                chat_id,
                category=await self._moderation.spam_category_for(user_id),
                display=display,
                message_deleted=message_deleted,
            )
            return True

    async def unban(self, user_id: int) -> UnbanResult | None:
        """Undo a detection; ``None`` when the user has nothing to undo."""
        async with self._user_locks.hold(user_id):
            existing = await self._users.get(user_id)
            if existing is None or (
                existing.spam_detected_at is None and not existing.trusted
            ):
                return None
            # Trust first: an interrupted unban must not leave the user flagged.
            await self._users.trust(user_id)
            return await self._moderation.unban_everywhere(user_id)

    async def _process_locked(
        self,
        chat_id: int,
        chat_type: str,
        title: str | None,
        user_id: int,
        text: str,
        display: UserDisplay | None = None,
    ) -> ProcessResult:
        existing = await self._users.get(user_id)
        await self._groups.upsert_observed(chat_id, title, chat_type)
        if existing is not None and existing.spam_detected_at is not None:
            category = await self._moderation.spam_category_for(user_id)
            await self._moderation.ban_in_group(
                user_id, chat_id, category=category, display=display
            )
            return ProcessResult(
                "spam_detected", existing.spam_probability, False, category
            )
        if existing is not None and existing.trusted:
            return ProcessResult("trusted")

        counters = await self._users.record_eligible_message(user_id)
        if (
            counters.successful_analysis_count >= self._settings.classify_first_n
            and not self._blacklist_matcher(text)
        ):
            return ProcessResult("ignored_limit")

        try:
            classification = await self._classifier.classify(text)
            probability = _validated_probability(classification.probability)
        except Exception as error:
            # Exceptions may include request payloads; never log their message.
            logger.warning("Jev classification failed (%s)", type(error).__name__)
            return ProcessResult("jevs_error")

        threshold = self._settings.threshold_for(classification.category)

        if is_actionable_spam(classification, threshold):
            await self._moderation.ban_everywhere(
                user_id,
                probability,
                category=classification.category,
                display=display,
            )
            return ProcessResult(
                "spam_detected", probability, True, classification.category
            )
        await self._users.record_analysis(user_id, probability)
        if probability > threshold:
            return ProcessResult(
                "exempt_ad", probability, True, classification.category
            )
        return ProcessResult("not_spam", probability, True, classification.category)


def _validated_probability(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Jev returned an invalid probability")
    probability = float(value)
    if not math.isfinite(probability) or not 0 <= probability <= 1:
        raise ValueError("Jev returned an invalid probability")
    return probability
