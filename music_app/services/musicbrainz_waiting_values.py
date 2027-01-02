"""Which waiting values of a match that is not certain the app shows before they are approved.

A value that tells the user something about the album they have shows at once: a year, an edition, an empty number
filled in, or a name that is the tag's own written otherwise, longer or shorter. A name of something else and a song
moved to another place wait, as on such a match they may belong to another album. "The same name" is what the matcher
calls so (musicbrainz_evidence, musicbrainz_track_order)."""
from __future__ import annotations

import re
from collections.abc import Mapping

from music_app.services.musicbrainz_evidence import (
    collaboration_participants, fold, name_relation, part_form, part_numbers, same_collaboration, title_keys, _scripts)
from music_app.services.musicbrainz_track_order import same_track_title, title_share

_SMALL_WORDS = frozenset({"and", "the", "feat", "featuring", "with", "part", "of", "in"})
_OWN_NUMBER = re.compile(r"^\d{1,3}\s*[.)-]\s*(?=\D)")
_LIKE_SPELLING = 0.7


def _words(name: str) -> set[str]:
    return {word for word in fold(name).split() if word not in _SMALL_WORDS and len(word) > 1}


def _like_artist(current: str, proposed: str) -> bool:
    """The same artist, or a credit that adds or leaves out others beside one."""
    ours, theirs = _words(current), _words(proposed)
    if ours and theirs and (ours <= theirs or theirs <= ours) or same_collaboration(current, proposed):
        return True
    for joined, other in ((current, proposed), (proposed, current)):
        relation = name_relation(joined, {"canonical_name": other})
        if relation not in ("different", "collaboration"):
            return True
        if any(name_relation(part, {"canonical_name": whole}) in ("same", "spelling", "contains")
               for part in collaboration_participants(joined) for whole in collaboration_participants(other) or [other]):
            return True
    return False


def _like_title(current: str, proposed: str) -> bool:
    """Titles alike by spelling or by half the words of the shorter one; never another part of the same work."""
    numbers = [part_numbers(part_form(fold(_OWN_NUMBER.sub("", title)))) for title in (current, proposed)]
    if all(numbers) and numbers[0] != numbers[1]:
        return False
    ours, theirs = _words(current), _words(proposed)
    return title_share(current, proposed) >= _LIKE_SPELLING or bool(ours and theirs) and (
        2 * len(ours & theirs) >= min(len(ours), len(theirs)))


def like_name(field: str, current: object, proposed: object, artist: object = "") -> bool:
    """Whether the proposed name is the tag's own written otherwise. One in another script is only where the matcher
    knows it as the same."""
    current, proposed = str(current or ""), str(proposed or "")
    if field in ("artist", "album_artist"):
        return _like_artist(current, proposed)
    one_script = _scripts(current) == _scripts(proposed)
    if field == "title" and same_track_title(current, proposed):
        return True
    # Album titles are compared with and without the artist's name in them; these keys drop a song's part number.
    if (field == "album" or not one_script) and any(
            title_keys(current, band) & title_keys(proposed, band) for band in ((), (str(artist or ""),))):
        return True
    return one_script and _like_title(current, proposed)


def shows_waiting(row: Mapping[str, object], artist: object = "", *, placeholder: bool = False) -> bool:
    """Whether a waiting row's value shows; ``placeholder``: its tag holds no name."""
    field = row["field"]
    if field in ("year", "edition"):
        return True
    if field in ("track_number", "disc_number"):
        return not str(row["current_value"] or "").strip("0 ")
    return field in ("album", "album_artist", "title", "artist") and (
        placeholder or like_name(field, row["current_value"], row["proposed_value"], artist))
