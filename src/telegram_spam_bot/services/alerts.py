"""Private warnings to the owner when Jev stops answering."""

import logging

from aiogram import Bot

from telegram_spam_bot.services.classification import Classification
from telegram_spam_bot.services.jev import JevClient


logger = logging.getLogger(__name__)

FAILURES_BEFORE_ALERT = 3

_STARTUP_ALERT = (
    "⚠️ La comprobación de Jev al arrancar ha fallado en al menos un modelo. "
    "Revisa los logs."
)
_OUTAGE_ALERT = (
    f"⚠️ Jev ha fallado {FAILURES_BEFORE_ALERT} veces seguidas. Los mensajes "
    "están pasando sin revisar. Revisa los logs."
)
_RECOVERY_NOTICE = "✅ Jev vuelve a responder."


class JevMonitor:
    """Wrap the Jev client and report outages to the owner, once per outage."""

    def __init__(
        self, classifier: JevClient, bot: Bot, owner_id: int | None
    ) -> None:
        self._classifier = classifier
        self._bot = bot
        self._owner_id = owner_id
        self._failures = 0
        self._alerted = False

    async def classify(self, text: str) -> Classification:
        try:
            result = await self._classifier.classify(text)
        except Exception:
            self._failures += 1
            if self._failures >= FAILURES_BEFORE_ALERT and not self._alerted:
                self._alerted = True
                self._alerted = await self._send(_OUTAGE_ALERT)
            raise
        self._failures = 0
        if self._alerted:
            self._alerted = False
            await self._send(_RECOVERY_NOTICE)
        return result

    async def check_connection(self) -> bool:
        connected = await self._classifier.check_connection()
        if not connected:
            await self._send(_STARTUP_ALERT)
        return connected

    async def _send(self, text: str) -> bool:
        if self._owner_id is None:
            return False
        try:
            await self._bot.send_message(chat_id=self._owner_id, text=text)
        except Exception as error:
            logger.warning("owner alert failed (%s)", type(error).__name__)
            return False
        return True
