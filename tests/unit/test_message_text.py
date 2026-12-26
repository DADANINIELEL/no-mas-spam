"""Tests for building analysis text from body, hidden links, and URL buttons."""

from types import SimpleNamespace

from telegram_spam_bot.handlers.content import build_analysis_text


def _msg(text=None, caption=None, entities=None, caption_entities=None, markup=None):
    return SimpleNamespace(
        text=text,
        caption=caption,
        entities=entities,
        caption_entities=caption_entities,
        reply_markup=markup,
    )


def _markup(*rows):
    return SimpleNamespace(inline_keyboard=list(rows))


def test_plain_text_and_caption_are_returned_unchanged():
    assert build_analysis_text(_msg(text="  hola  ")) == "  hola  "
    assert build_analysis_text(_msg(text=None, caption="pie de foto")) == "pie de foto"


def test_empty_or_non_string_content_without_extras_returns_none():
    assert build_analysis_text(_msg(text=None, caption=None)) is None
    assert build_analysis_text(_msg(text=" \n ", caption=None)) is None
    assert build_analysis_text(SimpleNamespace()) is None


def test_text_link_entities_are_appended_and_plain_url_entities_ignored():
    message = _msg(
        text="mira esto",
        entities=[
            SimpleNamespace(type="text_link", url="https://t.me/+oculto1"),
            SimpleNamespace(type="text_link", url="https://t.me/+oculto2"),
            SimpleNamespace(type="url", url="https://ejemplo.com"),
            SimpleNamespace(type="bold", url=None),
        ],
    )

    assert build_analysis_text(message) == (
        "mira esto\n"
        "[Enlace: https://t.me/+oculto1]\n"
        "[Enlace: https://t.me/+oculto2]"
    )


def test_caption_entities_text_link_is_appended():
    message = _msg(
        text=None,
        caption="foto con enlace",
        caption_entities=[SimpleNamespace(type="text_link", url="https://example.com/x")],
    )

    assert build_analysis_text(message) == (
        "foto con enlace\n[Enlace: https://example.com/x]"
    )


def test_entity_url_already_written_in_body_is_not_duplicated():
    body = "entra en https://t.me/+abc"
    message = _msg(
        text=body,
        entities=[SimpleNamespace(type="text_link", url="https://t.me/+abc")],
    )

    assert build_analysis_text(message) == body


def test_inline_url_buttons_are_appended_and_callback_buttons_ignored():
    markup = _markup(
        [
            SimpleNamespace(text="Unirse ahora", url="https://t.me/+btn1"),
            SimpleNamespace(text="Votar", callback_data="vote_yes", url=None),
        ],
        [
            SimpleNamespace(text="Repetido", url="https://t.me/+btn1"),
            SimpleNamespace(text="Login", login_url=SimpleNamespace(url="https://ejemplo.com/login")),
        ],
    )
    message = _msg(text="anuncio", markup=markup)

    assert build_analysis_text(message) == (
        "anuncio\n"
        "[Botón: Unirse ahora -> https://t.me/+btn1]\n"
        "[Botón: Login -> https://ejemplo.com/login]"
    )


def test_button_only_message_produces_analyzable_text():
    message = _msg(
        text=None,
        caption=None,
        markup=_markup([SimpleNamespace(text="Entrar", url="https://t.me/+solo")]),
    )

    assert build_analysis_text(message) == "[Botón: Entrar -> https://t.me/+solo]"


def test_callback_only_buttons_without_text_return_none():
    markup = _markup([SimpleNamespace(text="Ok", callback_data="ok", url=None)])

    assert build_analysis_text(_msg(text=None, markup=markup)) is None


def test_migration_message_with_cyrillic_homoglyphs_includes_button_url():
    body = (
        "¡Nuеstro chat «ResiTAI» se muda! ‼️\n\n"
        "Para seguir chаteando, pulsа el botón de abajo."
    )
    message = _msg(
        text=body,
        markup=_markup([SimpleNamespace(text="Ir al chat", url="https://t.me/+ResiTAI")]),
    )

    assert build_analysis_text(message) == (
        body + "\n[Botón: Ir al chat -> https://t.me/+ResiTAI]"
    )
