"""Log History entries of the Edits Queue's writes: one per kind of write and of its undo, under the run's actor.

Each entry names its type (``event_type``, and as ``action`` the label the Log History type filter lists), the album
and artist, the files by name only (never a folder), and for tag changes each field's old and new value in its
message, so the type filter, the date range and a text search for a value all find it. A failed write is an entry of
its own with its reason. A write that can be undone names its record (``undo_ref``, musicbrainz_history_undo). Entries
go through the shared Log History append; recording one never fails a write.
"""
from __future__ import annotations

import json
import logging
import ntpath
from collections.abc import Iterable, Mapping

_LOGGER = logging.getLogger(__name__)

# What an Undo of the whole queue says it undid.
UNDONE_COUNT_TEXT = "{count} change{s}"
# Each type and the label its entries show (the Log History type filter lists the labels).
EVENTS = {
    "musicbrainz_correction": "MusicBrainz tags written",
    "file_rename": "MusicBrainz files renamed",
    "file_move": "MusicBrainz files moved",
    "file_remove": "MusicBrainz broken files removed",
    "file_split": "MusicBrainz file split",
    # A conversion of rare lossless files is the library's own change, not one MusicBrainz proposed.
    "files_convert": "Files converted",
    "old_file_not_moved": "Old file not moved",
    "cue_sheet_write": "MusicBrainz CUE sheet written",
    "cue_sheet_replace": "MusicBrainz CUE sheet replaced",
    "cue_sheet_write_undo": "MusicBrainz CUE sheet removed",
    "cue_sheet_replace_undo": "MusicBrainz CUE sheet put back",
    "musicbrainz_write_failed": "MusicBrainz write failed",
    "musicbrainz_correction_undo": "MusicBrainz tags put back",
    "file_rename_undo": "MusicBrainz file names put back",
    "file_move_undo": "MusicBrainz files moved back",
    # An Undo and a Redo in the Edits Queue: a decision on a change, with no file touched and no Undo of its own.
    "musicbrainz_change_undone": "MusicBrainz change undone",
    "musicbrainz_change_redone": "MusicBrainz change redone",
    "musicbrainz_release_choice": "MusicBrainz release chosen",
    "musicbrainz_release_choice_undo": "MusicBrainz release choice undone",
    # A whole Write to files, and its Undo (musicbrainz_write_runs).
    "musicbrainz_write_run": "MusicBrainz changes written",
    "musicbrainz_write_run_undo": "MusicBrainz changes undone",
    "album_bonus_join": "Bonus songs joined to album",
    "album_bonus_join_ended": "Bonus songs no longer joined",
    "album_bonus_join_undo": "Bonus songs put back on their album",
    # The same of a whole disc of the album's release (album_bonus_joins.is_full_disc).
    "album_disc_join": "Disc joined to album",
    "album_disc_join_ended": "Disc no longer joined",
    "album_disc_join_undo": "Disc put back on its album",
}
# A field as its change reads in the entry.
_FIELD_LABELS = {"album": "Album", "edition": "Edition", "album_artist": "Album artist", "title": "Title", "artist": "Artist", "year": "Year",
                 "track_number": "Track number", "disc_number": "Disc number", "disc_total": "Disc total",
                 "disc_subtitle": "Disc subtitle", "genre": "Genre"}
_MAX_MESSAGE = 4000


EMPTY = "(empty)"


def change_text(rows: Iterable[Mapping[str, object]]) -> str:
    """Each row's change as "Field: old → new", a track's with its place ("Disc 1 track 2 title: …"); an empty
    value reads "(empty)"."""
    parts = []
    for row in rows:
        label = _FIELD_LABELS.get(str(row.get("field")), str(row.get("field")).replace("_", " ").capitalize())
        track = int(row.get("track_number") or 0)
        if track:
            label = f"Disc {int(row.get('disc_number') or 1)} track {track} {label.lower()}"
        parts.append(f"{label}: {row.get('current_value') or EMPTY} → {row.get('proposed_value') or EMPTY}")
    text = "; ".join(parts)
    return text if len(text) <= _MAX_MESSAGE else f"{text[:_MAX_MESSAGE - 1]}…"


def _as_it_went(event_type: str, rows: Iterable[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """The ``rows`` as an entry of ``event_type`` tells them: an Undo takes each change back, new value to old."""
    if event_type != "musicbrainz_change_undone":
        return list(rows)
    return [{**row, "current_value": row.get("proposed_value"), "proposed_value": row.get("current_value")} for row in rows]


def shown_album_title(title: object, shown: object) -> str:
    """The album's title as shown: an album title correction shown (applied or waiting), else its tag."""
    rows = json.loads(shown) if isinstance(shown, str) else list(shown or [])
    for row in rows:
        if row.get("field") == "album" and not row.get("track_number") and row.get("proposed_value"):
            return str(row["proposed_value"])
    return str(title or "")


def _name(path: object) -> str:
    # Either separator: ntpath reads both.
    return ntpath.basename(str(path))


def file_names(paths: Iterable[object]) -> list[str]:
    """Only each file's name: no folder of the library reaches Log History."""
    return [_name(path) for path in paths if path]


def move_text(moves: Iterable[tuple[object, object]]) -> str:
    """Each moved file as "name → the folder it moved into" (folder names only)."""
    return "; ".join(f"{_name(source)} → {_name(ntpath.dirname(str(target)))}" for source, target in moves)


def conversion_text(folder: object, count: int, made: str) -> str:
    """A file-by-file conversion as "album folder: 3 files → FLAC" (the folder by its name only)."""
    return f"{_name(folder)}: {int(count)} {'file' if int(count) == 1 else 'files'} → {str(made).upper()}"


def entry(event_type: str, *, album: Mapping[str, object], files: Iterable[object] | None = (), message: str = "",
          reason: str | None = None, count: int | None = None, undo_ref: str | None = None) -> dict[str, object]:
    """The entry of ``event_type`` for ``album`` ({album_title, artist_name}). ``files`` None: an entry of many albums
    names no files and counts none; its message says how many changes."""
    names = file_names(files or ())
    item = {"action": EVENTS[event_type], "event_type": event_type, "source": "musicbrainz",
             "album": str(album.get("album_title") or ""), "artist": str(album.get("artist_name") or ""),
             "message": message, "file_names": names, "level": "error" if reason else "info"}
    if files is not None:
        item["file_count"] = len(names)
    if reason:
        item["error"] = reason
    if count is not None:
        item["count"] = int(count)
    if undo_ref:
        item["undo_ref"] = undo_ref
    return item


def run_entry(count: int) -> dict[str, object]:
    """The one entry of an Undo of the whole queue: how many changes it undid, no album and no value named."""
    return entry("musicbrainz_change_undone", album={}, message=UNDONE_COUNT_TEXT.format(
        count=count, s="" if count == 1 else "s"), count=count)


def decided_entries(event_type: str, changes: Iterable[Mapping[str, object]],
                    albums: Mapping[str, Mapping[str, object]]) -> list[dict[str, object]]:
    """An entry an album for the ``changes`` a queue Undo or Redo decided (each with its ``album_key``; ``albums``:
    by that key the album's ``title`` and ``artist_name``): a tag's change with its old and new value, any other
    change by its name alone, as its values may name folders."""
    of_albums: dict[str, list[Mapping[str, object]]] = {}
    for change in changes:
        of_albums.setdefault(str(change["album_key"]), []).append(change)
    entries = []
    for album_key, rows in of_albums.items():
        others = sorted({str(row["field"]).replace("_", " ").capitalize() for row in rows
                         if row["field"] not in _FIELD_LABELS})
        message = "; ".join(part for part in (
            change_text(_as_it_went(event_type, (row for row in rows if row["field"] in _FIELD_LABELS))), *others) if part)
        album = albums.get(album_key) or {}
        entries.append(entry(event_type, album={"album_title": album.get("title"), "artist_name": album.get("artist_name")},
                             message=message, count=len(rows)))
    return entries


def loose_entries(event_type: str, changes: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """An entry a song for the loose tracks' ``changes`` a queue Undo or Redo decided (each with its ``track_id`` and
    the song as it was compared, ``compared_title`` and ``compared_artist``). A song whose title does not change is
    named before its changes."""
    tracks: dict[int, list[Mapping[str, object]]] = {}
    for change in changes:
        tracks.setdefault(int(change["track_id"]), []).append(change)
    entries = []
    for rows in tracks.values():
        text, title = change_text(_as_it_went(event_type, rows)), str(rows[0].get("compared_title") or "")
        named = any(row["field"] == "title" for row in rows) or not title
        entries.append(entry(event_type, album={"artist_name": rows[0].get("compared_artist")},
                             message=text if named else f"{title} · {text}", count=len(rows)))
    return entries


def scope(*, library_id: int, account_id: int | None):
    from music_app.services.log_history import HistoryScope

    return HistoryScope(library_id=int(library_id), account_id=account_id, origin_kind="background")


def record(config: Mapping[str, object], event_type: str, *, library_id: int, account_id: int | None,
           album: Mapping[str, object], files: Iterable[object] = (), message: str = "",
           reason: str | None = None, count: int | None = None, undo_ref: str | None = None,
           album_key: str | None = None, queue_row: Mapping[str, object] | None = None) -> None:
    """Append one entry of ``event_type`` for ``album``; never raises. A finished split's or conversion's
    (``queue_row``) ends in what became of its old files, and is written again as they are settled."""
    from music_app.services.log_history import append_log_history

    item = entry(event_type, album=album, files=files, message=message, reason=reason, count=count, undo_ref=undo_ref)
    try:
        if queue_row is not None:
            from music_app.services.postgres_connections import leased_connection
            from music_app.services.replaced_files_postgres import log_change

            with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
                log_change(connection, library_id=library_id, album_key=str(album_key), queue_row=queue_row, entry=item)
            return
        append_log_history(config, item, scope=scope(library_id=library_id, account_id=account_id))
    except Exception:
        _LOGGER.exception("A MusicBrainz write was not recorded in Log History.")
