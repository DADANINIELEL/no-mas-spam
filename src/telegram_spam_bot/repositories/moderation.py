"""Per-user, per-group ban and notice recovery state."""

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

import aiosqlite

from telegram_spam_bot.db import database_lock
from telegram_spam_bot.repositories.groups import Group


BAN_STATUSES = frozenset(
    {
        "pending",
        "banned",
        "permissions_insufficient",
        "retryable_error",
        "terminal_error",
    }
)
NOTICE_STATUSES = frozenset({"pending", "sent", "failed", "terminal_failed"})
ERROR_CODES = frozenset(
    {
        "telegram_api_error",
        "telegram_network_error",
        "telegram_permissions_insufficient",
        "telegram_rate_limited",
        "telegram_retryable_error",
        "telegram_terminal_error",
        "telegram_timeout",
        "notice_delivery_error",
        "unknown_error",
    }
)
UNKNOWN_ERROR_CODE = "unknown_error"


@dataclass(frozen=True)
class ModerationAttempt:
    user_id: int
    chat_id: int
    ban_status: str
    notice_status: str
    last_error: str | None
    updated_at: str
    spam_category: str | None = None


class ModerationRepository:
    def __init__(self, database: aiosqlite.Connection):
        self._database = database

    async def seed_attempts(self, user_id: int, groups: Iterable[Group]) -> None:
        """Create pending work once for each detected-user/active-group pair."""
        async with database_lock(self._database):
            await self._database.execute("BEGIN IMMEDIATE")
            try:
                await self._database.execute(
                    "INSERT INTO users (user_id) VALUES (?) ON CONFLICT(user_id) DO NOTHING",
                    (user_id,),
                )
                now = _utc_now()
                for group in groups:
                    await self._database.execute(
                        """
                        INSERT INTO moderation_attempts
                            (user_id, chat_id, ban_status, notice_status, updated_at)
                        VALUES (?, ?, 'pending', 'pending', ?)
                        ON CONFLICT(user_id, chat_id) DO NOTHING
                        """,
                        (user_id, group.chat_id, now),
                    )
                await self._database.commit()
            except BaseException:
                await self._database.rollback()
                raise

    async def record_spam_detection(
        self,
        user_id: int,
        spam_probability: float,
        category: str | None,
        groups: Iterable[Group],
    ) -> None:
        """Atomically persist the successful spam analysis and its group work."""
        try:
            probability = float(spam_probability)
        except (TypeError, ValueError):
            raise ValueError(
                "spam_probability must be a number between 0 and 1"
            ) from None
        if not math.isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError("spam_probability must be a number between 0 and 1")

        async with database_lock(self._database):
            await self._database.execute("BEGIN IMMEDIATE")
            try:
                await self._database.execute(
                    "INSERT INTO users (user_id) VALUES (?) ON CONFLICT(user_id) DO NOTHING",
                    (user_id,),
                )
                now = _utc_now()
                await self._database.execute(
                    """
                    UPDATE users
                    SET successful_analysis_count = successful_analysis_count + 1,
                        spam_probability = ?, spam_detected_at = ?
                    WHERE user_id = ?
                    """,
                    (probability, now, user_id),
                )
                for group in groups:
                    await self._database.execute(
                        """
                        INSERT INTO moderation_attempts
                            (user_id, chat_id, ban_status, notice_status,
                             spam_category, updated_at)
                        VALUES (?, ?, 'pending', 'pending', ?, ?)
                        ON CONFLICT(user_id, chat_id) DO NOTHING
                        """,
                        (user_id, group.chat_id, category, now),
                    )
                await self._database.commit()
            except BaseException:
                await self._database.rollback()
                raise

    async def ensure_attempt(
        self, user_id: int, chat_id: int, category: str | None
    ) -> None:
        """Create pending work for one group unless it already exists."""
        async with database_lock(self._database):
            await self._database.execute(
                """
                INSERT INTO moderation_attempts
                    (user_id, chat_id, ban_status, notice_status,
                     spam_category, updated_at)
                VALUES (?, ?, 'pending', 'pending', ?, ?)
                ON CONFLICT(user_id, chat_id) DO NOTHING
                """,
                (user_id, chat_id, category, _utc_now()),
            )

    async def chat_ids_for(self, user_id: int) -> list[int]:
        async with database_lock(self._database):
            cursor = await self._database.execute(
                "SELECT chat_id FROM moderation_attempts "
                "WHERE user_id = ? ORDER BY chat_id",
                (user_id,),
            )
            rows = await cursor.fetchall()
        return [row["chat_id"] for row in rows]

    async def delete_attempt(self, user_id: int, chat_id: int) -> None:
        async with database_lock(self._database):
            await self._database.execute(
                "DELETE FROM moderation_attempts WHERE user_id = ? AND chat_id = ?",
                (user_id, chat_id),
            )

    async def set_ban_status(
        self, user_id: int, chat_id: int, status: str, error: str | None = None
    ) -> None:
        if status not in BAN_STATUSES:
            raise ValueError("unsupported ban status")
        await self._set_status("ban_status", status, user_id, chat_id, error)

    async def set_notice_status(
        self, user_id: int, chat_id: int, status: str, error: str | None = None
    ) -> None:
        if status not in NOTICE_STATUSES:
            raise ValueError("unsupported notice status")
        await self._set_status("notice_status", status, user_id, chat_id, error)

    async def spam_category_for(self, user_id: int) -> str | None:
        """Return the spam category stored with the user's detection."""
        async with database_lock(self._database):
            cursor = await self._database.execute(
                """
                SELECT spam_category FROM moderation_attempts
                WHERE user_id = ? AND spam_category IS NOT NULL
                ORDER BY updated_at DESC, chat_id ASC
                LIMIT 1
                """,
                (user_id,),
            )
            row = await cursor.fetchone()
        return row["spam_category"] if row is not None else None

    async def list_pending(self) -> list[ModerationAttempt]:
        async with database_lock(self._database):
            cursor = await self._database.execute(
                """
                SELECT user_id, chat_id, ban_status, notice_status, last_error,
                       updated_at, spam_category
                FROM moderation_attempts
                WHERE ban_status IN ('pending', 'retryable_error')
                   OR notice_status IN ('pending', 'failed')
                ORDER BY user_id, chat_id
                """
            )
            rows = await cursor.fetchall()
        return [
            ModerationAttempt(
                user_id=row["user_id"],
                chat_id=row["chat_id"],
                ban_status=row["ban_status"],
                notice_status=row["notice_status"],
                last_error=row["last_error"],
                updated_at=row["updated_at"],
                spam_category=row["spam_category"],
            )
            for row in rows
        ]

    async def _set_status(
        self,
        column: str,
        status: str,
        user_id: int,
        chat_id: int,
        error: str | None,
    ) -> None:
        safe_error_code = _safe_error_code(error)
        async with database_lock(self._database):
            cursor = await self._database.execute(
                f"""
                UPDATE moderation_attempts
                SET {column} = ?, last_error = ?, updated_at = ?
                WHERE user_id = ? AND chat_id = ?
                """,
                (status, safe_error_code, _utc_now(), user_id, chat_id),
            )
        if cursor.rowcount == 0:
            raise KeyError("moderation attempt does not exist")


def _safe_error_code(error: str | None) -> str | None:
    if error is None:
        return None
    if not isinstance(error, str):
        raise TypeError("error must be a string or None")
    normalized = re.sub(r"[\s-]+", "_", error.strip().lower())
    if normalized in ERROR_CODES:
        return normalized
    return UNKNOWN_ERROR_CODE


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
