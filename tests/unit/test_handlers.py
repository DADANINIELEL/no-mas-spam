from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from telegram_spam_bot.handlers.membership import register_membership_handlers
from telegram_spam_bot.handlers.messages import register_message_handlers
from telegram_spam_bot.handlers.private import register_private_inspection_handlers
from telegram_spam_bot.repositories import GroupRepository
from telegram_spam_bot.services.inspector import InspectionResult
from telegram_spam_bot.services.jev import JevError
from telegram_spam_bot.services.message_processor import ProcessResult
from telegram_spam_bot.services.moderation import UserDisplay


def _message(
    *,
    chat_type="group",
    text="hello",
    caption=None,
    user_id=42,
    is_bot=False,
    sender_chat=None,
    message_id=101,
    username=None,
    first_name="Test",
    last_name=None,
    **service_fields,
):
    return SimpleNamespace(
        chat=SimpleNamespace(id=-1001, type=chat_type, title="Example"),
        from_user=(
            None
            if user_id is None
            else SimpleNamespace(
                id=user_id,
                is_bot=is_bot,
                username=username,
                first_name=first_name,
                last_name=last_name,
            )
        ),
        sender_chat=sender_chat,
        message_id=message_id,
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
        display=UserDisplay(username=None, first_name="Test", last_name=None),
    )
    bot.get_chat_member.assert_awaited_once_with(chat_id=-1001, user_id=42)


@pytest.mark.asyncio
async def test_author_profile_reaches_processor_for_group_mentions():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))
    )
    processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(
        _message(username="juana", first_name="Juana", last_name="Pérez")
    )

    display = processor.process.await_args.kwargs["display"]
    assert display == UserDisplay(
        username="juana", first_name="Juana", last_name="Pérez"
    )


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
async def test_spam_detection_deletes_the_triggering_message():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(),
    )
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("spam_detected", 0.97))
    )
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(_message(message_id=555))

    bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=555)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    ["not_spam", "exempt_ad", "ignored_limit", "jevs_error"],
)
async def test_non_spam_results_do_not_delete_the_message(status):
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(),
    )
    processor = SimpleNamespace(process=AsyncMock(return_value=ProcessResult(status)))
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(_message())

    bot.delete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_failure_is_logged_without_message_text(caplog):
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(side_effect=RuntimeError("payload-secret")),
    )
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("spam_detected", 0.97))
    )
    router = Router()
    register_message_handlers(router, bot, processor)
    secret = "spam-body-not-logged"

    with caplog.at_level(logging.WARNING):
        await router.message.handlers[0].callback(_message(text=secret))

    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "deletion failed" in joined
    assert "RuntimeError" in joined
    assert secret not in joined
    assert "payload-secret" not in joined


@pytest.mark.asyncio
async def test_delete_permission_failure_posts_warning_in_group():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(
            side_effect=TelegramForbiddenError(None, "not enough rights")
        ),
        send_message=AsyncMock(),
    )
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("spam_detected", 0.97))
    )
    router = Router()
    register_message_handlers(router, bot, processor)
    secret = "spam-body-not-logged"

    await router.message.handlers[0].callback(_message(text=secret))

    bot.send_message.assert_awaited_once()
    sent = bot.send_message.await_args.kwargs
    assert sent["chat_id"] == -1001
    assert "Borrar mensajes" in sent["text"]
    assert secret not in sent["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("boom"),
        TelegramBadRequest(None, "message to delete not found"),
    ],
)
async def test_delete_non_permission_failure_does_not_post_warning(error):
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(side_effect=error),
        send_message=AsyncMock(),
    )
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("spam_detected", 0.97))
    )
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.handlers[0].callback(_message())

    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_warning_send_failure_does_not_break_handler(caplog):
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(
            side_effect=TelegramForbiddenError(None, "not enough rights")
        ),
        send_message=AsyncMock(side_effect=RuntimeError("payload-secret")),
    )
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("spam_detected", 0.97))
    )
    router = Router()
    register_message_handlers(router, bot, processor)

    with caplog.at_level(logging.WARNING):
        await router.message.handlers[0].callback(_message(text="spam-body"))

    bot.send_message.assert_awaited_once()
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "payload-secret" not in joined
    assert "spam-body" not in joined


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
        daniel_user_id = 42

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

        async def count_active(self):
            events.append("count_active")
            return 0

        async def count(self):
            events.append("count_users")
            return 0

    monkeypatch.setattr(app, "GroupRepository", FakeRepository)
    monkeypatch.setattr(app, "UserRepository", FakeRepository)
    monkeypatch.setattr(app, "ModerationRepository", FakeRepository)

    classifier = SimpleNamespace(classify=AsyncMock(), check_connection=AsyncMock())
    monkeypatch.setattr(app, "JevClient", Mock(return_value=classifier))

    private_registration = Mock()
    monkeypatch.setattr(
        app, "register_private_inspection_handlers", private_registration, raising=False
    )

    await app.main()

    settings_loader.assert_called_once_with()
    assert events.index("resume") < events.index("poll")
    assert events.index("count_users") < events.index("poll")
    assert events[-3:] == ["telegram.close", "jev.close", "db.close"]
    bot_session.close.assert_awaited_once()
    jev_session.close.assert_awaited_once()
    database.close.assert_awaited_once()
    private_registration.assert_called_once()
    assert private_registration.call_args.args[2] == 42
    classifier.check_connection.assert_awaited_once()


def _private_message(
    *,
    user_id=42,
    text="hello",
    caption=None,
    chat_type="private",
    is_bot=False,
    from_user="default",
):
    return SimpleNamespace(
        chat=SimpleNamespace(id=7, type=chat_type, title=None),
        from_user=(
            SimpleNamespace(id=user_id, is_bot=is_bot)
            if from_user == "default"
            else from_user
        ),
        text=text,
        caption=caption,
        answer=AsyncMock(),
    )


def _register_private(inspector, allowed_user_id):
    router = Router()
    register_private_inspection_handlers(router, inspector, allowed_user_id)
    return router.message.handlers[0].callback


@pytest.mark.asyncio
async def test_private_message_from_allowed_user_reports_classification():
    inspector = SimpleNamespace(
        inspect=AsyncMock(
            return_value=InspectionResult(
                probability=0.02, category="no_spam", is_spam=False, threshold=0.90
            )
        )
    )
    callback = _register_private(inspector, allowed_user_id=42)
    message = _private_message(text="hola")

    await callback(message)

    inspector.inspect.assert_awaited_once_with("hola")
    message.answer.assert_awaited_once_with(
        "Spam: no\nCategoría: no_spam\nProbabilidad: 0.0200\nUmbral: 0.90"
    )


@pytest.mark.asyncio
async def test_private_caption_is_inspected_when_text_is_absent():
    inspector = SimpleNamespace(
        inspect=AsyncMock(
            return_value=InspectionResult(
                probability=0.95, category="spam_estafa", is_spam=True, threshold=0.90
            )
        )
    )
    callback = _register_private(inspector, allowed_user_id=42)
    message = _private_message(text=None, caption="caption text")

    await callback(message)

    inspector.inspect.assert_awaited_once_with("caption text")
    message.answer.assert_awaited_once_with(
        "Spam: sí\nCategoría: spam_estafa\nProbabilidad: 0.9500\nUmbral: 0.90"
    )


@pytest.mark.asyncio
async def test_private_reply_reflects_academy_exemption():
    inspector = SimpleNamespace(
        inspect=AsyncMock(
            return_value=InspectionResult(
                probability=0.95,
                category="anuncio_academia",
                is_spam=False,
                threshold=0.90,
            )
        )
    )
    callback = _register_private(inspector, allowed_user_id=42)
    message = _private_message(text="anuncio de curso")

    await callback(message)

    message.answer.assert_awaited_once_with(
        "Spam: no\nCategoría: anuncio_academia\nProbabilidad: 0.9500\nUmbral: 0.90"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "allowed_user_id"),
    [
        (_private_message(user_id=7), 42),
        (_private_message(from_user=None), 42),
        (_private_message(is_bot=True), 42),
        (_private_message(chat_type="group"), 42),
        (_private_message(text="", caption=None), 42),
        (_private_message(text="  ", caption=None), 42),
        (_private_message(text=None, caption=None), 42),
        (_private_message(), None),
    ],
)
async def test_ineligible_private_updates_are_ignored(message, allowed_user_id):
    inspector = SimpleNamespace(inspect=AsyncMock())
    callback = _register_private(inspector, allowed_user_id)

    await callback(message)

    inspector.inspect.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_inspection_failure_replies_without_leaking_details():
    inspector = SimpleNamespace(inspect=AsyncMock(side_effect=JevError("payload-secret")))
    callback = _register_private(inspector, allowed_user_id=42)
    message = _private_message()

    await callback(message)

    message.answer.assert_awaited_once()
    reply = message.answer.await_args.args[0]
    assert "payload-secret" not in reply
    assert "error" in reply.lower()


@pytest.mark.asyncio
async def test_private_handler_coexists_with_group_handler_on_one_router():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))
    )
    processor = SimpleNamespace(process=AsyncMock())
    inspector = SimpleNamespace(
        inspect=AsyncMock(
            return_value=InspectionResult(
                probability=0.02, category="no_spam", is_spam=False, threshold=0.90
            )
        )
    )
    router = Router()
    register_message_handlers(router, bot, processor)
    register_private_inspection_handlers(router, inspector, allowed_user_id=42)

    private_message = _private_message(text="hola")
    await router.message.trigger(private_message)

    inspector.inspect.assert_awaited_once_with("hola")
    private_message.answer.assert_awaited_once_with(
        "Spam: no\nCategoría: no_spam\nProbabilidad: 0.0200\nUmbral: 0.90"
    )
    processor.process.assert_not_awaited()


@pytest.mark.asyncio
async def test_group_handler_still_reaches_processor_with_private_handler_registered():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))
    )
    processor = SimpleNamespace(process=AsyncMock())
    inspector = SimpleNamespace(inspect=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)
    register_private_inspection_handlers(router, inspector, allowed_user_id=42)

    group_message = _message(chat_type="group", text="plain text")
    group_message.answer = AsyncMock()
    await router.message.trigger(group_message)

    processor.process.assert_awaited_once()
    inspector.inspect.assert_not_awaited()
    group_message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_inspection_logs_result_with_ids_and_without_text(caplog):
    inspector = SimpleNamespace(
        inspect=AsyncMock(
            return_value=InspectionResult(
                probability=0.95, category="spam_estafa", is_spam=True, threshold=0.90
            )
        )
    )
    callback = _register_private(inspector, allowed_user_id=42)
    secret = "private-dm-body-not-logged"
    message = _private_message(text=secret)

    with caplog.at_level(logging.INFO):
        await callback(message)

    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "private message inspected" in joined
    assert "user_id=42" in joined
    assert "chat_id=7" in joined
    assert "is_spam=True" in joined
    assert "category=spam_estafa" in joined
    assert secret not in joined


@pytest.mark.asyncio
async def test_private_inspection_failure_logs_ids_without_text(caplog):
    inspector = SimpleNamespace(
        inspect=AsyncMock(side_effect=JevError("payload-secret"))
    )
    callback = _register_private(inspector, allowed_user_id=42)
    secret = "private-dm-body-not-logged"
    message = _private_message(text=secret)

    with caplog.at_level(logging.INFO):
        await callback(message)

    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "user_id=42" in joined
    assert "chat_id=7" in joined
    assert "JevError" in joined
    assert secret not in joined
    assert "payload-secret" not in joined


@pytest.mark.asyncio
async def test_private_reply_shows_effective_category_threshold():
    inspector = SimpleNamespace(
        inspect=AsyncMock(
            return_value=InspectionResult(
                probability=0.68,
                category="spam_estafa",
                is_spam=True,
                threshold=0.50,
            )
        )
    )
    callback = _register_private(inspector, allowed_user_id=42)
    message = _private_message(text="invertí 3000")

    await callback(message)

    message.answer.assert_awaited_once_with(
        "Spam: sí\nCategoría: spam_estafa\nProbabilidad: 0.6800\nUmbral: 0.50"
    )
