"""Persistence operations for groups observed by the bot."""

from dataclasses import dataclass
from datetime import datetime, timezone

import aiosqlite

from telegram_spam_bot.db import database_lock


@dataclass(frozen=True)
class Group:
    chat_id: int
    title: str | None
    chat_type: str
    is_active: bool
    first_seen_at: str
    updated_at: str


class GroupRepository:
    def __init__(self, database: aiosqlite.Connection):
        self._database = database

    async def upsert_observed(
        self, chat_id: int, title: str | None, chat_type: str
    ) -> None:
        """Record a group message without reactivating an existing inactive row."""
        _validate_chat_type(chat_type)
        now = _utc_now()
        async with database_lock(self._database):
            await self._database.execute(
                """
                INSERT INTO groups (chat_id, title, chat_type, is_active, first_seen_at, updated_at)
                VALUES (?, ?, ?, 1, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    chat_type = excluded.chat_type,
                    updated_at = excluded.updated_at
                """,
                (chat_id, title, chat_type, now, now),
            )

    async def set_membership(
        self,
        chat_id: int,
        title: str | None,
        chat_type: str,
        status: str,
        is_member: bool,
    ) -> None:
        """Upsert membership state; only known-present bot states are active."""
        _validate_chat_type(chat_type)
        active = status in {"member", "administrator"} or (
            status == "restricted" and is_member
        )
        now = _utc_now()
        async with database_lock(self._database):
            await self._database.execute(
                """
                INSERT INTO groups (chat_id, title, chat_type, is_active, first_seen_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    chat_type = excluded.chat_type,
                    is_active = excluded.is_active,
                    updated_at = excluded.updated_at
                """,
                (chat_id, title, chat_type, int(active), now, now),
            )

    async def count_active(self) -> int:
        async with database_lock(self._database):
            cursor = await self._database.execute(
                "SELECT COUNT(*) FROM groups WHERE is_active = 1"
            )
            row = await cursor.fetchone()
        return int(row[0])

    async def list_active(self) -> list[Group]:
        async with database_lock(self._database):
            cursor = await self._database.execute(
                """
                SELECT chat_id, title, chat_type, is_active, first_seen_at, updated_at
                FROM groups
                WHERE is_active = 1
                ORDER BY chat_id
                """
            )
            rows = await cursor.fetchall()
        return [
            Group(
                chat_id=row["chat_id"],
                title=row["title"],
                chat_type=row["chat_type"],
                is_active=bool(row["is_active"]),
                first_seen_at=row["first_seen_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]


def _validate_chat_type(chat_type: str) -> None:
    if chat_type not in {"group", "supergroup"}:
        raise ValueError("chat_type must be 'group' or 'supergroup'")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
