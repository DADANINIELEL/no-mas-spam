"""Build classification text including hidden links and inline buttons."""


def _clean_url(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _entity_url(entity: object) -> str | None:
    if getattr(entity, "type", None) != "text_link":
        return None
    return _clean_url(getattr(entity, "url", None))


def _button_url(button: object) -> str | None:
    url = _clean_url(getattr(button, "url", None))
    if url is not None:
        return url
    login_url = getattr(button, "login_url", None)
    return _clean_url(getattr(login_url, "url", None))


def build_analysis_text(message) -> str | None:
    """Combine message text/caption with text_link URLs and URL buttons."""
    text = getattr(message, "text", None)
    caption = getattr(message, "caption", None)
    base = text if isinstance(text, str) and text.strip() else None
    if base is None and isinstance(caption, str) and caption.strip():
        base = caption

    extra_lines: list[str] = []
    seen_urls: set[str] = set()
    for entities in (
        getattr(message, "entities", None),
        getattr(message, "caption_entities", None),
    ):
        for entity in entities or ():
            url = _entity_url(entity)
            if url is None or url in seen_urls:
                continue
            if base is not None and url in base:
                continue
            seen_urls.add(url)
            extra_lines.append(f"[Enlace: {url}]")

    markup = getattr(message, "reply_markup", None)
    for row in getattr(markup, "inline_keyboard", None) or ():
        for button in row or ():
            url = _button_url(button)
            if url is None or url in seen_urls:
                continue
            seen_urls.add(url)
            label = getattr(button, "text", None)
            label = label.strip() if isinstance(label, str) else ""
            if label:
                extra_lines.append(f"[Botón: {label} -> {url}]")
            else:
                extra_lines.append(f"[Botón: {url}]")

    if base is not None and extra_lines:
        return base + "\n" + "\n".join(extra_lines)
    if base is not None:
        return base
    if extra_lines:
        return "\n".join(extra_lines)
    return None
