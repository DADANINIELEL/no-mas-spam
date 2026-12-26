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


def test_true_criteria_flag_group_migration_with_invitation_or_link():
    """Announcing that this group moves/closes to continue elsewhere is
    spam when paired with an invitation, link, or contact to the new
    group, even without money promises or referral incentives."""
    criteria = SPAM_CRITERIA["true"]
    assert "traslada" in criteria
    assert "muda" in criteria
    assert "cierra" in criteria
    assert "unirse" in criteria
    assert "enlace" in criteria
    assert "contacto" in criteria
    assert "incentivo de referido" in criteria


def test_false_criteria_exclude_migration_mention_without_invitation_or_link():
    """Merely mentioning that the group is moving, without inviting or
    giving a destination link/contact, stays non-spam; the plain-invite
    exception must not override the migration-plus-link rule."""
    criteria = SPAM_CRITERIA["false"]
    assert "traslada" in criteria or "muda" in criteria
    assert "sin invitar" in criteria or "sin invitación" in criteria
    assert "enlace" in criteria
    assert "sin anuncio de traslado" in criteria


def test_publicidad_category_covers_group_migration_with_invitation():
    """Group migration announcements with an invitation or link map to
    spam_publicidad rather than otro/no_spam."""
    criteria = CATEGORY_CRITERIA["spam_publicidad"]
    assert "traslado" in criteria
    assert "mudanza" in criteria
    assert "invitación" in criteria
    assert "enlace" in criteria


def test_true_criteria_treat_button_call_to_action_as_migration_invitation():
    """An invitation to tap the access button counts as the invite half of
    a migration scam even when the link sits on the button, not the body."""
    criteria = SPAM_CRITERIA["true"]
    assert "botón" in criteria
    assert "pulsar" in criteria
    assert "traslada" in criteria


def test_false_criteria_for_migration_also_require_no_access_button_invite():
    """The benign migration branch must exclude invitations to tap a button."""
    criteria = SPAM_CRITERIA["false"]
    assert "sin invitar a pulsar" in criteria
    assert "botón de acceso" in criteria
