"""The Edits Queue's Loose Tracks rows (Delivery 2, 0761, 0939): pure helpers, nothing read or written here.

A loose track has no album to hang its changes on, so the queue lists it by the track: one item per track under the
kind ``loose_track``, keyed "loose-track:<track id>", with one row for each tag corrected: its title, album, artist
and year. Each row is stored with its decision and whether it was written
(library.local_track_musicbrainz_corrections); its ``current_value`` is what an Undo puts back.

A file whose album the app writes stays a loose track (``album_local_membership.keeps_loose_album``).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_history import change_text, entry

KIND = "loose_track"
KEY_PREFIX = "loose-track:"
FIELDS = ("title", "album", "artist", "year")


def loose_key(track_id: object) -> str:
    return f"{KEY_PREFIX}{int(track_id)}"


def track_id_of(key: object) -> int | None:
    """The track a queue item's key names, None for an album's key."""
    text = str(key or "")
    number = text[len(KEY_PREFIX):]
    if not text.startswith(KEY_PREFIX) or not number.isascii() or not number.isdigit() or int(number) < 1:
        return None
    return int(number)


def queue_item(stored: Mapping[str, object]) -> dict[str, object]:
    """One track as the queue lists it: in an album's place, with a row for each change of the section."""
    track_id = int(stored["track_id"])
    changes = sorted(stored["changes"], key=lambda change: FIELDS.index(change["field"]))
    # Named as the app shows it: by its tags, a written one's new value (the match still names the ones it was asked with).
    named = {field: str(stored.get(f"compared_{field}") or "") for field in ("title", "artist", "album")}
    named |= {change["field"]: str(change["proposed_value"]) for change in changes
              if change.get("written") and named.get(change["field"]) == change["current_value"]}
    return {"album_key": loose_key(track_id), "album_title": named["album"],
            "artist_name": named["artist"], "sort_title": str(stored.get("sort_title") or ""),
            "source": "musicbrainz", "track_count": 1,
            "rows": [{"field": change["field"], "disc_number": 0, "track_number": 0,
                      "current_value": change["current_value"], "proposed_value": change["proposed_value"],
                      "kind": KIND, "mode": "auto" if change["certain"] else "review", "state": change["state"],
                      "source": "musicbrainz", "track_title": named["title"],
                      "local_track_id": track_id, "asked_at": stored.get("asked_at"),
                      **({"reason": change["reason"]} if change.get("reason") else {}),
                      **({"found_by": "sound"} if change.get("found_by") == "sound" else {})} for change in changes]}


def part_picked(rows: Iterable[Mapping[str, object]]) -> tuple[list[Mapping[str, object]], list[dict[str, object]]]:
    """The picked rows of albums as they are, and those of loose tracks, each by its track and its change."""
    albums, loose = [], []
    for row in rows:
        track_id = track_id_of(row.get("album_key"))
        if track_id is None:
            albums.append(row)
        elif row.get("field") in FIELDS:
            loose.append({"track_id": track_id, "field": str(row["field"]),
                          "current_value": str(row.get("current_value") or ""),
                          "proposed_value": str(row.get("proposed_value") or "")})
    return albums, loose


def _written(change: Mapping[str, object]) -> tuple[str, str]:
    """The value the file has and the one it gets: a put-back runs the change the other way."""
    old, new = str(change["current_value"]), str(change["proposed_value"])
    return (new, old) if change["put_back"] else (old, new)


def tag_updates(due: Mapping[str, object]) -> dict[str, dict[str, str]]:
    """The Edit Tags updates of one due track: its one file, with every tag it is owed."""
    return {str(due["path"]): {change["field"]: _written(change)[1] for change in due["changes"]}}


def held_tags(due: Mapping[str, object]) -> dict[str, str]:
    """The tags the track's file held when its changes were found or, of an Undo, written: what a write goes over."""
    return {change["field"]: str(change["proposed_value" if change["put_back"] else "current_value"])
            for change in due["changes"]}


def album_written(due: Mapping[str, object], *, put_back: bool) -> str | None:
    """The album the app writes into the track (``put_back``: takes out of it), None where it does not."""
    return next((str(change["proposed_value"]) for change in due["changes"]
                 if change["field"] == "album" and bool(change["put_back"]) is put_back), None)


def to_write(due: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The due changes that write a new value; the others put an undone one back."""
    return [change for change in due["changes"] if not change["put_back"]]


def history_entries(due: Mapping[str, object]) -> list[dict[str, object]]:
    """The Log History entries of one saved track, one for what was written and one for what was put back: the
    track's artist and album as its tags name them, the file by its name only, and each tag's two values."""
    entries = []
    for event, put_back in (("musicbrainz_correction", False), ("musicbrainz_correction_undo", True)):
        rows = [{"field": change["field"], "current_value": current, "proposed_value": proposed}
                for change in sorted(due["changes"], key=lambda change: FIELDS.index(change["field"]))
                if bool(change["put_back"]) is put_back for current, proposed in [_written(change)]]
        if rows:
            entries.append(entry(event, files=[due["path"]], message=change_text(rows), album={
                "album_title": due.get("compared_album"), "artist_name": due.get("compared_artist")}))
    return entries
