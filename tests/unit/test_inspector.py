from __future__ import annotations

from types import SimpleNamespace

import pytest

from telegram_spam_bot.services.classification import Classification
from telegram_spam_bot.services.inspector import MessageInspector
from telegram_spam_bot.services.jev import JevError


class FakeClassifier:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def classify(self, text):
        self.calls.append(text)
        if isinstance(self.result, Exception):
            raise self.result
        if isinstance(self.result, Classification):
            return self.result
        return Classification(probability=self.result, category="no_spam")


def settings(*, threshold=0.90):
    return SimpleNamespace(spam_threshold=threshold)


@pytest.mark.asyncio
async def test_inspect_reports_probability_and_verdict_below_threshold():
    classifier = FakeClassifier(0.02)
    inspector = MessageInspector(classifier, settings(threshold=0.90))

    result = await inspector.inspect("hola")

    assert classifier.calls == ["hola"]
    assert result.probability == 0.02
    assert result.is_spam is False
    assert result.threshold == 0.90


@pytest.mark.asyncio
async def test_inspect_flags_probability_above_threshold():
    inspector = MessageInspector(FakeClassifier(0.95), settings(threshold=0.90))

    result = await inspector.inspect("spam")

    assert result.probability == 0.95
    assert result.is_spam is True


@pytest.mark.asyncio
async def test_inspect_does_not_flag_probability_equal_to_threshold():
    inspector = MessageInspector(FakeClassifier(0.90), settings(threshold=0.90))

    result = await inspector.inspect("borderline")

    assert result.is_spam is False


@pytest.mark.asyncio
async def test_inspect_propagates_classifier_failure():
    inspector = MessageInspector(FakeClassifier(JevError("boom")), settings())

    with pytest.raises(JevError):
        await inspector.inspect("hola")
