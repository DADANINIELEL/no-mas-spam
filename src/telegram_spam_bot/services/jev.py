"""Asynchronous client for OpenCode Zen's Jev System One endpoint."""

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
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

# Wait applied before each retry attempt when the endpoint does not ask for a
# specific delay.
RETRY_DELAYS = (0.5, 1.0)

# Upper bound for a server-requested Retry-After delay, so a Telegram handler
# never waits indefinitely for a rate-limited endpoint.
MAX_RETRY_AFTER_SECONDS = 30.0

# Statuses that may mean the requested model was withdrawn or rejected. They are
# not retried with the same model, but a different model may still answer.
MODEL_REJECTED_STATUSES = frozenset({400, 403, 404})


@dataclass(frozen=True)
class _Attempt:
    """One request in the plan used to classify a single message."""

    model: str
    wait_before: float


def _build_plan(primary: str, fallback: str | None) -> tuple[_Attempt, ...]:
    """Return the ordered attempts used for one classification.

    The primary model is tried first. When a distinct fallback model is
    configured, it takes over after a transient failure of the primary one, or
    when the endpoint rejects the primary one (``MODEL_REJECTED_STATUSES``).
    The last model of the chain gets one extra retry of its own.
    """
    models = [primary]
    if fallback and fallback != primary:
        models.append(fallback)
    plan = [
        _Attempt(
            model=model,
            wait_before=0.0 if index == 0 else RETRY_DELAYS[index - 1],
        )
        for index, model in enumerate(models)
    ]
    plan.append(
        _Attempt(model=models[-1], wait_before=RETRY_DELAYS[len(models) - 1])
    )
    return tuple(plan)


def _retry_after_seconds(header: str | None) -> float | None:
    """Return the delay requested by a Retry-After header, if it is usable."""
    if header is None:
        return None
    try:
        seconds = float(header.strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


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
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session = session
        self._settings = settings
        self._sleep = sleep_func
        self._clock = clock
        self._pace_lock = asyncio.Lock()
        self._next_request_at = 0.0

    async def classify(self, text: str) -> Classification:
        """Return Jev's classification or raise a payload-free ``JevError``."""
        return await self._classify(
            text,
            _build_plan(
                self._settings.jev_model, self._settings.jev_fallback_model
            ),
        )

    async def _classify(
        self, text: str, plan: tuple[_Attempt, ...]
    ) -> Classification:
        """Run the attempts of ``plan`` until one of them classifies ``text``."""
        headers = {
            "Authorization": f"Bearer {self._settings.opencode_api_key}",
            "Content-Type": "application/json",
        }
        last_status: int | None = None
        retry_after: float | None = None

        for index, attempt in enumerate(plan):
            attempt_number = index + 1
            wait = attempt.wait_before
            if retry_after is not None:
                wait = max(wait, retry_after)
                retry_after = None
            if wait > 0:
                await self._sleep(wait)
            await self._pace()
            if index > 0 and attempt.model != plan[index - 1].model:
                logger.warning(
                    "Jev fallback model=%s after status=%s",
                    attempt.model,
                    last_status,
                )
            try:
                async with self._session.post(
                    self._settings.jev_endpoint,
                    json=self._payload(text, attempt.model),
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(
                        total=self._settings.jev_timeout_seconds
                    ),
                    allow_redirects=False,
                ) as response:
                    if response.status == 429 or response.status >= 500:
                        logger.warning(
                            "Jev retry status=%s attempt=%s model=%s",
                            response.status,
                            attempt_number,
                            attempt.model,
                        )
                        last_status = response.status
                        retry_after = _retry_after_seconds(
                            response.headers.get("Retry-After")
                        )
                        continue
                    if response.status < 200 or response.status >= 300:
                        logger.warning(
                            "Jev error status=%s attempt=%s model=%s",
                            response.status,
                            attempt_number,
                            attempt.model,
                        )
                        next_model = (
                            plan[attempt_number].model
                            if attempt_number < len(plan)
                            else attempt.model
                        )
                        if (
                            response.status in MODEL_REJECTED_STATUSES
                            and next_model != attempt.model
                        ):
                            last_status = response.status
                            continue
                        raise JevError("Jev request failed")
                    try:
                        result = await response.json()
                    except (
                        aiohttp.ContentTypeError,
                        json.JSONDecodeError,
                        UnicodeDecodeError,
                    ):
                        logger.warning(
                            "Jev invalid response status=%s attempt=%s model=%s",
                            response.status,
                            attempt_number,
                            attempt.model,
                        )
                        raise JevError(
                            "Jev returned an invalid response"
                        ) from None

                    probability = self._extract_probability(result)
                    category = normalize_category(
                        self._extract_category(result)
                    )
                    logger.info(
                        "Jev connected status=%s attempt=%s model=%s",
                        response.status,
                        attempt_number,
                        attempt.model,
                    )
                    return Classification(
                        probability=probability, category=category
                    )
            except JevError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as error:
                logger.warning(
                    "Jev unreachable attempt=%s model=%s (%s)",
                    attempt_number,
                    attempt.model,
                    type(error).__name__,
                )
                continue

        logger.warning("Jev failed after %s attempts", len(plan))
        raise JevError("Jev request failed")

    async def _pace(self) -> None:
        """Space request starts so the endpoint request rate stays bounded.

        The endpoint rate limit applies to the API key, not to a single model,
        so every request of this client shares the same slot queue.
        """
        interval = self._settings.jev_min_interval_seconds
        if interval <= 0:
            return
        async with self._pace_lock:
            now = self._clock()
            start_at = max(now, self._next_request_at)
            self._next_request_at = start_at + interval
            wait = start_at - now
            if wait > 0:
                await self._sleep(wait)

    def _payload(self, text: str, model: str) -> dict[str, Any]:
        """Return the request body used to classify ``text`` with ``model``."""
        return {
            "model": model,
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

    async def check_connection(self) -> bool:
        """Probe every configured model with fixed, non-user text.

        Each model is probed on its own, without falling back to the other, so
        a broken fallback shows up at startup and not when it is first needed.
        Return ``True`` only when all of them answer.
        """
        models = dict.fromkeys(
            (self._settings.jev_model, self._settings.jev_fallback_model)
        )
        connected = True
        for model in filter(None, models):
            try:
                await self._classify(CONNECTIVITY_PROBE, _build_plan(model, None))
            except JevError:
                logger.warning("Jev connectivity check failed model=%s", model)
                connected = False
            else:
                logger.info("Jev connectivity check passed model=%s", model)
        return connected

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
