from __future__ import annotations

import asyncio
from collections import defaultdict

import pytest
from aiogram.exceptions import TelegramForbiddenError

from telegram_spam_bot.config import Settings
from telegram_spam_bot.repositories import (
    GroupRepository,
    ModerationRepository,
    UserRepository,
)
from telegram_spam_bot.services.classification import Classification
from telegram_spam_bot.services.message_processor import MessageProcessor
from telegram_spam_bot.services.moderation import ModerationService, UserDisplay


class FakeJev:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def classify(self, text):
        self.calls.append(text)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, Classification):
            return result
        return Classification(probability=result, category="no_spam")


class FakeTelegramBot:
    def __init__(self):
        self.bans = []
        self.notices = []
        self.ban_errors = defaultdict(list)
        self.notice_errors = defaultdict(list)

    async def ban_chat_member(self, chat_id, user_id, revoke_messages=True):
        self.bans.append((chat_id, user_id, revoke_messages))
        errors = self.ban_errors[chat_id]
        if errors:
            raise errors.pop(0)

    async def send_message(self, chat_id, text, parse_mode=None):
        self.notices.append((chat_id, text, parse_mode))
        errors = self.notice_errors[chat_id]
        if errors:
            raise errors.pop(0)

    async def get_chat(self, chat_id):
        raise RuntimeError("profile lookup is not simulated")


def settings() -> Settings:
    return Settings(
        bot_token="",
        opencode_api_key="",
        jev_endpoint="https://example.invalid/jev",
        jev_model="test-model",
        db_path="unused-by-this-test",
        classify_first_n=3,
        spam_threshold=0.90,
        jev_timeout_seconds=1,
        log_level="CRITICAL",
    )


async def compose(database, jev, bot):
    groups = GroupRepository(database)
    users = UserRepository(database)
    attempts = ModerationRepository(database)
    moderation = ModerationService(bot, groups, users, attempts)
    processor = MessageProcessor(users, groups, jev, moderation, settings())
    return groups, users, attempts, processor


@pytest.mark.asyncio
async def test_three_successful_analyses_trigger_global_moderation_without_saving_text(
    database,
):
    active_ids = {-1001, -1002}
    inactive_id = -1003
    user_id = 73
    messages = ["ordinary-flow-body-a", "ordinary-flow-body-b", "spam-flow-body-c"]
    jev = FakeJev([0.12, 0.31, 0.97])
    bot = FakeTelegramBot()
    groups, users, attempts, processor = await compose(database, jev, bot)
    for chat_id in active_ids:
        await groups.set_membership(chat_id, None, "supergroup", "member", True)
    await groups.set_membership(inactive_id, None, "group", "left", False)
    display = UserDisplay(username="spammer", first_name="Spammer", last_name=None)

    results = [
        await processor.process(
            chat_id, "supergroup", None, user_id, text, display=display
        )
        for chat_id, text in zip((-1001, -1002, -1001), messages)
    ]
    fourth = await processor.process(
        -1002, "supergroup", None, user_id, "fourth-body", display=display
    )

    counters = await users.get(user_id)
    assert (counters.eligible_message_count, counters.successful_analysis_count) == (
        3,
        3,
    )
    assert [result.status for result in results] == [
        "not_spam",
        "not_spam",
        "spam_detected",
    ]
    assert fourth.status == "spam_detected"
    assert jev.calls == messages
    assert {chat_id for chat_id, _, _ in bot.bans} == active_ids
    assert set(bot.bans) == {(chat_id, user_id, True) for chat_id in active_ids}
    assert {chat_id for chat_id, *_ in bot.notices} == active_ids
    assert all(
        text == "El usuario @spammer fue expulsado y eliminado su mensaje por spam."
        for _, text, _ in bot.notices
    )
    assert all(parse_mode == "HTML" for _, _, parse_mode in bot.notices)
    assert all(inactive_id != chat_id for chat_id, _, _ in bot.bans)

    saved = []
    for table in ("groups", "users", "moderation_attempts"):
        rows = await (await database.execute(f"SELECT * FROM {table}")).fetchall()
        saved.extend(tuple(row) for row in rows)
    serialized = repr(saved)
    for text in [*messages, "fourth-body"]:
        assert text not in serialized
    outcome_rows = await (
        await database.execute(
            "SELECT chat_id, ban_status, notice_status FROM moderation_attempts"
        )
    ).fetchall()
    assert {
        (row[0], row[1], row[2]) for row in outcome_rows
    } == {(chat_id, "banned", "sent") for chat_id in active_ids}
    assert await attempts.list_pending() == []


@pytest.mark.asyncio
async def test_detection_and_attempts_commit_atomically_before_telegram_and_resume(
    database,
):
    user_id = 75
    jev = FakeJev([0.97])
    bot = FakeTelegramBot()
    groups, users, attempts, processor = await compose(database, jev, bot)
    for chat_id in (-1001, -1002):
        await groups.set_membership(chat_id, None, "supergroup", "member", True)
    await groups.set_membership(-1003, None, "group", "left", False)

    async def cancel_first_ban(chat_id, user_id, revoke_messages=True):
        bot.bans.append((chat_id, user_id, revoke_messages))
        raise asyncio.CancelledError

    bot.ban_chat_member = cancel_first_ban
    statements = []
    await database.set_trace_callback(statements.append)

    with pytest.raises(asyncio.CancelledError):
        await processor.process(-1001, "supergroup", None, user_id, "spam body")

    await database.set_trace_callback(None)
    counters = await users.get(user_id)
    assert counters.successful_analysis_count == 1
    assert counters.spam_probability == 0.97
    assert counters.spam_detected_at is not None
    assert {
        (attempt.user_id, attempt.chat_id)
        for attempt in await attempts.list_pending()
    } == {(user_id, -1001), (user_id, -1002)}
    assert [statement.upper() for statement in statements].count(
        "BEGIN IMMEDIATE"
    ) == 2
    assert [statement.upper() for statement in statements].count("COMMIT") == 2

    bot.ban_chat_member = FakeTelegramBot.ban_chat_member.__get__(bot)
    await ModerationService(
        bot, groups, users, attempts
    ).resume_pending()

    assert jev.calls == ["spam body"]
    assert {chat_id for chat_id, _, _ in bot.bans} == {-1001, -1002}
    assert {chat_id for chat_id, *_ in bot.notices} == {-1001, -1002}
    assert all(
        "fue expulsado y eliminado su mensaje por spam." in text
        for _, text, _ in bot.notices
    )
    assert all(f"tg://user?id={user_id}" in text for _, text, _ in bot.notices)
    assert await attempts.list_pending() == []


@pytest.mark.asyncio
async def test_four_non_spam_messages_enforce_composed_successful_analysis_limit(database):
    jev = FakeJev([0.1, 0.2, 0.3])
    bot = FakeTelegramBot()
    groups, users, attempts, processor = await compose(database, jev, bot)
    await groups.set_membership(-1001, None, "supergroup", "member", True)

    results = [
        await processor.process(-1001, "supergroup", None, 76, f"normal {i}")
        for i in range(4)
    ]

    assert [result.status for result in results] == [
        "not_spam",
        "not_spam",
        "not_spam",
        "ignored_limit",
    ]
    assert jev.calls == ["normal 0", "normal 1", "normal 2"]
    assert (await users.get(76)).successful_analysis_count == 3
    assert bot.bans == []
    assert bot.notices == []
    assert await attempts.list_pending() == []


@pytest.mark.asyncio
async def test_blacklist_triggers_ai_after_limit_and_only_bans_when_confirmed(
    database,
):
    user_id = 77
    jev = FakeJev(
        [
            0.1,
            0.2,
            0.15,
            Classification(0.25, "no_spam"),
            Classification(0.96, "spam_publicidad"),
        ]
    )
    bot = FakeTelegramBot()
    groups, users, attempts, processor = await compose(database, jev, bot)
    for chat_id in (-1001, -1002):
        await groups.set_membership(chat_id, None, "supergroup", "member", True)

    normal_texts = [
        "mensaje cotidiano uno",
        "mensaje cotidiano dos",
        "mensaje cotidiano tres",
    ]
    initial = [
        await processor.process(-1001, "supergroup", None, user_id, text)
        for text in normal_texts
    ]
    plain_after_limit = await processor.process(
        -1001, "supergroup", None, user_id, "mensaje cotidiano cuatro"
    )
    benign_blacklisted = await processor.process(
        -1001, "supergroup", None, user_id, "¿alguien recomienda cripto para aprender?"
    )
    spam_blacklisted = await processor.process(
        -1001, "supergroup", None, user_id, "NOS MUDAMOS, únete en https://t.me/+nuevo"
    )

    assert [result.status for result in initial] == ["not_spam"] * 3
    assert plain_after_limit.status == "ignored_limit"
    assert benign_blacklisted.status == "not_spam"
    assert spam_blacklisted.status == "spam_detected"
    assert jev.calls == [
        *normal_texts,
        "¿alguien recomienda cripto para aprender?",
        "NOS MUDAMOS, únete en https://t.me/+nuevo",
    ]
    assert {chat_id for chat_id, _, _ in bot.bans} == {-1001, -1002}
    assert all(uid == user_id for _, uid, _ in bot.bans)
    assert (await users.get(user_id)).spam_detected_at is not None
    assert await attempts.list_pending() == []


@pytest.mark.asyncio
async def test_already_flagged_user_keeps_the_category_stored_with_the_detection(
    database,
):
    user_id = 78
    jev = FakeJev([Classification(probability=0.97, category="spam_estafa")])
    bot = FakeTelegramBot()
    groups, users, attempts, processor = await compose(database, jev, bot)
    await groups.set_membership(-1001, None, "supergroup", "member", True)

    detected = await processor.process(
        -1001, "supergroup", None, user_id, "first spam body"
    )

    assert detected.status == "spam_detected"
    assert detected.category == "spam_estafa"

    again = await processor.process(
        -1001, "supergroup", None, user_id, "second spam body"
    )

    assert again.status == "spam_detected"
    assert again.category == "spam_estafa"
    assert again.probability == 0.97
    assert again.classified is False
    assert jev.calls == ["first spam body"]


@pytest.mark.asyncio
async def test_jev_timeout_fails_open_then_composed_moderation_records_group_failures(
    database, caplog
):
    user_id = 74
    timeout_message = "timeout-flow-private-body"
    valid_message = "next-valid-spam-body"
    jev = FakeJev([TimeoutError("timeout"), 0.97])
    bot = FakeTelegramBot()
    groups, users, attempts, processor = await compose(database, jev, bot)
    for chat_id in (-1001, -1002):
        await groups.set_membership(chat_id, None, "supergroup", "member", True)
    bot.ban_errors[-1001].append(
        TelegramForbiddenError(None, "not enough rights")
    )
    bot.notice_errors[-1002].append(
        TelegramForbiddenError(None, "bot cannot send messages")
    )

    failed = await processor.process(
        -1001, "supergroup", None, user_id, timeout_message
    )
    assert failed.status == "jevs_error"
    assert failed.classified is False
    assert bot.bans == []
    assert await attempts.list_pending() == []
    assert (await users.get(user_id)).successful_analysis_count == 0

    detected = await processor.process(
        -1002, "supergroup", None, user_id, valid_message
    )

    assert detected.status == "spam_detected"
    assert detected.probability == 0.97
    assert jev.calls == [timeout_message, valid_message]
    assert {chat_id for chat_id, _, _ in bot.bans} == {-1001, -1002}
    assert all(revoke_messages for _, _, revoke_messages in bot.bans)
    assert {chat_id for chat_id, *_ in bot.notices} == {-1001, -1002}
    notice_by_chat = {chat_id: text for chat_id, text, _ in bot.notices}
    assert "por falta de permisos de moderación." in notice_by_chat[-1001]
    assert "fue expulsado y eliminado su mensaje por spam." in notice_by_chat[-1002]
    assert all(f"tg://user?id={user_id}" in text for _, text, _ in bot.notices)
    assert (await users.get(user_id)).successful_analysis_count == 1
    outcome_rows = await (
        await database.execute(
            "SELECT chat_id, ban_status, notice_status, last_error "
            "FROM moderation_attempts"
        )
    ).fetchall()
    assert {
        (row[0], row[1], row[2], row[3]) for row in outcome_rows
    } == {
        (
            -1001,
            "permissions_insufficient",
            "sent",
            "telegram_permissions_insufficient",
        ),
        (-1002, "banned", "terminal_failed", "telegram_permissions_insufficient"),
    }
    counters = await users.get(user_id)
    assert counters.eligible_message_count == 2
    saved = []
    for table in ("groups", "users", "moderation_attempts"):
        rows = await (await database.execute(f"SELECT * FROM {table}")).fetchall()
        saved.extend(tuple(row) for row in rows)
    serialized = repr(saved)
    assert timeout_message not in serialized
    assert valid_message not in serialized
    assert await attempts.list_pending() == []
    assert timeout_message not in caplog.text
    assert valid_message not in caplog.text
