"""Whether a Discogs release that is not decided to be an album may be shown as a suggestion for it: only when its songs
support it (``release_suggestion_rule``). Its artist, title, year, catalogue number or barcode explains or ranks a
suggestion and never makes one. ``songs`` are the counts of that rule, {"agreeing", "files"}, as they are stored with a
release. One stored without them is no suggestion: its "3 of your 4 tracks" counted songs of other lengths too."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from music_app.services.release_suggestion_rule import songs_support

Songs = Mapping[str, object]
_SOME = re.compile(r"^(\d+) of your (\d+) tracks? are on it$")
_ALL = re.compile(r"^All (\d+) tracks agree$")
_LENGTHS = re.compile(r"^Lengths agree on (\d+) of ")


def supported(songs: Songs | None) -> bool:
    return bool(songs) and songs_support(songs.get("agreeing"), songs.get("files"))


def edition_songs(reasons: Iterable[Mapping[str, object]]) -> Songs | None:
    """The counts stored with the reasons of an album's closest edition. Before they were, the reasons said how many
    files it holds and on how many of them the lengths agree; without lengths only an edition of as many songs counts.
    ``library.discogs_edition_songs_support`` (0549) is this and ``songs_support`` in SQL."""
    told = {reason["key"]: reason for reason in reasons}
    tracks = told.get("tracks") or {}
    if songs := tracks.get("songs"):
        return songs
    text, lengths = str(tracks.get("text") or ""), told.get("lengths") or {}
    if whole := _ALL.match(text):
        held = files = int(whole[1])
    elif text == "Its track agrees":
        held = files = 1
    elif some := _SOME.match(text):
        held, files = int(some[1]), int(some[2])
    else:
        return None
    if lengths.get("agrees") is None:
        held = held if held == files and not {"missing", "order"} & set(told) else 0
    elif lengths["agrees"] is False:
        close = _LENGTHS.match(str(lengths.get("text") or ""))
        held = int(close[1]) if close else 0
    return {"agreeing": held, "files": files}
