"""Shared deletion of spam messages with an administrator-rights warning."""

import logging

from aiogram import Bot

from telegram_spam_bot.services.moderation import is_permission_error


logger = logging.getLogger(__name__)

DELETE_PERMISSION_WARNING = (
    "⚠️ No se pudo borrar un mensaje de spam detectado porque el bot no tiene "
    "el derecho «Borrar mensajes». Otórguelo en los ajustes de administradores "
    "de este grupo para que el bot pueda borrar estos mensajes automáticamente."
)


async def delete_spam_message(bot: Bot, chat_id: int, message_id: int) -> bool:
    """Delete a spam message, warning the group when the right is missing.

    Returns whether the message was deleted.
    """
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as error:
        # Never log message content; only the error category.
        logger.warning(
            "spam message deletion failed chat_id=%s message_id=%s (%s)",
            chat_id,
            message_id,
            type(error).__name__,
        )
        if is_permission_error(error):
            try:
                await bot.send_message(
                    chat_id=chat_id, text=DELETE_PERMISSION_WARNING
                )
            except Exception as warning_error:
                logger.warning(
                    "deletion permission warning failed chat_id=%s (%s)",
                    chat_id,
                    type(warning_error).__name__,
                )
        return False
    return True
