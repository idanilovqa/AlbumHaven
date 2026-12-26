"""CUE sheets that move with the files they play.

A file step that renames or moves audio files (musicbrainz_file_steps) carries each external sheet playing them
along, in the same step: a sheet whose every file moves into one folder goes there too (a sheet named after its one
file takes that file's new name), its FILE lines naming the files' new names, and its inactive copies go beside it.
The app's own sheet (the one it wrote, as written) is simply replaced and its record follows. A user's sheet whose
bytes change keeps its original once, as an inactive copy no player reads ("<name>.cue.inactive"); a later move whose
new names are the original's (the rename undone) puts that original back byte for byte, while the sheet is still
exactly what the move made of it.

A sheet some of whose files are renamed, each in its own folder (the sheet's, or a subfolder its FILE lines name),
stays there: the renamed files' FILE lines name their new file names, folder parts kept, and the others are kept. A sheet whose files go to different folders is left as it is, and named as no longer matching them.

``plan_sheets`` reads the sheets and refuses a move that would replace another sheet before any file moves; the plan
is recorded with the step's moves. ``carry_sheets`` runs it after the files moved, and again in recovery: each sheet
found as planned is carried, one already carried is finished, one changed since is left where it is.

A sheet never holds up its audio: a sheet that cannot be read, written or removed (open in another program) is left
as it is, nothing of it lost (a copy written beside a sheet that cannot be removed stays with it), and named with the
reason in ``left``; the step goes on and finishes. Windows' read-only flag is cleared as the audio writes clear it.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import ntpath
import os
import posixpath
import re
from collections.abc import Iterable, Mapping

from music_app.services.storage_devices import same_file_name

_FILE_LINE = re.compile(r'^(\s*FILE\s+)"([^"]*)"', re.IGNORECASE | re.MULTILINE)
_logger = logging.getLogger(__name__)


def _paths(path: str):
    return ntpath if "\\" in str(path) else posixpath


def _same(left: str, right: str) -> bool:
    left, right = os.path.normpath(left), os.path.normpath(right)
    if os.path.lexists(left) or os.path.lexists(right):
        return same_file_name(left, right)
    return os.path.normcase(left) == os.path.normcase(right)


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _read(path: str) -> bytes | None:
    """The file's bytes; None when it is not there. Any other OSError is raised, for the sheet to be left."""
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _decode(payload: bytes) -> tuple[str, str]:
    for encoding in ("utf-8-sig" if payload.startswith(b"\xef\xbb\xbf") else "utf-8", "cp1252"):
        with contextlib.suppress(UnicodeDecodeError):
            return payload.decode(encoding), encoding
    return payload.decode("latin-1"), "latin-1"


def file_names(payload: bytes) -> list[str]:
    """The names a sheet's FILE lines play, in order."""
    return [match.group(2) for match in _FILE_LINE.finditer(_decode(payload)[0])]


def renamed(payload: bytes, names: Mapping[str, str]) -> bytes:
    """The sheet with each FILE line naming ``names[old]`` instead of ``old`` (matched case-insensitively); every
    other byte as it was. A name its encoding cannot hold is written as UTF-8."""
    text, encoding = _decode(payload)
    folded = {old.casefold(): new for old, new in names.items()}
    text = _FILE_LINE.sub(lambda match: f'{match.group(1)}"{folded.get(match.group(2).casefold(), match.group(2))}"',
                          text)
    try:
        return text.encode(encoding)
    except UnicodeEncodeError:
        return text.encode("utf-8-sig")


def _copies(sheet: str) -> list[str]:
    """The sheet's inactive copies beside it (cue_external_writer.inactive_copy names them)."""
    found, number = [], 1
    while True:
        candidate = f"{sheet}.inactive" if number == 1 else f"{sheet}.{number}.inactive"
        if not os.path.lexists(candidate):
            return found
        found.append(candidate)
        number += 1


def _beside(path: str, sheet: str, target_sheet: str) -> str:
    return target_sheet + path[len(sheet):]


def _with_file_name(name: str, file_name: str) -> str:
    """A FILE line's name with its file name replaced, its folder part ("CD1\\") as it is written."""
    return name[:max(name.rfind("/"), name.rfind("\\")) + 1] + file_name


# ``left``'s reason for a sheet whose files went to different folders.
MISMATCH = "mismatch"


def _leave(left: list | None, sheet: str, reason: object) -> None:
    """The sheet named (never its path) with why it was left: MISMATCH, or the error's own words."""
    if left is not None:
        words = reason if isinstance(reason, str) else getattr(reason, "strerror", None) or type(reason).__name__
        left.append({"sheet": _paths(sheet).basename(sheet), "reason": str(words)})


def _clearing(path: str, action) -> None:
    """``action`` on ``path``, once more after clearing Windows' read-only flag (as the sheet writer does)."""
    from pathlib import Path

    from music_app.services.cue_external_writer import _clearing_read_only

    _clearing_read_only(Path(path), action)


def plan_sheets(moves: Iterable[Mapping[str, object]], sheets: Iterable[Mapping[str, object]], *,
                left: list | None = None) -> list[dict]:
    """How each sheet playing the moved files goes with them ({sheet, own_sha256, own_inactive} for each, as
    FileStepsPostgres reads them): one plan per sheet whose every file moves into one folder, or whose moved files
    each stay in their own folder. A sheet that cannot be read, or whose files go to different folders, is named in ``left``.
    Raises FileStepFailed when a sheet or its copy would replace another file."""
    from music_app.services.musicbrainz_file_steps import FileStepFailed
    from music_app.services.musicbrainz_one_file import cue_path_for

    moves = [(str(move["source"]), str(move["target"])) for move in moves]
    plans, seen = [], set()
    for entry in sheets:
        sheet = str(entry["sheet"])
        if os.path.normcase(sheet) in seen:
            continue
        seen.add(os.path.normcase(sheet))
        try:
            content = _read(sheet)
        except OSError as error:
            _leave(left, sheet, error)
            continue
        if content is None:
            continue
        paths, folder = _paths(sheet), _paths(sheet).dirname(sheet)
        names = file_names(content)
        played = [(name, move) for name in names
                  for move in [next((move for move in moves if _same(paths.join(folder, name), move[0])), None)]
                  if move is not None]
        if not played:
            continue
        targets = {os.path.normcase(paths.dirname(move[1])) for _name, move in played}
        # Each renamed in its own folder (some of its files or all), or every file, each named in the sheet's folder,
        # into one other.
        stays = all(_same(paths.dirname(move[0]), paths.dirname(move[1])) for _name, move in played)
        if not stays and not (len(targets) == 1 and len(played) == len(names)
                              and all(paths.basename(name) == name for name in names)):
            _leave(left, sheet, MISMATCH)
            continue
        target = cue_path_for(played[0][1][1]) if len(names) == 1 and _same(cue_path_for(played[0][1][0]), sheet) \
            else sheet if stays else paths.join(paths.dirname(played[0][1][1]), paths.basename(sheet))
        changes = {name: _with_file_name(name, paths.basename(move[1])) for name, move in played}
        new_content = renamed(content, changes)
        own = entry.get("own_sha256") == _digest(content)
        copies = [str(entry["own_inactive"])] if own and entry.get("own_inactive") and \
            os.path.lexists(str(entry["own_inactive"])) else [] if own else _copies(sheet)
        restore = None
        if not own:
            # A kept original is put back when this move gives every file its name there (a rename undone) and the
            # sheet is exactly what the earlier move made of that original.
            names_after = [name.casefold() for name in file_names(new_content)]
            for copy in copies:
                try:
                    kept = _read(copy) or b""
                except OSError:
                    continue
                if [name.casefold() for name in file_names(kept)] == names_after \
                        and renamed(kept, {new: name for name, new in changes.items()}) == content:
                    restore, new_content = copy, kept
                    break
        moved_copies = [[copy, _beside(copy, sheet, target)] for copy in copies if copy != restore]
        keep = f"{target}.inactive" if not own and new_content != content and restore is None and not copies \
            else None
        for path in [target, *(new for _old, new in moved_copies), *([keep] if keep else [])]:
            if not _same(path, sheet) and not any(_same(path, old) for old, _new in moved_copies) \
                    and os.path.lexists(path):
                raise FileStepFailed(f"Moving {paths.basename(played[0][1][0])} would replace another CUE sheet.")
        plans.append({"sheet": sheet, "target": target, "sha256": _digest(content), "new_sha256": _digest(new_content),
                      "renames": [[name, new] for name, new in changes.items()], "own": own,
                      "copies": [] if _same(target, sheet) else moved_copies, "keep": keep, "restore": restore,
                      "audio": [move[1] for _name, move in played]})
    return plans


def _write_new(path: str, payload: bytes) -> None:
    """``payload`` at ``path``, complete or not at all, never over another file; already there as ``payload``,
    nothing changes."""
    from music_app.services.cue_external_writer import CueExternalWriteConflict, create_external_cue
    from pathlib import Path

    if _read(path) == payload:
        return
    try:
        create_external_cue(Path(path), payload)
    except CueExternalWriteConflict as error:
        raise FileExistsError(path) from error


def _replace(path: str, payload: bytes) -> None:
    temporary = f"{path}.{os.getpid()}.moving"
    with open(temporary, "wb") as handle:
        handle.write(payload)
    try:
        _clearing(path, lambda: os.replace(temporary, path))
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(temporary)
        raise


def _remove(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        _clearing(path, lambda: os.remove(path))


def carry_sheets(plans: Iterable[Mapping[str, object]], *, left: list | None = None) -> list[dict]:
    """Each planned sheet carried with its files (run after they moved, and again by recovery): what each one carried
    is now ({sheet, target, content, own, inactive, audio}). A sheet changed since it was planned is left; one that
    cannot be read or written is left as it is and named in ``left``, and one carried whose old place or copies
    cannot be cleared is carried and named, nothing removed that the carried sheet does not hold."""
    from pathlib import Path

    carried = []
    for plan in plans:
        sheet, target = str(plan["sheet"]), str(plan["target"])
        try:
            current, there = _read(sheet), _read(target)
            if current is not None and _digest(current) == plan["sha256"]:
                if plan.get("restore"):
                    content = _read(str(plan["restore"])) or b""
                else:
                    content = renamed(current, {old: new for old, new in plan["renames"]})
                if _digest(content) != plan["new_sha256"]:
                    continue
                if plan.get("keep"):
                    _write_new(str(plan["keep"]), current)
                if _same(sheet, target):
                    if content != current:
                        _replace(target, content)
                else:
                    _write_new(target, content)
            elif there is not None and _digest(there) == plan["new_sha256"]:
                content = there  # Carried before a crash: what is left is finished below.
            else:
                continue
        except OSError as error:
            _leave(left, sheet, error)
            continue
        try:
            for old, new in plan.get("copies") or ():
                if os.path.lexists(str(old)) and not os.path.lexists(str(new)):
                    Path(str(old)).rename(str(new))
            if not _same(sheet, target):
                _remove(sheet)
            elif sheet != target:
                Path(sheet).rename(target)  # A name changed only in case.
            if plan.get("restore"):
                _remove(str(plan["restore"]))
        except OSError as error:
            _leave(left, sheet, error)
        inactive = plan.get("keep") or next((str(new) for _old, new in plan.get("copies") or ()), None)
        carried.append({"sheet": sheet, "target": target, "content": content, "own": bool(plan["own"]),
                        "inactive": inactive, "audio": list(plan["audio"])})
    return carried


# The external sheets playing the moved files, from the scan's index, and the sheets the app wrote for them, with
# what makes one the app's own (the digest of its last write) and its inactive copy: by the files' paths.
SHEETS_SQL = """
    select root.root_path, program.source_identity, null::text as album_key, null::text as own_sha256,
           null::text as own_inactive
    from library.cue_media_sources media
    join library.cue_track_segments segments on segments.media_source_id = media.id
    join library.cue_programs program on program.id = segments.program_id
    join library.library_roots root on root.id = program.library_root_id
    where media.library_id = %(library_id)s and media.private_path = any(%(paths)s)
      and program.source_kind = 'external' and program.source_status <> 'offline'
    union
    select null, written.cue_path, written.album_key, written.content_sha256, written.inactive_path
    from library.local_track_files file
    join library.local_tracks tracks on tracks.id = file.track_id
    join library.local_albums albums on albums.id = tracks.album_id
    join library.musicbrainz_written_cue_sheets written
      on written.library_id = albums.library_id and written.album_key = albums.album_key
     and written.audio_path = file.private_path
    where file.private_path = any(%(paths)s)
"""
# The app's own sheet carried: its record follows it, by its key.
_CARRIED_SHEET_SQL = """
    update library.musicbrainz_written_cue_sheets
    set cue_path = %(target)s, audio_path = %(audio)s, content = %(content)s, content_sha256 = %(sha256)s,
        inactive_path = coalesce(%(inactive)s, inactive_path)
    where library_id = %(library_id)s and album_key = %(album_key)s and cue_path = %(sheet)s
"""


def _row(row: object) -> Mapping[str, object]:
    return row if isinstance(row, Mapping) else dict(zip(
        ("root_path", "source_identity", "album_key", "own_sha256", "own_inactive"), row))  # type: ignore[arg-type]


def plan_moved_sheets(connection, library_id: int, moves: list[dict]) -> bool:
    """``plan_sheet_rows`` from one read by the files' paths."""
    return plan_sheet_rows(connection.execute(SHEETS_SQL, {
        "library_id": int(library_id), "paths": [str(move["source"]) for move in moves]}).fetchall(), moves)


def plan_sheet_rows(rows: Iterable[object], moves: list[dict]) -> bool:
    """Each move that carries a sheet gets its plan (``sheets``, recorded with the step), from the sheets read by
    the files' paths (``SHEETS_SQL``); a move that would replace another sheet gets ``sheets_refused``, its readable
    reason. The sheets left as they are go on the first move (``sheets_left``), for the step's Log History.
    Whether any move changed."""
    from music_app.services.musicbrainz_file_steps import FileStepFailed

    sheets: dict[str, dict] = {}
    for row in map(_row, rows):
        if row.get("source_identity") is None:
            continue  # The step's own row, read with no sheet beside it.
        if row.get("root_path") is None:
            sheet = str(row["source_identity"])
        else:
            root = str(row["root_path"])
            sheet = _paths(root).join(root, *str(row["source_identity"]).split("/"))
        entry = sheets.setdefault(os.path.normcase(sheet), {"sheet": sheet})
        if row["own_sha256"] is not None:
            entry.update(album_key=row["album_key"], own_sha256=row["own_sha256"], own_inactive=row["own_inactive"])
    if not sheets:
        return False
    left: list = []
    try:
        plans = plan_sheets(moves, list(sheets.values()), left=left)
    except FileStepFailed as refused:
        moves[0]["sheets_refused"] = str(refused)
        return True
    if left:
        moves[0]["sheets_left"] = left
    for plan in plans:
        plan["album_key"] = sheets[os.path.normcase(str(plan["sheet"]))].get("album_key")
        move = next(move for move in moves if _same(str(move["target"]), str(plan["audio"][0])))
        move.setdefault("sheets", []).append(plan)
    return bool(left or plans)


def refused(moves: Iterable[Mapping[str, object]]) -> str | None:
    """Why the step's sheets cannot move with its files (plan_moved_sheets), or None."""
    return next((str(move["sheets_refused"]) for move in moves if move.get("sheets_refused")), None)


def carry_moved_sheets(config: Mapping[str, object], moves: Iterable[Mapping[str, object]], root_of) -> tuple:
    """The step's planned sheets carried, after its files moved, and both places of each read as a scan reads them
    (``root_of``: a path's (root id, root path)), with the sheets left as they are: for record_moved_sheets in the
    step's transaction. A place that cannot be read is left out, and named; the files' change goes on."""
    from pathlib import Path

    from music_app.services.cue_external_writer import discover_external_cue

    moves = list(moves)
    left = [dict(item) for move in moves for item in move.get("sheets_left") or ()]
    carried = carry_sheets([plan for move in moves for plan in move.get("sheets") or ()], left=left)
    found = []
    for entry in carried:
        for path in dict.fromkeys((entry["sheet"], entry["target"])):
            root = root_of(path)
            if root is None:
                continue
            try:
                found.append(discover_external_cue(config, root_path=Path(root[1]), root_id=root[0],
                                                   source_path=Path(path), media_durations={}, checked=False))
            except Exception as error:  # A sheet never holds up its audio: the next scan reads it.
                _leave(left, path, error)
    plans = {str(plan["sheet"]): plan for move in moves for plan in move.get("sheets") or ()}
    for entry in carried:
        entry["album_key"] = plans[entry["sheet"]].get("album_key")
    return carried, found, left


def record_moved_sheets(config: Mapping[str, object], connection, library_id: int, carried: tuple) -> None:
    """In the step's transaction, which began the file change: both places of each carried sheet indexed, the
    app's own sheet's record following it, and each sheet left as it is logged and in Log History. Reads no file."""
    from music_app.services.cue_external_writer import index_external_cue_in
    from music_app.services.log_history_postgres import append_many

    sheets, found, left = carried
    entries = []
    for item in left:
        message = (f"{item['sheet']} no longer matches its files: they are in different folders now."
                   if item["reason"] == MISMATCH else
                   f"{item['sheet']} was left as it is, so it was not moved with its files: {item['reason']}.")
        _logger.warning("A CUE sheet was left as it is when its files moved: %s.", item["reason"])
        entries.append({"action": "CUE sheet left", "event_type": "file_change", "source": "library",
                        "level": "warning", "message": message})
    if entries:
        append_many(connection, int(library_id), entries)
    for item in found:
        index_external_cue_in(config, connection, item)
    for entry in sheets:
        if entry["own"] and entry.get("album_key"):
            connection.execute(_CARRIED_SHEET_SQL, {
                "library_id": int(library_id), "album_key": entry["album_key"], "sheet": entry["sheet"],
                "target": entry["target"], "audio": entry["audio"][0], "content": entry["content"],
                "sha256": _digest(entry["content"]), "inactive": entry["inactive"]})


def sheet_paths(moves: Iterable[Mapping[str, object]]) -> set[str]:
    """Every path the step's sheets take or leave, for the step's watch suppression."""
    return {str(path) for move in moves for plan in move.get("sheets") or ()
            for path in (plan["sheet"], plan["target"], plan.get("keep"), plan.get("restore"),
                         *(path for pair in plan.get("copies") or () for path in pair)) if path}
