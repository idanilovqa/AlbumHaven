"""Write to files: one album's MusicBrainz corrections as an Edit Tags payload.

The Edits Queue writes the rows applied automatically and the rows approved. Each album is one save through
the Edit Tags pipeline, so it has its reservation, intent, save task, History and undo like a user's edit.
Nothing here touches a file: this only turns stored rows into the tag updates of the album's files.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping

from music_app.services.edition_title_normalization import split_edition, with_edition
from music_app.services.cue_corrections import EDITABLE_METADATA_FIELDS as CUE_TRACK_FIELDS
# An album in one file: its CUE sheet and split rows are file steps of their own (musicbrainz_one_file_steps).
from music_app.services.musicbrainz_file_conversion import CONVERT_FIELD
from music_app.services.musicbrainz_one_file import FIELDS as ONE_FILE_FIELDS

# A correction row's field as the Edit Tags field it writes.
TAG_FIELDS = {"album": "album", "edition": "edition", "album_artist": "album_artist", "title": "title", "artist": "artist",
              "year": "year", "track_number": "track_number", "disc_number": "disc_number",
              "disc_total": "total_discs", "disc_subtitle": "disc_subtitle"}
# An edition leaves the title only for the edition tag.
_TITLE_FIELDS = ("album", "edition")
# An album's track order is one change, whichever fields its rows change: never written in part.
TRACK_ORDER_KIND = "track_order"
# The bonus-disc item's row: applied by musicbrainz_bonus_disc_apply, never as a tag of its own.
BONUS_DISC_FIELD = "bonus_disc"
# A picked row is named by its change (the Edits Queue's row identity).
ROW_IDENTITY = ("field", "disc_number", "track_number", "current_value", "proposed_value")


# A file name's leading track number ("08 - Song.flac", "8 Song.mp3", "(08) - Song.mp3"): a written track order
# renumbers it, keeping its brackets.
_LEADING_NUMBER = re.compile(r"^\(?(\d+)(?=\D)")
# The disc folder at the end of the place a joined disc's folder moves to ("2002 - Glass Harbour/CD2").
_DISC_FOLDER = re.compile(r"/CD\d+$")
_NUMBER_TITLE = re.compile(r"^(\(?\d+\)?) - (.*)$")


class AlbumNotWritable(ValueError):
    """The album's rows cannot be written as they are; the message says why."""


def row_identity(row: Mapping[str, object]) -> tuple[object, ...]:
    """What names a picked row's change. A joined disc's folder is named by the folder and its disc alone ("CD2"): the
    album folder it goes to takes the title the album has by then."""
    change = tuple(row.get(name) for name in ROW_IDENTITY)
    disc = _DISC_FOLDER.search(str(row.get("proposed_value") or "")) if row.get("field") == "folder" else None
    return (*change[:-1], disc.group()) if disc else change


def with_joined_rows(album: Mapping[str, object],
                     picked: list[Mapping[str, object]] | None) -> list[Mapping[str, object]] | None:
    """The picked rows with those each is written together with: the album's title and its edition, and every row of
    its track order."""
    if picked is None:
        return picked
    chosen = {row_identity(row) for row in picked}
    rows = list(album.get("rows") or ())
    titled = any(row.get("field") in _TITLE_FIELDS for row in picked)
    ordered = any(row.get("kind") == TRACK_ORDER_KIND and row_identity(row) in chosen for row in rows)
    return [*picked, *(row for row in rows if row_identity(row) not in chosen
                       and (titled and row["field"] in _TITLE_FIELDS or ordered and row.get("kind") == TRACK_ORDER_KIND))]


def written_identity(album: Mapping[str, object],
                     picked: Iterable[Mapping[str, object]] | None = None) -> dict[str, object] | None:
    """The title, edition and year the album has once its rows are written, where a row changes one of them and it
    then names an edition; else None. A title that loses its edition while the tag does not say it is refused."""
    wanted = None if picked is None else {row_identity(row) for row in picked}
    rows = {row["field"]: row for row in album.get("rows") or ()
            if row["field"] in (*_TITLE_FIELDS, "year") and not int(row["track_number"] or 0)
            and (wanted is None or row_identity(row) in wanted)}
    if not rows:
        return None
    edition = str(rows["edition"]["proposed_value"] if "edition" in rows else album.get("edition") or "")
    if "album" in rows:
        title = str(rows["album"]["proposed_value"])
        lost = split_edition(rows["album"]["current_value"], known=title)[1]
        if lost and not split_edition(title)[1] and with_edition(edition, lost) != edition:
            raise AlbumNotWritable(f"The album's title would lose its edition ({lost}).")
    else:
        title = str(album.get("album_title") or "")
    if not edition:
        return None
    year = rows["year"]["proposed_value"] if "year" in rows else album.get("year")
    return {"title": title, "edition": edition, "year": int(year) if year else None}


def album_updates(album: Mapping[str, object], picked: Iterable[Mapping[str, object]] | None = None, *,
                  cue: dict[int, dict[str, object]] | None = None) -> tuple[dict[str, dict[str, object]], int]:
    """The tag updates of ``album`` (its rows and compared tracks, as ``album_write`` reads them) by file path,
    and how many rows they write. ``picked`` limits them to those rows. An album row (track 0) applies to every
    track, or with a disc to that disc's tracks; the album's title and edition leave out a joined disc with a name of
    its own (``named_disc``), whose files' album tag holds that name. A track row applies to the track at its place
    (every copy there, as the comparison counts copies at one place as one track), or to the one track it names where
    two different tracks share the place. A track a CUE sheet plays has no file of its own: given ``cue``, its fields
    go there by its track id, for its sheet (cue_corrections); without it, the album is refused."""
    wanted = None if picked is None else {row_identity(row) for row in picked}
    # A broken file's row writes no tag: the file step removes its file. A bonus disc's item is its own write, and
    # a found track's folder row its own move.
    rows = [row for row in album.get("rows") or ()
            if (wanted is None or row_identity(row) in wanted) and row.get("kind") != "broken_file"
            and row["field"] not in (BONUS_DISC_FIELD, "folder", CONVERT_FIELD, *ONE_FILE_FIELDS)]
    tracks = list(album.get("tracks") or ())
    updates: dict[str, dict[str, object]] = {}
    for row in rows:
        field = TAG_FIELDS.get(str(row["field"]))
        if field is None:
            raise AlbumNotWritable(f"{row['field']} cannot be written to files.")
        disc, number = int(row["disc_number"] or 0), int(row["track_number"] or 0)
        if number:  # A track's place as the comparison addresses it (tracklist_sections.local_disc_number).
            targets = [track for track in tracks if _at(track, row, disc, number)]
            if not targets:
                raise AlbumNotWritable(f"The album has no disc {disc} track {number}.")
        else:
            targets = [track for track in tracks if (not disc or int(track["disc_number"] or 0) == disc)
                       and not (row["field"] in _TITLE_FIELDS and track.get("named_disc"))]
            if not targets:
                raise AlbumNotWritable("The album has no tracks to write.")
        for track in targets:
            if track.get("path"):
                tags = updates.setdefault(str(track["path"]), {})
            elif track.get("cue") and cue is not None:
                if field not in CUE_TRACK_FIELDS:
                    raise AlbumNotWritable(f"{row['field']} cannot be written to a CUE sheet.")
                tags = cue.setdefault(int(track["track_id"]), {})
            elif track.get("cue"):
                raise AlbumNotWritable("A CUE sheet's track has no file of its own to write.")
            else:
                raise AlbumNotWritable("A track has no file to write.")
            # An artist rename also renames the track's own artist where it still holds the old name, in any case:
            # lower(), as the store's shown value matches the same tracks.
            renamed = (row.get("kind") == "artist_rename"
                       and str(track.get("artist") or "").lower() == str(row["current_value"]).lower())
            for written in (field, "artist") if renamed else (field,):
                if tags.get(written, row["proposed_value"]) != row["proposed_value"]:
                    raise AlbumNotWritable(f"Two changes write different values to one track's {written}.")
                tags[written] = row["proposed_value"]
    return updates, len(rows)


def rows_left(album: Mapping[str, object], rows: Iterable[Mapping[str, object]],
              unsaved: Mapping[str, str]) -> tuple[list[Mapping[str, object]], list[tuple[Mapping[str, object], str]]]:
    """What a save that left the files ``unsaved`` (path to why) made of its tag ``rows``: those written into any file,
    and those not written into every one of theirs, each with why. An album's row can be both."""
    written, left = [], []
    for row in rows:
        targets = album_updates(album, [row], cue={})[0]
        if len(why := [unsaved[path] for path in targets if path in unsaved]) < len(targets) or not targets:
            written.append(row)
        if why:
            left.append((row, " ".join(dict.fromkeys(why))))
    return written, left


def written_into(album: Mapping[str, object], rows: Iterable[Mapping[str, object]],
                 left: Iterable[Mapping[str, object]] = ()) -> dict[int, tuple[list[int], list[str]]]:
    """The tracks and the tags each written tag row went into, by its place in ``rows``: such a row can be undone
    alone. Not one ``left`` out of some of its files, nor a track order, whose tags and file names go together."""
    track_ids = {str(track["path"]): int(track["track_id"]) for track in album.get("tracks") or ()
                 if track.get("path") and track.get("track_id") is not None}
    stays = {row_identity(row) for row in left}
    files = {}
    for place, row in enumerate(rows):
        if row.get("kind") == TRACK_ORDER_KIND or row_identity(row) in stays:
            continue
        updates = album_updates({**album, "rows": [row]}, cue={})[0]
        if updates and all(path in track_ids for path in updates):
            files[place] = ([track_ids[path] for path in updates],
                            sorted({tag for tags in updates.values() for tag in tags}))
    return files


def _at(track: Mapping[str, object], row: Mapping[str, object], disc: int, number: int) -> bool:
    """Whether a track row writes ``track``: the track it names, else every track at its place."""
    if row.get("local_track_id"):
        return int(track.get("track_id") or 0) == int(row["local_track_id"])
    return int(track["disc_number"] or 0) == disc and int(track["track_number"] or 0) == number


def broken_files(album: Mapping[str, object],
                 picked: Iterable[Mapping[str, object]] | None = None) -> list[Mapping[str, object]]:
    """The tracks of the album's approved broken-file rows (the picked ones, when given) that have a file."""
    wanted = None if picked is None else {row_identity(row) for row in picked}
    places = {(int(row["disc_number"] or 0), int(row["track_number"] or 0)) for row in album.get("rows") or ()
              if row.get("kind") == "broken_file" and (wanted is None or row_identity(row) in wanted)}
    return [track for track in album.get("tracks") or ()
            if track.get("path") and (int(track["disc_number"] or 0), int(track["track_number"] or 0)) in places]


def folder_moves(album: Mapping[str, object],
                 picked: Iterable[Mapping[str, object]] | None = None) -> list[dict[str, object]]:
    """The found tracks the album's approved folder rows (the picked ones, when given) move, each with the folder
    the user named: its file into ``<parent>/<folder name>``, named as the release's track ("07 - Title.flac"). Until
    the user changes the album folder's name it is the one the row shows (album_folder_name). A row with no folder
    named moves nothing."""
    from music_app.services.musicbrainz_release_folders import album_folder_name, moved_file_name

    wanted = None if picked is None else {row_identity(row) for row in picked}
    files = {int(track["track_id"]): track for track in album.get("tracks") or () if track.get("path")}
    moves = []
    for row in album.get("rows") or ():
        track = files.get(int(row.get("local_track_id") or 0))
        if row.get("kind") != "release_folder" or not row.get("move_parent") or track is None \
                or (wanted is not None and row_identity(row) not in wanted):
            continue
        source = str(track["path"])
        position = int(str(row["proposed_value"]).rsplit(":", 1)[-1])
        moves.append({"track_id": int(track["track_id"]), "source": source, "parent_path": str(row["move_parent"]),
                      "folder_name": str(row["move_folder"]) if row.get("move_folder_custom") is not False
                      else album_folder_name(row),
                      "file_name": moved_file_name(position, str(track.get("title") or ""), os.path.splitext(source)[1])})
    return moves


def _paths(path: str):
    return ntpath if "\\" in path else posixpath


def album_folder_members(tracks: list[Mapping[str, object]]) -> dict[str, list[Mapping[str, object]]]:
    """The tracks (each with its ``folder``) of each album folder they are in (album_folder_groups), by its path."""
    from music_app.services.album_separation import album_folder_groups

    return {min(group, key=len): [track for track in tracks if track["folder"] in group]
            for group in album_folder_groups(tracks)}


def folder_row_ends(row: Mapping[str, object],
                    members: Mapping[str, list[Mapping[str, object]]]) -> tuple[str | None, str | None]:
    """The paths of the outside folder and the album folder an outside-folder row names, of ``album_folder_members``.
    Both may have one name: the outside one holds the row's track, the album folder is the largest of the others."""
    from music_app.services.musicbrainz_correction_kinds import folder_base_name

    def named(name: object) -> list[str]:
        return sorted((path for path in members if folder_base_name(path) == str(name)), key=lambda path: len(members[path]))

    first = int(row.get("local_track_id") or 0)
    outside = min(named(row["current_value"]), default=None, key=lambda path: all(
        int(track["track_id"]) != first for track in members[path]))
    return outside, next((path for path in reversed(named(row["proposed_value"])) if path != outside), None)


def with_folders(tracks: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """The tracks that have a file, each with its ``folder``."""
    return [{**track, "folder": track.get("folder") or _paths(str(track["path"])).dirname(str(track["path"]))}
            for track in tracks if track.get("path")]


def album_folder_moves(album: Mapping[str, object],
                       picked: Iterable[Mapping[str, object]] | None = None, *,
                       stays: list[tuple[Mapping[str, object], str]] | None = None) -> list[dict[str, object]]:
    """The files the album's approved outside-folder rows (the picked ones, when given) move: each outside
    folder's files into the album folder, or the folder the user named, keeping their names and any disc folder
    inside it. The folders are found again from the files as they are now; a row whose folders no longer hold the
    album apart moves nothing, nor does one of copies, of another disc or with a song at a taken place
    (``album_folder_rows``' rules): its outside folder's first track and why are added to ``stays``."""
    from music_app.services.album_separation import FOLDER_IS_A_DISC, FOLDER_PLACE_TAKEN, why_folder_stays
    from music_app.services.musicbrainz_correction_kinds import ALBUM_FOLDER_KIND, disc_folder_place, folder_base_name

    wanted = None if picked is None else {row_identity(row) for row in picked}
    # A joined disc's folder is moved whole, under the album folder it names (disc_folder_moves), not into this one.
    rows = [row for row in album.get("rows") or () if row.get("kind") == ALBUM_FOLDER_KIND
            and disc_folder_place(row) is None and (wanted is None or row_identity(row) in wanted)]
    tracks = with_folders(album.get("tracks") or ())
    if not rows or not tracks:
        return []
    members = album_folder_members(tracks)
    moves, together = [], {}
    for row in rows:
        outside, home = folder_row_ends(row, members)
        if outside is None or home is None:
            # Two folders the rule now takes for one album folder are its discs; two it takes for two albums clash.
            held = [track for track in tracks if folder_base_name(track["folder"]) == row["current_value"]]
            if stays is not None and held and str(row["proposed_value"]) in {
                    folder_base_name(track["folder"]) for track in tracks} - {row["current_value"]}:
                stays.append((held[0], FOLDER_IS_A_DISC if members else FOLDER_PLACE_TAKEN))
            continue
        if len(members[home]) < len(members[outside]):
            continue
        there = together.setdefault(home, list(members[home]))
        if reason := why_folder_stays(there, members[outside]):
            if stays is not None:
                stays.append((members[outside][0], reason))
            continue
        there.extend(members[outside])
        target = str(row.get("move_parent") or home)
        for track in members[outside]:
            source = str(track["path"])
            paths = _paths(source)
            inside = paths.relpath(track["folder"], outside)
            moves.append({"track_id": int(track["track_id"]), "source": source, "parent_path": target,
                          "folder_name": "" if inside == "." else inside, "file_name": paths.basename(source)})
    return moves


def file_renames(album: Mapping[str, object], picked: Iterable[Mapping[str, object]] | None = None, *,
                 exists: Callable[[str], bool]) -> list[tuple[str, str]]:
    """The files a written track order or title renames, as (from, to) paths. A moved track's file takes its new
    number in place of its leading one, with the same padding ("12 - Song.flac" becomes "08 - Song.flac"); a
    retitled track's "NN - Title" file takes the new title, made safe for the file system ("09 - .mp3" becomes
    "09 - Song.mp3"). Other names are left as they are. A name another file keeps (``exists`` says, beyond the
    album's renamed files, under any spelling of their names), or two files taking one name (names that differ only in
    case are one where the folder says so), stops the album's write. Renames that swap names are
    both made. The album's own song renumbered (at a place it shared with a release song, or after a gap) is renamed only
    from the number it leaves: a file already saying another number keeps its name. A track moving to another disc
    of the release keeps its name. An untagged file's row leaves
    the number of its place."""
    from music_app.services.move_planner import safe_path_name
    from music_app.services.storage_devices import ignores_case, own_new_name

    wanted = None if picked is None else {row_identity(row) for row in picked}
    # Each change by its track's place, or by ("track", id) for a row naming its track.
    numbers: dict[tuple[object, int], tuple[int, int | None]] = {}
    titles: dict[tuple[object, int], str] = {}

    def place_of(row):
        named = row.get("local_track_id")
        return ("track", int(named)) if named else (int(row["disc_number"] or 0), int(row["track_number"] or 0))

    # A track moving to another disc of the release keeps its name: the discs share the folder.
    split = {place_of(row) for row in album.get("rows") or () if row["field"] == "disc_number"}
    for row in album.get("rows") or ():
        if wanted is not None and row_identity(row) not in wanted:
            continue
        named, place = row.get("local_track_id"), place_of(row)
        if row["field"] == "track_number" and row.get("kind") == TRACK_ORDER_KIND:
            numbers[place] = (int(row["proposed_value"]),
                              int(row["current_value"] or row["track_number"]) if named else None)
        elif row["field"] == "track_number" and row.get("kind") == "disc_track_number" and place not in split:
            # The album's own song renumbered (after a gap, or off a release song's number): from the number it leaves.
            numbers[place] = (int(row["proposed_value"]), int(row["current_value"] or row["track_number"]))
        elif row["field"] == "title" and int(row["track_number"] or 0) > 0 and str(row["proposed_value"] or "").strip():
            titles[place] = str(row["proposed_value"])
    renames: list[tuple[str, str]] = []
    for track in album.get("tracks") or ():
        by_id = ("track", int(track.get("track_id") or 0))
        place = (int(track["disc_number"] or 0), int(track["track_number"] or 0))
        path = str(track.get("path") or "")
        number, title = numbers.get(by_id) or numbers.get(place), titles.get(by_id) or titles.get(place)
        if not path or (number is None and title is None):
            continue
        paths = ntpath if "\\" in path else posixpath
        folder, name = paths.split(path)
        stem, extension = posixpath.splitext(name)
        titled = _NUMBER_TITLE.match(stem) if title is not None else None
        if titled:
            name = f"{titled.group(1)} - {safe_path_name(title)}{extension}"
        leading = _LEADING_NUMBER.match(name) if number is not None else None
        if leading and number[1] in (None, int(leading.group(1))):
            name = name[:leading.start(1)] + str(number[0]).zfill(len(leading.group(1))) + name[leading.end(1):]
        renamed = paths.join(folder, name)
        if renamed != path:
            renames.append((path, renamed))
    freed = {source for source, _target in renames}
    kept = {str(track.get("path") or "") for track in album.get("tracks") or ()} - freed
    targets: set[str] = set()
    folded: set[str] = set()
    for source, target in renames:
        if target in targets or target in kept or (target.casefold() in folded and ignores_case(source)) \
                or (target not in freed and exists(target) and not own_new_name(target, freed)):
            raise AlbumNotWritable(f"Renaming {posixpath.basename(source.replace(chr(92), '/'))} to "
                                   f"{posixpath.basename(target.replace(chr(92), '/'))} would replace another file.")
        targets.add(target)
        folded.add(target.casefold())
    return renames

