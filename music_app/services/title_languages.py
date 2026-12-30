"""The language of a title, told without asking anyone, for the languages the owner leaves out of title translations.

First what MusicBrainz says of the matched release, where that fits the title's letters; otherwise every listed language
the title can be in: by its script and alphabet, and for Latin letters by its small words (``title_capitals``). A title
that can be in a language left out counts as being in it: a missing translation is better than a paid one nobody wants.
"""
from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from music_app.services.title_capitals import title_language
from music_app.services.track_transliteration import (
    _ARABIC,
    _CHINESE_LANGUAGES,
    _CYRILLIC,
    _GREEK,
    _HAN,
    _HANGUL,
    _HEBREW,
    _KANA,
    _LATIN,
    _THAI,
    _has,
    _letters,
    _within,
)

# What the settings offer, in their order: MusicBrainz's codes and the names shown.
LANGUAGES = {
    "rus": "Russian", "ukr": "Ukrainian", "bel": "Belarusian", "bul": "Bulgarian", "srp": "Serbian",
    "jpn": "Japanese", "zho": "Chinese", "kor": "Korean", "ell": "Greek", "ara": "Arabic", "heb": "Hebrew", "tha": "Thai",
    "deu": "German", "fra": "French", "spa": "Spanish", "ita": "Italian", "por": "Portuguese", "nld": "Dutch",
    "pol": "Polish", "swe": "Swedish", "nor": "Norwegian", "dan": "Danish",
}
_SAME_LANGUAGE = {**{code: "zho" for code in _CHINESE_LANGUAGES}, "nob": "nor", "nno": "nor"}
_NO_LANGUAGE = frozenset({"mul", "und", "zxx", "qaa"})
_CYRILLIC_ALPHABETS = {
    "rus": "абвгдеёжзийклмнопрстуфхцчшщъыьэюя", "ukr": "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя",
    "bel": "абвгдеёжзійклмнопрстуўфхцчшыьэюя", "bul": "абвгдежзийклмнопрстуфхцчшщъьюя",
    "srp": "абвгдђежзијклљмнњопрстћуфхцчџш",
}
# The letters each language adds to a to z.
_LATIN_ACCENTS = {
    "deu": "äöüß", "fra": "àâæçéèêëîïôœùûüÿ", "spa": "áéíóúüñ", "ita": "àèéìíîòóùú", "por": "áâãàçéêíóôõúü",
    "nld": "áèéêëíïóöúü", "pol": "ąćęłńóśźż", "swe": "åäöéà", "nor": "æøåéòôó", "dan": "æøåé",
}
_WORDS_LANGUAGES = {"de": {"deu"}, "fr": {"fra"}, "es": {"spa"}, "it": {"ita"}, "pt": {"por"}, "nl": {"nld"}, "pl": {"pol"},
                    "nordic": {"swe", "nor", "dan"}, "en": set()}
_SCRIPTS = ((_HANGUL, "kor"), (_GREEK, "ell"), (_ARABIC, "ara"), (_HEBREW, "heb"), (_THAI, "tha"))
# Languages the settings do not list, by script: a release in one says its titles are in none of the listed ones.
_UNLISTED = ((_CYRILLIC, {"mkd", "kaz", "mon", "tat", "kir", "uzb", "tgk", "chv", "bak"}), (_ARABIC, {"fas", "per", "urd", "pus", "kur"}),
             (_HEBREW, {"yid"}), (_GREEK, {"grc"}))


@lru_cache(maxsize=8192)
def possible_languages(title: str) -> frozenset[str]:
    """The listed languages the title can be in. A part in another script decides over a Latin one ("Гавань (Live)"),
    and parts in two such scripts both count. None for a title without letters."""
    found: set[str] = set()
    cyrillic = {letter.lower() for letter in _letters(title) if _within(letter, _CYRILLIC)}
    if cyrillic:
        found |= {code for code, alphabet in _CYRILLIC_ALPHABETS.items() if cyrillic <= set(alphabet)}
    if _has(title, _KANA):
        found.add("jpn")
    elif _has(title, _HAN):
        found |= {"jpn", "zho"}
    found |= {code for ranges, code in _SCRIPTS if _has(title, ranges)}
    if any(not _within(letter, _LATIN) for letter in _letters(title)) or not _letters(title):
        return frozenset(found)
    words = title_language(title)
    if words is not None:
        return frozenset(_WORDS_LANGUAGES[words])
    accents = {letter for letter in "".join(_letters(title)).lower() if not letter.isascii()}
    return frozenset(code for code, letters in _LATIN_ACCENTS.items() if accents <= set(letters))


def settled_language(title: object, release_language: object) -> str | None:
    """The release's language, where a title with these letters can be in it; else None."""
    title, code = str(title or ""), str(release_language or "")
    code = _SAME_LANGUAGE.get(code, code)
    if not code or code in _NO_LANGUAGE or not _letters(title):
        return None
    if code in LANGUAGES and code not in _LATIN_ACCENTS:
        return code if code in possible_languages(title) else None
    script = next((ranges for ranges, codes in _UNLISTED if code in codes), _LATIN)
    return code if _has(title, script) and (script != _LATIN or all(_within(letter, _LATIN) for letter in _letters(title))) else None


def hide_excluded_translations(album: dict[str, object] | None, languages: Mapping[str, object] | None) -> dict[str, object] | None:
    """Takes the translation, whoever gave it, from every title of the album details in an excluded language.
    ``languages``: the "excluded" ones and the "release"'s own (``TITLE_LANGUAGES_COLUMN``)."""
    excluded = set((languages or {}).get("excluded") or [])
    if not album or not excluded:
        return album
    if is_excluded(album.get("title"), excluded, languages.get("release")):
        album.pop("title_machine_translation", None)
    for row in album.get("track_rows") or []:
        if isinstance(row, dict) and row.get("title_translation") and is_excluded(row.get("title"), excluded, languages.get("release")):
            row.pop("title_translation")
            row.pop("title_translation_machine", None)
    return album


def is_excluded(title: object, excluded: set[str], release_language: object = None) -> bool:
    settled = settled_language(title, release_language)
    return bool(excluded & ({settled} if settled else possible_languages(str(title or ""))))
