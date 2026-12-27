"""The Edits Queue's search: what is stored for a change, and what a typed query asks of it.

A change is found by its album's artist and title, its song's title and its values before and after. Each is stored in
the search key ``view_search`` compares by (case, Latin accents, punctuation and spacing ignored), one name per line, so
a query is compared by the stored text's trigram index alone and finds what ``search_terms_match_fields`` finds.
"""
from __future__ import annotations

from typing import Iterable

QUERY_MAX_LENGTH = 200
QUERY_MAX_WORDS = 8
# A search needs one word this long: a trigram index answers nothing shorter, so shorter words alone would read every
# change. Beside a longer word they narrow what it found.
QUERY_WORD_MIN = 3
# The changes a search reads at most, of the queue and of the finished file changes each; with more, the page says
# the search found more than it shows. A search lists everything it read at once.
SEARCH_ROW_LIMIT = 200


def _key(value: object) -> str:
    # Imported here: view_search's own imports reach the corrections service, which reads this module.
    from music_app.services.view_search import compact_search_key, fold_search_accents

    return compact_search_key(fold_search_accents(str(value or "")))


def _indexed(key: str) -> str:
    """A key as the stored text holds it: every character outside ASCII as "x" and its code in six hex digits.

    The text's trigram index is of the letters and digits the database's locale knows, and under the "C" locale
    those are ASCII alone: a Cyrillic word would then be searched by reading every change. Written so, a name in any
    script is found by the index in every database, and a part of a name is still a part of its text."""
    return "".join(char if char.isascii() else f"x{ord(char):06x}" for char in key)


def search_text(names: Iterable[object]) -> str:
    """The stored search text of a change: each name's key once, a line each."""
    keys: list[str] = []
    for name in names:
        key = _indexed(_key(name))
        if key and key not in keys:
            keys.append(key)
    return "\n".join(keys)


def row_search_text(album: dict, row: dict) -> str:
    """A compared album's row: the album's artist and title, the row's song and its two values."""
    song = ""
    if int(row.get("track_number") or 0) > 0:
        disc = int(row.get("disc_number") or 0)
        song = next((track.get("title") or "" for track in album.get("tracks") or ()
                     if int(track.get("track_number") or 0) == int(row["track_number"])
                     and int(track.get("disc_number") or 0) in (disc, 0 if disc == 1 else disc)), "")
    return search_text((album.get("artist_name"), album.get("title"), song, row.get("current_value"),
                        row.get("proposed_value")))


def search_patterns(query: object) -> list[str]:
    """The LIKE patterns of a typed query, one per word, every one of which a change's text must hold; none for an
    empty query. Raises ValueError for a query longer than the box allows, or with no word of QUERY_WORD_MIN
    characters."""
    text = str(query or "")
    if len(text) > QUERY_MAX_LENGTH:
        raise ValueError("The search is too long.")
    words: list[str] = []
    for word in text.split():
        key = _key(word)
        if key and key not in words:
            words.append(key)
    if len(words) > QUERY_MAX_WORDS:
        raise ValueError("The search has too many words.")
    if words and max(map(len, words)) < QUERY_WORD_MIN:
        raise ValueError("The search needs a longer word.")
    return ["%" + _indexed(key).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for key in words]
