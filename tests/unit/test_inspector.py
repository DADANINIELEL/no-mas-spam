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


def settings(*, threshold=0.90, estafa=0.50, publicidad=0.70):
    catalog = {"spam_estafa": estafa, "spam_publicidad": publicidad}
    return SimpleNamespace(
        spam_threshold=threshold,
        threshold_for=lambda category: catalog.get(category, threshold),
    )


@pytest.mark.asyncio
async def test_inspect_reports_probability_category_and_verdict_below_threshold():
    classifier = FakeClassifier(Classification(0.02, "no_spam"))
    inspector = MessageInspector(classifier, settings(threshold=0.90))

    result = await inspector.inspect("hola")

    assert classifier.calls == ["hola"]
    assert result.probability == 0.02
    assert result.category == "no_spam"
    assert result.is_spam is False
    assert result.threshold == 0.90


@pytest.mark.asyncio
async def test_inspect_flags_probability_above_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.95, "spam_estafa")), settings(threshold=0.90)
    )

    result = await inspector.inspect("spam")

    assert result.probability == 0.95
    assert result.category == "spam_estafa"
    assert result.is_spam is True


@pytest.mark.asyncio
async def test_inspect_does_not_flag_academy_above_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.95, "anuncio_academia")),
        settings(threshold=0.90),
    )

    result = await inspector.inspect("curso")

    assert result.category == "anuncio_academia"
    assert result.is_spam is False


@pytest.mark.asyncio
async def test_inspect_does_not_flag_probability_equal_to_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.90, "spam_publicidad")),
        settings(threshold=0.90, publicidad=0.90),
    )

    result = await inspector.inspect("borderline")

    assert result.is_spam is False


@pytest.mark.asyncio
async def test_inspect_uses_category_effective_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.68, "spam_estafa")),
        settings(threshold=0.90, estafa=0.50),
    )

    result = await inspector.inspect("invertí 3000")

    assert result.threshold == 0.50
    assert result.is_spam is True


@pytest.mark.asyncio
async def test_inspect_publicidad_uses_its_own_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.68, "spam_publicidad")),
        settings(threshold=0.90, publicidad=0.70),
    )

    result = await inspector.inspect("oferta")

    assert result.threshold == 0.70
    assert result.is_spam is False


@pytest.mark.asyncio
async def test_inspect_propagates_classifier_failure():
    inspector = MessageInspector(FakeClassifier(JevError("boom")), settings())

    with pytest.raises(JevError):
        await inspector.inspect("hola")
