"""The writer's file-by-file conversion of one album's rare lossless files (musicbrainz_file_conversion), as a part
of its file steps (``OneFileSteps``).

Each file is recorded as a step of its own, a split of that file into one new file, so everything a split already
guarantees holds for it unchanged: its new path is handed off before anything is written, its track keeps its
identity, the original leaves the folder for the Recycle Bin or the library's trash folder (never deleted by the
app) only after its new file is published, a file still playing is waited for, and a crash is recovered per file.
All files are converted before any is published: one that cannot be converted leaves the album as it was.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

from music_app.services.audio_conversion import ConversionPlan, Part, SourceFile, temp_path
from music_app.services.library_file_changes import FileChangeConflict
from music_app.services.musicbrainz_file_conversion import format_name, new_file_name
from music_app.services.musicbrainz_file_steps import FileStepFailed, record_step
from music_app.services.musicbrainz_one_file import SPLIT_STEP, file_name
from music_app.services.one_file_levels_postgres import file_identity

# The Log History action of a conversion's own lines (a split's read "Split").
CONVERT_ACTION = "Convert"


class FileConversion:
    """``OneFileSteps.convert_files``; the helpers it calls are that class's own."""

    def convert_files(self, plan: Mapping[str, object]) -> str | None:
        """Convert each rare lossless file of the album (``conversion_plan``: its songs' own files, each with its
        track) to ``plan["format"]`` ("flac" or "mp3", the format its approval kept); the readable reason nothing was
        converted, or None. A refusal is a failed step too, so its row shows why."""
        from music_app.services.musicbrainz_file_steps import plan_removal
        from music_app.services.musicbrainz_one_file_steps import _remove_parts, _resolve_ffmpeg, embedded_cover

        library_id, album_key = int(plan["library_id"]), str(plan["album_key"])
        files = [file for file in plan.get("files") or () if format_name(file_name(str(file.get("path") or "")))]
        if not files:
            return "This album has no file to convert."
        made = "mp3" if plan.get("format") == "mp3" else "flac"
        sources = [str(file["path"]) for file in files]
        targets = [os.path.join(os.path.dirname(source), new_file_name(file_name(source), made)) for source in sources]
        ffmpeg = self._ffmpeg() if self._ffmpeg is not None else _resolve_ffmpeg()
        roots = [self._root_of(source) for source in sources]
        clash = next((target for target in targets if targets.count(target) > 1 or os.path.lexists(target)), None)
        outside = next((source for source, root in zip(sources, roots) if root is None), None)
        refused = ("The files were not converted: ffmpeg is not available." if not ffmpeg
                   else f"{file_name(clash)} already exists, so the files were not converted." if clash is not None
                   else f"{file_name(outside)} is not in a library folder, so the files were not converted."
                   if outside is not None else None)
        if refused:
            return self._failed(self._record(library_id, album_key, SPLIT_STEP,
                                             [{"source": sources[0], "format": made, "parts": []}]), refused)
        moves = []
        for file, source, target, root in zip(files, sources, targets, roots):
            conversion = uuid4().hex
            moves.append({
                "source": source, "format": made, "action": CONVERT_ACTION, "conversion": conversion,
                "track_id": int(file["track_id"]),
                "parts": [{"temp": str(temp_path(conversion, 1, Path(target))), "target": target, "start": 0.0,
                           "start_frame": 0, "end_frame": None, "end": None,
                           "length": float(file.get("duration_seconds") or 0)}],
                "removal": plan_removal(source, root[1], today=self._today()), "handed_off": True,
                "album_id": plan.get("album_id"), "root": list(root),
                "covers": [str(temp_path(conversion, 0, Path(target).with_suffix(extension)))
                           for extension in (".jpg", ".png")],
                "cue": None})
        # Every file recorded with its new path handed off to its track, before anything is written.
        try:
            with self._connect(self._database_url) as connection:
                steps = []
                for move in moves:
                    step = record_step(connection, library_id=library_id, album_key=album_key, kind=SPLIT_STEP,
                                       moves=[move], request_id=None)
                    self._file_changes.hand_off(connection, library_id, step, plan.get("album_id"), [
                        (int(move["track_id"]), str(move["parts"][0]["target"]), 0.0, str(move["source"]))])
                    steps.append(step)
        except FileChangeConflict as conflict:
            return self._failed(self._record(library_id, album_key, SPLIT_STEP, [{**moves[0], "parts": []}]),
                                str(conflict))
        from music_app.services.library_watch_suppression import suppress_library_watch_events
        from music_app.services.save_tasks import (
            acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys)

        def give_up(reason: str) -> str:
            for move in moves:
                _remove_parts(move["parts"])
            for step in steps:
                self._fail_released(library_id, step, reason)
            return reason

        reservation = acquire_structural_tag_edit_reservation(
            structural_tag_edit_resource_keys(album_key, set(sources)))
        if reservation is None:
            return give_up("The album is being saved, so its files were not converted.")
        paths = {*sources, *targets, *(str(move["parts"][0]["temp"]) for move in moves)}
        # Converted, published and the originals taken out under the album's reservation, the watcher's events for
        # its files suppressed: no save or move of the album runs between them.
        try:
            with suppress_library_watch_events(paths):
                try:
                    for move in moves:
                        self._convert_file(move, made, ffmpeg, embedded_cover(str(move["source"])))
                    for move in moves:
                        part = move["parts"][0]
                        if os.path.lexists(str(part["target"])):
                            raise FileStepFailed(f"{file_name(str(part['target']))} already exists, so the files "
                                                 "were not converted.")
                        try:
                            os.rename(str(part["temp"]), str(part["target"]))
                            part["named"] = True
                        except OSError as error:
                            raise FileStepFailed(f"{file_name(str(part['target']))} could not be named: "
                                                 f"{error.strerror or error}.") from error
                except FileStepFailed as error:
                    return give_up(str(error))
                for step, move in zip(steps, moves):
                    with self._connect(self._database_url) as connection:
                        self._file_changes.prove_handoff(connection, library_id, step)
                    self._apply_split(step, {**move, "library_id": library_id, "album_key": album_key})
        finally:
            reservation.release()
        return None

    def _convert_file(self, move: Mapping[str, object], made: str, ffmpeg: str, cover: bytes | None) -> None:
        """One file written under its temporary name by the shared converter, which checks it against its source,
        writes its tags and cover and reads them back; FileStepFailed says why not."""
        source, part = str(move["source"]), move["parts"][0]
        result = self._convert(ConversionPlan(
            step_id=str(move["conversion"]), target=made,
            sources=[SourceFile(Path(source), file_identity(Path(source)))],
            parts=[Part(0, 0, None, Path(str(part["target"])), tags=file_tags(source))],
            cover=cover), ffmpeg_executable=ffmpeg)
        if not result.ok:
            raise FileStepFailed(result.reason or f"{file_name(source)} could not be converted.")


def file_tags(source: str) -> dict[str, list[str]]:
    """Every text tag of a file that is converted whole, under the names its new file takes."""
    from music_app.services.musicbrainz_one_file_steps import album_tags

    return album_tags(source, whole_file=True)
