"""Write to files: one album's MusicBrainz corrections as an Edit Tags payload.

The Edits Queue writes the rows applied automatically and the rows approved. Each album is one save through
the Edit Tags pipeline, so it has its reservation, intent, save task, History and undo like a user's edit.
Nothing here touches a file: this only turns stored rows into the tag updates of the album's files.
"""
from __future__ import annotations

import ntpath
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping

# A correction row's field as the Edit Tags field it writes.
TAG_FIELDS = {"album": "album", "album_artist": "album_artist", "title": "title", "artist": "artist",
              "year": "year", "track_number": "track_number", "disc_number": "disc_number",
              "disc_total": "total_discs", "disc_subtitle": "disc_subtitle"}
# A picked row is named by its change (the Edits Queue's row identity).
ROW_IDENTITY = ("field", "disc_number", "track_number", "current_value", "proposed_value")


# A file name's leading track number ("08 - Song.flac", "8 Song.mp3"): a written track order renumbers it.
_LEADING_NUMBER = re.compile(r"^(\d+)(?=\D)")


class AlbumNotWritable(ValueError):
    """The album's rows cannot be written as they are; the message says why."""


def row_identity(row: Mapping[str, object]) -> tuple[object, ...]:
    return tuple(row.get(name) for name in ROW_IDENTITY)


def album_updates(album: Mapping[str, object],
                  picked: Iterable[Mapping[str, object]] | None = None) -> tuple[dict[str, dict[str, object]], int]:
    """The tag updates of ``album`` (its rows and compared tracks, as ``album_write`` reads them) by file path,
    and how many rows they write. ``picked`` limits them to those rows. An album row (track 0) applies to every
    track, or with a disc to that disc's tracks; a track row to the track at its place (every copy there, as
    the comparison counts copies at one place as one track)."""
    wanted = None if picked is None else {row_identity(row) for row in picked}
    # A broken file's row writes no tag: the file step removes its file.
    rows = [row for row in album.get("rows") or ()
            if (wanted is None or row_identity(row) in wanted) and row.get("kind") != "broken_file"]
    tracks = list(album.get("tracks") or ())
    updates: dict[str, dict[str, object]] = {}
    for row in rows:
        field = TAG_FIELDS.get(str(row["field"]))
        if field is None:
            raise AlbumNotWritable(f"{row['field']} cannot be written to files.")
        disc, number = int(row["disc_number"] or 0), int(row["track_number"] or 0)
        if number:  # A track's place as the comparison addresses it (tracklist_sections.local_disc_number).
            targets = [track for track in tracks
                       if int(track["disc_number"] or 0) == disc and int(track["track_number"] or 0) == number]
            if not targets:
                raise AlbumNotWritable(f"The album has no disc {disc} track {number}.")
        else:
            targets = [track for track in tracks if not disc or int(track["disc_number"] or 0) == disc]
            if not targets:
                raise AlbumNotWritable("The album has no tracks to write.")
        for track in targets:
            if not track.get("path"):
                raise AlbumNotWritable("A CUE sheet's track has no file of its own to write.")
            tags = updates.setdefault(str(track["path"]), {})
            if tags.get(field, row["proposed_value"]) != row["proposed_value"]:
                raise AlbumNotWritable(f"Two changes write different values to one track's {field}.")
            tags[field] = row["proposed_value"]
    return updates, len(rows)


def broken_files(album: Mapping[str, object],
                 picked: Iterable[Mapping[str, object]] | None = None) -> list[Mapping[str, object]]:
    """The tracks of the album's approved broken-file rows (the picked ones, when given) that have a file."""
    wanted = None if picked is None else {row_identity(row) for row in picked}
    places = {(int(row["disc_number"] or 0), int(row["track_number"] or 0)) for row in album.get("rows") or ()
              if row.get("kind") == "broken_file" and (wanted is None or row_identity(row) in wanted)}
    return [track for track in album.get("tracks") or ()
            if track.get("path") and (int(track["disc_number"] or 0), int(track["track_number"] or 0)) in places]


def file_renames(album: Mapping[str, object], picked: Iterable[Mapping[str, object]] | None = None, *,
                 exists: Callable[[str], bool]) -> list[tuple[str, str]]:
    """The files a written track order renames, as (from, to) paths: a moved track's file takes its new number in
    place of its leading one, with the same padding ("12 - Song.flac" becomes "08 - Song.flac"); a name with no
    leading number is left as it is. A name another file keeps (``exists`` says, beyond the album's renamed
    files), or two files taking one name, stops the album's write. Renames that swap names are both made."""
    wanted = None if picked is None else {row_identity(row) for row in picked}
    moves = {(int(row["disc_number"] or 0), int(row["track_number"] or 0)): int(row["proposed_value"])
             for row in album.get("rows") or ()
             if row.get("kind") == "track_order" and row["field"] == "track_number"
             and (wanted is None or row_identity(row) in wanted)}
    renames: list[tuple[str, str]] = []
    for track in album.get("tracks") or ():
        number = moves.get((int(track["disc_number"] or 0), int(track["track_number"] or 0)))
        path = str(track.get("path") or "")
        if number is None or not path:
            continue
        paths = ntpath if "\\" in path else posixpath
        folder, name = paths.split(path)
        leading = _LEADING_NUMBER.match(name)
        if leading is None:
            continue
        renamed = paths.join(folder, str(number).zfill(len(leading.group(1))) + name[leading.end():])
        if renamed != path:
            renames.append((path, renamed))
    freed = {source for source, _target in renames}
    kept = {str(track.get("path") or "") for track in album.get("tracks") or ()} - freed
    targets: set[str] = set()
    for source, target in renames:
        if target in targets or target in kept or (target not in freed and exists(target)):
            raise AlbumNotWritable(f"Renaming {posixpath.basename(source.replace(chr(92), '/'))} to "
                                   f"{posixpath.basename(target.replace(chr(92), '/'))} would replace another file.")
        targets.add(target)
    return renames

