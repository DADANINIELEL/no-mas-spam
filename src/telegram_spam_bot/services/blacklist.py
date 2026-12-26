"""Static keyword/phrase blacklist that triggers AI review (never bans alone)."""

import re
import unicodedata


BLACKLIST_TERMS: tuple[str, ...] = (
    # Estafa / inversión / cripto / testimonios
    "cripto",
    "usdt",
    "invertí",
    "invirtió",
    "retiré",
    "retiro inmediato",
    "ganancias garantizadas",
    "beneficios garantizados",
    "rentabilidad garantizada",
    "inversión garantizada",
    "dinero fácil",
    "ganancias fáciles",
    "dobla tu dinero",
    "duplicar tu inversión",
    "sin riesgo",
    "señales de trading",
    "grupo de trading",
    # Captación / referidos / enlaces opacos
    "t.me/+",
    "código de referido",
    "enlace de referido",
    "link de referido",
    "acredítame",
    "acredita al",
    "menciona que te recomendé",
    "menciona que te lo recomendé",
    "muchas oportunidades",
    "historias de éxito",
    # Traslado del grupo a otro
    "nos mudamos",
    "nos trasladamos",
    "nos cambiamos",
    "se traslada el grupo",
    "trasladamos el grupo",
    "este grupo se cierra",
    "cerramos este grupo",
    "mudanza del grupo",
    "nuevo grupo oficial",
    "nuestro nuevo grupo",
    # Phishing / señuelos / premios falsos
    "verifica tu cuenta",
    "verifique su cuenta",
    "verificación de cuenta",
    "cuenta bloqueada",
    "cuenta suspendida",
    "actualiza tus datos",
    "has ganado un premio",
    "reclama tu premio",
    "felicidades has ganado",
    "felicidades ganaste",
)


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    without_marks = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    return " ".join(without_marks.split())


def _compile_term(term: str) -> str:
    normalized = _normalize(term)
    escaped = re.escape(normalized)
    if normalized[0].isalnum():
        escaped = r"(?<!\w)" + escaped
    if normalized[-1].isalnum():
        escaped += r"(?!\w)"
    return escaped


_BLACKLIST_PATTERN = re.compile(
    "|".join(_compile_term(term) for term in BLACKLIST_TERMS)
)


def matches_blacklist(text: str) -> bool:
    """Return whether normalized text contains any blacklisted term."""
    if not text or not text.strip():
        return False
    return _BLACKLIST_PATTERN.search(_normalize(text)) is not None
