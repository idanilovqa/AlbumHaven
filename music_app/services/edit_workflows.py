from __future__ import annotations

from collections import ChainMap
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
import errno
import logging
import os
from threading import local
from time import perf_counter, sleep
import uuid

from music_app.services.album_exception_rule import AlbumExceptionConflict, resolve_album_exception
from music_app.services.edit_state import entry_with_repairs, put_back_tags_worker
from music_app.services.edit_tag_timings import EditTagTimingRecorder, collect_persistence_stages, persistence_stage
from music_app.services.edited_songs import check_edited_songs, file_number
from music_app.services.file_write_access import HELD_BY_ANOTHER_PROGRAM, windows_open_error
from music_app.services.held_tags import HeldTags, read_file_tags, recorded_tags
from music_app.services.media_write_reservations import REPLACED_ERROR, MediaFileChanged
from music_app.services.metadata import TagVerificationError
from music_app.services.opened_tags import OpenedTagsOfOneSave
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.tag_edit_intents_postgres import DuplicateTagEditRequest
from music_app.services.tag_edit_left_alone import (
    ANOTHER_FILE_IN_ITS_PLACE, WRITE_BROKE_OFF, file_stamp, known_stamp, same_file_stamp, stamp_of,
)
from music_app.services.scan_cache_persistence import (
    StructuralTagEditDestinationConflict,
    StructuralTagEditTracksNotCurrent,
)


_LOGGER = logging.getLogger(__name__)

JsonDict = dict[str, object]
ConfigDict = dict[str, object]
FileCache = dict[str, JsonDict]
StateDict = dict[str, object]
TrackPathSet = set[str]
RepairBuilder = Callable[[JsonDict], dict[str, str]]
AliasRepairBuilder = Callable[[JsonDict, dict[str, str] | None], dict[str, str]]
RepairWorker = Callable[[str, dict[str, str]], tuple[str, bool, list[str]]]
CacheEntryUpdater = Callable[[Path, JsonDict, dict[str, str]], JsonDict]
AlbumDictBuilder = Callable[[Mapping[str, JsonDict], Mapping[str, JsonDict], TrackPathSet, TrackPathSet, set[str]], list[JsonDict]]
AlbumMatcher = Callable[[TrackPathSet], list[JsonDict]]
ProblematicAlbumMatcher = Callable[[TrackPathSet], JsonDict | None]
AlbumStateRebuilder = Callable[[StateDict, FileCache, FileCache, TrackPathSet, set[str]], None]
SetLoader = Callable[[ConfigDict], set[str]]
SetSaver = Callable[[ConfigDict, set[str]], None]

_RESTORE_ATTEMPTS = 5
_RESTORE_RETRY_SECONDS = 0.2
_HELD_FILES_WAIT_SECONDS = 3.0


class HeldFilePatience(local):
    """How long one save still waits for files other programs hold: about 3 s per writer thread, all its files
    together. A held file met after that gets one try, so an album of them never waits file after file."""

    def __init__(self, left: float = _HELD_FILES_WAIT_SECONDS) -> None:
        self.left = left

    def pause(self, seconds: float) -> bool:
        """Wait, no longer than what is left; False once nothing is."""
        if self.left <= 0:
            return False
        seconds = min(seconds, self.left)
        self.left = round(self.left - seconds, 6)
        with persistence_stage("retry_wait"):
            sleep(seconds)
        return True


def put_back_media_tags(
    path: str,
    held: HeldTags,
    *,
    patience: HeldFilePatience,
    verified_media_write: Callable[..., AbstractContextManager[None]] | None = None,
) -> None:
    """Give a file of a failed save its own tags back, never those of another song at its path. A file that a watcher
    or player holds for a moment is tried again before it counts as failed; ``patience`` is shared by one save's
    put-backs."""
    def put_back(raw_path: str, _written: dict[str, str]) -> None:
        with nullcontext() if verified_media_write is None else verified_media_write(raw_path):
            put_back_tags_worker(raw_path, held)

    write_media_tags_retrying_transient_errors(
        put_back, path, held.written, patience=patience, before=file_stamp(path),
    )


class HeldTagsByPath(dict[str, "HeldTags | Exception"]):
    """What `read_held_tags` found, the opened tags it leaves for the writes, and how long a writer may still wait for
    held files after it: one save waits no longer for reading and writing together than for writing alone."""

    wait_left = _HELD_FILES_WAIT_SECONDS

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.opened = OpenedTagsOfOneSave()


def read_held_tags(
    repair_jobs: list[tuple[str, JsonDict, dict[str, str]]], workers: int,
    looks: Mapping[str, os.stat_result] = {},
) -> HeldTagsByPath:
    """What each file holds of the tags its job writes, read on the save's own workers before the first write. Another
    program may hold a file for a moment, so the read waits as a write does. One that stays unreadable gives its
    error: the save does not write it, as it could not put it back. ``looks``: what `check_edited_songs` saw."""
    patience = HeldFilePatience()
    found = HeldTagsByPath()

    def read(job: tuple[str, JsonDict, dict[str, str]]) -> tuple[HeldTags | Exception, float]:
        path, _entry, repairs = job
        try:
            held = write_media_tags_retrying_transient_errors(
                lambda raw_path, wanted: read_file_tags(raw_path, wanted, found.opened, looks.get(path)), path, repairs,
                patience=patience,
            )
        except Exception as exc:
            held = exc
        return held, patience.left

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for (path, _entry, _repairs), (held, left) in zip(repair_jobs, pool.map(read, repair_jobs)):
            found[path] = held
            found.wait_left = min(found.wait_left, left)
    return found


def _error_chain(exc: BaseException) -> Iterator[BaseException]:
    """The error and those it wraps, outermost first."""
    # The app's writer chains mutagen's error with "from", and mutagen wraps the OS error as MutagenError(error).
    pending, seen = [exc], set()
    while pending and len(seen) < 8:
        error = pending.pop(0)
        if error is None or id(error) in seen:
            continue
        seen.add(id(error))
        yield error
        pending[:0] = [
            error.__cause__, error.__context__, *(arg for arg in error.args[:1] if isinstance(arg, BaseException)),
        ]


CHANGED_SINCE_READ = "{} is no longer the file the library read, so nothing of this album was written."


def _is_missing_file(exc: BaseException) -> bool:
    """A file that is not on disk (cut or deleted outside the app), as the writer or mutagen reports it."""
    return any(
        isinstance(error, FileNotFoundError) or getattr(error, "errno", None) == errno.ENOENT
        for error in _error_chain(exc)
    )


def _is_replaced_file(exc: BaseException) -> bool:
    """Another file took the edited song's place after the save's check of all its files."""
    return isinstance(exc, MediaFileChanged) and not _is_missing_file(exc)


def _is_not_at_its_path(exc: BaseException) -> bool:
    return _is_missing_file(exc) or isinstance(exc, MediaFileChanged)


@contextmanager
def _failed_write_marked(path: str, before: list[float] | None) -> Iterator[None]:
    """Mark a failed write's error with what the write left behind: ``write_broke_off`` when it may have stopped after
    its first byte, ``write_finished`` when only a later step failed. ``before`` is the file's size and time as last
    read; a file is looked at only after a failure."""
    try:
        yield
    except Exception as exc:
        chain = list(_error_chain(exc))
        step = next((error for error in chain if hasattr(error, "tag_write_step")), None)
        # Only a refused open names its file: nothing was written by that step.
        refused = any(isinstance(error, OSError) and error.filename is not None for error in chain)
        exc.write_broke_off = (
            step is not None and step.tag_write_step == "save" and not refused
            and (before is None or not same_file_stamp(file_stamp(path), before))
        )
        exc.write_finished = step is not None and not step.file_unchanged and not exc.write_broke_off
        raise


def _write_broke_off(exc: BaseException) -> bool:
    return getattr(exc, "write_broke_off", False)


def _unsaved_reason(exc: BaseException) -> str:
    """Why one file was not saved, in the owner's words for Log History (no path, no raw error)."""
    if _write_broke_off(exc):
        return WRITE_BROKE_OFF
    if _is_missing_file(exc):
        return "the file is missing"
    if _is_replaced_file(exc):
        return ANOTHER_FILE_IN_ITS_PLACE
    if isinstance(exc, TagVerificationError):
        return "the file could not keep these values"
    return "the file could not be written"


def _refused_open(exc: BaseException) -> tuple[str, OSError] | None:
    """The step and error of an open that was refused while the file still held its old tags; None for anything else,
    an error in the middle of a write included."""
    if _is_missing_file(exc):
        return None
    chain = list(_error_chain(exc))
    step = next((error for error in chain if hasattr(error, "tag_write_step")), None)
    # Only an open (or a change of the file's flags) names the file in its error; a read or write does not. The
    # nearest one counts: behind it may stand the failure this write is putting right.
    refused = next((error for error in chain if isinstance(error, OSError)), None)
    if step is None or refused is None or refused.filename is None or not step.file_unchanged:
        return None
    return step.tag_write_step, refused


def write_media_tags_retrying_transient_errors(
    apply_repairs_worker: RepairWorker,
    path: str,
    values: dict[str, str],
    *,
    patience: HeldFilePatience | None = None,
    before: list[float] | None = None,
) -> tuple[str, bool, list[str]]:
    """One tag write, tried again while another program holds the file (as Windows' indexer or a virus scanner does
    right after a save, sandbox1 2026-12-06), with back-off while ``patience`` (shared by the files of one save) lasts.

    Only a refused open is repeated: nothing of the file was written then. A refused permission fails at once."""
    patience = patience or HeldFilePatience()
    pauses = [_RESTORE_RETRY_SECONDS * (2 ** attempt) for attempt in range(_RESTORE_ATTEMPTS - 1)]
    tries, waited_ms, retried_when_free, held = 0, 0.0, False, None
    while True:
        tries += 1
        try:
            with _failed_write_marked(path, before):
                written = apply_repairs_worker(path, values)
        except Exception as exc:
            refusal = _refused_open(exc)
            number = refusal and windows_open_error(path, writing=refusal[0] == "save")
            if number == 0 and not retried_when_free:
                # The holder let go between the refusal and the question.
                retried_when_free, held = True, (*refusal, number)
                continue
            if number in HELD_BY_ANOTHER_PROGRAM:
                held = (*refusal, number)
                wait_started = perf_counter()
                if pauses and patience.pause(pauses.pop(0)):
                    waited_ms += (perf_counter() - wait_started) * 1000.0
                    continue
            if held is not None:
                _log_held_file((*refusal, number) if refusal else held, "failed", tries, waited_ms)
            raise
        if held is not None:
            _log_held_file(held, "written", tries, waited_ms)
        return written


def _log_held_file(held: tuple[str, OSError, int], outcome: str, tries: int, waited_ms: float) -> None:
    """Never the error's own text: it holds the file's path. winerror 0: the file was free again when asked."""
    step, error, number = held
    _LOGGER.warning(
        "Tag write needed %d tries: %s, step=%s waited_ms=%.0f error=%s winerror=%s errno=%s",
        tries, outcome, step, waited_ms, type(error).__name__, number, error.errno,
    )


ExceptionNormalizer = Callable[[object], str]
AppEventLogger = Callable[..., None]
LogHistoryAppender = Callable[[ConfigDict, JsonDict], None]
SaveTaskCreator = Callable[[str], str]
SaveTaskFinalizer = Callable[..., None]
ExceptionOverrideSaver = Callable[[ConfigDict, str, object], str]
ExceptionOverrideBatchSaver = Callable[[ConfigDict, dict[str, object]], dict[str, str]]
StructuralTagEditPrevalidator = Callable[..., object]
StructuralTagEditReservationAcquirer = Callable[[set[str]], object]
TagEditIntentPreparer = Callable[..., str]
TagEditIntentCheckpoint = Callable[[str], None]

# The fields that place a track in its album. A save that changes one of them moves tracks between albums, so it
# is saved partly only when no unsaved file is at its path any more: a song that is there but not saved would remain
# behind as a second album.
ALBUM_IDENTITY_EDIT_FIELDS = frozenset({
    "album",
    "album_artist",
    "year",
    "edition",
    "exception_type",
    "custom_collection_name",
})

_ALLOWED_TAG_EDIT_FIELDS = {
    "artist",
    "album_artist",
    "album",
    "title",
    "genre",
    "year",
    "track_number",
    "disc_number",
    "total_discs",
    "disc_subtitle",
    "edition",
    "album_type",
    "album_rating",
    "exception_type",
    "custom_collection_name",
}


def _request_loaded_entries(file_cache: Mapping[str, JsonDict]) -> FileCache:
    """The entries a request loaded over the live cache: a request-scoped state
    overlays the selected albums' inventory as the front maps of a ChainMap
    whose last map is the live cache. The live cache itself is never walked."""
    if not isinstance(file_cache, ChainMap):
        return {}
    *overlays, live = file_cache.maps
    loaded = _request_loaded_entries(live)
    for overlay in reversed(overlays):
        loaded.update(overlay)
    return loaded


def _album_log_context(album: JsonDict) -> dict[str, object]:
    return {
        "artist": str(album.get("album_artist") or ""),
        "album": str(album.get("name") or album.get("album") or ""),
    }


def track_names_for_refusal(album: Mapping[str, object], paths: Iterable[str]) -> list[str]:
    """Each path's track title from the request's album, or the album's name: never the path."""
    titles = {
        str(track.get("path") or "").strip(): str(track.get("title") or "").strip()
        for track in album.get("tracks") or [] if isinstance(track, Mapping)
    }
    fallback = str(album.get("name") or album.get("title") or "").strip() or "this album"
    return sorted({titles.get(path) or fallback for path in paths})


def tracks_not_in_library_text(names: Iterable[str]) -> str:
    """The refusal for tracks the library no longer holds. The failed-save alert shows this text."""
    return "These tracks are no longer in the library: " + ", ".join(names) + ". Reload the album and try again."


def _record_tag_edit_failure(
    *,
    album: JsonDict,
    paths: list[str] | set[str],
    error_text: str,
    config: ConfigDict,
    logger: object,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    reasons: Mapping[str, str] | None = None,
) -> JsonDict:
    files = sorted({str(path or "") for path in paths if str(path or "")})
    log_entry = {
        "id": uuid.uuid4().hex,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": "Tag edit failed",
        **_album_log_context(album),
        "file_count": len(files),
        "files": files,
        # Log History shows only file names (owner, 2026-12-07); the paths stay in the server log.
        "file_names": [PureWindowsPath(path).name for path in files],
        "error": error_text,
    }
    if reasons:
        # EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): Log History says which tracks did not save and why.
        log_entry["failed_files"] = [
            {"name": PureWindowsPath(path).name, "reason": reasons[path]} for path in files if path in reasons
        ]
    try:
        append_log_history(config, log_entry)
    except Exception:
        pass
    try:
        log_app_event(
            config,
            logger,
            "Tag edit failed",
            level="error",
            files=files,
            error=error_text,
            **_album_log_context(album),
        )
    except Exception:
        pass
    return {"ok": False, "error": error_text, "log_entry": log_entry}


def _log_intent_checkpoint_failure(
    log_app_event: AppEventLogger,
    config: ConfigDict,
    logger: object,
    album: JsonDict,
    intent_id: str,
    paths: list[str],
    event: str,
    error: str,
) -> None:
    """A durable-intent checkpoint that failed after the media writes: logged, never failing the save."""
    try:
        log_app_event(
            config, logger, event, level="error", history=True, tag_edit_intent_id=intent_id, files=paths,
            error=error, **_album_log_context(album),
        )
    except Exception:
        log_exception = getattr(logger, "exception", None)
        if callable(log_exception):
            try:
                log_exception("%s intent_id=%s files=%s error=%s", event, intent_id, paths, error)
            except Exception:
                pass


def _refuse_replaced_songs(
    reservation: object | None,
    entries: Mapping[str, JsonDict],
    *,
    album: JsonDict,
    tracks: Mapping[str, JsonDict],
    workers: int,
    looks: dict[str, os.stat_result] | None = None,
    **failure_options,
) -> tuple[dict[str, tuple[int, int] | None], JsonDict | None]:
    """Before a save's first write: the checked files' numbers, and the logged refusal when any path holds another
    song than the one edited. Then nothing of the save is written: its values were made for the songs as they lay."""
    checked, replaced, stale = check_edited_songs(
        entries, tracks, getattr(reservation, "stored_identity", None), workers=workers, looks=looks,
    )
    read_again = getattr(reservation, "read_again", None)
    if read_again is not None:
        for path in replaced or stale:
            read_again(path)
    if not replaced:
        songs_checked = getattr(reservation, "songs_checked", None)
        if songs_checked is not None:
            songs_checked(checked)
        return checked, None
    refusal = _record_tag_edit_failure(
        album=album, paths=replaced, error_text=REPLACED_ERROR,
        reasons=dict.fromkeys(replaced, ANOTHER_FILE_IN_ITS_PLACE), **failure_options,
    )
    return checked, {**refusal, "code": "file_replaced"}


def _corrected_since_read(
    repair_jobs: list[tuple[str, JsonDict, dict[str, str]]], looks: Mapping[str, os.stat_result], workers: int,
) -> set[str]:
    """The files whose text another program changed since the library read them, to something else than the repair
    would write: that correction stays. Only a file with another size or time than the library's, or whose size or
    time the library does not hold, is read; `looks` holds what the song check's one look at each file found,
    and no file is looked at again for this."""
    from music_app.services.metadata import read_metadata_for_file

    def corrected(job: tuple[str, JsonDict, dict[str, str]]) -> bool:
        path, entry, repairs = job
        found = looks.get(path)
        if found is None or same_file_stamp(known_stamp(entry), stamp_of(found)):
            return False
        try:
            current = read_metadata_for_file(Path(path))
        except OSError:
            return False  # its write reports it
        return any(
            str(current.get(field) or "").strip() not in (str(entry.get(field) or "").strip(), repairs[field].strip())
            for field in repairs.keys() & {"album", "album_artist", "artist", "title"}
        )

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return {job[0] for job, changed in zip(repair_jobs, pool.map(corrected, repair_jobs)) if changed}


def _changed_since_approval(
    repair_jobs: list[tuple[str, JsonDict, dict[str, str]]], approved_over: Mapping[str, Mapping[str, object]],
    workers: int,
) -> tuple[list[str], dict[str, list[float]]]:
    """The files that no longer hold what their changes were approved over, by their tags: another program may keep a
    file's size and time. And each read file's size and time at that reading."""
    from music_app.services.edited_songs import tags_changed
    from music_app.services.metadata import read_metadata_for_file

    def look(job: tuple[str, JsonDict, dict[str, str]]) -> tuple[str, bool, list[float] | None]:
        path, _entry, repairs = job
        try:
            current = read_metadata_for_file(Path(path))
        except OSError:
            return path, False, None  # its write reports it
        return path, tags_changed(current, approved_over[path], repairs), known_stamp(current)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        looked = list(pool.map(look, [job for job in repair_jobs if job[0] in approved_over]))
    return ([path for path, changed, _stamp in looked if changed],
            {path: stamp for path, _changed, stamp in looked if stamp})


def _unchanged_since(stamps: Mapping[str, list[float]], verified_media_write):
    """``verified_media_write`` for files whose tags were compared: one changed since then is left alone."""
    @contextmanager
    def write(path: str) -> Iterator[None]:
        with nullcontext() if verified_media_write is None else verified_media_write(path):
            if path in stamps and not same_file_stamp(file_stamp(path), stamps[path]):
                raise MediaFileChanged(ANOTHER_FILE_IN_ITS_PLACE)
            yield

    return write


def _write_media_tags(
    apply_repairs_worker, verified_media_write, raw_path, entry, repairs, held, file_stages=None, patience=None,
    opened=None,
):
    """Write one file's tags; under a media-write reservation, only while the checked file lies at the path
    (design 2026-12-08, section 4). A file that could not be read before (``held`` is its error) is not written.
    ``file_stages`` takes the time of each step, a failed write's too; ``opened`` holds the tags the read opened."""
    def write(path, values):
        # Each try opens the file and compares its identity afresh.
        with nullcontext() if verified_media_write is None else verified_media_write(raw_path):
            return apply_repairs_worker(path, values)

    if isinstance(held, Exception):
        # The check first: a file that is gone has to be looked for again.
        with nullcontext() if verified_media_write is None else verified_media_write(raw_path):
            raise held
    started_at = perf_counter()
    with collect_persistence_stages() as stages, nullcontext() if opened is None else opened.handed_over(raw_path):
        try:
            return write_media_tags_retrying_transient_errors(
                write, raw_path, repairs, patience=patience, before=known_stamp(entry),
            )
        finally:
            if file_stages is not None:
                file_stages.append({**stages, "total": (perf_counter() - started_at) * 1000.0})


def _run_edit_jobs(
    *,
    album: JsonDict,
    repair_jobs: list[tuple[str, JsonDict, dict[str, str]]],
    config: ConfigDict,
    logger: object,
    apply_repairs_worker: RepairWorker,
    update_cache_entry_after_repairs: CacheEntryUpdater,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    updated_file_cache: FileCache,
    action_name: str,
    failure_prefix: str,
    edit_write_workers: int,
    keep_saved_files: Callable[[BaseException], bool] | None = None,
    held_tags: HeldTagsByPath,
    verified_media_write: Callable[..., AbstractContextManager[None]] | None = None,
    compared: Mapping[str, list[float]] | None = None,
    file_stages: list[dict[str, float]] | None = None,
    left_alone: dict[str, str] | None = None,
) -> tuple[list[JsonDict], list[str], JsonDict | None]:
    """Write every job's tags; ``held_tags``: what `read_held_tags` found before; ``compared``: the size and time
    of the files whose tags were compared, each written only while it has them. A failure puts every written file
    back and returns the logged failure. When ``keep_saved_files`` accepts every failure and some file was saved, only
    the failed files are put back: the saved files are returned as changed and the logged failure has the
    "partially_saved" outcome and its ``unsaved_tracks``."""
    skipped_files: list[str] = []
    if not repair_jobs:
        return [], skipped_files, None

    future_map = {}
    completed_changes: list[tuple[int, str, JsonDict, dict[str, str], list[str]]] = []
    failures: list[tuple[int, str, Exception]] = []
    patience = HeldFilePatience(held_tags.wait_left)
    # For the write alone: a file to put back has changed since, by this save's own write.
    write_if_unchanged = _unchanged_since(compared, verified_media_write) if compared else verified_media_write
    with ThreadPoolExecutor(max_workers=edit_write_workers) as executor:
        for job_index, (raw_path, entry, repairs) in enumerate(repair_jobs):
            future = executor.submit(
                _write_media_tags, apply_repairs_worker, write_if_unchanged, raw_path, entry, repairs,
                held_tags[raw_path], file_stages, patience, held_tags.opened,
            )
            future_map[future] = (job_index, raw_path, entry, repairs)

        for future in as_completed(future_map):
            job_index, raw_path, entry, repairs = future_map[future]
            try:
                _path, changed, changed_fields = future.result()
            except Exception as exc:
                failures.append((job_index, raw_path, exc))
                if isinstance(exc, TagVerificationError) or getattr(exc, "write_finished", False):
                    # The writer saved before it read back: the file may hold the new values, so it is put back too.
                    completed_changes.append((job_index, raw_path, entry, repairs, sorted(repairs)))
                continue

            requested_fields = set(repairs)
            committed_fields = {
                str(field or "") for field in changed_fields if str(field or "")
            }
            missing_fields = sorted(requested_fields - committed_fields)
            unexpected_fields = sorted(committed_fields - requested_fields)
            if not changed or missing_fields or unexpected_fields:
                mismatch_parts = []
                if missing_fields:
                    mismatch_parts.append("missing fields " + ", ".join(missing_fields))
                if unexpected_fields:
                    mismatch_parts.append(
                        "unexpected fields " + ", ".join(unexpected_fields)
                    )
                if not changed and not mismatch_parts:
                    mismatch_parts.append("writer reported no committed changes")
                failures.append(
                    (
                        job_index,
                        raw_path,
                        TagVerificationError("; ".join(mismatch_parts)),
                    )
                )
                if committed_fields:
                    completed_changes.append(
                        (job_index, raw_path, entry, repairs, sorted(committed_fields))
                    )
                continue
            completed_changes.append(
                (job_index, raw_path, entry, repairs, changed_fields)
            )

    if failures:
        failed_paths = {path for _index, path, _exc in failures}
        reasons = {path: _unsaved_reason(exc) for _index, path, exc in failures}
        # Nothing is written into a file whose write broke off: its old tags would go over moved audio.
        unfinished = {} if left_alone is None else left_alone
        unfinished.update({path: reasons[path] for _index, path, exc in failures if _write_broke_off(exc)})
        compensation_failures = [f"{path}: {reasons[path]}" for path in sorted(unfinished)]
        restore_patience = HeldFilePatience()

        def put_back(changes) -> None:
            for _job_index, raw_path, _entry, _repairs, _changed_fields in sorted(changes):
                try:
                    put_back_media_tags(
                        raw_path, held_tags[raw_path],
                        patience=restore_patience, verified_media_write=verified_media_write,
                    )
                except Exception as exc:
                    compensation_failures.append(f"{raw_path}: {exc}")
                    if _write_broke_off(exc):
                        unfinished[raw_path] = reasons[raw_path] = _unsaved_reason(exc)

        # EDIT-TAGS-PARTIAL-SAVE (owner decision, 2026-12-08): save the tracks that can be saved. A failed file
        # that cannot be put back fails the whole batch, as before, so the library never holds unknown values.
        put_back(change for change in completed_changes if change[1] in failed_paths)
        partial = (
            keep_saved_files is not None
            and all(keep_saved_files(exc) for _index, _path, exc in failures)
            and not compensation_failures
            and len(failed_paths) < len(repair_jobs)
        )
        if not partial:
            put_back(change for change in completed_changes if change[1] not in failed_paths)

        _job_index, failed_path, failure = min(failures)
        error_text = f"{failure_prefix} {failed_path}: {failure}"
        if compensation_failures:
            error_text += (
                "; media compensation also failed: "
                + "; ".join(compensation_failures)
            )
        failure_payload = _record_tag_edit_failure(
            album=album,
            paths=failed_paths | set(unfinished),
            error_text=error_text,
            config=config,
            logger=logger,
            append_log_history=append_log_history,
            log_app_event=log_app_event,
            reasons=reasons,
        )
        entries = {raw_path: entry for raw_path, entry, _repairs in repair_jobs}
        if partial:
            failure_payload["edit_outcome"] = "partially_saved"
            failure_payload["unsaved_tracks"] = [
                {"path": path, **_track_shown_as(path, entries[path]), "reason": reasons[path]}
                for path in sorted(failed_paths)
            ]
            completed_changes = [change for change in completed_changes if change[1] not in failed_paths]
            return _keep_completed_changes(
                completed_changes, updated_file_cache, update_cache_entry_after_repairs,
            ), skipped_files, failure_payload
        failure_payload["edit_outcome"] = "recovery_pending" if compensation_failures else "failed_rolled_back"
        # The page says why by this stage (owner, 2026-11-22); the path and raw error stay in the log entry.
        # "media_write" (shown as "Read-only files") is a file that could not be written; a file that was
        # written but does not hold the value read back is "media_verification" (2026-12-06: the year 200).
        # EDIT-TAGS-MISSING-FILE (owner, 2026-12-07): a file cut before Apply is "missing", never "read-only",
        # and the page counts the files that could not be saved.
        missing_paths = [path for _index, path, exc in failures if _is_missing_file(exc)]
        if unfinished:
            _name_unfinished_tracks(failure_payload, unfinished, entries)
        elif any(_is_replaced_file(exc) for _index, _path, exc in failures):
            failure_payload.update(code="file_replaced", error=REPLACED_ERROR)
        elif missing_paths:
            failure_payload["failure_stage"] = "media_missing"
            failure_payload["failed_file_count"] = len(missing_paths)
        else:
            failure_payload["failure_stage"] = (
                "media_verification" if isinstance(failure, TagVerificationError) else "media_write"
            )
        return [], [], failure_payload

    return _keep_completed_changes(
        completed_changes, updated_file_cache, update_cache_entry_after_repairs,
    ), skipped_files, None


def _track_shown_as(path: str, entry: JsonDict) -> JsonDict:
    return {"title": str(entry.get("title") or ""), "file_name": PureWindowsPath(path).name}


def _name_unfinished_tracks(failure_payload: JsonDict, paths: Iterable[str], entries: Mapping[str, JsonDict]) -> None:
    """The page names the files whose write broke off: the person has to check that each still plays."""
    failure_payload["failure_stage"] = "media_unfinished"
    failure_payload["unfinished_tracks"] = [_track_shown_as(path, entries[path]) for path in sorted(paths)]


def _keep_completed_changes(
    completed_changes: list[tuple[int, str, JsonDict, dict[str, str], list[str]]],
    updated_file_cache: FileCache,
    update_cache_entry_after_repairs: CacheEntryUpdater,
) -> list[JsonDict]:
    changed_files: list[JsonDict] = []
    for _job_index, raw_path, entry, repairs, changed_fields in sorted(
        completed_changes
    ):
        applied_repairs = {
            field: repairs[field]
            for field in changed_fields
            if field in repairs
        }
        updated_file_cache[raw_path] = update_cache_entry_after_repairs(
            Path(raw_path),
            entry,
            applied_repairs,
        )
        changed_files.append({
            "path": raw_path,
            "fields": changed_fields,
        })
    return changed_files


def handle_repair_album_request(
    *,
    payload: JsonDict,
    album: JsonDict,
    requested_track_paths: TrackPathSet,
    config: ConfigDict,
    logger: object,
    get_state: Callable[[], StateDict],
    create_save_task: SaveTaskCreator,
    queue_finalize_save_task: SaveTaskFinalizer,
    build_text_repairs_for_entry: RepairBuilder,
    build_artist_alias_repairs_for_entry: AliasRepairBuilder,
    build_disc_marker_repairs_for_entry: RepairBuilder,
    apply_repairs_worker: RepairWorker,
    update_cache_entry_after_repairs: CacheEntryUpdater,
    build_affected_album_dicts: AlbumDictBuilder,
    find_problematic_album_by_track_paths: ProblematicAlbumMatcher,
    find_albums_by_track_paths: AlbumMatcher,
    rebuild_affected_albums_in_state: AlbumStateRebuilder,
    load_ignored_repair_keys: SetLoader,
    save_ignored_repair_keys: SetSaver,
    load_separate_release_keys: SetLoader,
    save_separate_release_keys: SetSaver,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    structural_edit_fields: set[str],
    edit_write_workers: int,
    structural_tag_edit_reservation: object | None = None,
) -> JsonDict | tuple[JsonDict, int]:
    selected_rows = payload.get("selected_rows")
    if not isinstance(selected_rows, list):
        return {"ok": False, "error": "No selected repairs were provided"}, 400
    ignored_rows = payload.get("ignored_rows")
    if not isinstance(ignored_rows, list):
        ignored_rows = []
    separate_release_rows = payload.get("separate_release_keys")
    if not isinstance(separate_release_rows, list):
        separate_release_rows = []

    selected_row_keys = {str(value).strip() for value in selected_rows if str(value).strip()}
    ignored_row_keys_to_save = {str(value).strip() for value in ignored_rows if str(value).strip()}
    separate_release_keys_to_save = {str(value).strip() for value in separate_release_rows if str(value).strip()}
    if ignored_row_keys_to_save:
        return {
            "ok": False,
            "error": (
                "Problem exclusions must use the dedicated problem exclusion API"
            ),
        }, 400

    if not selected_row_keys:
        if separate_release_keys_to_save:
            existing_separate = load_separate_release_keys(config)
            existing_separate.update(separate_release_keys_to_save)
            save_separate_release_keys(config, existing_separate)
            st = get_state()
            st["separate_release_keys"] = existing_separate
            file_cache = st.get("file_cache", {}) or {}
            rebuild_affected_albums_in_state(st, file_cache, file_cache, requested_track_paths, existing_separate)
            log_app_event(
                config,
                logger,
                "Release exception created",
                level="info",
                history=True,
                separate_release_keys=sorted(separate_release_keys_to_save),
            )
        if separate_release_keys_to_save:
            return {
                "ok": True,
                "changed_files": [],
                "skipped_files": [],
                "changed_count": 0,
                "updated_problematic_album": find_problematic_album_by_track_paths(requested_track_paths),
                "updated_albums": find_albums_by_track_paths(requested_track_paths),
                "requires_view_refresh": bool(separate_release_keys_to_save),
            }
        return {"ok": False, "error": "No repairs were selected"}, 400

    tracks = album.get("tracks")
    st = get_state()
    file_cache = st.get("file_cache", {}) or {}
    relation_views = st.get("relation_views", {}) or {}
    alias_to_canonical = relation_views.get("alias_to_canonical", {}) or {}
    # Only the repaired tracks' entries change; the library cache is never copied.
    updated_entries: FileCache = {}
    repair_jobs: list[tuple[str, JsonDict, dict[str, str]]] = []
    skipped_files: list[str] = []
    seen_paths: set[str] = set()

    for track in tracks:
        if not isinstance(track, dict):
            continue
        raw_path = str(track.get("path") or "")
        if not raw_path or raw_path in seen_paths:
            continue
        seen_paths.add(raw_path)

        entry = file_cache.get(raw_path)
        if not isinstance(entry, dict):
            skipped_files.append(raw_path)
            continue

        all_repairs = build_text_repairs_for_entry(entry)
        all_repairs.update(build_artist_alias_repairs_for_entry(entry, alias_to_canonical))
        repairs = {
            field: value
            for field, value in all_repairs.items()
            if f"{raw_path}::{field}" in selected_row_keys
        }
        if f"{raw_path}::album_disc_marker" in selected_row_keys:
            repairs.update(build_disc_marker_repairs_for_entry(entry))
        if not repairs:
            skipped_files.append(raw_path)
            continue
        repair_jobs.append((raw_path, entry, repairs))

    # The repairs were worked out from these entries just now, not on the page. A repair keeps no record that names
    # its files, so a reservation without stored numbers has nothing to look at them for.
    knows_numbers = getattr(structural_tag_edit_reservation, "stored_identity", None) is not None
    entries_to_write = {path: entry for path, entry, _repairs in repair_jobs} if knows_numbers else {}
    looks: dict[str, os.stat_result] = {}
    _checked, refusal = _refuse_replaced_songs(
        structural_tag_edit_reservation, entries_to_write, album=album, tracks={}, workers=edit_write_workers,
        looks=looks,
        config=config, logger=logger, append_log_history=append_log_history, log_app_event=log_app_event,
    )
    if refusal is not None:
        return refusal, 409
    corrected = _corrected_since_read(repair_jobs, looks, edit_write_workers)
    repair_jobs = [job for job in repair_jobs if job[0] not in corrected]
    read_again = getattr(structural_tag_edit_reservation, "read_again", None)
    for path in sorted(corrected):
        skipped_files.append(path)
        if read_again is not None:
            read_again(path)

    held_tags = read_held_tags(repair_jobs, edit_write_workers, looks)
    changed_files, job_skipped_files, job_error = _run_edit_jobs(
        album=album,
        repair_jobs=repair_jobs,
        config=config,
        logger=logger,
        apply_repairs_worker=apply_repairs_worker,
        update_cache_entry_after_repairs=update_cache_entry_after_repairs,
        append_log_history=append_log_history,
        log_app_event=log_app_event,
        updated_file_cache=updated_entries,
        action_name="Tag repair failed",
        failure_prefix="Failed to repair",
        edit_write_workers=edit_write_workers,
        held_tags=held_tags,
        verified_media_write=getattr(structural_tag_edit_reservation, "verified_media_write", None),
    )
    if job_error is not None:
        return job_error, 500
    skipped_files.extend(job_skipped_files)
    if not changed_files and not separate_release_keys_to_save:
        return {"ok": False, "error": "Nothing was repaired. No file was changed."}, 409

    separate_release_keys = set(st.get("separate_release_keys") or load_separate_release_keys(config))
    if separate_release_keys_to_save:
        separate_release_keys.update(separate_release_keys_to_save)
        save_separate_release_keys(config, separate_release_keys)
        st["separate_release_keys"] = separate_release_keys
        log_app_event(
            config,
            logger,
            "Release exception created",
            level="info",
            history=True,
            separate_release_keys=sorted(separate_release_keys_to_save),
        )

    changed_paths = {str(item.get("path") or "") for item in changed_files if str(item.get("path") or "")}
    changed_field_names = {
        str(field or "")
        for item in changed_files
        for field in item.get("fields", [])
        if str(field or "")
    }
    requires_view_refresh = bool(separate_release_keys_to_save or (changed_field_names & structural_edit_fields))
    updated_albums = build_affected_album_dicts(
        file_cache,
        ChainMap(updated_entries, file_cache),
        requested_track_paths,
        changed_paths or requested_track_paths,
        separate_release_keys,
    )
    task_id = ""
    if changed_files:
        task_id = create_save_task("repair-tags")
        queue_finalize_save_task(
            task_id=task_id,
            config=config,
            logger=logger,
            updated_file_cache=dict(updated_entries),
            previous_file_cache={path: dict(file_cache[path]) for path in changed_paths},
            changed_paths=set(changed_paths),
            requested_track_paths=set(requested_track_paths),
            separate_release_keys=set(separate_release_keys),
            changed_field_names=set(changed_field_names),
            held_tags=held_tags,
            log_entry={
                "id": uuid.uuid4().hex,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "action": "Tags repaired",
                **_album_log_context(album),
                "file_count": len(changed_paths),
                "files": sorted(changed_paths),
            },
            **({"structural_tag_edit_reservation": structural_tag_edit_reservation}
               if structural_tag_edit_reservation is not None else {}),
        )

    return {
        "ok": True,
        "changed_files": changed_files,
        "skipped_files": skipped_files,
        "changed_count": len(changed_files),
        "updated_album": updated_albums[0] if updated_albums else None,
        "updated_albums": updated_albums,
        "updated_problematic_album": None,
        "requires_view_refresh": requires_view_refresh,
        "save_task_id": task_id,
    }


def handle_edit_tags_request(
    *,
    acquire_structural_tag_edit_reservation: (
        StructuralTagEditReservationAcquirer | None
    ) = None,
    structural_tag_edit_resource_keys: set[str] | None = None,
    structural_tag_edit_reservation: object | None = None,
    **workflow_options,
) -> JsonDict | tuple[JsonDict, int]:
    reservation = structural_tag_edit_reservation
    if (
        reservation is None
        and acquire_structural_tag_edit_reservation is not None
    ):
        reservation = acquire_structural_tag_edit_reservation(
            set(structural_tag_edit_resource_keys or set())
        )
    try:
        result = _handle_edit_tags_request_after_reservation(
            structural_tag_edit_reservation=reservation,
            **workflow_options,
        )
        result_payload = result[0] if isinstance(result, tuple) else result
        if (
            reservation is not None
            and isinstance(result_payload, dict)
            and str(result_payload.get("save_task_id") or "").strip()
        ):
            reservation = None
        return result
    finally:
        if reservation is not None:
            release = getattr(reservation, "release", None)
            if callable(release):
                release()


def _handle_edit_tags_request_after_reservation(
    *,
    album: JsonDict,
    updates: JsonDict,
    requested_track_paths: TrackPathSet,
    config: ConfigDict,
    logger: object,
    get_state: Callable[[], StateDict],
    create_save_task: SaveTaskCreator,
    queue_finalize_save_task: SaveTaskFinalizer,
    apply_repairs_worker: RepairWorker,
    update_cache_entry_after_repairs: CacheEntryUpdater,
    build_affected_album_dicts: AlbumDictBuilder,
    load_separate_release_keys: SetLoader,
    normalize_exception_value: ExceptionNormalizer,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    structural_edit_fields: set[str],
    edit_write_workers: int,
    save_track_exception_override: ExceptionOverrideSaver,
    save_track_exception_overrides: ExceptionOverrideBatchSaver | None = None,
    prevalidate_structural_tag_edit: StructuralTagEditPrevalidator | None = None,
    structural_tag_edit_reservation: object | None = None,
    prepare_tag_edit_intent: TagEditIntentPreparer | None = None,
    mark_tag_edit_files_verified: TagEditIntentCheckpoint | None = None,
    narrow_tag_edit_intent: Callable[[str, list[str]], None] | None = None,
    settle_failed_tag_edit_intent: Callable[[str, dict[str, str]], None] | None = None,
    validate_proposals: Callable | None = None,
    all_or_nothing: bool = False,
    approved_over: Mapping[str, Mapping[str, object]] | None = None,
    check_rating_choice: Callable[[JsonDict], object] | None = None,
    album_rating_writer: object | None = None,
    reservation_wait_ms: float = 0.0,
    request_phases_ms: Mapping[str, float] | None = None,
) -> JsonDict | tuple[JsonDict, int]:
    from music_app.services.edit_tags_album_rating import parse_album_rating

    validation_started = perf_counter()
    st = get_state()
    if validate_proposals is not None:
        try:
            updates = validate_proposals(st, updates)
        except (ValueError, OSError, RuntimeError):
            return {"ok": False, "error": "Suggestions changed or could not be verified. Refresh and try again.", "proposal_status": "stale"}, 409
    file_cache = st.get("file_cache", {}) or {}
    # Only the edited tracks' entries change; the library cache is never copied.
    updated_entries: FileCache = {}
    updated_file_cache = ChainMap(updated_entries, file_cache)
    repair_jobs: list[tuple[str, JsonDict, dict[str, str]]] = []
    skipped_files: list[str] = []
    exception_updates: list[tuple[str, JsonDict, dict[str, str]]] = []
    # The typed Album Rating, by track: this account's app rating, never a file tag (edit_tags_album_rating).
    rating_updates: dict[str, int | None] = {}

    for raw_path, raw_edits in updates.items():
        path = str(raw_path or "")
        if not path or not isinstance(raw_edits, dict):
            continue
        if "album_rating" in raw_edits:
            # Rates the track's album; it needs no file entry.
            try:
                rating_updates[path] = parse_album_rating(raw_edits["album_rating"])
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}, 400

        entry = file_cache.get(path)
        if not isinstance(entry, dict):
            if path not in rating_updates:
                skipped_files.append(path)
            continue

        repairs: dict[str, str] = {}
        app_owned_updates: dict[str, str] = {}
        for field, value in raw_edits.items():
            field_name = str(field or "")
            if field_name not in _ALLOWED_TAG_EDIT_FIELDS or field_name == "album_rating":
                continue
            text_value = normalize_exception_value(value) if field_name == "exception_type" else str(value or "").strip()
            current_value = str(entry.get(field_name) or "").strip()
            if text_value != current_value:
                if field_name in {"exception_type", "custom_collection_name"}:
                    app_owned_updates[field_name] = text_value
                else:
                    repairs[field_name] = text_value

        try:
            resolve_album_exception(
                entry, repairs, app_owned_updates, normalize_exception=normalize_exception_value,
            )
        except AlbumExceptionConflict as exc:
            return {"ok": False, "error": str(exc)}, 400

        if app_owned_updates:
            effective_exception = normalize_exception_value(
                app_owned_updates.get("exception_type", entry.get("exception_type"))
            )
            effective_collection_name = str(
                app_owned_updates.get(
                    "custom_collection_name",
                    entry.get("custom_collection_name"),
                )
                or ""
            ).strip()
            if effective_exception == "Custom Collection" and not effective_collection_name:
                return {"ok": False, "error": "Custom Collection name is required."}, 400
            if (
                "custom_collection_name" in raw_edits
                or effective_exception == "Custom Collection"
                or str(entry.get("custom_collection_name") or "").strip()
            ):
                app_owned_updates = {
                    "exception_type": effective_exception,
                    "custom_collection_name": (
                        effective_collection_name
                        if effective_exception == "Custom Collection"
                        else ""
                    ),
                }
            else:
                app_owned_updates = {"exception_type": effective_exception}
            exception_updates.append((path, entry, app_owned_updates))

        if not repairs and not app_owned_updates:
            if path not in rating_updates:
                skipped_files.append(path)
            continue
        if repairs:
            repair_jobs.append((path, entry, repairs))

    if rating_updates and album_rating_writer is None:
        return {"ok": False, "error": "Sign in to rate albums."}, 403
    # A save that changes only the album rating reads no album and writes no file.
    rating_only = bool(rating_updates) and not repair_jobs and not exception_updates

    shown_tracks = {
        str(track.get("path") or ""): track for track in album.get("tracks") or [] if isinstance(track, dict)
    }
    looks: dict[str, os.stat_result] = {}
    checked_songs, refusal = _refuse_replaced_songs(
        structural_tag_edit_reservation,
        {path: entry for path, entry, _values in (*repair_jobs, *exception_updates)},
        album=album, tracks=shown_tracks, workers=edit_write_workers, looks=looks,
        config=config, logger=logger, append_log_history=append_log_history, log_app_event=log_app_event,
    )
    if refusal is not None:
        return refusal, 409

    compared: dict[str, list[float]] = {}
    if approved_over:
        changed_paths, compared = _changed_since_approval(repair_jobs, approved_over, edit_write_workers)
        if changed_paths:
            read_again = getattr(structural_tag_edit_reservation, "read_again", None)
            for path in changed_paths if read_again is not None else ():
                read_again(path, by_its_tags=True)
            refusal = _record_tag_edit_failure(
                album=album, paths=changed_paths, error_text=CHANGED_SINCE_READ.format(
                    PureWindowsPath(changed_paths[0]).name),
                config=config, logger=logger, append_log_history=append_log_history, log_app_event=log_app_event,
            )
            return {**refusal, "code": "tags_changed", "changed_files": changed_paths}, 409

    if prevalidate_structural_tag_edit is not None and (repair_jobs or exception_updates):
        prospective_entries: FileCache = {}
        prospective_changed_paths: set[str] = set()
        prospective_changed_fields: set[str] = set()
        for raw_path, entry, repairs in repair_jobs:
            prospective_entries[raw_path] = entry_with_repairs(entry, repairs)
            if raw_path in looks:  # the song check's look at the file; none is spent on a file not yet written
                prospective_entries[raw_path].update(zip(("size", "mtime"), stamp_of(looks[raw_path])))
            prospective_changed_paths.add(raw_path)
            prospective_changed_fields.update(repairs)
        for raw_path, entry, overrides in exception_updates:
            prospective_entries[raw_path] = {
                **prospective_entries.get(raw_path, entry),
                **overrides,
            }
            prospective_changed_paths.add(raw_path)
            prospective_changed_fields.update(overrides)
        try:
            prevalidate_structural_tag_edit(
                changed_paths=prospective_changed_paths,
                previous_file_entries=file_cache,
                updated_file_entries=prospective_entries,
                changed_field_names=prospective_changed_fields,
            )
        except (StructuralTagEditDestinationConflict, OrderedCoverSelectionConflict) as exc:
            failure_payload = _record_tag_edit_failure(
                album=album,
                paths=prospective_changed_paths,
                error_text=str(exc),
                config=config,
                logger=logger,
                append_log_history=append_log_history,
                log_app_event=log_app_event,
            )
            return failure_payload, 409
        except StructuralTagEditTracksNotCurrent as exc:
            # The same refusal, in the same words, as the request's own check for tracks the library lost.
            failure_payload = _record_tag_edit_failure(
                album=album,
                paths=prospective_changed_paths,
                error_text=tracks_not_in_library_text(track_names_for_refusal(album, exc.paths)),
                config=config,
                logger=logger,
                append_log_history=append_log_history,
                log_app_event=log_app_event,
            )
            return {**failure_payload, "code": "tracks_not_in_library"}, 409
        except Exception as exc:
            failure_payload = _record_tag_edit_failure(
                album=album,
                paths=prospective_changed_paths,
                error_text=str(exc),
                config=config,
                logger=logger,
                append_log_history=append_log_history,
                log_app_event=log_app_event,
            )
            return failure_payload, 500

    exception_values_by_path = {
        path: dict(override_payload)
        for path, _entry, override_payload in exception_updates
    }
    repairs_by_path = {
        path: dict(repairs)
        for path, _entry, repairs in repair_jobs
    }
    # Right before anything is journaled or written: a save that joins albums rated differently asks which
    # rating to keep (409), and a choice made on ratings that have changed since asks again.
    from music_app.services.edit_tags_rating_choice import without_unsaved

    rating_choice = None
    rating_question_started = perf_counter()
    if check_rating_choice is not None:
        from music_app.services.rating_choice import RatingChoiceRequired

        try:
            rating_choice = check_rating_choice(updates)
        except RatingChoiceRequired as exc:
            return {"ok": False, **exc.payload}, 409
    rating_question_ms = (perf_counter() - rating_question_started) * 1000.0
    held_tags = read_held_tags(repair_jobs, edit_write_workers, looks)
    verified_media_write = getattr(structural_tag_edit_reservation, "verified_media_write", None)
    tag_edit_intent_id = ""
    intent_prepare_ms = 0.0
    if prepare_tag_edit_intent is not None:
        intent_changes: list[dict[str, object]] = []
        for raw_path in updates:
            path = str(raw_path or "")
            entry = file_cache.get(path)
            if not isinstance(entry, dict):
                continue
            requested_values = dict(repairs_by_path.get(path, {}))
            if path in exception_values_by_path:
                requested_values.update(exception_values_by_path[path])
            if not requested_values:
                continue
            old_values = {
                field: str(
                    (entry.get("release_date") or entry.get("year") or "")
                    if field == "year"
                    else (entry.get(field) or "")
                ).strip()
                for field in requested_values
            }
            intent_changes.append(
                {
                    "path": path,
                    "old_values": old_values,
                    "requested_values": requested_values,
                    # After a stop it tells which files' writes had begun.
                    "file_before": known_stamp(entry) if path in repairs_by_path else None,
                    # And whether the file at the path is still the one it wrote.
                    "file_number": file_number(checked_songs.get(path)),
                    # What a start after a stop puts back.
                    **({"held_tags": tags} if (tags := recorded_tags(held_tags.get(path))) else {}),
                }
            )
        if intent_changes:
            intent_prepare_started = perf_counter()
            try:
                tag_edit_intent_id = str(
                    prepare_tag_edit_intent(changes=intent_changes) or ""
                ).strip()
                if not tag_edit_intent_id:
                    raise RuntimeError("Tag edit intent persistence returned no intent ID.")
            except DuplicateTagEditRequest:
                # A resent save the server already received: the first request finishes it.
                return {"ok": False, "code": "duplicate_request", "error": "This save was already received."}, 409
            except Exception as exc:
                failure_payload = _record_tag_edit_failure(
                    album=album,
                    paths=[change["path"] for change in intent_changes],
                    error_text=f"Failed to persist tag edit intent: {exc}",
                    config=config,
                    logger=logger,
                    append_log_history=append_log_history,
                    log_app_event=log_app_event,
                )
                return failure_payload, 500
            finally:
                intent_prepare_ms = (
                    perf_counter() - intent_prepare_started
                ) * 1000.0

    left_alone: dict[str, str] = {}

    def settle_failed_intent() -> None:
        if not tag_edit_intent_id or settle_failed_tag_edit_intent is None:
            return
        try:
            settle_failed_tag_edit_intent(tag_edit_intent_id, left_alone)
        except Exception as exc:
            _log_intent_checkpoint_failure(
                log_app_event, config, logger, album, tag_edit_intent_id, sorted(repairs_by_path),
                "Tag edit failed-save checkpoint failed", f"Failed to settle the failed save's intent: {exc}",
            )

    file_stages: list[dict[str, float]] = []
    media_writes_started = perf_counter()
    changed_files, job_skipped_files, job_error = _run_edit_jobs(
        album=album,
        repair_jobs=repair_jobs,
        config=config,
        logger=logger,
        apply_repairs_worker=apply_repairs_worker,
        update_cache_entry_after_repairs=update_cache_entry_after_repairs,
        append_log_history=append_log_history,
        log_app_event=log_app_event,
        updated_file_cache=updated_entries,
        action_name="Tag edit failed",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=edit_write_workers,
        # EDIT-TAGS-PARTIAL-SAVE (owner decisions, 2026-12-08): the tracks that can be saved are saved. An edit that
        # moves tracks between albums is saved partly only when every failed file is missing from disk (a file that
        # is there but not saved would stay behind as a second album). A batch of problem suggestions is never
        # saved partly: its outcome is reported for the whole batch. Nor is a save asked for whole (``all_or_nothing``).
        keep_saved_files=(
            None
            if validate_proposals is not None or all_or_nothing
            else _is_not_at_its_path
            if exception_updates
            or any(ALBUM_IDENTITY_EDIT_FIELDS.intersection(repairs) for _path, _entry, repairs in repair_jobs)
            else lambda _failure: True
        ),
        verified_media_write=verified_media_write,
        compared=compared,
        file_stages=file_stages,
        left_alone=left_alone,
        held_tags=held_tags,
    )
    media_writes_ms = (perf_counter() - media_writes_started) * 1000.0
    unsaved_tracks: list[JsonDict] = []
    if job_error is not None:
        if job_error.get("edit_outcome") != "partially_saved":
            settle_failed_intent()
            return job_error, 500
        unsaved_tracks = job_error["unsaved_tracks"]
    skipped_files.extend(job_skipped_files)

    unsaved_paths = sorted(item["path"] for item in unsaved_tracks)
    # An unsaved track keeps its old exception too.
    exception_updates = [update for update in exception_updates if update[0] not in unsaved_paths]
    if tag_edit_intent_id and unsaved_paths and narrow_tag_edit_intent is not None:
        # EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): the record drops the unsaved files on its own, before the
        # files are marked verified, so a stop in between never leaves them listed. If this write fails, the
        # finalizer drops them when it finishes the record, and startup recovery completes the saved files.
        try:
            narrow_tag_edit_intent(tag_edit_intent_id, unsaved_paths)
        except Exception as exc:
            _log_intent_checkpoint_failure(
                log_app_event, config, logger, album, tag_edit_intent_id, unsaved_paths,
                "Tag edit unsaved-files checkpoint failed", f"Failed to drop unsaved files from the intent: {exc}",
            )
    files_verified_checkpoint_ms = 0.0
    if tag_edit_intent_id and mark_tag_edit_files_verified is not None:
        checkpoint_started = perf_counter()
        try:
            mark_tag_edit_files_verified(tag_edit_intent_id)
        except Exception as exc:
            _log_intent_checkpoint_failure(
                log_app_event, config, logger, album, tag_edit_intent_id,
                sorted(set(repairs_by_path) | set(exception_values_by_path)),
                "Tag edit files-verified checkpoint failed", f"Failed to checkpoint verified tag files: {exc}",
            )
        finally:
            files_verified_checkpoint_ms = (
                perf_counter() - checkpoint_started
            ) * 1000.0

    changed_file_map = {
        str(item.get("path") or ""): {
            "path": str(item.get("path") or ""),
            "fields": [str(field or "") for field in item.get("fields", []) if str(field or "")],
        }
        for item in changed_files
        if str(item.get("path") or "")
    }
    for path, _entry, repairs in repair_jobs:
        if path not in changed_file_map or "album" not in repairs:
            continue
        refreshed_entry = dict(updated_file_cache.get(path) or {})
        # Tag readers may omit a removed TALB frame. Keep the request-owned
        # blank in the queued snapshot so runtime and Postgres agree.
        refreshed_entry["album"] = str(repairs.get("album") or "").strip()
        updated_entries[path] = refreshed_entry
    persisted_exception_updates = {
        path: (
            override_payload
            if "custom_collection_name" in override_payload
            else override_payload.get("exception_type", "")
        )
        for path, _entry, override_payload in exception_updates
    }
    try:
        normalized_exception_updates = (
            dict(persisted_exception_updates)
            if tag_edit_intent_id
            else (
            save_track_exception_overrides(
                config,
                    persisted_exception_updates,
            )
            if exception_updates and save_track_exception_overrides is not None
            else {}
            )
        )
    except Exception as exc:
        compensation_failures: list[str] = []
        restore_patience = HeldFilePatience()
        for path in changed_file_map:
            try:
                put_back_media_tags(
                    path, held_tags[path], patience=restore_patience, verified_media_write=verified_media_write,
                )
            except Exception as compensation_exc:
                compensation_failures.append(f"{path}: {compensation_exc}")
                if _write_broke_off(compensation_exc):
                    left_alone[path] = _unsaved_reason(compensation_exc)
        error_text = f"Failed to save track exceptions: {exc}"
        if compensation_failures:
            error_text += (
                "; media compensation also failed: "
                + "; ".join(compensation_failures)
            )
        failure_payload = _record_tag_edit_failure(
            album=album,
            paths=[*left_alone, *(path for path, _entry, _value in exception_updates)],
            error_text=error_text,
            config=config,
            logger=logger,
            append_log_history=append_log_history,
            log_app_event=log_app_event,
            reasons=left_alone,
        )
        settle_failed_intent()
        if left_alone:
            _name_unfinished_tracks(failure_payload, left_alone, {path: entry for path, entry, _ in repair_jobs})
        failure_payload["edit_outcome"] = "recovery_pending" if compensation_failures else "failed_rolled_back"
        return failure_payload, 500
    for path, entry, override_payload in exception_updates:
        saved_override = (
            normalized_exception_updates.get(
                path,
                normalize_exception_value(override_payload.get("exception_type")),
            )
            if tag_edit_intent_id or save_track_exception_overrides is not None
            else save_track_exception_override(
                config,
                path,
                override_payload
                if "custom_collection_name" in override_payload
                else override_payload.get("exception_type", ""),
            )
        )
        normalized_value = normalize_exception_value(
            saved_override.get("exception_type")
            if isinstance(saved_override, dict)
            else saved_override
        )
        updated_entries[path] = update_cache_entry_after_repairs(
            Path(path),
            updated_file_cache.get(path, entry),
            {
                "exception_type": normalized_value,
                **(
                    {"custom_collection_name": override_payload.get("custom_collection_name") or ""}
                    if "custom_collection_name" in override_payload
                    else {}
                ),
            },
        )
        file_change = changed_file_map.setdefault(path, {"path": path, "fields": []})
        if "exception_type" not in file_change["fields"]:
            file_change["fields"].append("exception_type")
        if (
            "custom_collection_name" in override_payload
            and "custom_collection_name" not in file_change["fields"]
        ):
            file_change["fields"].append("custom_collection_name")
    changed_files = list(changed_file_map.values())

    changed_paths = {str(item.get("path") or "") for item in changed_files if str(item.get("path") or "")}
    changed_field_names = {
        str(field or "")
        for item in changed_files
        for field in item.get("fields", [])
        if str(field or "")
    }
    separate_release_keys = set() if rating_only else set(
        st.get("separate_release_keys") or load_separate_release_keys(config))
    updated_albums = [] if rating_only else build_affected_album_dicts(
        file_cache,
        updated_file_cache,
        requested_track_paths,
        changed_paths or requested_track_paths,
        separate_release_keys,
    )
    requires_view_refresh = bool(changed_field_names & structural_edit_fields)
    task_id = ""
    if changed_files:
        task_id = create_save_task("edit-tags")
        timing_recorder = EditTagTimingRecorder(task_id)
        for phase, elapsed_ms in (request_phases_ms or {}).items():
            timing_recorder.record(phase, elapsed_ms)
        timing_recorder.record("reservation_wait", reservation_wait_ms)
        timing_recorder.record("edit_validation", (rating_question_started - validation_started) * 1000.0)
        timing_recorder.record("rating_question", rating_question_ms)
        timing_recorder.record("intent_prepare", intent_prepare_ms)
        timing_recorder.record("media_writes", media_writes_ms)
        timing_recorder.record_media_write_files(file_stages)
        timing_recorder.record(
            "files_verified_checkpoint", files_verified_checkpoint_ms
        )
        finalizer_options: dict[str, object] = {}
        if structural_tag_edit_reservation is not None:
            finalizer_options["structural_tag_edit_reservation"] = (
                structural_tag_edit_reservation
            )
        queue_finalize_save_task(
            task_id=task_id,
            config=config,
            logger=logger,
            # The changed entries over the inventory this request loaded for the
            # selected albums: a blank-Album edit weighs those siblings as well
            # as the live cache's (read by the finalizer).
            updated_file_cache={**_request_loaded_entries(file_cache), **updated_entries},
            previous_file_cache={path: dict(file_cache[path]) for path in changed_paths},
            changed_paths=set(changed_paths),
            requested_track_paths=set(requested_track_paths),
            separate_release_keys=set(separate_release_keys),
            changed_field_names=set(changed_field_names),
            timing_recorder=timing_recorder,
            tag_edit_intent_id=tag_edit_intent_id,
            exception_updates=dict(normalized_exception_updates),
            # A join one of whose moved files was not saved leaves its album a track: it is not made, so it
            # carries no choice.
            **({"rating_choice": kept_choice} if (kept_choice := without_unsaved(rating_choice, unsaved_paths))
               else {}),
            # The finalizer drops the unsaved files from the record in the statement that finishes it.
            **({"tag_edit_unsaved_paths": unsaved_paths} if unsaved_paths else {}),
            # Written last in the save's transaction, on the albums the tracks end in.
            **({"album_ratings": {"account_id": album_rating_writer.account_id, "ratings": dict(rating_updates)}}
               if rating_updates else {}),
            log_entry={
                "id": uuid.uuid4().hex,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "action": "Tags edited",
                **_album_log_context(album),
                "file_count": len(changed_paths),
                "files": sorted(changed_paths),
            },
            **finalizer_options,
        )
    elif rating_updates:
        # No file changes: the rating is written now, and the save makes no save task.
        try:
            album_rating_writer.write(rating_updates)
        except Exception as exc:
            logger.warning("Album rating save failed: %s", type(exc).__name__)
            return {"ok": False, "error": "The album rating could not be saved. Try again."}, 500

    committed_values = {
        path: {
            field: str(
                ""
                if (updated_file_cache.get(path) or {}).get(field) is None
                else (updated_file_cache.get(path) or {}).get(field)
            ).strip()
            for field in raw_edits
            if field in _ALLOWED_TAG_EDIT_FIELDS and field != "album_rating"
        }
        for path, raw_edits in updates.items()
        if path in changed_file_map and isinstance(raw_edits, dict)
    }
    for path, rating in rating_updates.items():
        committed_values.setdefault(path, {})["album_rating"] = "" if rating is None else str(rating)
    return {
        "ok": True,
        "changed_files": changed_files,
        "committed_values": committed_values,
        "skipped_files": skipped_files,
        "changed_count": len(changed_files),
        "updated_album": updated_albums[0] if updated_albums else None,
        "updated_albums": updated_albums,
        "updated_problematic_album": None,
        "requires_view_refresh": requires_view_refresh,
        "save_task_id": task_id,
        "tag_edit_intent_id": tag_edit_intent_id,
        **(
            {"unsaved_tracks": unsaved_tracks, "unsaved_log_entry": job_error["log_entry"]}
            if unsaved_tracks
            else {}
        ),
    }
