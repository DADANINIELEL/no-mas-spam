"""SQLite repositories and their immutable result records."""

from telegram_spam_bot.repositories.groups import Group, GroupRepository
from telegram_spam_bot.repositories.moderation import (
    ModerationAttempt,
    ModerationRepository,
)
from telegram_spam_bot.repositories.users import UserCounters, UserRepository

__all__ = [
    "Group",
    "GroupRepository",
    "ModerationAttempt",
    "ModerationRepository",
    "UserCounters",
    "UserRepository",
]
