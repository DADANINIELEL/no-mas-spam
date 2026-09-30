"""Asynchronous client for OpenCode Zen's Jev System One endpoint."""

import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import aiohttp

from telegram_spam_bot.config import Settings
from telegram_spam_bot.services.classification import (
    Classification,
    normalize_category,
)
from telegram_spam_bot.services.prompts import (
    CATEGORY_CRITERIA,
    CATEGORY_QUESTION,
    SPAM_CRITERIA,
    SPAM_QUESTION,
)


logger = logging.getLogger(__name__)

CONNECTIVITY_PROBE = "ping"


class JevError(Exception):
    """A sanitized error raised when Jev cannot provide a valid classification."""


class JevClient:
    """Classify message text using an externally managed aiohttp session."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        settings: Settings,
        *,
        sleep_func: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._session = session
        self._settings = settings
        self._sleep = sleep_func

    async def classify(self, text: str) -> Classification:
        """Return Jev's classification or raise a payload-free ``JevError``."""
        payload = {
            "model": self._settings.jev_model,
            "state": text,
            "questions": {
                "is_spam": {
                    "type": "noul",
                    "instructions": SPAM_QUESTION,
                    "criteria": SPAM_CRITERIA,
                },
                "category": {
                    "type": "choice",
                    "instructions": CATEGORY_QUESTION,
                    "criteria": CATEGORY_CRITERIA,
                },
            },
        }
        headers = {
            "Authorization": f"Bearer {self._settings.opencode_api_key}",
            "Content-Type": "application/json",
        }

        for attempt in range(2):
            attempt_number = attempt + 1
            retry_after_response = False
            try:
                async with self._session.post(
                    self._settings.jev_endpoint,
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(
                        total=self._settings.jev_timeout_seconds
                    ),
                    allow_redirects=False,
                ) as response:
                    if response.status == 429 or response.status >= 500:
                        if attempt == 0:
                            logger.warning(
                                "Jev retry status=%s attempt=%s",
                                response.status,
                                attempt_number,
                            )
                            retry_after_response = True
                        else:
                            logger.warning(
                                "Jev error status=%s attempt=%s",
                                response.status,
                                attempt_number,
                            )
                            raise JevError("Jev request failed")
                    elif response.status < 200 or response.status >= 300:
                        logger.warning(
                            "Jev error status=%s attempt=%s",
                            response.status,
                            attempt_number,
                        )
                        raise JevError("Jev request failed")
                    else:
                        try:
                            result = await response.json()
                        except (
                            aiohttp.ContentTypeError,
                            json.JSONDecodeError,
                            UnicodeDecodeError,
                        ):
                            logger.warning(
                                "Jev invalid response status=%s attempt=%s",
                                response.status,
                                attempt_number,
                            )
                            raise JevError("Jev returned an invalid response") from None

                        probability = self._extract_probability(result)
                        category = normalize_category(
                            self._extract_category(result)
                        )
                        logger.info(
                            "Jev connected status=%s attempt=%s",
                            response.status,
                            attempt_number,
                        )
                        return Classification(
                            probability=probability, category=category
                        )
                if retry_after_response:
                    await self._sleep(0.5)
                    continue
            except JevError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as error:
                logger.warning(
                    "Jev unreachable attempt=%s (%s)",
                    attempt_number,
                    type(error).__name__,
                )
                if attempt == 0:
                    await self._sleep(0.5)
                    continue
                raise JevError("Jev request failed") from None

        # The loop either returns or raises on every path; this is defensive.
        raise JevError("Jev request failed")

    async def check_connection(self) -> bool:
        """Probe Jev with fixed, non-user text to verify connectivity."""
        try:
            await self.classify(CONNECTIVITY_PROBE)
        except JevError:
            logger.warning("Jev connectivity check failed")
            return False
        logger.info("Jev connectivity check passed")
        return True

    @staticmethod
    def _extract_probability(result: Any) -> float:
        if not isinstance(result, Mapping):
            raise JevError("Jev returned an invalid response")

        answers = result.get("answers")
        if not isinstance(answers, Mapping):
            raise JevError("Jev returned an invalid response")

        answer = answers.get("is_spam")
        if not isinstance(answer, Mapping):
            raise JevError("Jev returned an invalid response")

        score = answer.get("noul")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise JevError("Jev returned an invalid response")
        try:
            is_valid_score = math.isfinite(score) and 0 <= score <= 1
        except OverflowError:
            is_valid_score = False
        if not is_valid_score:
            raise JevError("Jev returned an invalid response")

        return float(score)

    @staticmethod
    def _extract_category(result: Any) -> str:
        if not isinstance(result, Mapping):
            raise JevError("Jev returned an invalid response")

        answers = result.get("answers")
        if not isinstance(answers, Mapping):
            raise JevError("Jev returned an invalid response")

        answer = answers.get("category")
        if not isinstance(answer, Mapping):
            raise JevError("Jev returned an invalid response")

        choice = answer.get("choice")
        if not isinstance(choice, str) or not choice.strip():
            raise JevError("Jev returned an invalid response")

        return choice.strip()
