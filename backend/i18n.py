"""Lightweight backend i18n helper (NL / EN) for Bazaar Helper."""

from __future__ import annotations

from typing import Any

from .config import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES, normalize_language

NL: dict[str, str] = {
    "language.nl": "Nederlands",
    "language.en": "Engels",
    "error.invalid_language": "Ongeldige taal: {language} (kies 'nl' of 'en')",
    "status.ready": "Klaar",
}

EN: dict[str, str] = {
    "language.nl": "Dutch",
    "language.en": "English",
    "error.invalid_language": "Invalid language: {language} (choose 'nl' or 'en')",
    "status.ready": "Ready",
}

TRANSLATIONS: dict[str, dict[str, str]] = {
    "nl": NL,
    "en": EN,
}


def t(key: str, lang: str | None = DEFAULT_LANGUAGE, **params: Any) -> str:
    """Translate a key for the given language with optional str.format params."""
    norm = normalize_language(lang)
    table = TRANSLATIONS.get(norm, NL)
    template = table.get(key)
    if template is None:
        template = NL.get(key, EN.get(key, key))
    if params:
        try:
            return template.format(**params)
        except (KeyError, ValueError):
            return template
    return template


__all__ = [
    "DEFAULT_LANGUAGE",
    "EN",
    "NL",
    "SUPPORTED_LANGUAGES",
    "TRANSLATIONS",
    "normalize_language",
    "t",
]
