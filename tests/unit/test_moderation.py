from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)

from telegram_spam_bot.repositories import (
    GroupRepository,
    ModerationRepository,
    UserRepository,
)
from telegram_spam_bot.services.moderation import ModerationService, UserDisplay


class FakeBot:
    def __init__(self):
        self.bans = []
        self.messages = []
        self.ban_errors = defaultdict(list)
        self.message_errors = defaultdict(list)
        self.get_chat_calls = []
        self.get_chat_errors = {}
        self.chats = {}

    async def ban_chat_member(self, chat_id, user_id, revoke_messages=True):
        call = (chat_id, user_id, revoke_messages)
        self.bans.append(call)
        errors = self.ban_errors[chat_id]
        if errors:
            raise errors.pop(0)

    async def send_message(self, chat_id, text, parse_mode=None):
        self.messages.append((chat_id, text, parse_mode))
        errors = self.message_errors[chat_id]
        if errors:
            raise errors.pop(0)

    async def get_chat(self, chat_id):
        self.get_chat_calls.append(chat_id)
        if chat_id in self.get_chat_errors:
            raise self.get_chat_errors[chat_id]
        if chat_id not in self.chats:
            raise RuntimeError("chat not found")
        return self.chats[chat_id]


def telegram_error(error_type, message="test error", retry_after=0):
    if error_type is TelegramRetryAfter:
        return error_type(None, message, retry_after=retry_after)
    return error_type(None, message)


@pytest.mark.asyncio
async def test_ban_everywhere_fans_out_to_active_groups_and_records_per_group(
    database,
):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "supergroup", "member", True)
    await groups.set_membership(-1002, "Two", "group", "administrator", True)
    await groups.set_membership(-1003, "Inactive", "group", "left", False)
    bot = FakeBot()
    bot.ban_errors[-1002].append(
        telegram_error(TelegramForbiddenError, "not enough rights")
    )
    moderation = ModerationRepository(database)
    users = UserRepository(database)

    await ModerationService(bot, groups, users, moderation).ban_everywhere(
        42,
        0.97,
        category="spam_estafa",
        display=UserDisplay(username="juan", first_name="Juan", last_name=None),
    )

    assert bot.bans == [(-1002, 42, True), (-1001, 42, True)]
    assert [chat_id for chat_id, *_ in bot.messages] == [-1002, -1001]
    assert "permis" in bot.messages[0][1].lower()
    assert "expuls" in bot.messages[1][1].lower()
    assert all(parse_mode == "HTML" for _, _, parse_mode in bot.messages)
    assert "@juan" in bot.messages[0][1]
    assert "@juan" in bot.messages[1][1]
    assert "por estafa." in bot.messages[1][1]
    assert "Perfil del usuario" not in bot.messages[1][1]
    assert "48 horas" not in bot.messages[1][1]
    assert "One" not in bot.messages[1][1]
    assert await users.get(42) is not None
    attempts = await (await database.execute(
        "SELECT chat_id, ban_status, notice_status FROM moderation_attempts "
        "ORDER BY chat_id"
    )).fetchall()
    assert [tuple(attempt) for attempt in attempts] == [
        (-1002, "permissions_insufficient", "sent"),
        (-1001, "banned", "sent"),
    ]
    saved = await (await database.execute(
        "SELECT spam_probability, spam_detected_at FROM users WHERE user_id = 42"
    )).fetchone()
    assert saved[0] == 0.97
    assert saved[1] is not None


@pytest.mark.asyncio
async def test_failed_notice_does_not_interrupt_other_group_moderation(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "supergroup", "member", True)
    await groups.set_membership(-1002, "Two", "group", "member", True)
    bot = FakeBot()
    bot.message_errors[-1001].extend(
        [
            telegram_error(TelegramNetworkError, "connection failed"),
            telegram_error(TelegramNetworkError, "connection failed"),
        ]
    )
    moderation = ModerationRepository(database)

    await ModerationService(bot, groups, UserRepository(database), moderation).ban_everywhere(
        43, 0.98
    )

    assert bot.bans == [(-1002, 43, True), (-1001, 43, True)]
    assert [chat_id for chat_id, *_ in bot.messages] == [-1002, -1001, -1001]
    attempts = await moderation.list_pending()
    assert [(attempt.chat_id, attempt.ban_status, attempt.notice_status) for attempt in attempts] == [
        (-1001, "banned", "failed")
    ]
    assert attempts[0].last_error == "telegram_network_error"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "error_message"),
    [
        (TelegramForbiddenError, "bot cannot send messages"),
        (TelegramBadRequest, "chat not found"),
    ],
)
async def test_non_retryable_notice_failure_is_terminal_and_not_retried_on_resume(
    database, error_type, error_message
):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, None, "group", "member", True)
    bot = FakeBot()
    bot.message_errors[-1001].append(
        telegram_error(error_type, error_message)
    )
    moderation = ModerationRepository(database)
    service = ModerationService(bot, groups, UserRepository(database), moderation)

    await service.ban_everywhere(50, 0.99)

    row = await (await database.execute(
        "SELECT ban_status, notice_status FROM moderation_attempts "
        "WHERE user_id = 50 AND chat_id = -1001"
    )).fetchone()
    assert tuple(row) == ("banned", "terminal_failed")
    await service.resume_pending()
    assert [chat_id for chat_id, *_ in bot.messages] == [-1001]


@pytest.mark.asyncio
async def test_non_permission_bad_request_is_terminal_and_fanout_continues(database):
    groups = GroupRepository(database)
    for chat_id in (-1001, -1002):
        await groups.set_membership(chat_id, None, "group", "member", True)
    bot = FakeBot()
    bot.ban_errors[-1001].append(
        telegram_error(TelegramBadRequest, "user is not a member")
    )
    moderation = ModerationRepository(database)

    await ModerationService(bot, groups, UserRepository(database), moderation).ban_everywhere(
        44, 0.99
    )

    assert bot.bans == [(-1002, 44, True), (-1001, 44, True)]
    assert [chat_id for chat_id, *_ in bot.messages] == [-1002, -1001]
    attempts = await (await database.execute(
        "SELECT chat_id, ban_status, notice_status FROM moderation_attempts "
        "ORDER BY chat_id"
    )).fetchall()
    assert [tuple(attempt) for attempt in attempts] == [
        (-1002, "banned", "sent"),
        (-1001, "terminal_error", "sent"),
    ]


@pytest.mark.asyncio
async def test_bad_request_for_missing_moderation_rights_is_permission_failure(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, None, "group", "member", True)
    bot = FakeBot()
    bot.ban_errors[-1001].append(
        telegram_error(
            TelegramBadRequest,
            "not enough rights to restrict/unrestrict chat member",
        )
    )
    moderation = ModerationRepository(database)

    await ModerationService(bot, groups, UserRepository(database), moderation).ban_everywhere(
        49, 0.99
    )

    row = await (await database.execute(
        "SELECT ban_status, notice_status FROM moderation_attempts "
        "WHERE user_id = 49 AND chat_id = -1001"
    )).fetchone()
    assert tuple(row) == ("permissions_insufficient", "sent")
    assert "permis" in bot.messages[0][1].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_type", [TelegramNetworkError, TelegramServerError, TelegramRetryAfter]
)
async def test_transient_ban_error_is_retried_once_then_left_recoverable(
    database, error_type
):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, None, "group", "member", True)
    bot = FakeBot()
    bot.ban_errors[-1001].extend(
        [
            telegram_error(error_type),
            telegram_error(error_type),
        ]
    )
    moderation = ModerationRepository(database)

    await ModerationService(bot, groups, UserRepository(database), moderation).ban_everywhere(
        45, 0.99
    )

    assert bot.bans == [(-1001, 45, True), (-1001, 45, True)]
    assert (await moderation.list_pending())[0].ban_status == "retryable_error"


@pytest.mark.asyncio
async def test_retry_after_delay_is_honored_before_single_retry(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, None, "group", "member", True)
    bot = FakeBot()
    bot.ban_errors[-1001].append(
        telegram_error(TelegramRetryAfter, "rate limited", retry_after=7)
    )
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)

    await ModerationService(
        bot,
        groups,
        UserRepository(database),
        ModerationRepository(database),
        sleep_func=fake_sleep,
    ).ban_everywhere(51, 0.99)

    assert delays == [7]
    assert bot.bans == [(-1001, 51, True), (-1001, 51, True)]


@pytest.mark.asyncio
async def test_resume_retries_only_retryable_work_and_never_repeats_completed_operations(
    database,
):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "group", "member", True)
    await groups.set_membership(-1002, "Two", "group", "member", True)
    await groups.set_membership(-1003, "Inactive", "group", "member", True)
    active = await groups.list_active()
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(46, active)
    await moderation.set_ban_status(46, -1001, "banned")
    await moderation.set_notice_status(46, -1001, "sent")
    await moderation.set_ban_status(46, -1002, "permissions_insufficient")
    await moderation.set_notice_status(46, -1002, "sent")
    await moderation.set_ban_status(46, -1003, "retryable_error", "telegram_timeout")
    await groups.set_membership(-1003, "Inactive", "group", "left", False)
    bot = FakeBot()

    await ModerationService(bot, groups, UserRepository(database), moderation).resume_pending()

    assert bot.bans == []
    assert bot.messages == []
    pending = await moderation.list_pending()
    assert [(attempt.chat_id, attempt.ban_status) for attempt in pending] == [
        (-1003, "retryable_error")
    ]


@pytest.mark.asyncio
async def test_resume_retries_pending_and_failed_notices_without_repeating_ban(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "group", "member", True)
    await groups.set_membership(-1002, "Two", "group", "member", True)
    active = await groups.list_active()
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(47, active)
    await moderation.set_ban_status(47, -1001, "banned")
    await moderation.set_notice_status(47, -1001, "failed", "notice_delivery_error")
    await moderation.set_ban_status(47, -1002, "retryable_error", "telegram_timeout")
    await moderation.set_notice_status(47, -1002, "sent")
    bot = FakeBot()
    bot.ban_errors[-1002].extend(
        [
            telegram_error(TelegramNetworkError, "still unavailable"),
            telegram_error(TelegramNetworkError, "still unavailable"),
        ]
    )

    await ModerationService(bot, groups, UserRepository(database), moderation).resume_pending()

    assert bot.bans == [(-1002, 47, True), (-1002, 47, True)]
    assert [chat_id for chat_id, *_ in bot.messages] == [-1001]
    attempts = await moderation.list_pending()
    assert [(attempt.chat_id, attempt.ban_status, attempt.notice_status) for attempt in attempts] == [
        (-1002, "retryable_error", "sent")
    ]


@pytest.mark.asyncio
async def test_global_detection_and_attempts_are_seeded_before_external_calls(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "group", "member", True)
    bot = FakeBot()
    moderation = ModerationRepository(database)

    async def inspect_persisted_before_ban(chat_id, user_id, revoke_messages=True):
        saved = await (await database.execute(
            "SELECT spam_probability, spam_detected_at FROM users WHERE user_id = ?",
            (user_id,),
        )).fetchone()
        attempts = await moderation.list_pending()
        assert saved[0] == 0.95
        assert saved[1] is not None
        assert [(attempt.user_id, attempt.chat_id) for attempt in attempts] == [
            (user_id, chat_id)
        ]
        bot.bans.append((chat_id, user_id, revoke_messages))

    bot.ban_chat_member = inspect_persisted_before_ban

    await ModerationService(bot, groups, UserRepository(database), moderation).ban_everywhere(
        48, 0.95
    )

    assert bot.bans == [(-1001, 48, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("category", "label"),
    [
        ("spam_publicidad", "publicidad"),
        ("otro", "contenido sospechoso"),
        ("no_spam", "spam"),
        ("not_a_real_category", "spam"),
        (None, "spam"),
    ],
)
async def test_ban_notice_names_the_spam_type_in_readable_spanish(
    database, category, label
):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "supergroup", "member", True)
    bot = FakeBot()
    moderation = ModerationRepository(database)

    await ModerationService(
        bot, groups, UserRepository(database), moderation
    ).ban_everywhere(
        42,
        0.97,
        category=category,
        display=UserDisplay(username="juan", first_name="Juan", last_name=None),
    )

    assert bot.messages == [
        (
            -1001,
            f"El usuario @juan fue expulsado y eliminado su mensaje por {label}.",
            "HTML",
        )
    ]
    assert bot.get_chat_calls == []


@pytest.mark.asyncio
async def test_ban_notice_links_to_profile_when_user_has_no_username(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "supergroup", "member", True)
    bot = FakeBot()
    moderation = ModerationRepository(database)

    await ModerationService(
        bot, groups, UserRepository(database), moderation
    ).ban_everywhere(
        42,
        0.97,
        category="spam_estafa",
        display=UserDisplay(username=None, first_name="Ana <L>", last_name="García"),
    )

    assert bot.messages == [
        (
            -1001,
            "El usuario <a href=\"tg://user?id=42\">Ana &lt;L&gt; García</a> "
            "fue expulsado y eliminado su mensaje por estafa.",
            "HTML",
        )
    ]


@pytest.mark.asyncio
async def test_permission_failure_notice_uses_mention_instead_of_numeric_id(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, None, "group", "member", True)
    bot = FakeBot()
    bot.ban_errors[-1001].append(
        telegram_error(TelegramForbiddenError, "not enough rights")
    )
    moderation = ModerationRepository(database)

    await ModerationService(
        bot, groups, UserRepository(database), moderation
    ).ban_everywhere(
        42,
        0.99,
        category="spam_estafa",
        display=UserDisplay(username="juan", first_name="Juan", last_name=None),
    )

    text = bot.messages[0][1]
    assert text == (
        "No se pudo expulsar al usuario @juan por falta de permisos de moderación."
    )
    assert "42" not in text
    assert "Perfil del usuario" not in text


@pytest.mark.asyncio
async def test_unbannable_user_notice_uses_mention(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, None, "group", "member", True)
    bot = FakeBot()
    bot.ban_errors[-1001].append(
        telegram_error(TelegramBadRequest, "user is not a member")
    )
    moderation = ModerationRepository(database)

    await ModerationService(
        bot, groups, UserRepository(database), moderation
    ).ban_everywhere(
        42,
        0.99,
        category="spam_estafa",
        display=UserDisplay(username=None, first_name="Ana", last_name=None),
    )

    assert bot.messages[0][1] == (
        "No se pudo completar la moderación del usuario "
        '<a href="tg://user?id=42">Ana</a> en este grupo.'
    )


@pytest.mark.asyncio
async def test_resume_fetches_user_data_before_sending_pending_notice(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "group", "member", True)
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(47, await groups.list_active())
    await moderation.set_ban_status(47, -1001, "banned")
    bot = FakeBot()
    bot.chats[47] = SimpleNamespace(
        username="maria", first_name="María", last_name=None
    )

    await ModerationService(
        bot, groups, UserRepository(database), moderation
    ).resume_pending()

    assert bot.get_chat_calls == [47]
    assert bot.messages == [
        (
            -1001,
            "El usuario @maria fue expulsado y eliminado su mensaje por spam.",
            "HTML",
        )
    ]


@pytest.mark.asyncio
async def test_resume_notice_falls_back_to_profile_link_when_get_chat_fails(database):
    groups = GroupRepository(database)
    await groups.set_membership(-1001, "One", "group", "member", True)
    moderation = ModerationRepository(database)
    await moderation.seed_attempts(47, await groups.list_active())
    await moderation.set_ban_status(47, -1001, "banned")
    bot = FakeBot()
    bot.get_chat_errors[47] = RuntimeError("chat lookup failed")

    await ModerationService(
        bot, groups, UserRepository(database), moderation
    ).resume_pending()

    assert bot.messages == [
        (
            -1001,
            'El usuario <a href="tg://user?id=47">47</a> '
            "fue expulsado y eliminado su mensaje por spam.",
            "HTML",
        )
    ]
