"""An album in one file, on disk: its CUE sheet written or removed again, and its split.

Each is a recorded file step (0433's table, kinds 'cue' and 'split'), so a crash is finished or put back by
``recover`` and a failure keeps its readable reason for the Edits Queue row. The CUE sheet the app writes is recorded
with its exact bytes (0459); Undo removes it only while it still holds them.

A split cuts the file into the release's tracks under hidden temporary names in its folder, through the app's ffmpeg (an
MP3's frames copied without re-encoding; a WavPack disc image, PCM or DSD, encoded to MP3 at 320 kbps), decodes
each part to check its length, writes its tags through the Edit Tags tag writer, gives the parts
their names, and only then moves the original to the Recycle Bin (or its root's trash folder). Any failure before
that removes the parts and leaves the original as it was. The keyed library reconcile publishes the new files.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from uuid import uuid4

from music_app.services.cue_external_writer import (
    CueExternalWriteConflict, create_external_cue, read_external_cue, reconcile_external_cue, remove_external_cue,
    replace_external_cue)
from music_app.services import musicbrainz_history as history
from music_app.services.log_history_postgres import APPEND_CTE, append_params
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.musicbrainz_file_steps import FileStepFailed, finish_step, record_step
from music_app.services.musicbrainz_history_undo import UNDONE_MARK_CTE
from music_app.services.musicbrainz_one_file import (
    CUE_FIELD, CUE_REPLACE_FIELD, CUE_STEP, SPLIT_STEP, cue_path_for, digest, file_name, part_names, render_release_cue,
    PART_SUFFIX, split_format, track_starts)

CUE_FAILED = "The CUE sheet could not be written."
_FRAMES = 75
_LENGTH_TOLERANCE_SECONDS = 1.0
_SPLIT_PREFIX = ".album-haven-split-"
_CUT_TIMEOUT_SECONDS = 600

_RECORD_CUE_SQL = """
    insert into library.musicbrainz_written_cue_sheets
      (library_id, album_key, cue_path, audio_path, content, content_sha256, previous_content, tracks, written_at)
    values (%(library_id)s, %(album_key)s, %(cue_path)s, %(audio_path)s, %(content)s, %(sha256)s, %(previous)s,
            %(tracks)s::jsonb, now())
    returning id
"""
# The primary key answers both.
_WRITTEN_CUE_SQL = """
    select cue_path, audio_path, content, tracks from library.musicbrainz_written_cue_sheets
    where library_id = %(library_id)s and album_key = %(album_key)s
"""
# Undo names the album by its key in the active library.
_ACTIVE_WRITTEN_CUE_SQL = _active_library_cte() + """
    select written.id, written.library_id, written.album_key, written.cue_path, written.audio_path, written.content,
           written.previous_content as previous, written.tracks, albums.title as album_title,
           (select artists.name from library.local_artists artists where artists.id = albums.artist_id) as artist_name
    from library.musicbrainz_written_cue_sheets written
    left join library.local_albums albums
      on albums.library_id = written.library_id and albums.album_key = written.album_key
    where written.library_id = (select library_id from active_library) and written.album_key = %(album_key)s
"""
_FORGET_CUE_SQL = """
    delete from library.musicbrainz_written_cue_sheets where library_id = %(library_id)s and album_key = %(album_key)s
"""
# Undone: the row stays in "Applied automatically" as undone, and is never written again. Its Log History entry and
# the write's undone mark are written by the same statement, so there is no undo without its entry.
_UNDONE_CUE_SQL = f"""
    with {APPEND_CTE}, {UNDONE_MARK_CTE}
    insert into library.local_album_musicbrainz_correction_decisions
      (library_id, album_key, field, current_value, proposed_value, decision, decided_by_account_id, decided_at)
    values (%(library_id)s, %(album_key)s, %(field)s, %(current)s, %(proposed)s, 'undone', %(actor)s, now())
    on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
    do update set decision = 'undone', decided_by_account_id = excluded.decided_by_account_id,
                  decided_at = excluded.decided_at
"""


def _mapping(row: object) -> Mapping[str, object]:
    return row if isinstance(row, Mapping) else {str(key): row[key] for key in row.keys()}


def _cut(ffmpeg: str, source: str, target: str, start: float, end: float | None, codec: list[str]) -> None:
    """One part of ``source`` from ``start`` to ``end`` (s; None: its end) into ``target``; never over a file."""
    from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags
    from music_app.services.playback_own_lossless import ffmpeg_input

    command = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-n", "-i", ffmpeg_input(Path(source)),
               "-ss", f"{start:.3f}", *(["-to", f"{end:.3f}"] if end is not None else []),
               "-map", "0:a:0", *codec, "-map_metadata", "-1", target]
    subprocess.run(command, check=True, capture_output=True, timeout=_CUT_TIMEOUT_SECONDS,
                   creationflags=hidden_subprocess_creation_flags())


def cut_part(how: str, ffmpeg: str, source: str, target: str, start: float, end: float | None) -> None:
    """One part, as SPLIT_FORMATS says: an MP3's frames copied as they are, or a WavPack stream inside a disc image
    encoded to MP3 (``mp3_encoding``)."""
    codec = ["-c", "copy", "-f", "mp3"] if how == "copy" else mp3_encoding(ffmpeg, source)
    _cut(ffmpeg, source, target, start, end, codec)


def mp3_rate(rate: int) -> int:
    """An MP3 part's sample rate for its source's: 32, 44.1 and 48 kHz stay, the MPEG-1 rates 320 kbps is made at;
    any other goes to its family's, 44.1 kHz (22.05, 88.2 and 176.4 kHz, and DSD) or 48 kHz (24, 96 and 192 kHz)."""
    return rate if rate in (32000, 44100, 48000) else 44100 if rate % 11025 == 0 else 48000


def mp3_encoding(ffmpeg: str, source: str) -> list[str]:
    """The encoder arguments of an MP3 part: libmp3lame at 320 kbps, stereo, at ``mp3_rate``. DSD is low-passed
    before it is resampled, against its high-frequency noise. Unlike the playback encoder it keeps the Xing/LAME
    header, so players know each part's exact length and parts that run together play without an added gap."""
    rate = source_rate(ffmpeg, source)
    if not rate:
        raise OSError(f"the sample rate of {file_name(source)} could not be read")
    target = mp3_rate(rate)
    filters = [*(["lowpass=f=20000"] if _holds_dsd(source) else []),
               *([f"aresample={target}"] if target != rate else [])]
    return [*(["-af", ",".join(filters)] if filters else []), "-c:a", "libmp3lame", "-b:a", "320k", "-ac", "2",
            "-ar", str(target), "-write_xing", "1", "-f", "mp3"]


def source_rate(ffmpeg: str, source: str) -> int:
    """The sample rate ffmpeg decodes ``source`` at (a DSD stream's is its bit rate / 8), or 0 when it reads none."""
    from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags
    from music_app.services.playback_own_lossless import ffmpeg_input

    report = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", ffmpeg_input(Path(source))],
                            check=False, capture_output=True, timeout=_CUT_TIMEOUT_SECONDS,
                            creationflags=hidden_subprocess_creation_flags())
    found = re.search(r"Audio: [^\n]*?, (\d+) Hz", report.stderr.decode(errors="replace"))
    return int(found.group(1)) if found else 0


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


def write_part_tags(path: str, tags: dict[str, str]) -> None:
    from music_app.services.metadata import apply_text_repairs_to_file

    apply_text_repairs_to_file(Path(path), tags)


class OneFileSteps:
    """The writer's CUE sheet and split steps for one album; run only by its own task (and Undo's route)."""

    def __init__(self, config: Mapping[str, object], *, connect=None, reconcile_cue=None,
                 queue_reconcile: Callable[[str], object] | None = None, ffmpeg: Callable[[], str | None] | None = None,
                 cut=cut_part, length=decoded_length, tag=write_part_tags, remove_original=None, today=None) -> None:
        from music_app.services.postgres_connections import leased_connection

        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._reconcile_cue = reconcile_cue or (lambda **kwargs: reconcile_external_cue(config, **kwargs))
        self._queue_reconcile = queue_reconcile
        self._ffmpeg = ffmpeg
        self._cut, self._length, self._tag = cut, length, tag
        self._remove_original = remove_original
        self._today = today or date.today

    # -- The CUE sheet ------------------------------------------------------------------------------------------

    def write_cue(self, plan: Mapping[str, object], *, replace: bool = False,
                  recorded: list[int] | None = None) -> str | None:
        """Write the album's CUE sheet beside its file and index it; the readable reason it was not, or None. Only an
        approved replacement (``replace``) writes over a sheet already there, keeping its bytes for Undo. The write's
        record id is added to ``recorded``."""
        library_id, album_key, audio = int(plan["library_id"]), str(plan["album_key"]), str(plan["path"])
        tracks = list(plan["tracks"])
        cue_path = cue_path_for(audio)
        starts = track_starts(tracks, float(plan.get("duration_seconds") or 0))
        try:
            payload = render_release_cue(audio_name=file_name(audio), album_title=str(plan.get("album_title") or ""),
                                         album_artist=str(plan.get("album_artist") or ""), tracks=tracks,
                                         starts=starts) if starts else None
        except ValueError:
            payload = None
        step = self._record(library_id, album_key, CUE_STEP, [{"source": audio, "target": cue_path,
                                                               "sha256": digest(payload) if payload else None}])
        if payload is None:
            return self._failed(step, CUE_FAILED)
        from music_app.services.library_watch_suppression import suppress_library_watch_events

        previous = None
        if replace:
            try:
                previous = read_external_cue(Path(cue_path))
            except OSError:
                return self._failed(step, CUE_FAILED)
        with suppress_library_watch_events({cue_path}):
            try:
                if previous is None:
                    create_external_cue(Path(cue_path), payload)
                else:
                    replace_external_cue(Path(cue_path), expected_source=previous, replacement=payload)
            except CueExternalWriteConflict as error:
                return self._failed(step, str(error))
            except OSError:
                return self._failed(step, CUE_FAILED)
            try:
                self._reconcile_cue(root_path=Path(str(plan["root_path"])), root_id=str(plan["root_id"]),
                                    source_path=Path(cue_path),
                                    media_durations={audio: float(plan.get("duration_seconds") or 0)})
            except Exception:
                # Not indexed as the album's tracks: the sheet goes again (the old one back), as if never written.
                with contextlib.suppress(CueExternalWriteConflict, OSError):
                    if previous is None:
                        remove_external_cue(Path(cue_path), expected_source=payload)
                    else:
                        replace_external_cue(Path(cue_path), expected_source=payload, replacement=previous)
                return self._failed(step, CUE_FAILED)
        with self._connect(self._database_url) as connection:
            found = connection.execute(_RECORD_CUE_SQL, {
                "library_id": library_id, "album_key": album_key, "cue_path": cue_path, "audio_path": audio,
                "content": payload, "sha256": digest(payload), "previous": previous,
                "tracks": json.dumps(tracks)}).fetchone()
            finish_step(connection, step, "done")
        if recorded is not None and found is not None:
            recorded.append(int(_mapping(found)["id"]))
        return None

    def undo_cue(self, *, album_key: str, actor_account_id: int | None) -> str | None:
        """Remove the CUE sheet the app wrote for the album (its key, in the active library), or put back the sheet it
        replaced, byte for byte, only while it is as written, and index it again; the readable reason it stayed, or
        None."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_ACTIVE_WRITTEN_CUE_SQL, {"album_key": album_key}).fetchone()
        if row is None:
            return None
        written = _mapping(row)
        return self.undo_cue_write({**written, "album_key": album_key, "expected": bytes(written["content"])},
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

        with suppress_library_watch_events({cue_path} if written.get("expected") is not None else set()):
            try:
                if written.get("expected") is None:
                    pass
                elif previous is None:
                    remove_external_cue(Path(cue_path), expected_source=bytes(written["expected"]))
                else:
                    replace_external_cue(Path(cue_path), expected_source=bytes(written["expected"]),
                                         replacement=previous)
            except CueExternalWriteConflict as error:
                return str(error)
            except OSError:
                return "The CUE sheet could not be removed." if previous is None else "The CUE sheet could not be put back."
            root = self._root_of(cue_path)
            if root is not None:
                # Indexed as a scan finds it now: gone, or the old sheet back with whatever problems it has.
                with contextlib.suppress(Exception):
                    self._reconcile_cue(root_path=Path(root[1]), root_id=root[0], source_path=Path(cue_path),
                                        media_durations={}, checked=False)
        with self._connect(self._database_url) as connection:
            connection.execute(_FORGET_CUE_SQL, {"library_id": library_id, "album_key": album_key})
            connection.execute(_UNDONE_CUE_SQL, {"library_id": library_id, "album_key": album_key,
                                                 "field": CUE_FIELD if previous is None else CUE_REPLACE_FIELD,
                                                 "current": file_name(audio),
                                                 "proposed": str(len(tracks)), "actor": actor_account_id,
                                                 "undo_ref": undo_ref, **logged})
        self._queue(audio)
        return None

    def put_back_sheets(self, sheets: list[Mapping[str, object]]) -> str | None:
        """Each CUE sheet the Edits Queue wrote corrections into, back to its bytes from before the write while it
        holds ``expected``, and indexed again; the readable reason one stayed, or None. Sheets already put back stay
        put back."""
        from music_app.services.library_watch_suppression import suppress_library_watch_events

        for sheet in sheets:
            cue_path = str(sheet["cue_path"])
            with suppress_library_watch_events({cue_path}):
                try:
                    replace_external_cue(Path(cue_path), expected_source=bytes(sheet["expected"]),
                                         replacement=bytes(sheet["previous"]))
                except CueExternalWriteConflict as error:
                    return str(error)
                except OSError:
                    return "The CUE sheet could not be put back."
                root = self._root_of(cue_path)
                if root is not None:
                    with contextlib.suppress(Exception):
                        self._reconcile_cue(root_path=Path(root[1]), root_id=root[0], source_path=Path(cue_path),
                                            media_durations={}, checked=False)
        return None

    # -- The split ----------------------------------------------------------------------------------------------

    def split(self, plan: Mapping[str, object]) -> str | None:
        """Cut the album's file into its release's tracks; the readable reason it was not, or None. A refusal is a
        failed step too, so its row shows why."""
        library_id, album_key, source = int(plan["library_id"]), str(plan["album_key"]), str(plan["path"])
        name = file_name(source)
        how = split_format(source)
        if how is None:
            return f"{name} is not a file the app can split."
        written = plan.get("written") or None
        tracks = list((written or {}).get("tracks") or plan["tracks"])
        starts = track_starts(tracks, float(plan.get("duration_seconds") or 0))
        folder = os.path.dirname(source)
        names = part_names(tracks)
        targets = [os.path.join(folder, part) for part in names]
        ffmpeg = self._ffmpeg() if self._ffmpeg is not None else _resolve_ffmpeg()
        clash = next((part for part, target in zip(names, targets)
                      if names.count(part) > 1 or os.path.lexists(target)), None)
        root = self._root_of(source)
        refused = (f"The release's track lengths do not fit {name}, so it was not split." if not starts
                   else f"{name} was not split: ffmpeg is not available." if not ffmpeg
                   else f"{clash} already exists, so {name} was not split." if clash is not None
                   else f"{name} is not in a library folder, so it was not split." if root is None else None)
        if refused:
            return self._failed(self._record(library_id, album_key, SPLIT_STEP, [{"source": source, "parts": []}]),
                                refused)
        seconds = [start / _FRAMES for start in starts]
        total = float(plan.get("duration_seconds") or 0)
        parts = [{"temp": os.path.join(folder, f"{_SPLIT_PREFIX}{uuid4().hex}{PART_SUFFIX}"),
                  "target": target, "start": seconds[index],
                  "end": seconds[index + 1] if index + 1 < len(seconds) else None,
                  "length": (seconds[index + 1] if index + 1 < len(seconds) else total) - seconds[index]}
                 for index, target in enumerate(targets)]
        from music_app.services.musicbrainz_file_steps import plan_removal

        removal = plan_removal(source, root[1], today=self._today())
        step = self._record(library_id, album_key, SPLIT_STEP, [{
            "source": source, "parts": parts, "removal": removal,
            "cue": {"path": str(written["cue_path"]), "sha256": digest(bytes(written["content"]))} if written else None}])
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        paths = {source, *(part["temp"] for part in parts), *targets}
        reservation = acquire_structural_tag_edit_reservation(structural_tag_edit_resource_keys(album_key, {source}))
        if reservation is None:
            return self._failed(step, f"{name} is being saved, so it was not split.")
        try:
            with suppress_library_watch_events(paths):
                try:
                    self._write_parts(how, ffmpeg, parts, tracks, plan)
                    self._original_removed(removal)
                except FileStepFailed as error:
                    _remove_parts(parts)
                    return self._failed(step, str(error))
        finally:
            reservation.release()
        if written:
            with contextlib.suppress(CueExternalWriteConflict, OSError):
                remove_external_cue(Path(str(written["cue_path"])), expected_source=bytes(written["content"]))
        with self._connect(self._database_url) as connection:
            if written:
                connection.execute(_FORGET_CUE_SQL, {"library_id": library_id, "album_key": album_key})
            finish_step(connection, step, "done")
        for path in (source, *targets, *([str(written["cue_path"])] if written else [])):
            self._queue(path)
        return None

    def _write_parts(self, how: str, ffmpeg: str, parts: list[dict[str, object]], tracks: list[Mapping[str, object]],
                     plan: Mapping[str, object]) -> None:
        """Every part cut, checked and tagged under its temporary name, then given its name (marked ``named``);
        FileStepFailed says why not (the caller removes the parts)."""
        source = str(plan["path"])
        name = file_name(source)
        discs = {int(track["disc_number"]) for track in tracks}
        for part, track in zip(parts, tracks):
            try:
                self._cut(how, ffmpeg, source, str(part["temp"]), float(part["start"]), part["end"])
            except (OSError, subprocess.SubprocessError) as error:
                raise FileStepFailed(f"{name} could not be cut: {error}.") from error
            try:
                length = self._length(str(part["temp"]))
            except Exception:
                length = 0.0
            if abs(length - float(part["length"])) > _LENGTH_TOLERANCE_SECONDS:
                raise FileStepFailed(f"A part of {name} came out {length:.0f} s long instead of "
                                     f"{float(part['length']):.0f} s, so {name} was not split.")
            tags = {"title": str(track["title"]), "artist": str(track.get("artist") or plan.get("album_artist") or ""),
                    "album": str(plan.get("album_title") or ""), "album_artist": str(plan.get("album_artist") or ""),
                    "track_number": str(track["track_number"]), "year": str(plan.get("year") or ""),
                    "musicbrainz_release_id": str(plan.get("release_mbid") or ""),
                    "musicbrainz_release_group_id": str(plan.get("release_group_mbid") or "")}
            if len(discs) > 1:
                tags.update({"disc_number": str(track["disc_number"]), "total_discs": str(max(discs))})
            try:
                self._tag(str(part["temp"]), {field: value for field, value in tags.items() if value})
            except Exception as error:
                raise FileStepFailed(f"A part of {name} could not be tagged: {error}.") from error
        for part in parts:
            if os.path.lexists(str(part["target"])):
                raise FileStepFailed(f"{file_name(str(part['target']))} already exists, so {name} was not split.")
            try:
                os.rename(str(part["temp"]), str(part["target"]))
                part["named"] = True
            except OSError as error:
                raise FileStepFailed(f"A part of {name} could not be named: {error.strerror or error}.") from error

    def _original_removed(self, removal: Mapping[str, object]) -> None:
        """The original out of the library, never deleted for good (as a broken file goes)."""
        if self._remove_original is not None:
            self._remove_original(removal)
            return
        from music_app.services.musicbrainz_file_steps import remove_broken_file

        remove_broken_file(removal, has_audio=lambda _path: False)

    # -- Recovery -----------------------------------------------------------------------------------------------

    def recover(self, step: Mapping[str, object]) -> str | None:
        """A CUE sheet or split step a crash interrupted: finished when it got past its last check, else put back."""
        [move] = list(step["moves"])
        library_id, album_key = int(step["library_id"]), str(step["album_key"])
        if step["kind"] == CUE_STEP:
            with self._connect(self._database_url) as connection:
                recorded = connection.execute(_WRITTEN_CUE_SQL, {"library_id": library_id,
                                                                 "album_key": album_key}).fetchone()
            if recorded is None and move.get("sha256") and os.path.lexists(str(move["target"])):
                with contextlib.suppress(OSError):
                    if digest(Path(str(move["target"])).read_bytes()) == move["sha256"]:
                        os.remove(str(move["target"]))  # Written, never recorded: as if never written.
            self._finish(int(step["id"]), "done" if recorded is not None else "cancelled")
            return None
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
                connection.execute(_FORGET_CUE_SQL, {"library_id": library_id, "album_key": album_key})
        self._finish(int(step["id"]), "done")
        for path in (str(move["source"]), *(str(part["target"]) for part in move["parts"])):
            self._queue(path)
        return None

    # -- Shared -------------------------------------------------------------------------------------------------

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


def _holds_dsd(path: str) -> bool:
    """Whether a WavPack stream (also one inside a disc image) holds DSD: its MP3 parts are low-passed first."""
    from music_app.services.playback_own_lossless import wavpack_holds_dsd

    try:
        return wavpack_holds_dsd(Path(path))
    except OSError:
        return False


def _resolve_ffmpeg() -> str | None:
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

    return resolve_ffmpeg_executable()


def _remove_parts(parts: list[Mapping[str, object]]) -> None:
    """The split's parts gone: their temporary files, and the files it named itself (``named``); never a file another
    hand put at a part's name."""
    for part in parts:
        for key in ("temp", "target") if part.get("named") else ("temp",):
            with contextlib.suppress(OSError):
                os.remove(str(part[key]))
