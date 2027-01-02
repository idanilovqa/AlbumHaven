"""One-time re-read of long single-file albums whose embedded CUE sheet was never read.

Reader version 8 added ``embedded_cue``, filled only when a file is read again: an unchanged file indexed before
it has no such key ("not read yet"). A whole-album image (one file of 20 minutes or more) with an embedded
sheet therefore stays one long track until its folder is rescanned. This re-reads exactly those files, one by
one, through the watcher's own targeted reconciliation, which reads the file and turns an embedded sheet into
CUE tracks as a scan would. A file read once (with or without a sheet) is no longer a candidate, so a rerun
continues where a stopped one ended.

Run by an operator with the app stopped (``scripts/reread_long_single_file_albums.py``), never on a request.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from music_app.services.library_event_coordinator import TargetedReconciliationRequest

LONG_IMAGE_SECONDS = 20 * 60

# Albums of exactly one live track, 20 minutes or more, whose stored entry was never read for an embedded sheet
# and whose file is not already the media of an active CUE program (as the MusicBrainz matcher's guard reads it).
CANDIDATES_SQL = """
    select albums.id as album_id, albums.album_key, files.private_path,
           coalesce(nullif(roots.metadata ->> 'root_id', ''), files.metadata ->> 'library_root_id') as root_id
    from library.local_albums albums
    join library.local_tracks tracks on tracks.library_id = albums.library_id and tracks.album_id = albums.id
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    left join library.library_roots roots on roots.id = files.library_root_id
    where tracks.duration_seconds >= %(seconds)s
      and not (coalesce(files.metadata #> '{scan_cache,file_entry}', '{}'::jsonb) ? 'embedded_cue')
      and not exists (
        select 1 from library.local_tracks others
        join library.local_track_files other_files on other_files.track_id = others.id
         and other_files.scan_cache_stale is false
        where others.library_id = albums.library_id and others.album_id = albums.id and others.id <> tracks.id)
      and not exists (
        select 1 from library.cue_media_sources media
        join library.cue_track_segments segments on segments.media_source_id = media.id
        join library.cue_programs programs
          on programs.id = segments.program_id and programs.is_active and programs.is_valid
        where media.library_id = albums.library_id and media.private_path = files.private_path)
    order by albums.id
"""

# After its re-read: whether the file now holds a read entry and how many active CUE tracks it gives.
_OUTCOME_SQL = """
    select coalesce(files.metadata #> '{scan_cache,file_entry}', '{}'::jsonb) ? 'embedded_cue' as read,
           (select count(*) from library.cue_media_sources media
            join library.cue_track_segments segments on segments.media_source_id = media.id
            join library.cue_programs programs
              on programs.id = segments.program_id and programs.is_active and programs.is_valid
            where media.private_path = files.private_path) as cue_tracks
    from library.local_track_files files where files.private_path = %(path)s
"""


def candidates(connection: Any) -> list[dict[str, object]]:
    return [dict(row) for row in connection.execute(CANDIDATES_SQL, {"seconds": LONG_IMAGE_SECONDS}).fetchall()]


def reread(
    found: Iterable[dict[str, object]],
    *,
    reconcile: Callable[[TargetedReconciliationRequest], object],
    connect: Callable[[], Any],
    report: Callable[[str], None],
) -> dict[str, int]:
    """Re-read each candidate's file; one keyed reconciliation per file, its outcome read back by key."""
    rows = list(found)
    totals = {"split": 0, "no_sheet": 0, "missing": 0, "not_read": 0}
    for index, row in enumerate(rows, start=1):
        path = Path(str(row["private_path"]))
        if not path.is_file():
            outcome = "missing"
        else:
            reconcile(TargetedReconciliationRequest(root_id=str(row["root_id"] or ""), paths=frozenset({path})))
            with connect() as connection:
                after = connection.execute(_OUTCOME_SQL, {"path": str(path)}).fetchone()
            outcome = ("split" if after and after["cue_tracks"] else "no_sheet") if after and after["read"] \
                else "not_read"
        totals[outcome] += 1
        report(f"[{index}/{len(rows)}] album {row['album_id']}: {outcome.replace('_', ' ')}")
    return totals
