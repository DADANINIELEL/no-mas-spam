"""Environment-backed application settings."""

import math
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    bot_token: str
    opencode_api_key: str
    jev_endpoint: str
    jev_model: str
    db_path: str
    classify_first_n: int
    spam_threshold: float
    jev_timeout_seconds: float
    log_level: str
    spam_threshold_estafa: float = 0.50
    spam_threshold_publicidad: float = 0.70
    proprietario_user_id: int | None = None
    jev_fallback_model: str | None = None
    jev_min_interval_seconds: float = 5.0

    def threshold_for(self, category: str) -> float:
        """Return the ban threshold that applies to a category."""
        if category == "spam_estafa":
            return self.spam_threshold_estafa
        if category == "spam_publicidad":
            return self.spam_threshold_publicidad
        return self.spam_threshold

    @classmethod
    def from_env(cls) -> "Settings":
        """Load settings from the environment, supplemented by a local .env file."""
        load_dotenv()

        bot_token = _required("BOT_TOKEN")
        opencode_api_key = _required("OPENCODE_API_KEY")
        jev_endpoint = os.getenv(
            "JEV_ENDPOINT", "https://opencode.ai/zen/v1/systemone"
        )
        try:
            parsed_endpoint = urlsplit(jev_endpoint)
            is_https_endpoint = (
                parsed_endpoint.scheme == "https" and bool(parsed_endpoint.netloc)
            )
        except ValueError:
            is_https_endpoint = False
        if not is_https_endpoint:
            raise ValueError("JEV_ENDPOINT must be an HTTPS URL")

        classify_first_n = _positive_int("CLASSIFY_FIRST_N", 3)
        spam_threshold = _float("SPAM_THRESHOLD", 0.90)
        if not 0 <= spam_threshold <= 1:
            raise ValueError("SPAM_THRESHOLD must be between 0 and 1")

        spam_threshold_estafa = _float("SPAM_THRESHOLD_ESTAFA", 0.50)
        if not 0 <= spam_threshold_estafa <= 1:
            raise ValueError("SPAM_THRESHOLD_ESTAFA must be between 0 and 1")

        spam_threshold_publicidad = _float("SPAM_THRESHOLD_PUBLICIDAD", 0.70)
        if not 0 <= spam_threshold_publicidad <= 1:
            raise ValueError("SPAM_THRESHOLD_PUBLICIDAD must be between 0 and 1")

        jev_timeout_seconds = _float("JEV_TIMEOUT_SECONDS", 30.0)
        if not math.isfinite(jev_timeout_seconds) or jev_timeout_seconds <= 0:
            raise ValueError("JEV_TIMEOUT_SECONDS must be positive")

        jev_min_interval_seconds = _float("JEV_MIN_INTERVAL_SECONDS", 5.0)
        if not math.isfinite(jev_min_interval_seconds) or jev_min_interval_seconds < 0:
            raise ValueError("JEV_MIN_INTERVAL_SECONDS must not be negative")

        return cls(
            bot_token=bot_token,
            opencode_api_key=opencode_api_key,
            jev_endpoint=jev_endpoint,
            jev_model=os.getenv("JEV_MODEL", "jev-1.14"),
            db_path=os.getenv("DB_PATH", "./data/bot.sqlite3"),
            classify_first_n=classify_first_n,
            spam_threshold=spam_threshold,
            spam_threshold_estafa=spam_threshold_estafa,
            spam_threshold_publicidad=spam_threshold_publicidad,
            jev_timeout_seconds=jev_timeout_seconds,
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            proprietario_user_id=_optional_int("PROPIETARIO"),
            jev_fallback_model=_optional_text("JEV_FALLBACK_MODEL"),
            jev_min_interval_seconds=jev_min_interval_seconds,
        )


def _required(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise ValueError(f"{name} is required")
    return value


def _positive_int(name: str, default: int) -> int:
    value = _int(name, default)
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{name} must be an integer") from None


def _float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        raise ValueError(f"{name} must be a number") from None


def _optional_int(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{name} must be an integer") from None


def _optional_text(name: str) -> str | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return value.strip()
