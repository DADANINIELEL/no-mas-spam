from __future__ import annotations

import pytest
import pytest_asyncio

from telegram_spam_bot.db import open_database
from telegram_spam_bot.repositories import GroupRepository


@pytest.fixture
def database_path(tmp_path):
    return tmp_path / "persistent" / "bot.sqlite3"


@pytest_asyncio.fixture
async def database(database_path):
    connection = await open_database(database_path)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def groups(database):
    repository = GroupRepository(database)
    await repository.set_membership(-1001, "One", "supergroup", "member", True)
    await repository.set_membership(-1002, None, "group", "administrator", True)
    return await repository.list_active()
