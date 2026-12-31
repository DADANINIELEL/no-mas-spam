from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from telegram_spam_bot.config import Settings
from telegram_spam_bot.handlers.check import register_check_handlers
from telegram_spam_bot.handlers.membership import register_membership_handlers
from telegram_spam_bot.handlers.messages import register_message_handlers
from telegram_spam_bot.handlers.private import register_private_inspection_handlers
from telegram_spam_bot.repositories import GroupRepository, UserRepository
from telegram_spam_bot.services.classification import Classification
from telegram_spam_bot.services.inspector import InspectionResult
from telegram_spam_bot.services.jev import JevError
from telegram_spam_bot.services.message_processor import (
    MessageProcessor,
    ProcessResult,
)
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
    processor = SimpleNamespace(
        process=AsyncMock(), is_flagged=AsyncMock(return_value=False)
    )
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
        proprietario_user_id = 42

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
    check_registration = Mock()
    monkeypatch.setattr(
        app, "register_check_handlers", check_registration, raising=False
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
    check_registration.assert_called_once()
    assert check_registration.call_args.args[4] == 42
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


def _check_command(
    *,
    chat_id=-1001,
    chat_type="group",
    user_id=42,
    text="/check",
    reply_to=None,
):
    """Build the /check command message as Telegram would deliver it."""
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type=chat_type, title="Example"),
        from_user=SimpleNamespace(
            id=user_id,
            is_bot=False,
            username=None,
            first_name="Admin",
            last_name=None,
        ),
        message_id=900,
        text=text,
        caption=None,
        reply_to_message=reply_to,
        answer=AsyncMock(),
    )


def _reviewed_message(
    *,
    text="mensaje sospechoso",
    caption=None,
    user_id=77,
    message_id=555,
    is_bot=False,
):
    """Build the group message that an administrator asks to review."""
    return SimpleNamespace(
        chat=SimpleNamespace(id=-1001, type="group"),
        from_user=SimpleNamespace(
            id=user_id,
            is_bot=is_bot,
            username="spammer",
            first_name="Spam",
            last_name=None,
        ),
        message_id=message_id,
        text=text,
        caption=caption,
    )


def _check_settings(**overrides):
    values = {
        "bot_token": "",
        "opencode_api_key": "",
        "jev_endpoint": "https://example.invalid",
        "jev_model": "test-model",
        "db_path": "unused-by-this-test",
        "classify_first_n": 3,
        "spam_threshold": 0.90,
        "jev_timeout_seconds": 1,
        "log_level": "CRITICAL",
    }
    values.update(overrides)
    return Settings(**values)


def _register_check(bot, processor, *, allowed_user_id=42, settings=None):
    router = Router()
    register_check_handlers(
        router,
        bot,
        processor,
        settings if settings is not None else _check_settings(),
        allowed_user_id,
    )
    return router


def _admin_bot(status="administrator"):
    return SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status=status)),
        delete_message=AsyncMock(),
        send_message=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_administrator_check_reviews_the_replied_message_and_reports_it():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.12, True, "no_spam")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(text="hola"))

    await router.message.trigger(command)

    processor.process.assert_awaited_once_with(
        chat_id=-1001,
        chat_type="group",
        title="Example",
        user_id=77,
        text="hola",
        display=UserDisplay(username="spammer", first_name="Spam", last_name=None),
    )
    command.answer.assert_awaited_once_with(
        "Spam: no\nCategoría: no_spam\nProbabilidad: 0.1200\nUmbral: 0.90"
    )


@pytest.mark.asyncio
async def test_group_owner_check_is_allowed():
    bot = _admin_bot("creator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(text="hola"))

    await router.message.trigger(command)

    processor.process.assert_awaited_once()


@pytest.mark.asyncio
async def test_proprietario_check_is_allowed_without_admin_membership():
    bot = _admin_bot("member")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    router = _register_check(bot, processor, allowed_user_id=42)
    command = _check_command(user_id=42, reply_to=_reviewed_message(text="hola"))

    await router.message.trigger(command)

    processor.process.assert_awaited_once()
    bot.get_chat_member.assert_not_awaited()


@pytest.mark.asyncio
async def test_ordinary_member_cannot_run_the_check_command():
    bot = _admin_bot("member")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    router = _register_check(bot, processor, allowed_user_id=42)
    command = _check_command(user_id=7, reply_to=_reviewed_message(text="hola"))

    await router.message.trigger(command)

    processor.process.assert_not_awaited()
    command.answer.assert_awaited_once()
    assert "permiso" in command.answer.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_check_without_a_replied_message_explains_the_usage():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=None)

    await router.message.trigger(command)

    processor.process.assert_not_awaited()
    command.answer.assert_awaited_once()
    assert "/check" in command.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_check_of_a_message_without_text_is_rejected():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(
        reply_to=_reviewed_message(text=None, caption=None)
    )

    await router.message.trigger(command)

    processor.process.assert_not_awaited()
    command.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_of_a_bot_message_is_rejected():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(is_bot=True))

    await router.message.trigger(command)

    processor.process.assert_not_awaited()
    command.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_reports_the_analysis_limit_instead_of_classifying():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("ignored_limit"))
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(text="hola"))

    await router.message.trigger(command)

    command.answer.assert_awaited_once()
    reply = command.answer.await_args.args[0]
    assert "varios mensajes" in reply
    assert "no se comprueba" in reply


@pytest.mark.asyncio
async def test_check_reports_a_technical_failure_without_leaking_details():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("jevs_error"))
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(text="hola"))

    await router.message.trigger(command)

    command.answer.assert_awaited_once()
    reply = command.answer.await_args.args[0]
    assert "error" in reply.lower()
    assert "payload-secret" not in reply


@pytest.mark.asyncio
async def test_check_reports_an_exempt_advertisement():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("exempt_ad", 0.95, True, "anuncio_academia")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(text="curso de python"))

    await router.message.trigger(command)

    command.answer.assert_awaited_once_with(
        "Spam: no (exento: anuncio_academia)\n"
        "Categoría: anuncio_academia\n"
        "Probabilidad: 0.9500\n"
        "Umbral: 0.90"
    )
    bot.delete_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_deletes_the_replied_message_when_spam_is_detected():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("spam_detected", 0.97, True, "spam_estafa")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(message_id=555))

    await router.message.trigger(command)

    bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=555)
    command.answer.assert_awaited_once_with(
        "Spam: sí\n"
        "Categoría: spam_estafa\n"
        "Probabilidad: 0.9700\n"
        "Umbral: 0.50\n"
        "Mensaje borrado y veto aplicado en los grupos activos."
    )


@pytest.mark.asyncio
async def test_check_warns_the_group_when_the_deletion_right_is_missing():
    bot = _admin_bot("administrator")
    bot.delete_message = AsyncMock(
        side_effect=TelegramForbiddenError(None, "not enough rights")
    )
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("spam_detected", 0.97, True, "spam_estafa")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(message_id=555))

    await router.message.trigger(command)

    bot.send_message.assert_awaited_once()
    warning = bot.send_message.await_args.kwargs
    assert warning["chat_id"] == -1001
    assert "Borrar mensajes" in warning["text"]
    assert "no se pudo borrar el mensaje" in command.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_check_reports_a_user_already_flagged_as_spam():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("spam_detected", 0.95, False, "spam_estafa")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(reply_to=_reviewed_message(message_id=555))

    await router.message.trigger(command)

    command.answer.assert_awaited_once_with(
        "Spam: sí\n"
        "Categoría: spam_estafa\n"
        "Probabilidad: 0.9500\n"
        "Umbral: 0.50\n"
        "El usuario ya estaba marcado como spam. Mensaje borrado."
    )


@pytest.mark.asyncio
async def test_check_command_mentions_the_bot_are_recognized():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    router = _register_check(bot, processor)
    command = _check_command(
        text="/check@mi_bot", reply_to=_reviewed_message(text="hola")
    )

    await router.message.trigger(command)

    processor.process.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_command_is_ignored_outside_groups():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(process=AsyncMock())
    router = _register_check(bot, processor)
    command = _check_command(
        chat_type="private", reply_to=_reviewed_message(text="hola")
    )

    await router.message.trigger(command)

    processor.process.assert_not_awaited()
    command.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_command_is_handled_before_the_automatic_message_pipeline():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(),
        send_message=AsyncMock(),
    )
    check_processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("not_spam", 0.05, True, "no_spam")
        )
    )
    message_processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_check_handlers(router, bot, check_processor, _check_settings(), 7)
    register_message_handlers(router, bot, message_processor)
    command = _check_command(user_id=7, reply_to=_reviewed_message(text="hola"))

    await router.message.trigger(command)

    check_processor.process.assert_awaited_once()
    message_processor.process.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_command_text_is_not_classified_by_the_automatic_pipeline():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))
    )
    processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.trigger(_message(text="/check"))

    processor.process.assert_not_awaited()


@pytest.mark.asyncio
async def test_slash_text_that_is_not_a_command_is_still_classified():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))
    )
    processor = SimpleNamespace(process=AsyncMock())
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.trigger(_message(text="/hola"))

    processor.process.assert_awaited_once()


@pytest.mark.asyncio
async def test_private_command_message_is_not_inspected():
    inspector = SimpleNamespace(inspect=AsyncMock())
    callback = _register_private(inspector, allowed_user_id=42)
    message = _private_message(text="/check")

    await callback(message)

    inspector.inspect.assert_not_awaited()


@pytest.mark.asyncio
async def test_automatic_handler_sends_button_url_and_deletes_spam_after_limit(
    database,
):
    users = UserRepository(database)
    classifier_results = [
        Classification(0.05, "no_spam"),
        Classification(0.96, "spam_publicidad"),
    ]
    classifier_calls = []

    async def classify(text):
        classifier_calls.append(text)
        return classifier_results.pop(0)

    class RecordingModeration:
        def __init__(self):
            self.banned = []

        async def ban_everywhere(
            self, user_id, spam_probability, *, category=None, display=None
        ):
            self.banned.append(user_id)
            await users.mark_spam_detected(user_id, spam_probability)

        async def spam_category_for(self, user_id):
            return None

    moderation = RecordingModeration()
    proc_settings = SimpleNamespace(
        classify_first_n=1,
        spam_threshold=0.90,
        threshold_for=lambda category: 0.70 if category == "spam_publicidad" else 0.90,
    )
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        SimpleNamespace(classify=classify),
        moderation,
        proc_settings,
    )
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        delete_message=AsyncMock(),
    )
    router = Router()
    register_message_handlers(router, bot, processor)

    await router.message.trigger(
        _message(text="hola buenas", user_id=88, message_id=101)
    )
    body = (
        "¡Nuеstro chat «ResiTAI» se muda! ‼️\n\n"
        "Para seguir chаteando, pulsа el botón de abajo."
    )
    spam_message = _message(text=body, user_id=88, message_id=777)
    spam_message.reply_markup = SimpleNamespace(
        inline_keyboard=[[SimpleNamespace(text="Unirse", url="https://t.me/+ResiTAI")]]
    )
    await router.message.trigger(spam_message)

    assert classifier_calls == [
        "hola buenas",
        body + "\n[Botón: Unirse -> https://t.me/+ResiTAI]",
    ]
    assert moderation.banned == [88]
    bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=777)


@pytest.mark.asyncio
async def test_check_command_passes_inline_button_url_to_processor_and_deletes():
    bot = _admin_bot("administrator")
    processor = SimpleNamespace(
        process=AsyncMock(
            return_value=ProcessResult("spam_detected", 0.95, True, "spam_publicidad")
        )
    )
    router = _register_check(bot, processor)
    target = _reviewed_message(text="mensaje con botón", user_id=77, message_id=555)
    target.reply_markup = SimpleNamespace(
        inline_keyboard=[[SimpleNamespace(text="Ir", url="https://t.me/+oculto")]]
    )
    command = _check_command(reply_to=target)

    await router.message.trigger(command)

    assert processor.process.await_args.kwargs["text"] == (
        "mensaje con botón\n[Botón: Ir -> https://t.me/+oculto]"
    )
    bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=555)


@pytest.mark.asyncio
async def test_automatic_handler_appends_hidden_text_link_entity_url():
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))
    )
    processor = SimpleNamespace(
        process=AsyncMock(return_value=ProcessResult("not_spam", 0.1, True, "no_spam"))
    )
    router = Router()
    register_message_handlers(router, bot, processor)
    message = _message(text="mira este mensaje importante", message_id=556)
    message.entities = [
        SimpleNamespace(type="text_link", url="https://t.me/+oculto2"),
        SimpleNamespace(type="bold"),
    ]

    await router.message.trigger(message)

    assert processor.process.await_args.kwargs["text"] == (
        "mira este mensaje importante\n[Enlace: https://t.me/+oculto2]"
    )
