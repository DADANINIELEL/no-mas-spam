from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Router

from telegram_spam_bot.handlers.membership import register_membership_handlers
from telegram_spam_bot.handlers.messages import register_message_handlers
from telegram_spam_bot.repositories import GroupRepository


def _message(
    *,
    chat_type="group",
    text="hello",
    caption=None,
    user_id=42,
    is_bot=False,
    sender_chat=None,
    **service_fields,
):
    return SimpleNamespace(
        chat=SimpleNamespace(id=-1001, type=chat_type, title="Example"),
        from_user=(
            None
            if user_id is None
            else SimpleNamespace(id=user_id, is_bot=is_bot)
        ),
        sender_chat=sender_chat,
        text=text,
        caption=caption,
        **service_fields,
    )


def _membership_update(status, is_member=False):
    return SimpleNamespace(
        chat=SimpleNamespace(id=-1001, title="Example", type="supergroup"),
        new_chat_member=SimpleNamespace(status=status, is_member=is_member),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "expected_content"),
    [
        (_message(chat_type="group", text="plain text"), "plain text"),
        (_message(chat_type="supergroup", text=None, caption="caption"), "caption"),
    ],
)
async def test_text_and_caption_from_group_humans_reach_processor(
    message, expected_content
):
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))
    )
    processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(message)

    processor.process.assert_awaited_once_with(
        chat_id=-1001,
        chat_type=message.chat.type,
        title="Example",
        user_id=42,
        text=expected_content,
    )
    bot.get_chat_member.assert_awaited_once_with(chat_id=-1001, user_id=42)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        _message(chat_type="private"),
        _message(chat_type="channel"),
        _message(sender_chat=SimpleNamespace(id=-42)),
        _message(user_id=None),
        _message(text="", caption=None),
        _message(text=" \n ", caption=None),
        _message(text=None, caption="  "),
        _message(text=None, caption=None),
        _message(text="service text", pinned_message=object()),
        _message(text=None, caption="photo caption", is_bot=True),
    ],
)
async def test_ineligible_updates_do_not_reach_processor(message):
    bot = SimpleNamespace(get_chat_member=AsyncMock())
    processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(message)

    processor.process.assert_not_awaited()
    bot.get_chat_member.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["creator", "administrator"])
async def test_administrators_and_creators_are_not_classified(status):
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status=status))
    )
    processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(_message())

    bot.get_chat_member.assert_awaited_once_with(chat_id=-1001, user_id=42)
    processor.process.assert_not_awaited()


@pytest.mark.asyncio
async def test_membership_lookup_error_safely_skips_classification():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(side_effect=RuntimeError("offline"))
    )
    processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(_message())

    processor.process.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "is_member", "expected_active"),
    [
        ("member", False, True),
        ("administrator", False, True),
        ("restricted", True, True),
        ("restricted", False, False),
        ("left", False, False),
        ("kicked", False, False),
    ],
)
async def test_membership_updates_persist_active_state(
    database, status, is_member, expected_active
):
    groups = GroupRepository(database)
    router = Router()
    register_membership_handlers(router, groups)

    await router.my_chat_member.handlers[0].callback(
        _membership_update(status, is_member)
    )

    active_groups = await groups.list_active()
    assert [group.chat_id for group in active_groups] == (
        [-1001] if expected_active else []
    )
    stored = await (
        await database.execute(
            "SELECT title, chat_type, is_active FROM groups WHERE chat_id = -1001"
        )
    ).fetchone()
    assert tuple(stored) == ("Example", "supergroup", int(expected_active))


@pytest.mark.asyncio
async def test_membership_updates_ignore_non_group_chats():
    groups = SimpleNamespace(set_membership=AsyncMock())
    router = Router()
    register_membership_handlers(router, groups)
    update = _membership_update("member")
    update.chat.type = "private"

    await router.my_chat_member.handlers[0].callback(update)

    groups.set_membership.assert_not_awaited()


@pytest.mark.asyncio
async def test_main_resumes_pending_before_polling_and_closes_all_resources(monkeypatch):
    from telegram_spam_bot import main as app

    events = []
    database = SimpleNamespace(
        close=AsyncMock(side_effect=lambda: events.append("db.close"))
    )
    jev_session = SimpleNamespace(
        close=AsyncMock(side_effect=lambda: events.append("jev.close"))
    )
    bot_session = SimpleNamespace(
        close=AsyncMock(side_effect=lambda: events.append("telegram.close"))
    )
    bot = SimpleNamespace(session=bot_session)

    class FakeDispatcher:
        def include_router(self, router):
            events.append("include_router")

        async def start_polling(self, bot, *, allowed_updates, close_bot_session):
            events.append("poll")
            assert allowed_updates == ["message", "my_chat_member"]
            assert close_bot_session is False

    class FakeModeration:
        def __init__(self, *args):
            pass

        async def resume_pending(self):
            events.append("resume")

    class FakeSettings:
        bot_token = "bot-token"
        opencode_api_key = "api-secret"
        jev_endpoint = "https://example.test"
        jev_model = "jev-test"
        db_path = "bot.sqlite3"
        classify_first_n = 3
        spam_threshold = 0.9
        jev_timeout_seconds = 1
        log_level = "INFO"

    settings_loader = Mock(return_value=FakeSettings())
    monkeypatch.setattr(
        app, "Settings", SimpleNamespace(from_env=settings_loader)
    )
    monkeypatch.setattr(app, "open_database", AsyncMock(return_value=database))
    monkeypatch.setattr(app.aiohttp, "ClientSession", Mock(return_value=jev_session))
    monkeypatch.setattr(app, "Bot", Mock(return_value=bot))
    monkeypatch.setattr(app, "Dispatcher", Mock(return_value=FakeDispatcher()))
    monkeypatch.setattr(app, "ModerationService", FakeModeration)

    class FakeRepository:
        def __init__(self, database):
            pass

    monkeypatch.setattr(app, "GroupRepository", FakeRepository)
    monkeypatch.setattr(app, "UserRepository", FakeRepository)
    monkeypatch.setattr(app, "ModerationRepository", FakeRepository)

    await app.main()

    settings_loader.assert_called_once_with()
    assert events.index("resume") < events.index("poll")
    assert events[-3:] == ["telegram.close", "jev.close", "db.close"]
    bot_session.close.assert_awaited_once()
    jev_session.close.assert_awaited_once()
    database.close.assert_awaited_once()
