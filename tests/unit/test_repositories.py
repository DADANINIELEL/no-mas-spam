from __future__ import annotations

import asyncio

import aiosqlite
import pytest

from telegram_spam_bot.db import open_database
from telegram_spam_bot.repositories import (
    GroupRepository,
    ModerationRepository,
    UserRepository,
)


@pytest.mark.asyncio
async def test_open_database_creates_parent_and_configures_sqlite(database_path):
    database = await open_database(database_path)
    try:
        assert database_path.exists()
        foreign_keys = await (await database.execute("PRAGMA foreign_keys")).fetchone()
        assert tuple(foreign_keys) == (1,)
        journal_mode = await (await database.execute("PRAGMA journal_mode")).fetchone()
        assert str(journal_mode[0]).lower() == "wal"
        timeout = await (await database.execute("PRAGMA busy_timeout")).fetchone()
        assert 0 < timeout[0] <= 10_000
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_user_counts_are_global_and_survive_reopen(database, database_path):
    users = UserRepository(database)
    await users.record_eligible_message(42)
    counted = await users.record_analysis(42, 0.12)
    assert counted.eligible_message_count == 1
    assert counted.successful_analysis_count == 1

    await database.close()
    reopened = await open_database(database_path)
    try:
        saved = await UserRepository(reopened).get(42)
        assert saved.eligible_message_count == 1
        assert saved.successful_analysis_count == 1
        assert saved.spam_probability == 0.12
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_concurrent_user_counter_writes_share_atomic_connection_transactions(
    database,
):
    users = UserRepository(database)
    await asyncio.gather(
        *(users.record_eligible_message(user_id) for user_id in range(1, 9))
    )

    for user_id in range(1, 9):
        saved = await users.get(user_id)
        assert saved.eligible_message_count == 1


@pytest.mark.asyncio
async def test_user_analysis_and_spam_detection_store_only_numeric_state(database):
    users = UserRepository(database)
    await users.record_eligible_message(7)
    await users.record_analysis(7, 0.94)
    await users.mark_spam_detected(7, 0.94)

    saved = await users.get(7)
    assert saved.spam_probability == 0.94
    assert saved.spam_detected_at is not None
    columns = await (await database.execute("PRAGMA table_info(users)")).fetchall()
    assert {column[1] for column in columns} == {
        "user_id",
        "eligible_message_count",
        "successful_analysis_count",
        "spam_probability",
        "spam_detected_at",
        "trusted",
    }
    assert await users.get(999) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "is_member", "active"),
    [
        ("member", False, True),
        ("administrator", False, True),
        ("restricted", True, True),
        ("restricted", False, False),
        ("left", True, False),
        ("kicked", True, False),
    ],
)
async def test_membership_updates_active_groups(database, status, is_member, active):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "Example", "supergroup", status, is_member)

    listed = await groups.list_active()
    assert [group.chat_id for group in listed] == ([-1001] if active else [])


@pytest.mark.asyncio
async def test_observed_group_updates_metadata_without_reactivating_inactive_group(
    database,
):
    groups = GroupRepository(database)
    await groups.set_membership(-1002, "Old title", "group", "left", False)
    await groups.upsert_observed(-1002, "New title", "supergroup")

    saved = await (await database.execute(
        "SELECT title, chat_type, is_active FROM groups WHERE chat_id = ?", (-1002,)
    )).fetchone()
    assert tuple(saved) == ("New title", "supergroup", 0)
    assert await groups.list_active() == []


@pytest.mark.asyncio
async def test_group_count_active_excludes_inactive_groups(database):
    groups = GroupRepository(database)
    assert await groups.count_active() == 0

    await groups.set_membership(-1001, "Active one", "supergroup", "member", True)
    await groups.set_membership(-1002, "Active two", "group", "administrator", True)
    await groups.set_membership(-1003, "Departed", "group", "left", False)

    assert await groups.count_active() == 2


@pytest.mark.asyncio
async def test_user_count_returns_zero_then_distinct_user_total(database):
    users = UserRepository(database)
    assert await users.count() == 0

    for user_id in (42, 43, 44):
        await users.record_eligible_message(user_id)
    await users.record_eligible_message(42)

    assert await users.count() == 3


@pytest.mark.asyncio
async def test_observed_group_creates_active_row_with_nullable_title(database):
    groups = GroupRepository(database)
    await groups.upsert_observed(-1003, None, "group")

    saved = (await groups.list_active())[0]
    assert saved.chat_id == -1003
    assert saved.title is None
    assert saved.chat_type == "group"


@pytest.mark.asyncio
async def test_pending_attempts_are_unique_per_user_and_group(database, groups):
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(42, groups)
    await moderation.seed_attempts(42, groups)

    assert len(await moderation.list_pending()) == len(groups)


@pytest.mark.asyncio
async def test_record_spam_detection_persists_category_for_pending_notices(
    database, groups
):
    moderation = ModerationRepository(database)

    await moderation.record_spam_detection(42, 0.97, "spam_estafa", groups)

    pending = await moderation.list_pending()
    assert [(attempt.user_id, attempt.chat_id) for attempt in pending] == [
        (42, groups[0].chat_id),
        (42, groups[1].chat_id),
    ]
    assert [attempt.spam_category for attempt in pending] == [
        "spam_estafa",
        "spam_estafa",
    ]


@pytest.mark.asyncio
async def test_seeded_attempts_expose_null_category(database, groups):
    moderation = ModerationRepository(database)

    await moderation.seed_attempts(42, groups)

    pending = await moderation.list_pending()
    assert pending
    assert all(attempt.spam_category is None for attempt in pending)


@pytest.mark.asyncio
async def test_spam_category_for_returns_the_stored_category(database, groups):
    moderation = ModerationRepository(database)

    await moderation.record_spam_detection(42, 0.97, "spam_estafa", groups)

    assert await moderation.spam_category_for(42) == "spam_estafa"
    assert await moderation.spam_category_for(99) is None


@pytest.mark.asyncio
async def test_pending_attempt_filter_keeps_notice_work_after_permanent_ban_failure(
    database, groups
):
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(42, groups)
    await moderation.set_ban_status(42, groups[0].chat_id, "permissions_insufficient")
    await moderation.set_notice_status(42, groups[0].chat_id, "pending")
    await moderation.set_ban_status(42, groups[1].chat_id, "terminal_error")
    await moderation.set_notice_status(42, groups[1].chat_id, "sent")

    pending = await moderation.list_pending()
    assert [(attempt.user_id, attempt.chat_id) for attempt in pending] == [
        (42, groups[0].chat_id)
    ]
    assert pending[0].ban_status == "permissions_insufficient"
    assert pending[0].notice_status == "pending"


@pytest.mark.asyncio
async def test_retryable_ban_or_failed_notice_remains_pending(database, groups):
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(43, groups)
    await moderation.set_ban_status(
        43, groups[0].chat_id, "retryable_error", "temporary"
    )
    await moderation.set_notice_status(43, groups[0].chat_id, "sent")
    await moderation.set_ban_status(43, groups[1].chat_id, "banned")
    await moderation.set_notice_status(43, groups[1].chat_id, "failed", "send failed")

    pending = await moderation.list_pending()
    assert [attempt.chat_id for attempt in pending] == [
        groups[0].chat_id,
        groups[1].chat_id,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsafe_error",
    [
        "token=api-secret-value",
        "401 from Telegram bot 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        "Please click this suspicious link and send me your password.",
    ],
)
async def test_unknown_moderation_errors_store_only_generic_code(
    database, groups, unsafe_error
):
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(45, groups)
    await moderation.set_ban_status(
        45, groups[0].chat_id, "retryable_error", unsafe_error
    )

    saved = (await moderation.list_pending())[0]
    assert saved.last_error == "unknown_error"
    assert unsafe_error not in saved.last_error


@pytest.mark.asyncio
async def test_moderation_error_codes_are_normalized_from_allow_list(database, groups):
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(46, groups)
    await moderation.set_ban_status(
        46, groups[0].chat_id, "retryable_error", " TELEGRAM-TIMEOUT "
    )

    saved = (await moderation.list_pending())[0]
    assert saved.last_error == "telegram_timeout"


@pytest.mark.asyncio
async def test_pending_attempts_survive_database_reopen(
    database, database_path, groups
):
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(44, groups)
    await moderation.set_ban_status(
        44, groups[0].chat_id, "retryable_error", "temporary"
    )

    await database.close()
    reopened = await open_database(database_path)
    try:
        pending = await ModerationRepository(reopened).list_pending()
        assert [(attempt.user_id, attempt.chat_id) for attempt in pending] == [
            (44, groups[0].chat_id),
            (44, groups[1].chat_id),
        ]
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_open_database_migrates_legacy_notice_status_constraint(database_path):
    database_path.parent.mkdir(parents=True)
    legacy = await aiosqlite.connect(database_path)
    await legacy.executescript(
        """
        CREATE TABLE users (user_id INTEGER PRIMARY KEY);
        CREATE TABLE groups (chat_id INTEGER PRIMARY KEY);
        CREATE TABLE moderation_attempts (
            user_id INTEGER NOT NULL REFERENCES users(user_id),
            chat_id INTEGER NOT NULL REFERENCES groups(chat_id),
            ban_status TEXT NOT NULL DEFAULT 'pending' CHECK (
                ban_status IN (
                    'pending', 'banned', 'permissions_insufficient',
                    'retryable_error', 'terminal_error'
                )
            ),
            notice_status TEXT NOT NULL DEFAULT 'pending' CHECK (
                notice_status IN ('pending', 'sent', 'failed')
            ),
            last_error TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, chat_id)
        );
        INSERT INTO users (user_id) VALUES (71);
        INSERT INTO groups (chat_id) VALUES (-7001);
        INSERT INTO moderation_attempts
            (user_id, chat_id, ban_status, notice_status, updated_at)
        VALUES (71, -7001, 'banned', 'failed', '2026-09-29T00:00:00+00:00');
        """
    )
    await legacy.commit()
    await legacy.close()

    migrated = await open_database(database_path)
    try:
        moderation = ModerationRepository(migrated)
        await moderation.set_notice_status(
            71, -7001, "terminal_failed", "telegram_permissions_insufficient"
        )
        saved = await (await migrated.execute(
            "SELECT ban_status, notice_status, last_error "
            "FROM moderation_attempts WHERE user_id = 71 AND chat_id = -7001"
        )).fetchone()
        assert tuple(saved) == (
            "banned",
            "terminal_failed",
            "telegram_permissions_insufficient",
        )
        assert await moderation.list_pending() == []
    finally:
        await migrated.close()


@pytest.mark.asyncio
async def test_open_database_adds_spam_category_to_modern_legacy_attempts(
    database_path,
):
    database_path.parent.mkdir(parents=True)
    legacy = await aiosqlite.connect(database_path)
    await legacy.executescript(
        """
        CREATE TABLE users (user_id INTEGER PRIMARY KEY);
        CREATE TABLE groups (chat_id INTEGER PRIMARY KEY);
        CREATE TABLE moderation_attempts (
            user_id INTEGER NOT NULL REFERENCES users(user_id),
            chat_id INTEGER NOT NULL REFERENCES groups(chat_id),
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
        );
        INSERT INTO users (user_id) VALUES (71);
        INSERT INTO groups (chat_id) VALUES (-7001);
        INSERT INTO moderation_attempts
            (user_id, chat_id, ban_status, notice_status, updated_at)
        VALUES (71, -7001, 'banned', 'failed', '2026-09-30T00:00:00+00:00');
        """
    )
    await legacy.commit()
    await legacy.close()

    migrated = await open_database(database_path)
    try:
        columns = await (
            await migrated.execute("PRAGMA table_info(moderation_attempts)")
        ).fetchall()
        assert "spam_category" in {column[1] for column in columns}
        pending = await ModerationRepository(migrated).list_pending()
        assert [attempt.spam_category for attempt in pending] == [None]
    finally:
        await migrated.close()
