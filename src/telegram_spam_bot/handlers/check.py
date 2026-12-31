"""Handler for the /check command that reviews a replied group message."""

import logging

from aiogram import Bot, F, Router
from aiogram.types import Message

from telegram_spam_bot.config import Settings
from telegram_spam_bot.handlers.content import build_analysis_text
from telegram_spam_bot.handlers.deletion import delete_spam_message
from telegram_spam_bot.services.message_processor import (
    MessageProcessor,
    ProcessResult,
)
from telegram_spam_bot.services.moderation import UserDisplay


logger = logging.getLogger(__name__)

CHECK_COMMAND = "check"

_USAGE = "Responde a un mensaje con /check para revisarlo."
_NO_PERMISSION = "No tienes permiso para usar /check en este grupo."
_NO_TEXT = "El mensaje no tiene texto para revisar."
_NO_BOT = "No se pueden revisar mensajes de bots."
_LIMIT_REPORT = "El usuario ya tiene varios mensajes analizados; no se comprueba."
_TRUSTED_REPORT = "El usuario es de confianza (/unban); no se comprueba."
_FAILURE_REPORT = "No se pudo clasificar el mensaje (error técnico)."


def is_check_command(text: str | None) -> bool:
    """Whether the message text invokes the /check command."""
    if not isinstance(text, str):
        return False
    parts = text.strip().split(maxsplit=1)
    if not parts:
        return False
    token = parts[0]
    if not token.startswith("/"):
        return False
    name = token[1:].split("@", 1)[0]
    return name.casefold() == CHECK_COMMAND


async def _is_check_command(message: Message) -> bool:
    """Filter that keeps only the /check command messages."""
    return is_check_command(message.text)


def register_check_handlers(
    router: Router,
    bot: Bot,
    processor: MessageProcessor,
    settings: Settings,
    allowed_user_id: int | None,
) -> None:
    """Register the /check command that reviews a replied group message."""

    async def on_check(message: Message) -> None:
        chat = message.chat
        user = message.from_user
        if user is None or getattr(user, "is_bot", False):
            return
        if not await _is_authorized(bot, chat.id, user.id, allowed_user_id):
            await message.answer(_NO_PERMISSION)
            return

        target = getattr(message, "reply_to_message", None)
        if target is None:
            await message.answer(_USAGE)
            return
        author = target.from_user
        if author is None or getattr(author, "is_bot", False):
            await message.answer(_NO_BOT)
            return
        content = build_analysis_text(target)
        if content is None or not content.strip():
            await message.answer(_NO_TEXT)
            return

        display = UserDisplay(
            username=getattr(author, "username", None),
            first_name=getattr(author, "first_name", None),
            last_name=getattr(author, "last_name", None),
        )
        result = await processor.process(
            chat_id=chat.id,
            chat_type=chat.type,
            title=chat.title,
            user_id=author.id,
            text=content,
            display=display,
        )
        deleted = None
        if result.status == "spam_detected":
            deleted = await delete_spam_message(bot, chat.id, target.message_id)

        logger.info(
            "check reviewed user_id=%s chat_id=%s status=%s category=%s probability=%s",
            author.id,
            chat.id,
            result.status,
            result.category,
            result.probability,
        )
        await message.answer(_format_report(result, settings, deleted))

    router.message.register(
        on_check,
        F.chat.type.in_({"group", "supergroup"}),
        _is_check_command,
    )


async def _is_authorized(
    bot: Bot, chat_id: int, user_id: int, allowed_user_id: int | None
) -> bool:
    """Whether the sender may run the /check command in this group."""
    if allowed_user_id is not None and user_id == allowed_user_id:
        return True
    try:
        membership = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
    except Exception as error:
        # An unavailable role lookup must never grant moderation rights.
        logger.warning(
            "membership lookup failed chat_id=%s user_id=%s (%s)",
            chat_id,
            user_id,
            type(error).__name__,
        )
        return False
    return getattr(membership, "status", None) in {"creator", "administrator"}


def _format_report(
    result: ProcessResult, settings: Settings, deleted: bool | None
) -> str:
    """Render the review outcome with the data an administrator needs."""
    if result.status == "ignored_limit":
        return _LIMIT_REPORT
    if result.status == "trusted":
        return _TRUSTED_REPORT
    if result.status == "jevs_error":
        return _FAILURE_REPORT

    category = result.category or "otro"
    threshold = settings.threshold_for(category)
    probability = result.probability
    lines = [
        f"Spam: {_verdict(result, category)}",
        f"Categoría: {category}",
        "Probabilidad: "
        + (f"{probability:.4f}" if probability is not None else "n/d"),
        f"Umbral: {threshold:.2f}",
    ]
    note = _action_note(result, deleted)
    if note:
        lines.append(note)
    return "\n".join(lines)


def _verdict(result: ProcessResult, category: str) -> str:
    """Render the spam verdict of a reviewed message."""
    if result.status == "spam_detected":
        return "sí"
    if result.status == "exempt_ad":
        return f"no (exento: {category})"
    return "no"


def _action_note(result: ProcessResult, deleted: bool | None) -> str | None:
    """Render the moderation action taken on a reviewed message."""
    if result.status != "spam_detected":
        return None
    if not result.classified:
        if deleted:
            return "El usuario ya estaba marcado como spam. Mensaje borrado."
        return "El usuario ya estaba marcado como spam. No se pudo borrar el mensaje."
    if deleted:
        return "Mensaje borrado y veto aplicado en los grupos activos."
    return "Veto aplicado en los grupos activos; no se pudo borrar el mensaje."
