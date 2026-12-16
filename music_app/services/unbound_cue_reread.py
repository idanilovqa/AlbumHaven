"""One-time re-read of image albums whose CUE sheet never bound to the image.

A CUE sheet always wins over its image: the album shows the sheet's tracks, never the image and never both. A sheet
whose FILE line names no file in its folder (the image was renamed after the sheet was written) now plays the
folder's one audio file (``metadata.sheet_image``). A sheet stored before that has an invalid program with a FILE
reference problem, and its image stays one track, often without a duration (a DSD WavPack image that mutagen could
not read, ``wavpack_stream``). This re-reads exactly those sheets and their images, one folder at a time, through
the watcher's targeted reconciliation, which reads the image again and stores the sheet's tracks as a scan would.

Run by an operator with the app stopped (``scripts/reread_unbound_cue_images.py``), never on a request.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from music_app.services.cue_program import decode_cue_text, parse_cue_program
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.library_event_coordinator import TargetedReconciliationRequest
from music_app.services.metadata import sheet_image

_FILE_REFERENCE_PROBLEMS = [
    "CUE FILE reference is absolute.", "CUE FILE reference escapes the library root.",
    "CUE FILE reference uses an unsupported audio format.", "CUE FILE reference is missing.",
]

# Each external sheet's latest stored program, when it could not play its FILE line and the sheet has no active
# program. One pass over the stored programs: the operator's one-time run.
_UNBOUND_SHEETS_SQL = """
    select distinct on (programs.library_id, programs.library_root_id, programs.source_identity)
           programs.library_id, programs.source_identity, programs.source_bytes, programs.problems,
           roots.root_path, nullif(roots.metadata ->> 'root_id', '') as root_id
    from library.cue_programs programs
    join library.library_roots roots on roots.id = programs.library_root_id and roots.is_active
    where programs.source_kind = 'external'
      and not exists (
        select 1 from library.cue_programs active
        where active.library_id = programs.library_id and active.library_root_id = programs.library_root_id
          and active.source_kind = 'external' and active.source_identity = programs.source_identity
          and active.is_active)
    order by programs.library_id, programs.library_root_id, programs.source_identity, programs.id desc
"""

# The image's live album, by the file's unique path.
_IMAGE_ALBUM_SQL = """
    select tracks.album_id, files.metadata ->> 'library_root_id' as root_id
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    where files.private_path = %(path)s and files.scan_cache_stale is false and tracks.library_id = %(library_id)s
"""

# After its re-read: the active CUE tracks the image plays.
_OUTCOME_SQL = """
    select count(*) as cue_tracks
    from library.cue_media_sources media
    join library.cue_track_segments segments on segments.media_source_id = media.id
    join library.cue_programs programs on programs.id = segments.program_id and programs.is_active and programs.is_valid
    where media.private_path = %(path)s
"""


def candidates(connection: Any) -> list[dict[str, object]]:
    """The stored sheets a re-read now binds: a FILE reference problem, and one audio file in the sheet's folder."""
    found = []
    for row in connection.execute(_UNBOUND_SHEETS_SQL).fetchall():
        if not set(row["problems"] or ()) & set(_FILE_REFERENCE_PROBLEMS):
            continue
        sheet = Path(str(row["root_path"])) / Path(str(row["source_identity"]))
        program = parse_cue_program(decode_cue_text(bytes(row["source_bytes"])), source_name=str(row["source_identity"]))
        image = sheet_image(sheet.parent, program.files, set(LIBRARY_AUDIO_EXTENSIONS))
        if image is None:
            continue
        album = connection.execute(_IMAGE_ALBUM_SQL, {"path": str(image), "library_id": row["library_id"]}).fetchone()
        if album is None:
            continue
        found.append({"album_id": album["album_id"], "sheet_path": str(sheet), "image_path": str(image),
                      "root_id": row["root_id"] or album["root_id"] or ""})
    return sorted(found, key=lambda item: (item["album_id"], item["sheet_path"]))


def reread(
    found: Iterable[dict[str, object]],
    *,
    reconcile: Callable[[TargetedReconciliationRequest], object],
    connect: Callable[[], Any],
    report: Callable[[str], None],
) -> dict[str, int]:
    """Re-read each candidate's sheet and image; one keyed reconciliation per folder, its outcome read by key."""
    rows = list(found)
    totals = {"split": 0, "missing": 0, "not_split": 0}
    for index, row in enumerate(rows, start=1):
        sheet, image = Path(str(row["sheet_path"])), Path(str(row["image_path"]))
        if not (sheet.is_file() and image.is_file()):
            outcome = "missing"
        else:
            reconcile(TargetedReconciliationRequest(root_id=str(row["root_id"]), paths=frozenset({sheet, image})))
            with connect() as connection:
                after = connection.execute(_OUTCOME_SQL, {"path": str(image)}).fetchone()
            outcome = "split" if after and after["cue_tracks"] else "not_split"
        totals[outcome] += 1
        report(f"[{index}/{len(rows)}] album {row['album_id']}: {outcome.replace('_', ' ')}")
    return totals
