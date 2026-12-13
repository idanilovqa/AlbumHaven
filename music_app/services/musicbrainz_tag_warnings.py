"""How far an edit goes against MusicBrainz (Delivery 2, three levels for
artist names). ``static/js/runtime/musicbrainz-tag-warnings.js`` answers the same for each keystroke;
``tests/fixtures/musicbrainz/tag-warning-cases.json`` holds the two together.

Titles follow Data Correction's kinds. An artist name has three levels: one letter is a typo
(hint); two or three letters, up to half the name, is a hint that still asks before saving; a
word added, removed or replaced, or anything more, is a big difference (panel, and asks).
"""
from __future__ import annotations

import re

from music_app.services.musicbrainz_correction_kinds import (
    AUTO_KINDS,
    classify,
    comparable,
    edit_distance,
    plain_letters,
)

_MAX_LETTERS = 3


def warning_level(field: str, value: object, musicbrainz: object) -> str:
    """same, hint (the line under the field) or panel."""
    if not str(musicbrainz or "").strip() or comparable(value) == comparable(musicbrainz):
        return "same"
    if not plain_letters(comparable(value)) and not plain_letters(comparable(musicbrainz)):
        # Symbols alone have no letters to be near on.
        return "panel"
    if field in ("album", "title"):
        return "hint" if classify(field, value, musicbrainz) in AUTO_KINDS else "panel"
    return "hint" if _artist_letters(value, musicbrainz) is not None else "panel"


def asks_first(field: str, value: object, musicbrainz: object) -> bool:
    """Whether saving this change for the whole album opens the confirm dialog: a big difference
    (an edition suffix excepted), or an artist name two or three letters away."""
    level = warning_level(field, value, musicbrainz)
    if field not in ("album", "album_artist") or level == "same":
        return False
    if field == "album":
        return level == "panel" and classify(field, value, musicbrainz) != "edition_suffix"
    return level == "panel" or (_artist_letters(value, musicbrainz) or 0) > 1


def _artist_letters(value: object, musicbrainz: object) -> int | None:
    """Letters between two artist names that are near; None when they are not."""
    mine, theirs = comparable(value), comparable(musicbrainz)
    left, right = plain_letters(mine), plain_letters(theirs)
    if left == right:
        return 0
    my_words, their_words = _words(mine), _words(theirs)
    if len(my_words) != len(their_words):
        return None
    for my_word, their_word in zip(my_words, their_words):
        allowed = max(1, min(_MAX_LETTERS, len(their_word) // 2))
        if edit_distance(my_word, their_word, limit=allowed) > allowed:
            return None
    letters = edit_distance(left, right, limit=_MAX_LETTERS)
    if letters <= 1 or (letters <= _MAX_LETTERS and letters * 2 <= len(right)):
        return letters
    return None


def _words(text: str) -> list[str]:
    words = (plain_letters(word) for word in re.split(r"\s+", text))
    return [word for word in words if word]
