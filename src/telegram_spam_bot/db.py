"""SQLite connection setup and persistent schema."""

import asyncio
from pathlib import Path

import aiosqlite


BUSY_TIMEOUT_MS = 5_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS groups (
    chat_id INTEGER PRIMARY KEY,
    title TEXT,
    chat_type TEXT NOT NULL CHECK (chat_type IN ('group', 'supergroup')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    eligible_message_count INTEGER NOT NULL DEFAULT 0
        CHECK (eligible_message_count >= 0),
    successful_analysis_count INTEGER NOT NULL DEFAULT 0
        CHECK (successful_analysis_count >= 0),
    spam_probability REAL CHECK (
        spam_probability IS NULL OR spam_probability BETWEEN 0 AND 1
    ),
    spam_detected_at TEXT,
    trusted INTEGER NOT NULL DEFAULT 0 CHECK (trusted IN (0, 1))
);

CREATE TABLE IF NOT EXISTS moderation_attempts (
    user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    chat_id INTEGER NOT NULL REFERENCES groups(chat_id) ON DELETE CASCADE,
    ban_status TEXT NOT NULL DEFAULT 'pending' CHECK (
        ban_status IN (
            'pending', 'banned', 'permissions_insufficient',
            'retryable_error', 'terminal_error'
        )
    ),
    notice_status TEXT NOT NULL DEFAULT 'pending' CHECK (
        notice_status IN ('pending', 'sent', 'failed', 'terminal_failed')
    ),
    last_error TEXT,
    spam_category TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, chat_id)
);
"""


async def open_database(path: Path) -> aiosqlite.Connection:
    """Open a persistent SQLite database and ensure its operational schema."""
    database_path = Path(path)
    database_path.parent.mkdir(parents=True, exist_ok=True)

    connection = await aiosqlite.connect(
        database_path,
        timeout=BUSY_TIMEOUT_MS / 1_000,
        isolation_level=None,
    )
    try:
        connection.row_factory = aiosqlite.Row
        await connection.execute("PRAGMA foreign_keys = ON")
        await connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        await connection.execute("PRAGMA journal_mode = WAL")
        await connection.executescript(_SCHEMA)
        await _migrate_moderation_notice_status(connection)
        await _migrate_moderation_spam_category(connection)
        await _migrate_users_trusted(connection)
        connection._telegram_spam_bot_lock = asyncio.Lock()
        return connection
    except BaseException:
        await connection.close()
        raise


async def _migrate_moderation_notice_status(
    connection: aiosqlite.Connection,
) -> None:
    """Extend the notice status check on databases created by the old schema."""
    cursor = await connection.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE type = 'table' AND name = 'moderation_attempts'"
    )
    row = await cursor.fetchone()
    if row is None or "'terminal_failed'" in row["sql"]:
        return

    await connection.execute("BEGIN IMMEDIATE")
    try:
        await connection.execute(
            """
            CREATE TABLE moderation_attempts_new (
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                chat_id INTEGER NOT NULL REFERENCES groups(chat_id) ON DELETE CASCADE,
                ban_status TEXT NOT NULL DEFAULT 'pending' CHECK (
                    ban_status IN (
                        'pending', 'banned', 'permissions_insufficient',
                        'retryable_error', 'terminal_error'
                    )
                ),
                notice_status TEXT NOT NULL DEFAULT 'pending' CHECK (
                    notice_status IN (
                        'pending', 'sent', 'failed', 'terminal_failed'
                    )
                ),
                last_error TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, chat_id)
            )
            """
        )
        await connection.execute(
            """
            INSERT INTO moderation_attempts_new
                (user_id, chat_id, ban_status, notice_status, last_error, updated_at)
            SELECT user_id, chat_id, ban_status, notice_status, last_error, updated_at
            FROM moderation_attempts
            """
        )
        await connection.execute("DROP TABLE moderation_attempts")
        await connection.execute(
            "ALTER TABLE moderation_attempts_new RENAME TO moderation_attempts"
        )
        await connection.commit()
    except BaseException:
        await connection.rollback()
        raise


async def _migrate_moderation_spam_category(
    connection: aiosqlite.Connection,
) -> None:
    """Add the notice category column on databases created by the old schema."""
    cursor = await connection.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE type = 'table' AND name = 'moderation_attempts'"
    )
    row = await cursor.fetchone()
    if row is None or "spam_category" in row["sql"]:
        return

    await connection.execute(
        "ALTER TABLE moderation_attempts ADD COLUMN spam_category TEXT"
    )


async def _migrate_users_trusted(connection: aiosqlite.Connection) -> None:
    """Add the trusted flag on databases created by the old schema."""
    cursor = await connection.execute("PRAGMA table_info(users)")
    if any(row["name"] == "trusted" for row in await cursor.fetchall()):
        return

    await connection.execute(
        "ALTER TABLE users ADD COLUMN trusted INTEGER NOT NULL DEFAULT 0 "
        "CHECK (trusted IN (0, 1))"
    )


def database_lock(connection: aiosqlite.Connection) -> asyncio.Lock:
    """Return the shared operation lock for this single-process connection."""
    lock = getattr(connection, "_telegram_spam_bot_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        connection._telegram_spam_bot_lock = lock
    return lock
