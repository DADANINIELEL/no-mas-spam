"""Global per-user counters and spam detection state."""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import math

import aiosqlite

from telegram_spam_bot.db import database_lock


@dataclass(frozen=True)
class UserCounters:
    user_id: int
    eligible_message_count: int
    successful_analysis_count: int
    spam_probability: float | None
    spam_detected_at: str | None
    trusted: bool = False


class UserRepository:
    def __init__(self, database: aiosqlite.Connection):
        self._database = database

    async def record_eligible_message(self, user_id: int) -> UserCounters:
        async with _transaction(self._database):
            await _ensure_user(self._database, user_id)
            await self._database.execute(
                "UPDATE users SET eligible_message_count = eligible_message_count + 1 WHERE user_id = ?",
                (user_id,),
            )
            return await self._get_required(user_id)

    async def record_analysis(
        self, user_id: int, spam_probability: float
    ) -> UserCounters:
        probability = _validate_probability(spam_probability)
        async with _transaction(self._database):
            await _ensure_user(self._database, user_id)
            await self._database.execute(
                """
                UPDATE users
                SET successful_analysis_count = successful_analysis_count + 1,
                    spam_probability = ?
                WHERE user_id = ?
                """,
                (probability, user_id),
            )
            return await self._get_required(user_id)

    async def mark_spam_detected(self, user_id: int, spam_probability: float) -> None:
        probability = _validate_probability(spam_probability)
        async with _transaction(self._database):
            await _ensure_user(self._database, user_id)
            await self._database.execute(
                """
                UPDATE users
                SET spam_probability = ?, spam_detected_at = ?
                WHERE user_id = ?
                """,
                (probability, _utc_now(), user_id),
            )

    async def trust(self, user_id: int) -> None:
        """Clear a detection and exempt the user from automatic checks."""
        async with _transaction(self._database):
            await _ensure_user(self._database, user_id)
            await self._database.execute(
                """
                UPDATE users
                SET spam_detected_at = NULL, spam_probability = NULL, trusted = 1
                WHERE user_id = ?
                """,
                (user_id,),
            )

    async def list_flagged(self, limit: int = 10) -> list[UserCounters]:
        """Return the most recently detected spammers."""
        async with database_lock(self._database):
            cursor = await self._database.execute(
                """
                SELECT user_id, eligible_message_count, successful_analysis_count,
                       spam_probability, spam_detected_at, trusted
                FROM users WHERE spam_detected_at IS NOT NULL
                ORDER BY spam_detected_at DESC LIMIT ?
                """,
                (limit,),
            )
            rows = await cursor.fetchall()
        return [_user_counters(row) for row in rows]

    async def count(self) -> int:
        async with database_lock(self._database):
            cursor = await self._database.execute("SELECT COUNT(*) FROM users")
            row = await cursor.fetchone()
        return int(row[0])

    async def get(self, user_id: int) -> UserCounters | None:
        async with database_lock(self._database):
            return await self._get(user_id)

    async def _get(self, user_id: int) -> UserCounters | None:
        cursor = await self._database.execute(
            """
            SELECT user_id, eligible_message_count, successful_analysis_count,
                   spam_probability, spam_detected_at, trusted
            FROM users WHERE user_id = ?
            """,
            (user_id,),
        )
        row = await cursor.fetchone()
        return _user_counters(row) if row is not None else None

    async def _get_required(self, user_id: int) -> UserCounters:
        result = await self._get(user_id)
        assert result is not None
        return result


@asynccontextmanager
async def _transaction(database: aiosqlite.Connection):
    """Serialize atomic read-modify-writes on the shared SQLite connection."""
    async with database_lock(database):
        await database.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            await database.rollback()
            raise
        else:
            try:
                await database.commit()
            except BaseException:
                await database.rollback()
                raise


async def _ensure_user(database: aiosqlite.Connection, user_id: int) -> None:
    await database.execute(
        "INSERT INTO users (user_id) VALUES (?) ON CONFLICT(user_id) DO NOTHING",
        (user_id,),
    )


def _user_counters(row: aiosqlite.Row) -> UserCounters:
    return UserCounters(
        user_id=row["user_id"],
        eligible_message_count=row["eligible_message_count"],
        successful_analysis_count=row["successful_analysis_count"],
        spam_probability=row["spam_probability"],
        spam_detected_at=row["spam_detected_at"],
        trusted=bool(row["trusted"]),
    )


def _validate_probability(value: float) -> float:
    try:
        probability = float(value)
    except (TypeError, ValueError):
        raise ValueError("spam_probability must be a number between 0 and 1") from None
    if not math.isfinite(probability) or not 0 <= probability <= 1:
        raise ValueError("spam_probability must be a number between 0 and 1")
    return probability


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
