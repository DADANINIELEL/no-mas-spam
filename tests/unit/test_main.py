from __future__ import annotations

import logging

import pytest
from aiogram.exceptions import TelegramNetworkError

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


class FakeDispatcher:
    """Dispatches aiogram polling calls with scripted outcomes per call."""

    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = []

    async def start_polling(self, bot, *, allowed_updates, close_bot_session):
        self.calls.append(
            {
                "bot": bot,
                "allowed_updates": allowed_updates,
                "close_bot_session": close_bot_session,
            }
        )
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome


def _recording_sleep():
    delays: list[float] = []

    async def sleep_func(delay):
        delays.append(delay)

    return sleep_func, delays


def _network_error():
    return TelegramNetworkError(
        method="GetMe",
        message="ClientConnectorError: Cannot connect to host api.telegram.org:443",
    )


@pytest.mark.asyncio
async def test_run_polling_starts_with_the_configured_updates_and_keeps_session():
    dispatcher = FakeDispatcher([None])

    await app_main.run_polling(dispatcher, "bot", sleep_func=_recording_sleep()[0])

    assert dispatcher.calls == [
        {
            "bot": "bot",
            "allowed_updates": ["message", "my_chat_member"],
            "close_bot_session": False,
        }
    ]


@pytest.mark.asyncio
async def test_run_polling_retries_after_a_transient_network_error(caplog):
    dispatcher = FakeDispatcher([_network_error(), None])
    sleep_func, delays = _recording_sleep()

    with caplog.at_level(logging.WARNING, logger="telegram_spam_bot.main"):
        await app_main.run_polling(dispatcher, "bot", sleep_func=sleep_func)

    assert len(dispatcher.calls) == 2
    assert delays == [app_main.POLLING_RETRY_INITIAL_SECONDS]
    assert "TelegramNetworkError" in caplog.text
    assert "api.telegram.org" not in caplog.text


@pytest.mark.asyncio
async def test_run_polling_doubles_the_backoff_and_caps_it():
    failures = [_network_error() for _ in range(8)]
    dispatcher = FakeDispatcher([*failures, None])
    sleep_func, delays = _recording_sleep()

    await app_main.run_polling(dispatcher, "bot", sleep_func=sleep_func)

    assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]


@pytest.mark.asyncio
async def test_run_polling_resets_the_backoff_after_a_long_running_session():
    dispatcher = FakeDispatcher([_network_error(), _network_error(), None])
    sleep_func, delays = _recording_sleep()
    clock_values = iter([0.0, 40.0, 40.0, 41.0, 41.0])

    await app_main.run_polling(
        dispatcher,
        "bot",
        sleep_func=sleep_func,
        clock=lambda: next(clock_values),
    )

    # The first failure ended a session that had run for a while, so its
    # backoff restarts from the initial delay; the second failure was quick.
    assert delays == [1.0, 2.0]


@pytest.mark.asyncio
async def test_run_polling_propagates_non_network_errors():
    dispatcher = FakeDispatcher([RuntimeError("boom")])
    sleep_func, delays = _recording_sleep()

    with pytest.raises(RuntimeError, match="boom"):
        await app_main.run_polling(dispatcher, "bot", sleep_func=sleep_func)

    assert delays == []
    assert len(dispatcher.calls) == 1
