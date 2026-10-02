from __future__ import annotations

import logging

import pytest

from telegram_spam_bot import main as app_main
from telegram_spam_bot.repositories import GroupRepository, UserRepository


@pytest.mark.asyncio
async def test_startup_status_logs_active_groups_and_users_in_database(
    database, caplog
):
    groups = GroupRepository(database)
    users = UserRepository(database)
    await groups.set_membership(-1001, "Still here", "supergroup", "member", True)
    await groups.set_membership(-1002, "Departed", "group", "left", False)
    for user_id in (42, 43, 44):
        await users.record_eligible_message(user_id)

    with caplog.at_level(logging.INFO, logger="telegram_spam_bot.main"):
        await app_main.log_startup_status(groups, users)

    assert "Startup: 1 active groups, 3 users in database" in caplog.messages


@pytest.mark.asyncio
async def test_startup_status_reports_empty_database(database, caplog):
    groups = GroupRepository(database)
    users = UserRepository(database)

    with caplog.at_level(logging.INFO, logger="telegram_spam_bot.main"):
        await app_main.log_startup_status(groups, users)

    assert "Startup: 0 active groups, 0 users in database" in caplog.messages
