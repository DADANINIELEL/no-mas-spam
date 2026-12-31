from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram_spam_bot.services.alerts import JevMonitor


@pytest.mark.asyncio
async def test_alerts_once_after_three_failures_and_on_recovery():
    failure = RuntimeError("down")
    classifier = SimpleNamespace(
        classify=AsyncMock(side_effect=[failure] * 4 + ["ok", "ok"])
    )
    bot = SimpleNamespace(send_message=AsyncMock())
    monitor = JevMonitor(classifier, bot, 42)

    sent = []
    for _ in range(4):
        with pytest.raises(RuntimeError):
            await monitor.classify("x")
        sent.append(bot.send_message.await_count)
    await monitor.classify("x")
    await monitor.classify("x")

    assert sent == [0, 0, 1, 1]
    assert bot.send_message.await_count == 2
    assert bot.send_message.await_args.kwargs["chat_id"] == 42


@pytest.mark.asyncio
@pytest.mark.parametrize(("connected", "owner", "alerts"), [
    (False, 42, 1), (True, 42, 0), (False, None, 0),
])
async def test_startup_failure_alerts_the_owner(connected, owner, alerts):
    classifier = SimpleNamespace(check_connection=AsyncMock(return_value=connected))
    bot = SimpleNamespace(send_message=AsyncMock())

    assert await JevMonitor(classifier, bot, owner).check_connection() is connected
    assert bot.send_message.await_count == alerts
