"""An album in one file, on disk: its CUE sheet written or removed again, and its split.

Each is a recorded file step (0433's table, kinds 'cue' and 'split'), so a crash is finished or put back by
``recover`` and a failure keeps its readable reason for the Edits Queue row. The CUE sheet the app writes is recorded
with its exact bytes (0459); Undo removes it only while it still holds them.

A split cuts the file into the release's tracks under hidden temporary names in its folder, through the app's ffmpeg (an
MP3's frames copied without re-encoding; a rare lossless file, PCM or DSD, converted to FLAC or MP3: the format its
approval kept), decodes
each part to check its length, writes its tags through the Edit Tags tag writer, gives the parts
their names, and only then moves the original to the Recycle Bin (replaced_files_postgres). Any failure before
that removes the parts and leaves the original as it was. The keyed library reconcile publishes the new files.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path, PurePath
from uuid import uuid4

from music_app.services.cue_external_writer import (
    CueExternalWriteConflict, create_external_cue, discover_external_cue, inactive_copy, index_external_cue_in,
    read_external_cue, remove_external_cue, replace_external_cue)
from music_app.services import musicbrainz_history as history
from music_app.services.audio_conversion import (
    SOURCE_CHANGED, ConversionPlan, ConversionRefused, Part, SourceFile, convert_album, flush, temp_path, write_tags)
from music_app.services import library_file_changes, replaced_files_postgres
from music_app.services.library_file_changes import FileChange, FileChangeConflict, apply_file_change, begin_file_change
from music_app.services.log_history_postgres import APPEND_CTE, append_many, append_params
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.library_reachability import MISSING_DELETED, missing_reason_for_path
from music_app.services.musicbrainz_file_steps import FileStepFailed, finish_step, plan_removal, record_step
from music_app.services.musicbrainz_file_conversion_steps import FileConversion
from music_app.services.musicbrainz_history_undo import UNDONE_MARK_CTE
from music_app.services.one_file_levels_postgres import file_identity, unchanged_since
from music_app.services.recycle_bin import IN_USE, KEPT
from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
from music_app.services.musicbrainz_one_file import (
    CUE_FIELD, CUE_REPLACE_FIELD, CUE_STEP, HIDDEN_TRACK, NOT_MEASURED, SPLIT_STEP, SongStarts, cue_path_for, digest,
    file_name, part_format, part_names, path_ends_with_sql, render_release_cue, shown_file_name_sql, song_starts,
    split_format)

_logger = logging.getLogger(__name__)
CUE_FAILED = "The CUE sheet could not be written."
_FRAMES = 75
_LENGTH_TOLERANCE_SECONDS = 1.0
_SPLIT_PREFIX = ".album-haven-split-"
_CUT_TIMEOUT_SECONDS = 600

_RECORD_CUE_SQL = """
    insert into library.musicbrainz_written_cue_sheets
      (library_id, album_key, part, cue_path, audio_path, content, content_sha256, previous_content, inactive_path,
       tracks, root_id, root_path, written_at)
    values (%(library_id)s, %(album_key)s, %(part)s, %(cue_path)s, %(audio_path)s, %(content)s, %(sha256)s,
            %(previous)s, %(inactive_path)s, %(tracks)s::jsonb, %(root_id)s, %(root_path)s,
            now())
    returning id
"""
# The primary key's album answers both; an album's sheets are one per file.
_WRITTEN_CUE_SQL = """
    select cue_path, audio_path, content, tracks from library.musicbrainz_written_cue_sheets
    where library_id = %(library_id)s and album_key = %(album_key)s and cue_path = %(cue_path)s
"""
# Undo names the album by its key in the active library, and the sheet by its row: the name of the file it plays
# (its row's change), else (an older page) its part. Of two sheets for files of one name, the row's part's first.
# The name its rows show is the one the page sent; only a request without it works the name out from the album's
# other files (two more rows read). With the sheet comes the library root it was written under (0496), so the
# Undo reads no root row; ``_held_root`` says whether that root may still be used.
_ACTIVE_WRITTEN_CUE_SQL = _active_library_cte() + f"""
    select written.id, written.library_id, written.album_key, written.part, written.cue_path, written.audio_path,
           written.content, albums.id as album_id,
           (case when %(file)s::text is not null then %(file)s::text
                 else {shown_file_name_sql("written.audio_path", "albums.id")} end) as shown,
           written.root_id, written.root_path,
           written.previous_content as previous, written.inactive_path, written.tracks, albums.title as album_title,
           (select artists.name from library.local_artists artists where artists.id = albums.artist_id) as artist_name
    from library.musicbrainz_written_cue_sheets written
    left join library.local_albums albums
      on albums.library_id = written.library_id and albums.album_key = written.album_key
    where written.library_id = (select library_id from active_library) and written.album_key = %(album_key)s
      and (case when %(file)s::text is null then written.part = %(part)s
                else {path_ends_with_sql("written.audio_path", "%(file)s::text")} end)
    order by (written.part = %(part)s) desc, written.id desc
    limit 1
"""
# The album's file's songs as its published sheet holds them: each segment's track and start, by the file's path.
_SEGMENT_TRACKS_SQL = """
    select segments.track_id, segments.start_frame
    from library.cue_media_sources media
    join library.cue_track_segments segments on segments.media_source_id = media.id
    where media.library_id = %(library_id)s and media.private_path = %(path)s
    order by segments.start_frame, segments.track_id
"""
# A handed-off split's parts still waiting for their apply (library.track_file_handoffs, by its step).
# Where a handed-off split stands, by its step's key: its parts still wait for their apply ('new' rows), or the
# apply published them and handed off its original's path ('original' row). Neither: it was released unpublished.
_HANDOFF_STATE_SQL = """
    select exists (select 1 from library.track_file_handoffs
                   where library_id = %(library_id)s and step_id = %(step_id)s and kind = 'new') as waiting,
           exists (select 1 from library.track_file_handoffs
                   where library_id = %(library_id)s and step_id = %(step_id)s and kind = 'original') as published
"""
_FORGET_CUE_SQL = """
    delete from library.musicbrainz_written_cue_sheets
    where library_id = %(library_id)s and album_key = %(album_key)s and cue_path = %(cue_path)s
"""
# Undone: the row stays in "Applied automatically" as undone, and is never written again. Its Log History entry,
# the write's undone mark and the forgotten sheet record are written by the same statement, so there is no undo
# without its entry.
_UNDONE_CUE_SQL = f"""
    with {APPEND_CTE}, {UNDONE_MARK_CTE}, forgotten as (
      delete from library.musicbrainz_written_cue_sheets
      where library_id = %(library_id)s and album_key = %(album_key)s and cue_path = %(cue_path)s
    ), listed_again as (
      -- Cleared from the Edits Queue once written: undone, it is listed again.
      update library.local_album_musicbrainz_correction_clears
      set cleared_at = '-infinity', cleared_by_account_id = null
      where library_id = %(library_id)s and album_key = %(album_key)s and field = %(field)s and disc_number = 0
        and track_number = %(part)s and current_value = %(current)s and proposed_value = %(proposed)s
    )
    insert into library.local_album_musicbrainz_correction_decisions
      (library_id, album_key, field, track_number, current_value, proposed_value, decision, decided_by_account_id,
       decided_at)
    values (%(library_id)s, %(album_key)s, %(field)s, %(part)s, %(current)s, %(proposed)s, 'undone', %(actor)s,
            now())
    on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
    do update set decision = 'undone', decided_by_account_id = excluded.decided_by_account_id,
                  decided_at = excluded.decided_at
"""


def _mapping(row: object) -> Mapping[str, object]:
    return row if isinstance(row, Mapping) else {str(key): row[key] for key in row.keys()}


def _cut(ffmpeg: str, source: str, target: str, arguments: list[str]) -> None:
    """One part of ``source`` into ``target`` (its window and encoding in ``arguments``); never over a file."""
    from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags
    from music_app.services.playback_own_lossless import ffmpeg_input

    command = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-n", "-i", ffmpeg_input(Path(source)),
               "-map", "0:a:0", *arguments, "-map_metadata", "-1", target]
    subprocess.run(command, check=True, capture_output=True, timeout=_CUT_TIMEOUT_SECONDS,
                   creationflags=hidden_subprocess_creation_flags())


def cut_mp3(ffmpeg: str, source: str, target: str, start: float, end: float | None) -> None:
    """One part of an MP3 from ``start`` to ``end`` (s; None: the file's end): its frames copied as they are, cut at
    the nearest frame, never encoded again. A converted file's parts come from ``audio_conversion.convert_album``."""
    _cut(ffmpeg, source, target, ["-ss", f"{start:.3f}", *(["-to", f"{end:.3f}"] if end is not None else []),
                                  "-c", "copy", "-f", "mp3"])
    _copy_pictures(source, target)


def _copy_pictures(source: str, target: str) -> None:
    """The MP3's embedded pictures (its cover) on its cut part too: FFmpeg keeps them only on a part from its start."""
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        pictures = ID3(source).getall("APIC")
    except ID3NoHeaderError:
        return
    if not pictures:
        return
    try:
        tags = ID3(target)
    except ID3NoHeaderError:
        tags = ID3()
    tags.delall("APIC")
    for picture in pictures:
        tags.add(picture)
    tags.save(target)


class ApprovalOutdated(str):
    """A step's reason when its file is not the one its approval saw: the writer clears that approval, so the row
    waits for approval again and the next Write to files leaves it alone."""


class SheetWaits(str):
    """A CUE sheet write's answer when nothing was tried: the file is not the one its levels were read for, so the
    sheet waits for them to be read again. No step is recorded and no failure; the writer leaves the row as it is."""


class _OutdatedDuringStep(FileStepFailed):
    pass


def changed_since_approval(source: str) -> ApprovalOutdated:
    """Why nothing was written for a file that is not the one its approval saw."""
    return ApprovalOutdated(f"{file_name(source)} changed after it was approved, so nothing was written. "
                            "Approve it again.")


def not_measured_yet(source: str) -> str:
    return f"{file_name(source)} has not been measured yet, so its CUE sheet waits."


def changed_while_placed(source: str) -> str:
    return f"{file_name(source)} changed while its songs were being placed, so its CUE sheet was not written."


def sheet_starts(audio: str, tracks: list[Mapping[str, object]], duration_seconds: float) -> list[int] | None:
    """The INDEX 01 starts (CUE frames) of the sheet beside ``audio`` under its name, when it is a sheet of that file
    alone that reads without a problem; None otherwise (none there, broken, or another file's). A sheet of the
    original rip, naming one audio file of the same name with another extension ("Album.wav" beside "Album.flac"),
    counts too while it plays the release's ``tracks``: as many, every start inside the file (``duration_seconds``)
    and each song's length agreeing with its release track's as the matcher compares them."""
    from music_app.services.cue_program import decode_cue_text, index_one_frame, parse_cue_program
    from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
    from music_app.services.musicbrainz_track_order import lengths_agree

    try:
        source = read_external_cue(Path(cue_path_for(audio)))
    except OSError:
        return None
    if source is None:
        return None
    program = parse_cue_program(decode_cue_text(source), source_name=file_name(cue_path_for(audio)))
    if program.problems or len(program.files) != 1:
        return None
    starts = [index_one_frame(track) for track in program.tracks]
    if None in starts:
        return None
    named, own = PurePath(program.files[0].replace("\\", "/")).name, PurePath(file_name(audio))
    if named.casefold() == own.name.casefold():
        return starts  # type: ignore[return-value]
    if PurePath(named).stem.casefold() != own.stem.casefold() \
            or PurePath(named).suffix.casefold() not in LIBRARY_AUDIO_EXTENSIONS:
        return None
    end = int(float(duration_seconds or 0) * 75)
    if len(starts) != len(tracks) or not starts or any(start >= end for start in starts):  # type: ignore[operator]
        return None
    lengths = [(after - start) / 75 for start, after in zip(starts, [*starts[1:], end])]  # type: ignore[operator]
    agree = all(int(track.get("length_ms") or 0) > 0
                and lengths_agree(length, int(track["length_ms"]) / 1000) for length, track in zip(lengths, tracks))
    return starts if agree else None  # type: ignore[return-value]


# The original's tags that hold for the whole album and go to every part, by mutagen's easy name, with the other
# names a file may store them under. Any other tag goes along under its own name too, unless it belongs to one track
# or is wrong after the split (``_NOT_CARRIED``), or the release sets it (``part_tags``).
_ALBUM_TAG_NAMES = {"genre": ("genre",), "organization": ("organization", "label", "publisher"),
                    "catalognumber": ("catalognumber", "catalog", "catalog #"), "barcode": ("barcode", "upc", "ean"),
                    "comment": ("comment", "description"), "composer": ("composer",), "copyright": ("copyright",),
                    "albumartistsort": ("albumartistsort", "album artist sort"), "compilation": ("compilation",),
                    "media": ("media",)}
_NOT_CARRIED = frozenset({
    "title", "track", "tracknumber", "totaltracks", "tracktotal", "disc", "discnumber", "totaldiscs", "disctotal",
    "isrc", "lyrics", "unsyncedlyrics", "cuesheet", "encoder", "encodedby", "encoded by", "encodersettings",
    "length", "titlesort", "artistsort", "album", "artist", "albumartist", "album artist", "date", "year",
    "originaldate", "originalyear", "cover art (front)", "cover art (back)"})
# iTunes keeps player data (iTunNORM, iTunSMPB, ...) under such names; it is wrong for a part.
_NOT_CARRIED_PREFIXES = ("replaygain_", "musicbrainz_", "musicbrainz ", "itun")


# A file converted whole keeps every text tag: only what describes the old file itself stays behind. Its APEv2
# names for a song's own tags go under the names the new file's tags take.
_NOT_CARRIED_WHOLE = frozenset({"cuesheet", "encoder", "encodedby", "encoded by", "encodersettings", "length",
                                "cover art (front)", "cover art (back)"})
_SONG_TAG_NAMES = {"tracknumber": ("track",), "discnumber": ("disc",), "date": ("year",),
                   "albumartist": ("album artist",)}


def album_tags(source: str, *, whole_file: bool = False) -> dict[str, list[str]]:
    """The original file's tags that hold for the whole album, every value, read once: the named album tags under
    their easy names and any other text tag under its own name (lower case); none when unreadable. ``whole_file``:
    every text tag, the song's own too, for a file converted as it is."""
    try:
        from mutagen import File as MutagenFile
        from music_app.services.metadata import name_m4a_edition

        from music_app.services.dsf_tag_file import DSF, EasyDsf

        name_m4a_edition()
        audio = MutagenFile(source, easy=True)
        if isinstance(audio, DSF):
            audio = EasyDsf(audio)  # Its ID3 chunk under the easy names, as an MP3's.
    except Exception:
        return {}
    tags = getattr(audio, "tags", None)
    if tags is None:
        return {}
    named = {**_ALBUM_TAG_NAMES, **_SONG_TAG_NAMES} if whole_file else _ALBUM_TAG_NAMES
    aliases = {alias: name for name, names in named.items() for alias in names}
    left, left_prefixes = (_NOT_CARRIED_WHOLE, ()) if whole_file else (_NOT_CARRIED, _NOT_CARRIED_PREFIXES)
    found: dict[str, list[str]] = {}
    for stored in list(tags.keys()):
        key = str(stored).casefold()
        if key in left or key.startswith(left_prefixes):
            continue
        value = tags[stored]
        if getattr(value, "kind", 0) != 0:
            continue  # An APEv2 binary or external item (a picture): the cover goes by ``embedded_cover``.
        # A list (ID3, Vorbis), or an APEv2 text value, which iterates over its values.
        values = [str(item) for item in ([value] if isinstance(value, str) else value or [])]
        if values := [item for item in values if item.strip()]:
            found.setdefault(aliases.get(key, key), []).extend(values)
    if source.casefold().endswith(".mp3"):
        found.update({key: values for key, values in _id3_extra_tags(source).items() if key not in found})
    return found


def _id3_extra_tags(source: str) -> dict[str, list[str]]:
    """An MP3's comments and custom TXXX tags, which mutagen's easy names leave out. A comment with a description goes
    under its description (iTunes' player data, iTunNORM and the like, not at all)."""
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        frames = ID3(source)
    except (ID3NoHeaderError, OSError):
        return {}
    found: dict[str, list[str]] = {}
    for frame in (*frames.getall("COMM"), *frames.getall("TXXX")):
        key = str(frame.desc).casefold() or ("comment" if frame.FrameID == "COMM" else "")
        if key and key not in _NOT_CARRIED and not key.startswith(_NOT_CARRIED_PREFIXES):
            found.setdefault(key, []).extend(str(text) for text in frame.text if str(text).strip())
    return {key: values for key, values in found.items() if values}


def part_tags(plan: Mapping[str, object], track: Mapping[str, object], discs: set[int],
              carried: Mapping[str, list[str]]) -> dict[str, str | list[str]]:
    """One part's tags by mutagen's easy names: its song, the release, and the original's album-wide tags. Total discs
    go in ``discnumber`` as "1/2" (EasyID3 has no disc total)."""
    tags: dict[str, str | list[str]] = {
        "title": str(track["title"]), "artist": str(track.get("artist") or plan.get("album_artist") or ""),
        "album": str(plan.get("album_title") or ""), "albumartist": str(plan.get("album_artist") or ""),
        "tracknumber": str(track["track_number"]), "date": str(plan.get("year") or ""),
        "musicbrainz_albumid": str(plan.get("release_mbid") or ""),
        "musicbrainz_releasegroupid": str(plan.get("release_group_mbid") or ""), **carried}
    if len(discs) > 1:
        tags["discnumber"] = f"{int(track['disc_number'])}/{max(discs)}"
    return {key: value for key, value in tags.items() if value}


def embedded_cover(source: str) -> bytes | None:
    """The picture embedded in the original (the APEv2 front cover of a WavPack, Monkey's Audio or TTA file, a DSD
    Stream File's ID3 picture), for every converted part. An MP3's cut parts keep its pictures (``cut_mp3``)."""
    from music_app.services.apev2_tag_file import apev2_front_cover
    from music_app.services.dsf_tag_file import dsf_front_cover

    try:
        if source.casefold().endswith(".dsf"):
            return dsf_front_cover(Path(source))
        return apev2_front_cover(Path(source))
    except OSError:
        return None


def approved_identity(plan: Mapping[str, object]) -> dict[str, int] | None:
    """The file as its approval saw it (0467), in ``one_file_levels_postgres.file_identity``'s keys; None for an
    approval made before plans were kept."""
    approved = plan.get("approved") or {}
    if approved.get("file_size_bytes") is None or approved.get("file_mtime_ns") is None:
        return None
    return {"file_size_bytes": int(approved["file_size_bytes"]), "modified_at_ns": int(approved["file_mtime_ns"])}


def decoded_length(path: str) -> float:
    """The seconds of audio ffmpeg decodes from ``path``; 0 when it is not available or reports any decode error."""
    from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags

    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        return 0.0
    report = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-stats", "-i", path, "-f", "null", "-"],
                            check=False, capture_output=True, timeout=_CUT_TIMEOUT_SECONDS,
                            creationflags=hidden_subprocess_creation_flags())
    text = report.stderr.decode(errors="replace")
    errors = [line for line in text.replace("\r", "\n").splitlines()
              if line.strip() and "time=" not in line and not line.startswith(("size=", "frame="))]
    if report.returncode != 0 or errors or "time=" not in text:
        return 0.0
    hours, minutes, seconds = text.rsplit("time=", 1)[1].split()[0].split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


class OneFileSteps(FileConversion):
    """The writer's CUE sheet, split and file conversion steps for one album; run only by its own task (and Undo's
    route)."""

    def __init__(self, config: Mapping[str, object], *, connect=None, reconcile_cue=None, publish_cue=None,
                 begin_change=None, publish_change=None,
                 queue_reconcile: Callable[[str], object] | None = None, ffmpeg: Callable[[], str | None] | None = None,
                 cut=cut_mp3, convert=None, length=decoded_length, tag=write_tags,
                 old_files=replaced_files_postgres, stored_levels: Callable[[Path], object | None] | None = None,
                 file_changes=None, recount: Callable[[str], None] | None = None,
                 read_entry: Callable[[Path, tuple[str, str]], Mapping[str, object]] | None = None,
                 queue_drain: Callable[[], object] | None = None) -> None:
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.postgres_connections import leased_connection

        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        # A sheet read from disk (reconcile_cue), then, in the transaction that records the step, the file change
        # begun (begin_change: both publication locks and the inventory revision, library_file_changes), the sheet
        # indexed (publish_cue: whether a library row changed) and its album published (publish_change): one commit,
        # which reads no file.
        self._begin_change = begin_change or begin_file_change
        self._reconcile_cue = reconcile_cue or (lambda **kwargs: discover_external_cue(config, **kwargs))
        self._publish_cue = publish_cue or (lambda connection, found: index_external_cue_in(config, connection, found))
        self._publish_change = publish_change or (
            lambda connection, library_id, album_key, action, album_id=None: apply_album_file_change(
                config, connection, library_id=library_id, album_key=album_key, action=action, album_id=album_id))
        self._queue_reconcile = queue_reconcile
        # After a commit that changed an album: published before the Gallery took in a scan, it stays journaled, and
        # this brings it there.
        self._queue_drain = queue_drain or (lambda: queue_journaled_relation_drain(config))
        self._ffmpeg = ffmpeg
        self._cut, self._length, self._tag = cut, length, tag
        self._convert = convert or convert_album
        # The published original's way to the Recycle Bin, and what became of it.
        self._old_files = old_files
        # The Edits Queue's counts of an album whose finished change is now listed there.
        self._recount = recount or self._recount_album
        self._stored_levels = stored_levels
        # A split's parts handed off, proven and published as one file change (library_file_changes), each part's
        # scan entry read as the keyed reconcile reads it (read_entry: a path and its (root id, root path)).
        self._file_changes = file_changes or library_file_changes
        self._read_entry = read_entry or self._library_entry
        self._exception_overrides: dict[str, str] | None = None

    def outdated(self, plan: Mapping[str, object], kind: str) -> str | None:
        """Why an approval no longer holds, or None: the file its plan was made for (0467: size and modification time)
        is different now, so nothing is written and the row waits for approval again. Recorded as a failed step of
        ``kind`` (CUE_STEP or SPLIT_STEP), so its row shows why."""
        identity = approved_identity(plan)
        source = str(plan["path"])
        if identity is None or unchanged_since(Path(source), identity):
            return None
        reason = changed_since_approval(source)
        return ApprovalOutdated(self._failed(self._record(int(plan["library_id"]), str(plan["album_key"]), kind,
                                         [{"source": source, "parts": []} if kind == SPLIT_STEP
                                          else {"source": source, "target": cue_path_for(source), "sha256": None}]),
                            reason))

    # -- The CUE sheet ------------------------------------------------------------------------------------------

    def write_cue(self, plan: Mapping[str, object], *, replace: bool = False,
                  log: Callable[[int], Mapping[str, object]] | None = None) -> str | None:
        """Write the album's CUE sheet beside its file and index it; the readable reason it was not, or None. A
        replacement (``replace``) sets a sheet already there aside, as it is, as an inactive copy under the first free
        name (``inactive_copy``), recorded with the step and the write, and keeps its bytes for Undo. ``log`` gives
        the write's Log History entry by its record's id: it commits with the sheet, so an app stopped right after
        never leaves a written sheet without its entry.

        Written and indexed under the album's reservation, as a split is: a tag save of the album holds the same one,
        so the sheet waits for a save in flight and no save starts beside it."""
        from music_app.services import save_tasks

        audio = Path(str(plan["path"]))
        try:
            asked_for: Mapping[str, object] | None = file_identity(audio)
        except OSError:
            asked_for = None
        reservation = save_tasks.acquire_structural_tag_edit_reservation(
            save_tasks.structural_tag_edit_resource_keys(str(plan["album_key"]), {str(plan["path"])}))
        if reservation is None:
            return CUE_FAILED
        try:
            # A save the sheet waited for wrote the file: its levels are read again first, as for any file not
            # measured yet, and the sheet is asked for again then.
            if asked_for is not None and not unchanged_since(audio, asked_for):
                return SheetWaits(not_measured_yet(str(audio)))
            return self._write_cue_reserved(plan, replace=replace, log=log)
        finally:
            reservation.release()

    def _write_cue_reserved(self, plan: Mapping[str, object], *, replace: bool,
                            log: Callable[[int], Mapping[str, object]] | None) -> str | None:
        library_id, album_key, audio = int(plan["library_id"]), str(plan["album_key"]), str(plan["path"])
        tracks = list(plan["tracks"])
        cue_path = cue_path_for(audio)
        # The file as its levels were read for: nothing is written once it is another.
        try:
            identity: Mapping[str, object] | None = file_identity(Path(audio))
        except OSError:
            identity = None
        found = self.song_starts(plan, tracks)
        try:
            payload = render_release_cue(audio_name=file_name(audio), album_title=str(plan.get("album_title") or ""),
                                         album_artist=str(plan.get("album_artist") or ""), tracks=tracks,
                                         starts=found.starts) if found.starts else None
        except ValueError:
            payload = None
        inactive = inactive_copy(cue_path) if replace and os.path.lexists(cue_path) else None
        step = self._record(library_id, album_key, CUE_STEP, [{"source": audio, "target": cue_path,
                                                               "sha256": digest(payload) if payload else None,
                                                               **({"inactive": inactive} if inactive else {})}])
        if payload is None:
            return self._failed(step, not_measured_yet(audio) if found.refusal == NOT_MEASURED else CUE_FAILED)
        if identity is None or not unchanged_since(Path(audio), identity):
            return self._failed(step, changed_while_placed(audio))
        from music_app.services.library_watch_suppression import suppress_library_watch_events

        previous = None
        if inactive is not None:
            try:
                previous = read_external_cue(Path(cue_path))
            except OSError:
                return self._failed(step, CUE_FAILED)
        with suppress_library_watch_events({cue_path, *([inactive] if inactive else [])}):
            try:
                if previous is not None:
                    _set_aside(cue_path, inactive)
                create_external_cue(Path(cue_path), payload)
            except (CueExternalWriteConflict, OSError) as error:
                reason = str(error) if isinstance(error, CueExternalWriteConflict) else CUE_FAILED
                if previous is not None and not _old_sheet_active(cue_path, inactive):
                    return reason  # The old sheet is still set aside: the step stays open, and recovery puts it back.
                return self._failed(step, reason)
            record = {"library_id": library_id, "album_key": album_key, "part": int(plan.get("part") or 0),
                      "cue_path": cue_path, "audio_path": audio,
                      "content": payload, "sha256": digest(payload), "previous": previous,
                      "inactive_path": inactive if previous is not None else None,
                      "root_id": str(plan["root_id"]), "root_path": str(plan["root_path"]),
                      "tracks": json.dumps([{**track, "start": start, "best_guess": guess}
                                            for track, start, guess in zip(tracks, found.starts, found.best_guess)])}
            try:
                read = self._reconcile_cue(root_path=Path(str(plan["root_path"])), root_id=str(plan["root_id"]),
                                           source_path=Path(cue_path),
                                           media_durations={audio: float(plan.get("duration_seconds") or 0)})
                # Indexed, recorded, the step done, the album published and its entry: one transaction, or none of it.
                with self._connect(self._database_url) as connection:
                    self._begin_change(connection, library_id)
                    if read is not None:
                        self._publish_cue(connection, read)
                    written = connection.execute(_RECORD_CUE_SQL, record).fetchone()
                    finish_step(connection, step, "done")
                    self._publish_change(connection, library_id, album_key,
                                         "CUE sheet replaced" if previous is not None else "CUE sheet written",
                                         plan.get("album_id"))
                    if log is not None:
                        append_many(connection, library_id, [log(int(_mapping(written)["id"]))])
            except Exception:
                # Not indexed as the album's tracks: the sheet goes again (the old one back), as if never written. A
                # crash before this leaves the step open: recovery does the same.
                with contextlib.suppress(CueExternalWriteConflict, OSError):
                    remove_external_cue(Path(cue_path), expected_source=payload)
                if previous is not None and not _old_sheet_active(cue_path, inactive):
                    return CUE_FAILED  # As above: left open for recovery.
                return self._failed(step, CUE_FAILED)
        self._queue_drain()
        return None

    def undo_cue(self, *, album_key: str, actor_account_id: int | None, part: int = 0,
                 file: str | None = None) -> str | None:
        """Remove the CUE sheet the app wrote for the album (its key, in the active library; the sheet of ``file``,
        the name of the file its row shows, else of ``part``), or put back the sheet it replaced, byte for byte, only
        while it is as written, and index it again; the readable reason it stayed, or None. The row undone is the
        row's own (``part``, its track number now)."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_ACTIVE_WRITTEN_CUE_SQL, {"album_key": album_key, "part": int(part),
                                                               "file": file}).fetchone()
        if row is None:
            return None
        written = _mapping(row)
        return self.undo_cue_write({**written, "album_key": album_key, "part": int(part),
                                    "expected": bytes(written["content"])},
                                   actor_account_id=actor_account_id,
                                   undo_ref=f"cue_sheet:{written['id']}" if written.get("id") is not None else None)

    def undo_cue_write(self, written: Mapping[str, object], *, actor_account_id: int | None,
                       undo_ref: str | None) -> str | None:
        """Remove a written sheet (or put back the one it replaced) while it holds ``expected``: the bytes it was
        written with, or those it holds now once the user agreed to lose later edits. With no ``expected`` the sheet
        is already as it was before the write (an undo whose record failed after the file step): only the record is
        written. Records the row undone, the write's undone mark (``undo_ref``) and its Log History entry in one
        statement."""
        library_id, album_key = int(written["library_id"]), str(written["album_key"])
        cue_path, audio = str(written["cue_path"]), str(written["audio_path"])
        previous = bytes(written["previous"]) if written.get("previous") is not None else None
        tracks = written["tracks"] if isinstance(written["tracks"], list) else json.loads(str(written["tracks"]))
        # Its Log History entry, ready before any file changes: it commits with the row undone.
        logged = append_params(history.entry(
            "cue_sheet_write_undo" if previous is None else "cue_sheet_replace_undo", album=written, files=[cue_path],
            message=f"{file_name(audio)} → one file" if previous is None else f"{file_name(cue_path)} put back"),
            scope=history.scope(library_id=library_id, account_id=actor_account_id))
        from music_app.services.library_watch_suppression import suppress_library_watch_events

        inactive = str(written.get("inactive_path") or "")
        # The root the sheet was written under while the server still holds it, else found among the configured
        # roots. A sheet under no root the server holds is left alone: nothing is removed or indexed there.
        root = self._held_root(written, cue_path) or self._root_of(cue_path)
        if root is None and written.get("expected") is not None:
            return "The CUE sheet could not be removed." if previous is None else "The CUE sheet could not be put back."
        with suppress_library_watch_events({cue_path, *([inactive] if inactive else [])}
                                           if written.get("expected") is not None else set()):
            try:
                if written.get("expected") is None:
                    pass
                elif previous is None:
                    remove_external_cue(Path(cue_path), expected_source=bytes(written["expected"]))
                else:
                    # The old sheet takes the replacement's place in one step, byte for byte: its inactive copy while
                    # it holds those bytes, else the bytes kept for Undo (a copy edited by hand stays as it is). A
                    # failed swap leaves the replacement, so Undo can be tried again.
                    _put_old_sheet_back(cue_path, inactive if inactive and _same_bytes(inactive, previous) else None,
                                        expected=bytes(written["expected"]), previous=previous)
            except CueExternalWriteConflict as error:
                return str(error)
            except OSError:
                return "The CUE sheet could not be removed." if previous is None else "The CUE sheet could not be put back."
            read = None
            if root is not None:
                # Indexed as a scan finds it now: gone, or the old sheet back with whatever problems it has.
                with contextlib.suppress(Exception):
                    read = self._reconcile_cue(root_path=Path(root[1]), root_id=root[0], source_path=Path(cue_path),
                                               media_durations={}, checked=False)
        # Indexed, forgotten, recorded undone and the album published: one transaction. A failure leaves the write
        # recorded; Undo again finds the sheet already gone (or put back) and finishes it. An Undo whose indexing
        # changed no library row (the sheet was never in the index, or could not be read) publishes nothing: no
        # album is published and no relation pass starts.
        with self._connect(self._database_url) as connection:
            self._begin_change(connection, library_id)
            changed = read is not None and bool(self._publish_cue(connection, read))
            connection.execute(_UNDONE_CUE_SQL, {"library_id": library_id, "album_key": album_key,
                                                 "cue_path": cue_path,
                                                 "part": int(written.get("part") or 0),
                                                 "field": CUE_FIELD if previous is None else CUE_REPLACE_FIELD,
                                                 "current": str(written.get("shown") or file_name(audio)),
                                                 "proposed": str(len(tracks)), "actor": actor_account_id,
                                                 "undo_ref": undo_ref, **logged})
            if changed:
                self._publish_change(connection, library_id, album_key, "CUE sheet undone", written.get("album_id"))
        if changed:
            self._queue_drain()
        self._queue(audio)
        return None

    def put_back_sheets(self, sheets: list[Mapping[str, object]]) -> str | None:
        """Each CUE sheet the Edits Queue wrote corrections into, back to its bytes from before the write while it
        holds ``expected``, and indexed again; the readable reason one stayed, or None. The write's inactive copy
        becomes the sheet again while it holds those bytes, else they are written back from Postgres (a copy edited by
        hand stays as it is). Sheets already put back stay put back."""
        from music_app.services.library_watch_suppression import suppress_library_watch_events

        for sheet in sheets:
            cue_path, copy = str(sheet["cue_path"]), str(sheet.get("inactive_path") or "")
            previous = bytes(sheet["previous"])
            with suppress_library_watch_events({cue_path, *([copy] if copy else [])}):
                try:
                    _put_old_sheet_back(cue_path, copy if copy and _same_bytes(copy, previous) else None,
                                        expected=bytes(sheet["expected"]), previous=previous)
                except CueExternalWriteConflict as error:
                    return str(error)
                except OSError:
                    return "The CUE sheet could not be put back."
                root = self._root_of(cue_path)
                if root is not None:
                    with contextlib.suppress(Exception):
                        read = self._reconcile_cue(root_path=Path(root[1]), root_id=root[0], source_path=Path(cue_path),
                                                   media_durations={}, checked=False)
                        if read is not None:
                            with self._connect(self._database_url) as connection:
                                connection.execute(inventory_publication_advisory_lock_sql(caller="musicbrainz_one_file"))
                                self._publish_cue(connection, read)
        return None

    # -- The split ----------------------------------------------------------------------------------------------

    def split(self, plan: Mapping[str, object]) -> str | None:
        """Cut the album's file into its release's tracks; the readable reason it was not, or None. A refusal is a
        failed step too, so its row shows why. A converted file's parts are in ``plan["format"]`` ("flac" or "mp3"),
        the format its approval kept; the step records it, so recovery never reads the setting."""
        library_id, album_key, source = int(plan["library_id"]), str(plan["album_key"]), str(plan["path"])
        name = file_name(source)
        how = split_format(source)
        if how is None:
            return f"{name} is not a file the app can split."
        written = plan.get("written") or None
        tracks = list((written or {}).get("tracks") or plan["tracks"])
        folder = os.path.dirname(source)
        ffmpeg = self._ffmpeg() if self._ffmpeg is not None else _resolve_ffmpeg()
        found = self.song_starts(plan, tracks, measure_with=ffmpeg)
        lead_in = found.refusal
        # Cut where the published sheet's songs start, each part playing the one track whose segment starts there.
        segments = self._segments(library_id, source)
        frames = [int(segment["start_frame"]) for segment in segments]
        matched = bool(found.starts) and _one_track_per_song(segments, tracks)
        starts = frames if matched else found.starts
        made = part_format(how, plan.get("format"))
        names = part_names(tracks, f".{made}")
        targets = [os.path.join(folder, part) for part in names]
        clash = next((part for part, target in zip(names, targets)
                      if names.count(part) > 1 or os.path.lexists(target)), None)
        root = self._root_of(source)
        refused = (f"{name} has a hidden track before its first song, so it was not split." if lead_in == HIDDEN_TRACK
                   else f"The start of {name} could not be checked, so it was not split." if lead_in
                   else f"The release's track lengths do not fit {name}, so it was not split." if not starts
                   else f"The songs of {name} do not match its CUE sheet, so it was not split." if not matched
                   else f"{name} was not split: ffmpeg is not available." if not ffmpeg
                   else f"{clash} already exists, so {name} was not split." if clash is not None
                   else f"{name} is not in a library folder, so it was not split." if root is None else None)
        if refused:
            return self._failed(self._record(library_id, album_key, SPLIT_STEP,
                                             [{"source": source, "format": made, "parts": []}]), refused)
        seconds = [start / _FRAMES for start in starts]
        total = float(plan.get("duration_seconds") or 0)
        # A converted file's parts are written by the shared converter under its temporary names, by this split's id.
        conversion = uuid4().hex
        parts = [{"temp": os.path.join(folder, f"{_SPLIT_PREFIX}{uuid4().hex}.{made}") if how == "copy"
                  else str(temp_path(conversion, index + 1, Path(target))),
                  "target": target, "start": seconds[index], "start_frame": starts[index],
                  "end_frame": starts[index + 1] if index + 1 < len(starts) else None,
                  "end": seconds[index + 1] if index + 1 < len(seconds) else None,
                  "length": (seconds[index + 1] if index + 1 < len(seconds) else total) - seconds[index]}
                 for index, target in enumerate(targets)]
        removal = plan_removal(source)
        move = {
            "source": source, "format": made, "parts": parts, "removal": removal, "handed_off": True,
            "queue_row": plan.get("queue_row"), "album_id": plan.get("album_id"), "root": list(root),
            # The converter's temporary cover file, by either picture type (``audio_conversion._cover_file``).
            "covers": [str(temp_path(conversion, 0, Path(targets[0]).with_suffix(extension)))
                       for extension in (".jpg", ".png")] if how != "copy" else [],
            "cue": {"path": str(written["cue_path"]), "sha256": digest(bytes(written["content"]))} if written else None}
        # Recorded with its parts handed off to their tracks, before any part is written: scans leave those paths.
        try:
            with self._connect(self._database_url) as connection:
                step = record_step(connection, library_id=library_id, album_key=album_key, kind=SPLIT_STEP,
                                   moves=[move], request_id=None)
                self._file_changes.hand_off(connection, library_id, step, plan.get("album_id"), [
                    (int(segment["track_id"]), str(part["target"]), float(part["start"]), source)
                    for segment, part in zip(segments, parts)])
        except FileChangeConflict as conflict:
            return self._failed(self._record(library_id, album_key, SPLIT_STEP, [{**move, "parts": []}]),
                                str(conflict))
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        paths = {source, *(part["temp"] for part in parts), *targets}
        reservation = acquire_structural_tag_edit_reservation(structural_tag_edit_resource_keys(album_key, {source}))
        if reservation is None:
            return self._fail_released(library_id, step, f"{name} is being saved, so it was not split.")
        # Written, published and its original taken out under the album's reservation, the watcher's events for
        # its files suppressed: no save or move of the album runs between them.
        try:
            with suppress_library_watch_events(paths):
                try:
                    self._write_parts(how, made, ffmpeg, parts, tracks, plan, conversion)
                except FileStepFailed as error:
                    _remove_parts(parts)
                    reason = self._fail_released(library_id, step, str(error))
                    return ApprovalOutdated(reason) if isinstance(error, _OutdatedDuringStep) else reason
                with self._connect(self._database_url) as connection:
                    self._file_changes.prove_handoff(connection, library_id, step)
                self._apply_split(step, {**move, "library_id": library_id, "album_key": album_key})
        finally:
            reservation.release()
        return None

    def _fail_released(self, library_id: int, step: int, reason: str) -> str:
        """A split that wrote nothing it keeps: its paths released and the step failed in one transaction, so no
        crash leaves it open with nothing handed off (which nothing could tell from a split never started)."""
        with self._connect(self._database_url) as connection:
            self._file_changes.release_step(connection, library_id, step)
            finish_step(connection, step, "failed", reason)
        return reason

    def sheet_needed(self, plan: Mapping[str, object]) -> str | None:
        """What the album's file needs before it is split at its sheet's songs: None when its published sheet has one
        track per song, "replace" when a sheet beside it does not (a broken sheet, or another file's), else "write"."""
        source = str(plan["path"])
        tracks = list((plan.get("written") or {}).get("tracks") or plan.get("tracks") or ())
        if _one_track_per_song(self._segments(int(plan["library_id"]), source), tracks):
            return None
        return "replace" if os.path.lexists(cue_path_for(source)) else "write"

    def _segments(self, library_id: int, source: str) -> list[Mapping[str, object]]:
        with self._connect(self._database_url) as connection:
            return [_mapping(row) for row in connection.execute(
                _SEGMENT_TRACKS_SQL, {"library_id": int(library_id), "path": source}).fetchall()]

    def _apply_split(self, step: int, move: Mapping[str, object]) -> None:
        """The proven parts published in one transaction (each its track, the original's row gone), then the original
        moved to the Recycle Bin and the step done. While a client plays the original the step waits, proven: recovery
        finishes it. A scan that read every part first has applied it already."""
        library_id, source = int(move["library_id"]), str(move["source"])
        root = tuple(move["root"])
        entries = {str(part["target"]): self._read_entry(Path(str(part["target"])), root) for part in move["parts"]}
        with self._connect(self._database_url) as connection:
            applied = self._file_changes.apply_handed_off(connection, library_id, step, entries,
                                                          action=_action(move), config=self._config)
            if applied is None and self._file_changes.originals_playing(connection, library_id, {source},
                                                                        config=self._config):
                return
        self._queue_drain()
        self._take_out(step, move)

    def _take_out(self, step: int, move: Mapping[str, object]) -> None:
        """The original of a published split moved to the Recycle Bin and the split done. One a stopped server had moved
        is found there; the app never deletes it. While its drive does not answer the step stays open."""
        outcome = self._old_files.move_to_bin(self._config, _original(move))
        if outcome is None:
            return
        said = (f"{file_name(str(move['source']))} has been replaced by another file, so it was left where it is."
                if outcome[0] == KEPT else None)
        self._finish_split(step, move, *outcome, said=said)

    def _finish_split(self, step: int, move: Mapping[str, object], state: str, reason: str | None = None, *,
                      said: str | None = None) -> None:
        """The app's sheet for the original gone, what became of the original (``state``, ``reason``) recorded and the
        split done, but for an original in use: its step stays open and is tried again. ``said``: the warning in Log
        History on one that was left for good."""
        library_id, album_key = int(move["library_id"]), str(move["album_key"])
        cue = move.get("cue")
        if cue:
            with contextlib.suppress(CueExternalWriteConflict, OSError):
                sheet = Path(str(cue["path"]))
                if digest(sheet.read_bytes()) == cue["sha256"]:
                    remove_external_cue(sheet, expected_source=sheet.read_bytes())
        with self._connect(self._database_url) as connection:
            if cue:
                connection.execute(_FORGET_CUE_SQL, {"library_id": library_id, "album_key": album_key,
                                                     "cue_path": str(cue["path"])})
            listed = self._old_files.record(
                connection, library_id=library_id, album_key=album_key,
                kind="split" if _noun(move) == "split" else "convert", step_id=step, file=_original(move), state=state,
                reason=reason, queue_row=move.get("queue_row"))
            if said:
                append_many(connection, library_id, [{"action": _action(move), "event_type": "file_change",
                                                      "source": "library", "level": "warning", "message": said}])
            if reason != IN_USE:
                finish_step(connection, step, "done")
        if listed:
            self._recount(album_key)
        if cue:
            self._queue(str(cue["path"]))

    def _recount_album(self, album_key: str) -> None:
        """In a transaction of its own: the corrections' lock is never awaited while a step's rows are held. The step
        is done by now, so counts that could not be stored fail nothing; the album's next change stores them."""
        from music_app.services.musicbrainz_corrections_postgres import lock_corrections, recount_albums

        try:
            with self._connect(self._database_url) as connection:
                lock_corrections(connection)
                recount_albums(connection, [album_key])
        except Exception as error:
            logging.getLogger(__name__).warning("The Edits Queue's counts were not stored (%s).", type(error).__name__)

    def _library_entry(self, path: Path, root: tuple[str, str]) -> Mapping[str, object]:
        """A written part's scan entry, read as the keyed reconcile reads a changed file (its tags, then its root,
        exception and cover enrichment)."""
        from music_app.services.exception_overrides import load_exception_overrides
        from music_app.services.library_indexing import enrich_library_file_entry
        from music_app.services.library_roots import get_library_roots
        from music_app.services.metadata import read_metadata_for_file

        if self._exception_overrides is None:
            self._exception_overrides = dict(load_exception_overrides(dict(self._config)) or {})
        definition = next((item for item in get_library_roots(dict(self._config))
                           if str(item.get("id") or "") == str(root[0])), {"id": root[0]})
        return enrich_library_file_entry(read_metadata_for_file(path), path=path, root_definition=definition,
                                         image_extensions=set(self._config.get("IMAGE_EXTENSIONS") or set()),
                                         exception_overrides=self._exception_overrides)

    def _write_parts(self, how: str, made: str, ffmpeg: str, parts: list[dict[str, object]],
                     tracks: list[Mapping[str, object]], plan: Mapping[str, object], conversion: str) -> None:
        """Every part written, checked and tagged under its temporary name, then given its name (marked ``named``);
        FileStepFailed says why not (the caller removes the parts). An MP3's parts are cut from its frames here; a
        converted file's are written and proven against it by ``convert_album``, all or none."""
        source = str(plan["path"])
        name = file_name(source)
        discs = {int(track["disc_number"]) for track in tracks}
        carried = album_tags(source)
        if how == "copy":
            # The file as approved, or as this step found it: cut parts of any other file are not its parts.
            identity = approved_identity(plan) or file_identity(Path(source))
            for part, track in zip(parts, tracks):
                try:
                    self._cut(ffmpeg, source, str(part["temp"]), float(part["start"]), part["end"])
                except (OSError, subprocess.SubprocessError) as error:
                    raise FileStepFailed(f"{name} could not be cut: {error}.") from error
                try:
                    length = self._length(str(part["temp"]))
                except Exception:
                    length = 0.0
                if abs(length - float(part["length"])) > _LENGTH_TOLERANCE_SECONDS:
                    raise FileStepFailed(f"A part of {name} came out {length:.0f} s long instead of "
                                         f"{float(part['length']):.0f} s, so {name} was not split.")
                # Tagged and flushed by the converter's own writer, so every part of a split is tagged alike.
                try:
                    self._tag(Path(str(part["temp"])), part_tags(plan, track, discs, carried))
                    flush(Path(str(part["temp"])))
                except ConversionRefused as refusal:
                    raise FileStepFailed(str(refusal)) from refusal
                except OSError as error:
                    raise FileStepFailed(f"A part of {name} could not be tagged: {error}.") from error
            if not unchanged_since(Path(source), identity):
                raise _OutdatedDuringStep(changed_since_approval(source))
        else:
            # The converter writes the tags and the cover, reads them back and flushes the parts: nothing writes to
            # a part after it.
            result = self._convert(ConversionPlan(
                step_id=conversion, target=made,
                sources=[SourceFile(Path(source), approved_identity(plan) or file_identity(Path(source)))],
                parts=[Part(0, int(part["start_frame"]), part["end_frame"], Path(str(part["target"])),
                            tags=part_tags(plan, track, discs, carried))
                       for part, track in zip(parts, tracks)],
                cover=embedded_cover(source)), ffmpeg_executable=ffmpeg)
            if not result.ok and result.code == SOURCE_CHANGED:
                # Changed during the step: as if the check before it had found it.
                raise _OutdatedDuringStep(changed_since_approval(source))
            if not result.ok:
                raise FileStepFailed(result.reason or f"{name} could not be converted.")
        for part in parts:
            if os.path.lexists(str(part["target"])):
                raise FileStepFailed(f"{file_name(str(part['target']))} already exists, so {name} was not split.")
            try:
                os.rename(str(part["temp"]), str(part["target"]))
                part["named"] = True
            except OSError as error:
                raise FileStepFailed(f"A part of {name} could not be named: {error.strerror or error}.") from error

    # -- Recovery -----------------------------------------------------------------------------------------------

    def recover(self, step: Mapping[str, object]) -> str | None:
        """A CUE sheet or split step a crash interrupted: finished when it got past its last check, else put back."""
        [move] = list(step["moves"])
        library_id, album_key = int(step["library_id"]), str(step["album_key"])
        if step["kind"] == CUE_STEP:
            with self._connect(self._database_url) as connection:
                recorded = connection.execute(_WRITTEN_CUE_SQL, {"library_id": library_id, "album_key": album_key,
                                                                 "cue_path": str(move["target"])}).fetchone()
            if recorded is None and move.get("sha256") and os.path.lexists(str(move["target"])):
                with contextlib.suppress(OSError):
                    if digest(Path(str(move["target"])).read_bytes()) == move["sha256"]:
                        os.remove(str(move["target"]))  # Written, never recorded: as if never written.
            if recorded is None and move.get("inactive"):
                _make_active_again(str(move["target"]), str(move["inactive"]))  # The sheet it set aside.
            self._finish(int(step["id"]), "done" if recorded is not None else "cancelled")
            return None
        for cover in move.get("covers") or ():
            with contextlib.suppress(OSError):
                os.remove(str(cover))
        if move.get("handed_off"):
            return self._recover_handed_off(step, move)
        if os.path.lexists(str(move["source"])):
            # A part already named is removed only when it is evidently this split's: as long as its slot.
            for part in move["parts"]:
                with contextlib.suppress(Exception):
                    part["named"] = abs(self._length(str(part["target"])) - float(part["length"])) \
                        <= _LENGTH_TOLERANCE_SECONDS
            _remove_parts(move["parts"])
            self._finish(int(step["id"]), "cancelled")
            return None
        cue = move.get("cue")
        if cue:
            with contextlib.suppress(OSError):
                if digest(Path(str(cue["path"])).read_bytes()) == cue["sha256"]:
                    os.remove(str(cue["path"]))
            with self._connect(self._database_url) as connection:
                connection.execute(_FORGET_CUE_SQL, {"library_id": library_id, "album_key": album_key,
                                                     "cue_path": str(cue["path"])})
        self._finish(int(step["id"]), "done")
        for path in (str(move["source"]), *(str(part["target"]) for part in move["parts"])):
            self._queue(path)
        return None

    def _recover_handed_off(self, step: Mapping[str, object], move: Mapping[str, object]) -> None:
        """A split recorded with its parts handed off, by where it stands (_HANDOFF_STATE_SQL). Published: its
        original taken out (tried again while it is there), only with every part on disk and as cut; else the
        original stays for good, and the step says so. Still waiting: put back while a part is missing (its paths
        released), else proven and published as the step would have. Neither (released, its failure never recorded):
        nothing is moved. A file not there counts as gone only where its root can be read, the scans' own test; a
        drive or share that dropped out leaves the step as it is for the next pass."""
        library_id, step_id = int(step["library_id"]), int(step["id"])
        move = {**move, "library_id": library_id, "album_key": str(step["album_key"])}
        source, targets = str(move["source"]), [str(part["target"]) for part in move["parts"]]
        root_path = str(tuple(move["root"])[1])
        there = {path: os.path.lexists(path) for path in (source, *targets)}  # Each path looked at once.
        if any(not found and missing_reason_for_path(root_path, path) != MISSING_DELETED
               for path, found in there.items()):
            return None
        with self._connect(self._database_url) as connection:
            state = _mapping(connection.execute(
                _HANDOFF_STATE_SQL, {"library_id": library_id, "step_id": step_id}).fetchone())
        missing = next((path for path in targets if not there[path]), None)
        if not state["waiting"]:
            if not state["published"]:
                self._finish(step_id, "cancelled")
            elif not there[source]:
                self._take_out(step_id, move)  # Out already: looked for in the bin, and finished.
            else:
                kept = (f"{file_name(missing)} of its {_noun(move)} is missing." if missing is not None
                        else self._part_not_as_cut(move))
                if kept:
                    # The original holds the only whole copy of that song.
                    self._finish_split(step_id, move, KEPT, said=f"{file_name(source)} was kept in its folder: {kept}")
                else:
                    self._under_reservation(move, lambda: self._take_out(step_id, move))
            return None
        if there[source] and missing is not None:
            for part in move["parts"]:
                with contextlib.suppress(Exception):
                    part["named"] = abs(self._length(str(part["target"])) - float(part["length"])) \
                        <= _LENGTH_TOLERANCE_SECONDS
            _remove_parts(move["parts"])
            with self._connect(self._database_url) as connection:
                self._file_changes.release_step(connection, library_id, step_id)
                finish_step(connection, step_id, "cancelled")
            return None
        if there[source]:
            # Every part named: each was written and checked before its name, so it is proven now if it was not.
            with self._connect(self._database_url) as connection:
                self._file_changes.prove_handoff(connection, library_id, step_id)
            self._under_reservation(move, lambda: self._apply_split(step_id, move))
            return None
        # The original went (moved or deleted) while its parts waited for their apply.
        if missing is None:
            with self._connect(self._database_url) as connection:
                self._file_changes.prove_handoff(connection, library_id, step_id)
            entries = {path: self._read_entry(Path(path), tuple(move["root"])) for path in targets}
            with self._connect(self._database_url) as connection:
                self._file_changes.apply_handed_off(connection, library_id, step_id, entries,
                                                    action=_action(move), config=self._config)
            self._queue_drain()
            self._take_out(step_id, move)
            return None
        reason = (f"{file_name(source)} was gone before its {_noun(move)} was published, and "
                  f"{file_name(missing)} is missing, so the {_noun(move)} was not finished.")
        with self._connect(self._database_url) as connection:
            self._file_changes.release_step(connection, library_id, step_id)
            append_many(connection, library_id, [{"action": f"{_noun(move).capitalize()} not finished",
                                                  "event_type": "file_change",
                                                  "source": "library", "level": "warning", "message": reason}])
            finish_step(connection, step_id, "failed", reason)
        return reason

    def _part_not_as_cut(self, move: Mapping[str, object]) -> str | None:
        """The first part that no longer plays as long as it was cut, as its line names it."""
        for part in move["parts"]:
            try:
                as_cut = abs(self._length(str(part["target"])) - float(part["length"])) <= _LENGTH_TOLERANCE_SECONDS
            except Exception:
                as_cut = False
            if not as_cut:
                return (f"{file_name(str(part['target']))} of its {_noun(move)} does not play as "
                        f"{'cut' if _noun(move) == 'split' else 'converted'}.")
        return None

    def _under_reservation(self, move: Mapping[str, object], action: Callable[[], None]) -> None:
        """``action`` under the album's reservation, the watcher's events for the split's files suppressed; not run
        while the album is being saved (the next pass tries again)."""
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        source = str(move["source"])
        reservation = acquire_structural_tag_edit_reservation(
            structural_tag_edit_resource_keys(str(move["album_key"]), {source}))
        if reservation is None:
            return
        try:
            with suppress_library_watch_events({source, *(str(part["target"]) for part in move["parts"])}):
                action()
        finally:
            reservation.release()

    # -- Shared -------------------------------------------------------------------------------------------------

    def song_starts(self, plan: Mapping[str, object], tracks: list[Mapping[str, object]], *,
                    measure_with: str | None = None) -> SongStarts:
        """Where the album's songs start (musicbrainz_one_file.song_starts), from its sheet beside the file and its
        stored levels; with ``measure_with`` (ffmpeg) a file not measured yet is measured now (a split)."""
        audio = str(plan["path"])
        return song_starts(plan, tracks,
                           sheet=lambda: sheet_starts(audio, tracks, float(plan.get("duration_seconds") or 0)),
                           levels=lambda: self._levels(audio, measure_with))

    def _levels(self, source: str, ffmpeg: str | None):
        """The file's loudness: as measured for its gaps while the file is unchanged, else measured now with
        ``ffmpeg`` (None: not measured here)."""
        from music_app.services.one_file_gaps import measure_levels
        from music_app.services.one_file_levels_postgres import PostgresOneFileLevels

        with contextlib.suppress(Exception):
            stored = (self._stored_levels or PostgresOneFileLevels(self._config, connect=self._connect).get)(Path(source))
            if stored is not None:
                return stored
        if not ffmpeg:
            return None
        try:
            return measure_levels(Path(source), ffmpeg_executable=ffmpeg)
        except Exception:
            return None

    def _record(self, library_id: int, album_key: str, kind: str, moves: list[Mapping[str, object]]) -> int:
        with self._connect(self._database_url) as connection:
            return record_step(connection, library_id=library_id, album_key=album_key, kind=kind, moves=moves,
                               request_id=None)

    def _finish(self, step: int, state: str, reason: str | None = None) -> None:
        with self._connect(self._database_url) as connection:
            finish_step(connection, step, state, reason)

    def _failed(self, step: int, reason: str) -> str:
        self._finish(step, "failed", reason)
        return reason

    def _held_root(self, written: Mapping[str, object], cue_path: str) -> tuple[str, str] | None:
        """The root a sheet was written under (id, path), while the running server holds a configured root of that
        id at that path and the sheet still lies under it; else None (a root removed or moved since, a sheet carried
        elsewhere, a sheet written before the root was kept). Reads the roots the server already holds."""
        from music_app.services.library_roots import configured_library_roots_snapshot

        root_id, root_path = str(written.get("root_id") or ""), str(written.get("root_path") or "").rstrip("\\/")
        if not root_id or not root_path:
            return None
        root_key, key = os.path.normcase(root_path), os.path.normcase(cue_path)
        if not (key.startswith(root_key) and key[len(root_key):len(root_key) + 1] in ("\\", "/")):
            return None
        held = any(held_id == root_id and os.path.normcase(str(held_path).rstrip("\\/")) == root_key
                   for held_id, held_path in configured_library_roots_snapshot(self._config))
        return (root_id, root_path) if held else None

    def _root_of(self, path: str) -> tuple[str, str] | None:
        from music_app.services.musicbrainz_file_steps import FileStepsPostgres

        return FileStepsPostgres(self._config, connect=self._connect)._root_of(path)

    def _queue(self, path: str) -> None:
        """The keyed library reconcile indexes ``path`` as it is now (new, changed or gone)."""
        if self._queue_reconcile is not None:
            self._queue_reconcile(path)
            return
        from music_app.services import save_tasks

        if save_tasks._media_write_reconcile is not None:
            save_tasks._media_write_reconcile(path)


def apply_album_file_change(config: Mapping[str, object], connection, *, library_id: int, album_key: str, action: str,
                  album_id: int | None = None) -> None:
    """The album of a CUE sheet step published in the step's transaction (library_file_changes): ``album_id`` when
    the step read it, else found by its key. The caller began the change (begin_file_change: both publication locks
    and the inventory revision, so a scan that listed the disk before it does not bring the old sheet back) and
    commits."""

    if album_id is None:
        row = connection.execute("select id from library.local_albums where library_id = %(library_id)s"
                                 " and album_key = %(album_key)s",
                                 {"library_id": int(library_id), "album_key": str(album_key)}).fetchone()
        album_id = None if row is None else int(_mapping(row)["id"])
    if album_id is not None:
        apply_file_change(connection, int(library_id), FileChange(action=action, album_id=int(album_id)),
                          config=config, begun=True)


def _original(move: Mapping[str, object]) -> dict[str, object]:
    """The split's original as ``replaced_files_postgres`` takes it."""
    root_id, root_path = move["root"]
    return {**move["removal"], "root_id": str(root_id), "root_path": str(root_path)}


def _action(move: Mapping[str, object]) -> str:
    """The Log History action of a step's own lines: a split's, or the one its move names (a conversion's)."""
    return str(move.get("action") or "Split")


def _noun(move: Mapping[str, object]) -> str:
    """What a step's own lines call it: a split, or (a file converted whole, its move naming the action) a
    conversion."""
    return "split" if _action(move) == "Split" else "conversion"


def _one_track_per_song(segments: list[Mapping[str, object]], tracks: list[Mapping[str, object]]) -> bool:
    """The published sheet has a track for each song and no two at one start."""
    frames = [int(segment["start_frame"]) for segment in segments]
    return bool(tracks) and len(segments) == len(tracks) and len(set(frames)) == len(frames)


def _resolve_ffmpeg() -> str | None:
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

    return resolve_ffmpeg_executable()


def _set_aside(cue_path: str, inactive: str) -> None:
    """The sheet, as it is, renamed to its inactive copy; never over a file already there."""
    if os.path.lexists(inactive):
        raise FileExistsError(inactive)
    os.rename(cue_path, inactive)


def _make_active_again(cue_path: str, inactive: str) -> bool:
    """The inactive copy renamed back to the sheet while no sheet is there; whether it was."""
    if os.path.lexists(cue_path) or not os.path.lexists(inactive):
        return False
    try:
        os.rename(inactive, cue_path)
    except OSError:
        return False
    return True


def _old_sheet_active(cue_path: str, inactive: str) -> bool:
    """Whether the sheet a failed replacement set aside is active again (or was never set aside)."""
    return not os.path.lexists(inactive) or _make_active_again(cue_path, inactive)


def _put_old_sheet_back(cue_path: str, copy: str | None, *, expected: bytes, previous: bytes) -> None:
    """The replacement at ``cue_path``, while it holds ``expected`` (CueExternalWriteConflict otherwise), swapped in one
    step for the old sheet: its unchanged inactive ``copy`` renamed over it, else ``previous`` written over it. With
    the replacement already gone the old sheet is put back all the same."""
    if not os.path.lexists(cue_path):
        if copy is None or not _make_active_again(cue_path, copy):
            create_external_cue(Path(cue_path), previous)
        return
    if copy is None:
        replace_external_cue(Path(cue_path), expected_source=expected, replacement=previous)
        return
    try:
        current = Path(cue_path).read_bytes()
    except OSError as error:
        raise CueExternalWriteConflict("The CUE sheet could not be read.") from error
    if current != expected:
        raise CueExternalWriteConflict("The CUE sheet was changed since it was written, so it was kept.")
    os.replace(copy, cue_path)


def _same_bytes(path: str, content: bytes) -> bool:
    try:
        return Path(path).read_bytes() == content
    except OSError:
        return False


def _remove_parts(parts: list[Mapping[str, object]]) -> None:
    """The split's parts gone: their temporary files, and the files it named itself (``named``); never a file another
    hand put at a part's name."""
    for part in parts:
        for key in ("temp", "target") if part.get("named") else ("temp",):
            with contextlib.suppress(OSError):
                os.remove(str(part[key]))
