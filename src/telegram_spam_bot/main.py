"""Application entry point for the single-process Telegram bot."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp
from aiogram import Bot, Dispatcher, Router
from aiogram.exceptions import TelegramNetworkError

from telegram_spam_bot.config import Settings
from telegram_spam_bot.db import open_database
from telegram_spam_bot.handlers.check import register_check_handlers
from telegram_spam_bot.handlers.membership import register_membership_handlers
from telegram_spam_bot.handlers.messages import register_message_handlers
from telegram_spam_bot.handlers.private import register_private_inspection_handlers
from telegram_spam_bot.handlers.unban import register_unban_handlers
from telegram_spam_bot.repositories import (
    GroupRepository,
    ModerationRepository,
    UserRepository,
)
from telegram_spam_bot.services.alerts import JevMonitor
from telegram_spam_bot.services.jev import JevClient
from telegram_spam_bot.services.inspector import MessageInspector
from telegram_spam_bot.services.message_processor import MessageProcessor
from telegram_spam_bot.services.moderation import ModerationService


logger = logging.getLogger(__name__)


async def log_startup_status(
    groups: GroupRepository, users: UserRepository
) -> None:
    """Log how many groups the bot currently belongs to and how many users exist."""
    active_groups = await groups.count_active()
    total_users = await users.count()
    logger.info(
        "Startup: %s active groups, %s users in database",
        active_groups,
        total_users,
    )


POLLING_RETRY_INITIAL_SECONDS = 1.0
POLLING_RETRY_MAX_SECONDS = 30.0


async def run_polling(
    dispatcher: Dispatcher,
    bot: Bot,
    *,
    sleep_func: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Poll until stopped, retrying transient Telegram network failures.

    aiogram retries its own `getUpdates` loop, but the first `getMe` call made
    when polling starts lets a network error escape and end the process. A bot
    with no exposed port and a SQLite file cannot recover that in-flight work
    by restarting elsewhere, so retry in place with a capped backoff.
    """
    delay = POLLING_RETRY_INITIAL_SECONDS
    while True:
        started_at = clock()
        try:
            await dispatcher.start_polling(
                bot,
                allowed_updates=["message", "my_chat_member"],
                close_bot_session=False,
            )
            return
        except TelegramNetworkError as error:
            if clock() - started_at >= POLLING_RETRY_MAX_SECONDS:
                # A session that ran for a while shows the connection works, so
                # start the next backoff over again from the initial delay.
                delay = POLLING_RETRY_INITIAL_SECONDS
            logger.warning(
                "Telegram polling failed (%s), retrying in %.1f seconds",
                type(error).__name__,
                delay,
            )
            await sleep_func(delay)
            delay = min(delay * 2, POLLING_RETRY_MAX_SECONDS)


async def main() -> None:
    """Load configuration, initialize dependencies, poll, and close resources."""
    # Settings.from_env loads .env before validating the required credentials.
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO)
    )

    database = None
    jev_session = None
    bot = None
    try:
        database = await open_database(Path(settings.db_path))
        jev_session = aiohttp.ClientSession()
        bot = Bot(token=settings.bot_token)

        groups = GroupRepository(database)
        users = UserRepository(database)
        moderation_attempts = ModerationRepository(database)
        classifier = JevMonitor(
            JevClient(jev_session, settings), bot, settings.proprietario_user_id
        )
        moderation = ModerationService(
            bot, groups, users, moderation_attempts
        )
        processor = MessageProcessor(
            users, groups, classifier, moderation, settings
        )
        inspector = MessageInspector(classifier, settings)

        router = Router()
        register_membership_handlers(router, groups)
        # The /check command must be registered before the message handler:
        # aiogram stops the propagation on the first handler that matches.
        register_check_handlers(
            router, bot, processor, settings, settings.proprietario_user_id
        )
        register_message_handlers(router, bot, processor)
        register_unban_handlers(
            router, bot, processor, users, settings.proprietario_user_id
        )
        register_private_inspection_handlers(
            router, inspector, settings.proprietario_user_id
        )

        dispatcher = Dispatcher()
        dispatcher.include_router(router)

        # Complete recoverable work before accepting any new message updates.
        await moderation.resume_pending()
        # Verify Jev connectivity once at startup; a failure is fail-open.
        await classifier.check_connection()
        await log_startup_status(groups, users)
        await run_polling(dispatcher, bot)
    finally:
        # Nest cleanup so a failure closing one resource cannot skip the rest.
        try:
            if bot is not None:
                await bot.session.close()
        finally:
            try:
                if jev_session is not None:
                    await jev_session.close()
            finally:
                if database is not None:
                    await database.close()


if __name__ == "__main__":
    asyncio.run(main())
