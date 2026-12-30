"""The native-script display name MusicBrainz offers for a matched artist.

Matching itself lives in ``musicbrainz_evidence``: names only retrieve
candidates, and an artist is accepted on album evidence.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Iterable

from music_app.services.musicbrainz_client import normalize_name
from music_app.services.track_transliteration import latin_search_key


JsonDict = dict[str, object]


def _values(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def native_name(local: JsonDict, candidate: JsonDict) -> str | None:
    locale = str(local.get("locale") or "").strip().casefold()
    if not locale:
        return None
    canonical = str(candidate.get("canonical_name") or "").strip()
    local_names = {
        normalize_name(local.get("name")),
        *(
            normalize_name(credit.get("credited_artist"))
            for credit in _values(local.get("release_credits"))
            if isinstance(credit, dict)
        ),
    }
    if canonical and any(
        character.isalpha() and "LATIN" not in unicodedata.name(character, "")
        for character in canonical
    ) and normalize_name(canonical) in local_names:
        return canonical
    aliases = [alias for alias in _values(candidate.get("aliases")) if isinstance(alias, dict)]
    matches = [
        alias for alias in aliases
        if str(alias.get("locale") or "").strip().casefold().split("-")[0] == locale.split("-")[0]
        and str(alias.get("name") or "").strip()
        and any(
            character.isalpha() and not character.isascii()
            for character in str(alias.get("name"))
        )
    ]
    matches.sort(key=lambda alias: (not bool(alias.get("primary")), normalize_name(alias.get("name"))))
    return str(matches[0]["name"]).strip() if matches else None


def _letters_of(value: str, script: str) -> bool:
    letters = [character for character in value if character.isalpha()]
    return bool(letters) and all(script in unicodedata.name(character, "") for character in letters)


def needs_romanized_name(name: str) -> bool:
    """Japanese, Korean, Hebrew and every other script but Latin and Cyrillic (approved J3:
    Cyrillic names get only the hover form)."""
    return any(
        character.isalpha()
        and not any(script in unicodedata.name(character, "") for script in ("LATIN", "CYRILLIC"))
        for character in name
    )


def _is_latin_name_of(tag: str, artist: JsonDict) -> bool:
    """Whether MusicBrainz knows the artist by ``tag``, in Latin letters: marks, case and spacing aside, and a sort
    name read either way round."""
    if not _letters_of(tag, "LATIN"):
        return False
    last, _comma, first = str(artist.get("sort_name") or "").partition(", ")
    known = [artist.get("canonical_name"), f"{last} {first}", f"{first} {last}", *(
        alias.get("name") for alias in _values(artist.get("aliases"))
        if isinstance(alias, dict) and str(alias.get("kind") or "").strip().casefold() != "search hint")]
    return latin_search_key(tag) in {latin_search_key(name) for name in known} - {""}


def romanized_name(local_name: object, artist: JsonDict | None, *, tags: Iterable[str] = ()) -> str | None:
    """The Latin form of an original-script artist name, from the stored MusicBrainz artist
    (J3): a primary Latin alias (English first), else a Latin canonical
    name, else another Latin alias with a locale, else the Latin sort name read first name
    first ("Hayase, Kenji" is "Kenji Hayase"). Search hints never count. ``tags`` are the names in the
    files that the name is shown for: the first one MusicBrainz knows the artist by comes before all of these."""
    name = str(local_name or "").strip()
    if not artist or not needs_romanized_name(name):
        return None
    for tag in tags:
        if _is_latin_name_of(tag, artist) and tag.casefold() not in name.casefold():
            return tag
    aliases = [
        alias for alias in _values(artist.get("aliases"))
        if isinstance(alias, dict) and _letters_of(str(alias.get("name") or ""), "LATIN")
        and str(alias.get("kind") or "").strip().casefold() != "search hint"
    ]
    aliases.sort(key=lambda alias: str(alias.get("locale") or "").casefold().split("-")[0] != "en")
    canonical = str(artist.get("canonical_name") or "").strip()
    sort_name = str(artist.get("sort_name") or "").strip()
    last, separator, first = sort_name.partition(", ")
    candidates = [
        *(alias["name"] for alias in aliases if alias.get("primary")),
        canonical if _letters_of(canonical, "LATIN") else "",
        *(alias["name"] for alias in aliases if not alias.get("primary") and alias.get("locale")),
        (f"{first} {last}" if separator and first else sort_name) if _letters_of(sort_name, "LATIN") else "",
    ]
    latin = next((str(candidate).strip() for candidate in candidates if str(candidate or "").strip()), None)
    # A name that already carries its Latin form ("ナイトメア Nightmare") needs no second one.
    return latin if latin and latin.casefold() not in name.casefold() else None
