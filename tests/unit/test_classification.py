from telegram_spam_bot.services.classification import (
    Classification,
    is_actionable_spam,
    normalize_category,
)


def test_normalize_category_keeps_known_values():
    assert normalize_category("anuncio_academia") == "anuncio_academia"
    assert normalize_category("otro") == "otro"


def test_normalize_category_maps_unknown_to_otro():
    assert normalize_category("something-else") == "otro"


def test_is_actionable_spam_true_above_threshold_for_non_academy():
    classification = Classification(probability=0.95, category="spam_estafa")
    assert is_actionable_spam(classification, 0.90) is True


def test_is_actionable_spam_false_for_academy_above_threshold():
    classification = Classification(probability=0.95, category="anuncio_academia")
    assert is_actionable_spam(classification, 0.90) is False


def test_is_actionable_spam_false_at_threshold():
    classification = Classification(probability=0.90, category="spam_publicidad")
    assert is_actionable_spam(classification, 0.90) is False


def test_is_actionable_spam_false_below_threshold():
    classification = Classification(probability=0.10, category="no_spam")
    assert is_actionable_spam(classification, 0.90) is False


def test_unknown_category_is_not_exempt():
    classification = Classification(0.95, normalize_category("categoria-rara"))
    assert classification.category == "otro"
    assert is_actionable_spam(classification, 0.90) is True
