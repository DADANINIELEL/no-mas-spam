"""Behavior tests for the static blacklist matcher (no AI involved)."""

import pytest

from telegram_spam_bot.services.blacklist import (
    BLACKLIST_TERMS,
    matches_blacklist,
)


@pytest.mark.parametrize(
    "text",
    [
        "¡Esto es CRIPTO puro!",
        "me pagan en usdt.",
        "Invertí 3000 y luego retiré 29000",
        "Inversión garantizada para todos",
        "Gana DINERO FÁCIL desde casa",
        "tienes ganancias\n\n  GARANTIZADAS si entras",
        "Amigos, nos\n\n   MUDAMOS al otro grupo",
        "ESTE   GRUPO\nSE CIERRA hoy",
        "NOS TRASLADAMOS a un canal nuevo",
        "entra en https://t.me/+AbCdEf123",
        "enlace directo t.me/+AbC sin más",
        "escríbeme y usa mi código de referido",
        "porfa menciona que te recomendé al entrar",
        "mira estas historias de éxito increíbles",
        "URGENTE: verifica tu cuenta ahora",
        "Su cuenta bloqueada por seguridad",
        "Felicitaciones, has ganado un premio!",
        "sin riesgo alguno",
        "haz trading con nuestras SEÑALES DE TRADING",
    ],
)
def test_matches_blacklisted_words_and_phrases(text: str):
    assert matches_blacklist(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   \n\t  ",
        "¿Alguien sabe de qué trata la criptografía?",
        "usdtoken no es un término financiero",
        "retiremos los libros de la biblioteca",
        "retiro voluntario de la propuesta",
        "Hoy hablamos de trading y de inversión a largo plazo",
        "un canal público normal https://t.me/canalpublico",
        "visita nott.me/+algo",
        "Ayer vi cómo mudaban una oficina",
        "¿Cómo verifico mi cuenta de correo? ¿Me ayudas?",
        "Mi cuenta bancaria funciona bien",
        "me interesa el curso de Python de la academia",
    ],
)
def test_does_not_match_plain_conversation_or_substrings(text: str):
    assert matches_blacklist(text) is False


def test_every_declared_term_matches_itself_and_is_non_empty():
    assert len(BLACKLIST_TERMS) > 0
    for term in BLACKLIST_TERMS:
        assert term.strip()
        assert matches_blacklist(f"xx {term} yy") is True, term
