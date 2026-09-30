"""Prompt contract tests for the Jev spam and category criteria."""

from telegram_spam_bot.services.prompts import (
    CATEGORY_CRITERIA,
    SPAM_CRITERIA,
)


def test_true_criteria_explain_opaque_invite_referral_recruitment():
    """Recommendation of an opaque invite link is spam when referral
    incentive or unverifiable success claims also appear."""
    criteria = SPAM_CRITERIA["true"]
    assert "t.me/+" in criteria
    assert "recomendar" in criteria
    assert "recomendó" in criteria
    assert "oportunidades" in criteria
    assert "historias de éxito" in criteria


def test_false_criteria_keep_plain_invite_sharing_off_the_hook():
    """Sharing an invite link without the spam signal combination stays
    non-spam."""
    criteria = SPAM_CRITERIA["false"]
    assert "enlace de invitación" in criteria
    assert "sin" in criteria


def test_publicidad_category_covers_external_member_recruitment():
    """The publicidad category mentions recruiting members for external
    communities, with or without referral incentives."""
    criteria = CATEGORY_CRITERIA["spam_publicidad"]
    assert "grupos o canales" in criteria
    assert "referido" in criteria
