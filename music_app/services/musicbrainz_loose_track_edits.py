"""The Edits Queue's Loose Tracks rows (Delivery 2, 0761): pure helpers, nothing read or written here.

A loose track has no album to hang its change on, so the queue lists it by the track: one item per track under the
kind ``loose_track``, keyed "loose-track:<track id>", with one row for its corrected title. The stored match
(library.local_track_musicbrainz_matches) holds the change, its decision and whether it was written; the title the
file had before is its ``compared_title``, which an Undo puts back.

Only the title is written. A filled album tag is not offered yet: a file whose album the app filled must stay a
loose track through every scan first.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_history import change_text, entry

KIND = "loose_track"
_KEY_PREFIX = "loose-track:"
FIELD = "title"


def loose_key(track_id: object) -> str:
    return f"{_KEY_PREFIX}{int(track_id)}"


def track_id_of(key: object) -> int | None:
    """The track a queue item's key names, None for an album's key."""
    text = str(key or "")
    number = text[len(_KEY_PREFIX):]
    if not text.startswith(_KEY_PREFIX) or not number.isascii() or not number.isdigit() or int(number) < 1:
        return None
    return int(number)


def queue_item(stored: Mapping[str, object]) -> dict[str, object]:
    """One stored match as the queue lists it: the track in an album's place, with its title row."""
    track_id = int(stored["track_id"])
    return {"album_key": loose_key(track_id), "album_title": str(stored.get("compared_album") or ""),
            "artist_name": str(stored.get("compared_artist") or ""), "sort_title": str(stored.get("sort_title") or ""),
            "source": "musicbrainz", "track_count": 1,
            "rows": [{"field": FIELD, "disc_number": 0, "track_number": 0,
                      "current_value": str(stored["compared_title"]), "proposed_value": str(stored["proposed_title"]),
                      "kind": KIND, "mode": "auto" if stored.get("certain") else "review",
                      "state": str(stored["state"]), "source": "musicbrainz",
                      "track_title": str(stored["compared_title"]), "local_track_id": track_id}]}


def part_picked(rows: Iterable[Mapping[str, object]]) -> tuple[list[Mapping[str, object]], list[dict[str, object]]]:
    """The picked rows of albums as they are, and those of loose tracks, each by its track and its change."""
    albums, loose = [], []
    for row in rows:
        track_id = track_id_of(row.get("album_key"))
        if track_id is None:
            albums.append(row)
        elif row.get("field") == FIELD:
            loose.append({"track_id": track_id, "current_value": str(row.get("current_value") or ""),
                          "proposed_value": str(row.get("proposed_value") or "")})
    return albums, loose


def _change(due: Mapping[str, object]) -> tuple[str, str]:
    """The title the file has and the one it gets: a put-back runs the change the other way."""
    old, new = str(due["compared_title"]), str(due["proposed_title"])
    return (new, old) if due.get("put_back") else (old, new)


def tag_updates(due: Mapping[str, object]) -> dict[str, dict[str, str]]:
    """The Edit Tags updates of one due track: its file's title alone."""
    return {str(due["path"]): {FIELD: _change(due)[1]}}


def history_entry(due: Mapping[str, object]) -> dict[str, object]:
    """The Log History entry of one written or put-back title: the track's artist and album as its tags name them,
    the file by its name only, and both values."""
    current, proposed = _change(due)
    return entry("musicbrainz_correction_undo" if due.get("put_back") else "musicbrainz_correction",
                 album={"album_title": due.get("compared_album"), "artist_name": due.get("compared_artist")},
                 files=[due["path"]],
                 message=change_text([{"field": FIELD, "current_value": current, "proposed_value": proposed}]))
