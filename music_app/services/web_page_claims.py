"""How far one web page's word goes against a tag.

A page is typed by somebody, once. Where it differs from a tag by a little (a letter, a mark, a bracket, a capital), either
may hold the slip: the tag changes by itself only where it is evidently the worse of the two, and what is merely another way
to write the same is not even proposed. Another artist needs better proof than one page. A shop's words are no part of an
album's title, and a list that is no album's says nothing of an order.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from music_app.services.musicbrainz_correction_kinds import comparable, plain_letters

_SMALL = frozenset({"case", "spacing", "case_spacing", "punctuation", "accents", "small_edit", "leading_the"})
_ARTIST_KINDS = frozenset({"track_artist_renamed", "track_artist_joined", "album_artist_renamed", "album_artist_joined"})
_SHOP_WORDS = re.compile(r"\s*(?:\s[-–—]\s*(?:single|ep|сингл)|[(\[](?:single|ep|сингл)[)\]])\s*$", re.IGNORECASE)
_GUESTS = re.compile(r"\s*(?:[(\[]\s*(?:feat|ft|featuring)\b\.?\s*(?P<within>[^()\[\]]+)[)\]]|\s(?:feat\.|ft\.|featuring)\s+(?P<last>[^()\[\]]+)$)", re.IGNORECASE)
_JOINS = re.compile(r"[,;&/+]|\s(?:and|und|et|y|и|x|vs\.?|with|feat\.?|ft\.?|featuring)\s", re.IGNORECASE)
_NOBODY = frozenset(map(plain_letters, ("Various Artists", "Various", "VA", "V.A.", "Разные исполнители", "Сборник")))
# A letter lost on the way ("Caf?s", "Caf\ufffd"), or a file name's stand-in for a mark or a space.
_DAMAGED = re.compile(r"[\ufffd_\\]|\w\?\w|\s{2}|^\s|\s$")
# A name and the same in brackets, as a page writes one for readers of another script.
_NAME_TWICE = re.compile(r"(?P<name>[^()\[\]]+?)\s*[(\[](?P<again>[^()\[\]]+)[)\]]")
_LATIN = re.compile(r"[a-z\u00df-\u024f]", re.IGNORECASE)
_WORDS = re.compile(r"[^\W\d_]{2,}")
_ALBUMS_PAGE = re.compile(r"/(?:albums?|releases?)/", re.IGNORECASE)
_LISTS = re.compile(r"/(?:songs|\+?tracks|popular(?:[-_]tracks)?|top[-_]?(?:tracks|songs)|playlists?|charts?|search)(?:/|$)", re.IGNORECASE)


def album_title(title: object) -> str:
    """An album's title without what a shop writes beside it: "- Single", "- EP", "(feat. Mara Voss)"."""
    text = str(title or "").strip()
    plain = _GUESTS.sub("", _SHOP_WORDS.sub("", text)).strip()
    plain = _SHOP_WORDS.sub("", plain).strip()  # They stand before the guests too.
    return plain or text


def song_title(title: object, local: Mapping[str, object] | None) -> str:
    """A page's song title without the guests that ``local``, the file's own tags, names in its artist; where its title names
    them, or neither does, the page's stays whole."""
    text = str(title or "").strip()
    guests = _GUESTS.search(text)
    if local is None or not guests or _GUESTS.search(str(local.get("title") or "")) \
            or not _people(guests["within"] or guests["last"]) <= _people(local.get("artist")):
        return text
    return _GUESTS.sub("", text).strip() or text


def gives_order(url: object) -> bool:
    """Whether a page's list can be an album's own order: not an artist's songs, a playlist, a chart or a search."""
    parts = urlsplit(str(url or ""))
    if (parts.hostname or "").removeprefix("www.") == "myspace.com":
        return False
    if "list=OLAK" in parts.query:  # YouTube's own list of an album.
        return True
    return bool(_ALBUMS_PAGE.search(parts.path)) or not _LISTS.search(parts.path)


def _people(credit: object) -> set[str]:
    return {name for part in _JOINS.split(comparable(credit)) if (name := plain_letters(part))}


def _marks(text: str) -> int:
    return sum(not (letter.isalnum() or letter.isspace()) for letter in comparable(text))


def _evidently_worse(kind: str, current: str, proposed: str) -> bool:
    if _DAMAGED.search(current) and not _DAMAGED.search(proposed) or "?" in current and "?" not in proposed and not proposed.isascii():
        return True
    if kind == "small_edit":  # Another letter: nothing says whose slip it is.
        return False
    shouted = current.isupper() and len(_WORDS.findall(current)) > 1
    return (current.islower() or shouted) and not (proposed.islower() or proposed.isupper())


def _small_difference(row: Mapping[str, object]) -> Mapping[str, object] | None:
    kind, current, proposed = row["kind"], str(row["current_value"]), str(row["proposed_value"])
    if _evidently_worse(kind, current, proposed):
        return row
    if kind == "spacing" or kind == "case" and (proposed.isupper() or proposed.islower()) or kind == "punctuation" and _marks(proposed) <= _marks(current):
        return None
    return {**row, "mode": "review"}


def _names_in_two_scripts(credit: object, name: object) -> bool:
    """Whether ``credit`` is ``name`` with its form in another script beside it: "Гавань (GAVAN)" for "Гавань"."""
    both = _NAME_TWICE.fullmatch(comparable(credit))
    return both is not None and not _GUESTS.search(str(credit)) and bool(_LATIN.search(both["name"])) != bool(_LATIN.search(both["again"])) \
        and plain_letters(str(name)) in {plain_letters(both["name"]), plain_letters(both["again"])}


def _another_artist(row: Mapping[str, object], page: Mapping[str, object]) -> Mapping[str, object] | None:
    current, proposed = _people(row["current_value"]), _people(row["proposed_value"])
    if current == proposed or _names_in_two_scripts(row["proposed_value"], row["current_value"]) \
            or _names_in_two_scripts(row["current_value"], row["proposed_value"]):
        return None
    if page.get("artists_own") or page.get("chosen") or current <= _NOBODY \
            or any(_people(name) == proposed for name in page.get("other_artists") or ()):
        return row
    # A guest beside the tag's own artist, or another singer on an album the page gives to that very artist.
    if current < proposed or row["field"] == "artist" and _people(page.get("artist")) == _people(page.get("album_artist")):
        return {**row, "mode": "review"}
    return None


def as_far_as_it_goes(row: Mapping[str, object], page: Mapping[str, object]) -> Mapping[str, object] | None:
    """A change a page proposes, as it is, waiting, or None for none. ``page``: its ``artist`` and the tags' ``album_artist``,
    whether it is the artist's own (``artists_own``) or the library owner ``chosen`` it, and the ``other_artists`` that pages of
    other sites which prove the album too name."""
    if row["field"] == "album" and plain_letters(album_title(row["current_value"])) == plain_letters(str(row["proposed_value"])) != plain_letters(str(row["current_value"])):
        return None  # The tag's own "EP" stays.
    if row["kind"] in _SMALL:
        return _small_difference(row)
    return _another_artist(row, page) if row["kind"] in _ARTIST_KINDS else row


__all__ = ["album_title", "as_far_as_it_goes", "gives_order", "song_title"]
