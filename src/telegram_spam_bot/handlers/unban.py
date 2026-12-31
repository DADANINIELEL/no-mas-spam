"""Owner-only private /unban command that reverts a false positive."""

import logging

from aiogram import Bot, F, Router
from aiogram.types import Message

from telegram_spam_bot.repositories import UserRepository
from telegram_spam_bot.services.message_processor import MessageProcessor


logger = logging.getLogger(__name__)

_USAGE = "Uso: /unban <ID de usuario>"
_NONE_FLAGGED = "No hay usuarios marcados como spam."
_NOT_FLAGGED = "Ese usuario no está marcado como spam."


def is_unban_command(text: str | None) -> bool:
    """Whether the message text invokes the /unban command."""
    parts = text.split() if isinstance(text, str) else []
    return bool(parts) and parts[0].split("@", 1)[0].casefold() == "/unban"


async def _is_unban(message: Message) -> bool:
    return is_unban_command(message.text)


def register_unban_handlers(
    router: Router,
    bot: Bot,
    processor: MessageProcessor,
    users: UserRepository,
    allowed_user_id: int | None,
) -> None:
    """Register /unban; it must precede the private inspection handler."""

    async def on_unban(message: Message) -> None:
        user = message.from_user
        if allowed_user_id is None or user is None or user.id != allowed_user_id:
            return

        args = message.text.split()[1:]
        if not args:
            await message.answer(await _list_flagged(bot, users))
            return
        try:
            target = int(args[0])
        except ValueError:
            await message.answer(_USAGE)
            return
        # SQLite and Telegram IDs are positive 64-bit integers.
        if len(args) != 1 or not 0 < target < 2**63:
            await message.answer(_USAGE)
            return

        result = await processor.unban(target)
        if result is None:
            await message.answer(_NOT_FLAGGED)
            return
        logger.info(
            "user unbanned user_id=%s groups=%s failed=%s",
            target,
            result.unbanned,
            result.failed,
        )
        lines = [
            f"Usuario {target} desbloqueado en {result.unbanned} grupo(s) y marcado "
            "como de confianza. Tiene que volver a unirse por su cuenta."
        ]
        if result.failed:
            lines.append(
                f"Falló en {result.failed} grupo(s); revisa los permisos del bot "
                f"y repite /unban {target}."
            )
        await message.answer("\n".join(lines))

    router.message.register(on_unban, F.chat.type == "private", _is_unban)


async def _list_flagged(bot: Bot, users: UserRepository) -> str:
    flagged = await users.list_flagged()
    if not flagged:
        return _NONE_FLAGGED
    lines = ["Últimos usuarios marcados como spam:"]
    for record in flagged:
        lines.append(
            f"{record.user_id} {await _name(bot, record.user_id)}"
            f"({(record.spam_detected_at or '')[:10]})"
        )
    lines.append(_USAGE)
    return "\n".join(lines)


async def _name(bot: Bot, user_id: int) -> str:
    try:
        chat = await bot.get_chat(user_id)
    except Exception:
        return ""
    name = chat.username and f"@{chat.username}" or chat.first_name
    return f"{name} " if name else ""
