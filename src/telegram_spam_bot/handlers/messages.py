"""Handlers for new group and supergroup messages."""

import logging

from aiogram import Bot, F, Router
from aiogram.types import Message

from telegram_spam_bot.services.message_processor import MessageProcessor
from telegram_spam_bot.services.moderation import UserDisplay, is_permission_error


logger = logging.getLogger(__name__)

_DELETE_PERMISSION_WARNING = (
    "⚠️ No se pudo borrar un mensaje de spam detectado porque el bot no tiene "
    "el derecho «Borrar mensajes». Otórguelo en los ajustes de administradores "
    "de este grupo para que el bot pueda borrar estos mensajes automáticamente."
)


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
        if any(getattr(message, field, None) for field in _SERVICE_MESSAGE_FIELDS):
            return

        user = message.from_user
        content = message.text or message.caption
        if user is None or getattr(user, "is_bot", False):
            return
        if not isinstance(content, str) or not content.strip():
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

        display = UserDisplay(
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
        )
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
            try:
                await bot.delete_message(
                    chat_id=chat.id, message_id=message.message_id
                )
            except Exception as error:
                # Never log message content; only the error category.
                logger.warning(
                    "spam message deletion failed chat_id=%s message_id=%s (%s)",
                    chat.id,
                    message.message_id,
                    type(error).__name__,
                )
                if is_permission_error(error):
                    try:
                        await bot.send_message(
                            chat_id=chat.id, text=_DELETE_PERMISSION_WARNING
                        )
                    except Exception as warning_error:
                        logger.warning(
                            "deletion permission warning failed chat_id=%s (%s)",
                            chat.id,
                            type(warning_error).__name__,
                        )

    router.message.register(on_message, F.chat.type.in_({"group", "supergroup"}))
