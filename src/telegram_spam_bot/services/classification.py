"""Shared classification contract and spam moderation policy."""

from dataclasses import dataclass

CATEGORIES = (
    "no_spam",
    "anuncio_academia",
    "spam_estafa",
    "spam_publicidad",
    "otro",
)
VALID_AD_CATEGORY = "anuncio_academia"
UNKNOWN_CATEGORY = "otro"


@dataclass(frozen=True)
class Classification:
    probability: float
    category: str


def normalize_category(value: str) -> str:
    return value if value in CATEGORIES else UNKNOWN_CATEGORY


def is_actionable_spam(classification: Classification, threshold: float) -> bool:
    """Whether the classification should trigger a ban."""
    return (
        classification.probability > threshold
        and classification.category != VALID_AD_CATEGORY
    )
