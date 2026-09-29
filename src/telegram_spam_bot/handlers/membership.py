"""Handlers for changes to the bot's group membership."""

from aiogram import Router
from aiogram.types import ChatMemberUpdated

from telegram_spam_bot.repositories import GroupRepository


def register_membership_handlers(router: Router, groups: GroupRepository) -> None:
    """Register the handler that persists the bot's group membership state."""

    async def on_my_chat_member(update: ChatMemberUpdated) -> None:
        chat = update.chat
        if chat.type not in {"group", "supergroup"}:
            return

        member = update.new_chat_member
        await groups.set_membership(
            chat_id=chat.id,
            title=chat.title,
            chat_type=chat.type,
            status=member.status,
            is_member=bool(getattr(member, "is_member", False)),
        )

    router.my_chat_member.register(on_my_chat_member)
