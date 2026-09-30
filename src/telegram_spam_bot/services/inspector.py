"""Read-only spam inspection used by the private diagnostics path."""

from dataclasses import dataclass

from telegram_spam_bot.config import Settings
from telegram_spam_bot.services.classification import is_actionable_spam
from telegram_spam_bot.services.message_processor import Classifier


@dataclass(frozen=True)
class InspectionResult:
    probability: float
    category: str
    is_spam: bool
    threshold: float


class MessageInspector:
    """Classify one message and report the outcome without side effects."""

    def __init__(self, classifier: Classifier, settings: Settings) -> None:
        self._classifier = classifier
        self._settings = settings

    async def inspect(self, text: str) -> InspectionResult:
        classification = await self._classifier.classify(text)
        threshold = self._settings.threshold_for(classification.category)
        return InspectionResult(
            probability=classification.probability,
            category=classification.category,
            is_spam=is_actionable_spam(classification, threshold),
            threshold=threshold,
        )
