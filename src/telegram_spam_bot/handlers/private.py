"""Handler for allowlisted private-message spam inspection."""

import logging
from typing import Protocol

from aiogram import F, Router
from aiogram.types import Message

from telegram_spam_bot.handlers.check import is_check_command
from telegram_spam_bot.services.inspector import InspectionResult


logger = logging.getLogger(__name__)


class Inspector(Protocol):
    async def inspect(self, text: str) -> InspectionResult: ...


def register_private_inspection_handlers(
    router: Router, inspector: Inspector, allowed_user_id: int | None
) -> None:
    """Report Jev classification results for the allowlisted user's DMs."""

    async def on_private_message(message: Message) -> None:
        if allowed_user_id is None:
            return
        if message.chat.type != "private":
            return

        user = message.from_user
        if user is None or getattr(user, "is_bot", False):
            return
        if user.id != allowed_user_id:
            return

        content = message.text or message.caption
        if not isinstance(content, str) or not content.strip():
            return
        # Bot commands are not user content to classify.
        if is_check_command(message.text):
            return

        try:
            result = await inspector.inspect(content)
        except Exception as error:
            # Exceptions may include request payloads; never log their message.
            logger.warning(
                "Jev classification failed user_id=%s chat_id=%s (%s)",
                user.id,
                message.chat.id,
                type(error).__name__,
            )
            await message.answer("No se pudo clasificar el mensaje (error técnico).")
            return

        logger.info(
            "private message inspected user_id=%s chat_id=%s is_spam=%s category=%s probability=%s",
            user.id,
            message.chat.id,
            result.is_spam,
            result.category,
            result.probability,
        )
        await message.answer(_format_result(result))

    router.message.register(on_private_message, F.chat.type == "private")


def _format_result(result: InspectionResult) -> str:
    verdict = "sí" if result.is_spam else "no"
    return (
        f"Spam: {verdict}\n"
        f"Categoría: {result.category}\n"
        f"Probabilidad: {result.probability:.4f}\n"
        f"Umbral: {result.threshold:.2f}"
    )
