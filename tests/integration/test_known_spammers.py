from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest
from aiogram import Router
from aiogram.exceptions import TelegramForbiddenError

from telegram_spam_bot.db import open_database
from telegram_spam_bot.handlers.messages import register_message_handlers
from telegram_spam_bot.handlers.unban import register_unban_handlers
from telegram_spam_bot.repositories import UserRepository
from test_application_flow import FakeJev, FakeTelegramBot, compose

USER = 73


class Bot(FakeTelegramBot):
    def __init__(self):
        super().__init__()
        self.unbans = []
        self.deleted = []
        self.unban_errors = {}

    async def unban_chat_member(self, chat_id, user_id, only_if_banned=False):
        assert only_if_banned is True
        if chat_id in self.unban_errors:
            raise self.unban_errors[chat_id]
        self.unbans.append(chat_id)

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(status="member")

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))


async def detected(database, *results):
    bot = Bot()
    jev = FakeJev([0.99, *results])
    groups, users, attempts, processor = await compose(database, jev, bot)
    await groups.set_membership(-1001, "A", "supergroup", "member", True)
    await processor.process(-1001, "supergroup", "A", USER, "spam")
    return bot, jev, groups, users, processor


def message(chat_id, **fields):
    user = SimpleNamespace(
        id=USER, is_bot=False, username="u", first_name="U", last_name=None
    )
    values = {
        "chat": SimpleNamespace(id=chat_id, type="supergroup", title="B"),
        "from_user": user,
        "sender_chat": None,
        "message_id": 5,
        "text": None,
        "caption": None,
    }
    values.update(fields)
    return SimpleNamespace(**values), user


@pytest.mark.asyncio
async def test_known_spammer_is_banned_in_a_later_group_when_writing(database):
    bot, jev, _, _, processor = await detected(database)

    await processor.process(-1002, "supergroup", "B", USER, "hola")
    await processor.process(-1002, "supergroup", "B", USER, "hola")

    assert [ban[0] for ban in bot.bans] == [-1001, -1002]
    assert jev.calls == ["spam"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["join", "media"])
async def test_known_spammer_is_banned_on_join_and_on_media(database, kind):
    bot, _, _, _, processor = await detected(database)
    router = Router()
    register_message_handlers(router, bot, processor)
    update, user = message(-1002)
    if kind == "join":
        update.new_chat_members = [user]

    await router.message.handlers[0].callback(update)

    assert [ban[0] for ban in bot.bans] == [-1001, -1002]
    assert bot.deleted == ([] if kind == "join" else [(-1002, 5)])
    assert ("eliminado" in bot.notices[-1][1]) is (kind == "media")


@pytest.mark.asyncio
async def test_unban_lifts_bans_and_trusts_the_user(database):
    bot, jev, _, users, processor = await detected(database)

    result = await processor.unban(USER)
    after = await processor.process(-1001, "supergroup", "A", USER, "spam")

    assert (result.unbanned, result.failed) == (1, 0)
    assert bot.unbans == [-1001]
    assert after.status == "trusted"
    assert jev.calls == ["spam"]
    assert (await users.get(USER)).spam_detected_at is None
    assert await processor.unban(999) is None


@pytest.mark.asyncio
async def test_failed_unban_can_be_repeated(database):
    bot, _, _, _, processor = await detected(database)
    bot.unban_errors[-1001] = TelegramForbiddenError(method=None, message="no")

    first = await processor.unban(USER)
    bot.unban_errors.clear()
    second = await processor.unban(USER)

    assert (first.unbanned, first.failed) == (0, 1)
    assert (second.unbanned, second.failed) == (1, 0)


@pytest.mark.asyncio
async def test_unban_command_is_owner_only_and_lists_flagged_users(database):
    bot, _, _, users, processor = await detected(database)
    router = Router()
    register_unban_handlers(router, bot, processor, users, 1)
    handler = router.message.handlers[0].callback

    def command(sender, text):
        return SimpleNamespace(
            from_user=SimpleNamespace(id=sender), text=text, answer=AsyncMock()
        )

    stranger = command(2, f"/unban {USER}")
    await handler(stranger)
    listing = command(1, "/unban")
    await handler(listing)
    owner = command(1, f"/unban {USER}")
    await handler(owner)

    stranger.answer.assert_not_awaited()
    assert str(USER) in listing.answer.await_args.args[0]
    assert "desbloqueado en 1" in owner.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_old_database_gains_the_trusted_column_keeping_its_users(tmp_path):
    path = tmp_path / "old.sqlite3"
    async with aiosqlite.connect(path) as old:
        await old.execute(
            "CREATE TABLE users (user_id INTEGER PRIMARY KEY, "
            "eligible_message_count INTEGER NOT NULL DEFAULT 0, "
            "successful_analysis_count INTEGER NOT NULL DEFAULT 0, "
            "spam_probability REAL, spam_detected_at TEXT)"
        )
        await old.execute("INSERT INTO users (user_id) VALUES (7)")
        await old.commit()

    database = await open_database(path)
    try:
        assert (await UserRepository(database).get(7)).trusted is False
    finally:
        await database.close()
