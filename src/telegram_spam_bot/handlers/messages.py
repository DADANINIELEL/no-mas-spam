"""Handlers for new group and supergroup messages."""

from aiogram import Bot, F, Router
from aiogram.types import Message

from telegram_spam_bot.handlers.check import is_check_command
from telegram_spam_bot.handlers.content import build_analysis_text
from telegram_spam_bot.handlers.deletion import delete_spam_message
from telegram_spam_bot.services.message_processor import MessageProcessor
from telegram_spam_bot.services.moderation import UserDisplay


_SERVICE_MESSAGE_FIELDS = (
    "new_chat_members",
    "left_chat_member",
    "new_chat_title",
    "new_chat_photo",
    "delete_chat_photo",
    "group_chat_created",
    "supergroup_chat_created",
    "channel_chat_created",
    "chat_owner_left",
    "chat_owner_changed",
    "message_auto_delete_timer_changed",
    "migrate_to_chat_id",
    "migrate_from_chat_id",
    "pinned_message",
    "forum_topic_created",
    "forum_topic_edited",
    "forum_topic_closed",
    "forum_topic_reopened",
    "general_forum_topic_hidden",
    "general_forum_topic_unhidden",
    "video_chat_scheduled",
    "video_chat_started",
    "video_chat_ended",
    "video_chat_participants_invited",
    "write_access_allowed",
    "web_app_data",
    "successful_payment",
    "refunded_payment",
    "users_shared",
    "user_shared",
    "chat_shared",
    "gift",
    "unique_gift",
    "gift_upgrade_sent",
    "connected_website",
    "passport_data",
    "proximity_alert_triggered",
    "boost_added",
    "chat_background_set",
    "checklist_tasks_done",
    "checklist_tasks_added",
    "direct_message_price_changed",
    "giveaway_created",
    "giveaway",
    "giveaway_winners",
    "giveaway_completed",
    "managed_bot_created",
    "paid_message_price_changed",
    "poll_option_added",
    "poll_option_deleted",
    "suggested_post_approved",
    "suggested_post_approval_failed",
    "suggested_post_declined",
    "suggested_post_paid",
    "suggested_post_refunded",
)


def _display(user) -> UserDisplay:
    return UserDisplay(
        username=user.username,
        first_name=user.first_name,
        last_name=user.last_name,
    )


def register_message_handlers(
    router: Router, bot: Bot, processor: MessageProcessor
) -> None:
    """Register filtering and classification for eligible new messages."""

    async def on_message(message: Message) -> None:
        chat = message.chat
        if chat.type not in {"group", "supergroup"}:
            return
        if getattr(message, "sender_chat", None) is not None:
            return
        for member in getattr(message, "new_chat_members", None) or ():
            # A known spammer is banned on entry, before writing anything.
            if not member.is_bot:
                await processor.ban_if_flagged(
                    chat.id,
                    chat.type,
                    chat.title,
                    member.id,
                    _display(member),
                    message_deleted=False,
                )
        if any(getattr(message, field, None) for field in _SERVICE_MESSAGE_FIELDS):
            return

        user = message.from_user
        if user is None or getattr(user, "is_bot", False):
            return
        # Bot commands are not user content to classify.
        if is_check_command(message.text):
            return
        content = build_analysis_text(message)
        has_content = content is not None and bool(content.strip())
        # Media without text is only acted on for known spammers.
        if not has_content and not await processor.is_flagged(user.id):
            return

        try:
            membership = await bot.get_chat_member(
                chat_id=chat.id, user_id=user.id
            )
        except Exception:
            # An unavailable role lookup must never lead to classification.
            return
        if membership.status in {"creator", "administrator"}:
            return

        display = _display(user)
        if not has_content:
            if await processor.ban_if_flagged(
                chat.id, chat.type, chat.title, user.id, display
            ):
                await delete_spam_message(bot, chat.id, message.message_id)
            return
        result = await processor.process(
            chat_id=chat.id,
            chat_type=chat.type,
            title=chat.title,
            user_id=user.id,
            text=content,
            display=display,
        )
        # revoke_messages does not remove the spam for other members, so the
        # triggering message must be deleted explicitly.
        if result.status == "spam_detected":
            await delete_spam_message(bot, chat.id, message.message_id)

    router.message.register(on_message, F.chat.type.in_({"group", "supergroup"}))
