"""One-time re-read of image albums whose CUE sheet never bound to the image, or bound twice.

A CUE sheet always wins over its image: the album shows the sheet's tracks, never the image and never both, and
one track set. Two causes left such an image one track:
- the sheet's FILE line names no file in its folder (the image was renamed after the sheet was written). The sheet
  was stored invalid with that problem; it now plays the folder's one audio file (``metadata.sheet_image``).
- the image is a WavPack stream inside a disc image (an ".iso.wv" rip), stored without a duration, so its sheet
  could not end the last track and was never stored. The stream is now read from its first block
  (``playback_own_lossless``).
  An image with no sheet beside it kept no length either (the album shows none, and "Album in one file: split
  suggested" cannot compare it): it is read again alone, which stores the length its first block gives.
Once the ".iso.wv" stream was read, an image carrying a cuesheet in its own tags besides its folder's sheet showed
both sheets' track sets. The external sheet now wins (``metadata.external_sheet_playing``), and storing it retires
the embedded sheet's program.
A pregap under ten seconds before track 1 was stored as its own "Hidden Track One Audio" track; it now plays as the
start of track 1 (``cue_program.HIDDEN_TRACK_MINIMUM_FRAMES``), and a re-read stores the sheet that way, keeping
every track's identity.
This re-reads exactly those sheets and their images, one folder at a time, through the watcher's targeted
reconciliation, which reads the image again and stores the sheet's tracks as a scan would. Each image's own row
stays: it is the file, hidden from the album while an active sheet plays it.

Run by an operator with the app stopped (``scripts/reread_unbound_cue_images.py``), never on a request.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from music_app.services.cue_program import HIDDEN_TRACK_MINIMUM_FRAMES, decode_cue_text, parse_cue_program
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.library_event_coordinator import TargetedReconciliationRequest
from music_app.services.metadata import external_sheet_playing, sheet_image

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

# Albums of one live WavPack file stored without a duration that no active CUE program plays: an image whose sheet
# could not be stored, or a lone image whose length was never read. One pass over the tracks without a duration:
# the operator's one-time run.
_UNTIMED_IMAGES_SQL = """
    select albums.id as album_id, files.private_path,
           coalesce(nullif(roots.metadata ->> 'root_id', ''), files.metadata ->> 'library_root_id') as root_id
    from library.local_tracks tracks
    join library.local_albums albums on albums.library_id = tracks.library_id and albums.id = tracks.album_id
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    left join library.library_roots roots on roots.id = files.library_root_id
    where tracks.duration_seconds is null and lower(files.private_path) like '%%.wv'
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
"""

# The image's live album, by the file's unique path.
_IMAGE_ALBUM_SQL = """
    select tracks.album_id, files.metadata ->> 'library_root_id' as root_id
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    where files.private_path = %(path)s and files.scan_cache_stale is false and tracks.library_id = %(library_id)s
"""

# Images two or more active programs play (an embedded sheet beside its image's external sheet), with the image's
# album. One pass over the active segments: the operator's one-time run.
_DOUBLED_IMAGES_SQL = """
    select media.private_path, min(tracks.album_id) as album_id,
           coalesce(nullif(roots.metadata ->> 'root_id', ''), roots.id::text) as root_id
    from library.cue_media_sources media
    join library.cue_track_segments segments on segments.media_source_id = media.id
    join library.cue_programs programs on programs.id = segments.program_id and programs.is_active
    join library.library_roots roots on roots.id = media.library_root_id and roots.is_active
    join library.local_track_files files on files.private_path = media.private_path and files.scan_cache_stale is false
    join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = media.library_id
    group by media.private_path, roots.id, roots.metadata
    having count(distinct programs.id) > 1 and min(tracks.album_id) is not null
"""

# Images an active program plays with a hidden track 0 shorter than the pregap a track 1 now starts with, with the
# image's album and whether the program is the image's own tagged sheet. One pass over the active programs' first
# segments: the operator's one-time run.
_SHORT_PREGAP_IMAGES_SQL = """
    select distinct media.private_path, tracks.album_id, programs.source_kind,
           coalesce(nullif(roots.metadata ->> 'root_id', ''), roots.id::text) as root_id
    from library.cue_track_segments segments
    join library.cue_programs programs on programs.id = segments.program_id and programs.is_active and programs.is_valid
    join library.local_tracks hidden on hidden.id = segments.track_id and hidden.track_number = 0
    join library.cue_media_sources media on media.id = segments.media_source_id
    join library.library_roots roots on roots.id = media.library_root_id and roots.is_active
    join library.local_track_files files on files.private_path = media.private_path and files.scan_cache_stale is false
    join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = media.library_id
    where segments.start_frame = 0 and segments.end_frame < %(folded)s and tracks.album_id is not null
"""

# After its re-read alone: the length now stored for the image's track.
_TIMED_SQL = """
    select tracks.duration_seconds
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    where files.private_path = %(path)s and files.scan_cache_stale is false
"""

# After its re-read: the active CUE tracks the image plays, from how many programs (one track set is one), and its
# hidden tracks now played as the start of track 1.
_OUTCOME_SQL = """
    select count(*) as cue_tracks, count(distinct programs.id) as programs,
           count(*) filter (where tracks.track_number = 0 and segments.start_frame = 0
                            and segments.end_frame < %(folded)s) as short_pregaps
    from library.cue_media_sources media
    join library.cue_track_segments segments on segments.media_source_id = media.id
    join library.cue_programs programs on programs.id = segments.program_id and programs.is_active and programs.is_valid
    join library.local_tracks tracks on tracks.id = segments.track_id
    where media.private_path = %(path)s
"""


def _program(sheet: Path, source: bytes):
    return parse_cue_program(decode_cue_text(source), source_name=sheet.name)


def candidates(connection: Any) -> list[dict[str, object]]:
    """The images a re-read now splits into their sheets' tracks, each with its album: a stored sheet whose FILE
    line names no file and that now binds its folder's one image with an album, a WavPack image without a
    duration (with the sheet that plays it, else alone: ``sheet_path`` None), an image two active programs play,
    re-read with the external sheet that wins, and an image whose sheet's short pregap is still its own hidden
    track (its tagged sheet: the image alone)."""
    found: dict[str, dict[str, object]] = {}
    for row in connection.execute(_UNBOUND_SHEETS_SQL).fetchall():
        if not set(row["problems"] or ()) & set(_FILE_REFERENCE_PROBLEMS):
            continue
        sheet = Path(str(row["root_path"])) / Path(str(row["source_identity"]))
        image = sheet_image(sheet.parent, _program(sheet, bytes(row["source_bytes"])).files,
                            set(LIBRARY_AUDIO_EXTENSIONS))
        album = image and connection.execute(
            _IMAGE_ALBUM_SQL, {"path": str(image), "library_id": row["library_id"]}).fetchone()
        # An image whose track has no album (untagged, a non-album exception, withheld) is skipped: a CUE track
        # belongs to its image's album, so a re-read would store the sheet again with CUE_AUDIO_WITHOUT_ALBUM.
        # The pass that gives the image an album stores the sheet's tracks.
        if album and album["album_id"] is not None:
            found[str(image)] = {"album_id": album["album_id"], "sheet_path": str(sheet), "image_path": str(image),
                                 "root_id": row["root_id"] or album["root_id"] or ""}
    for row in connection.execute(_UNTIMED_IMAGES_SQL).fetchall():
        image = Path(str(row["private_path"]))
        if str(image) not in found:
            playing = external_sheet_playing(image)
            found[str(image)] = {"album_id": row["album_id"], "sheet_path": str(playing[0]) if playing else None,
                                 "image_path": str(image), "root_id": row["root_id"] or ""}
    for row in connection.execute(_DOUBLED_IMAGES_SQL).fetchall():
        image = Path(str(row["private_path"]))
        if str(image) not in found and (playing := external_sheet_playing(image)) is not None:
            found[str(image)] = {"album_id": row["album_id"], "sheet_path": str(playing[0]),
                                 "image_path": str(image), "root_id": row["root_id"] or ""}
    for row in connection.execute(_SHORT_PREGAP_IMAGES_SQL, {"folded": HIDDEN_TRACK_MINIMUM_FRAMES}).fetchall():
        image = Path(str(row["private_path"]))
        playing = external_sheet_playing(image) if row["source_kind"] == "external" else (image,)
        if str(image) not in found and playing is not None:
            found[str(image)] = {"album_id": row["album_id"], "sheet_path": str(playing[0]),
                                 "image_path": str(image), "root_id": row["root_id"] or ""}
    return sorted(found.values(), key=lambda item: (item["album_id"], item["sheet_path"] or item["image_path"]))


def reread(
    found: Iterable[dict[str, object]],
    *,
    reconcile: Callable[[TargetedReconciliationRequest], object],
    connect: Callable[[], Any],
    report: Callable[[str], None],
) -> dict[str, int]:
    """Re-read each candidate's sheet and image, or a lone image alone; one keyed reconciliation per folder, its
    outcome read by key."""
    rows = list(found)
    totals = {"split": 0, "timed": 0, "missing": 0, "not_split": 0, "not_timed": 0}
    for index, row in enumerate(rows, start=1):
        image = Path(str(row["image_path"]))
        sheet = Path(str(row["sheet_path"])) if row["sheet_path"] else None
        if not (image.is_file() and (sheet is None or sheet.is_file())):
            outcome = "missing"
        elif sheet is None:
            reconcile(TargetedReconciliationRequest(root_id=str(row["root_id"]), paths=frozenset({image})))
            with connect() as connection:
                after = connection.execute(_TIMED_SQL, {"path": str(image)}).fetchone()
            outcome = "timed" if after and after["duration_seconds"] is not None else "not_timed"
        else:
            reconcile(TargetedReconciliationRequest(root_id=str(row["root_id"]), paths=frozenset({sheet, image})))
            with connect() as connection:
                after = connection.execute(
                    _OUTCOME_SQL, {"path": str(image), "folded": HIDDEN_TRACK_MINIMUM_FRAMES}).fetchone()
            outcome = ("split" if after and after["cue_tracks"] and after["programs"] == 1 and not after["short_pregaps"]
                       else "not_split")
        totals[outcome] += 1
        report(f"[{index}/{len(rows)}] album {row['album_id']}: {outcome.replace('_', ' ')}")
    return totals
