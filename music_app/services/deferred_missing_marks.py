"""A full scan's missing-file marks, written after the scan has published and finished (owner, 2026-12-01).

Marking a file missing rewrites its row: tens of thousands of files that are gone from disk took 40 s in one
statement, under the inventory publication lock, so the scan reported busy and every save waited behind it.
A scan now publishes what it read and finishes; the files it did not find are marked here, in the
background, in short batches of ``BATCH_FILES``. Each batch is its own transaction under the inventory
publication lock, so a save or another publication waits at most one batch. Albums and tracks already shown
stay as they are until their files' marks arrive; a file seen again since the scan (a newer publication
wrote its row) is never marked. A small set is still marked inside the scan's own publication. A job that
marked or removed anything then advances the inventory revision once, as that publication would have, and is
announced like a watcher event, so open pages show the missing albums.

The batches run one job at a time on one background thread, in the order the scans queued them, and stop at
the next batch when the app shuts down (the rest is marked by the next full scan, which finds them again).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import logging
import threading
from typing import Any

from music_app.services.runtime_shutdown import create_daemon_executor, runtime_shutdown_requested

_LOGGER = logging.getLogger(__name__)
# About 0.7 s of row rewrites and index updates per batch on the synthetic-large library.
BATCH_FILES = 1000
_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-missing-marks")
# Jobs queued and not yet finished: the library is still changing after its scan reported done.
_PENDING_JOBS = 0
_PENDING_LOCK = threading.Lock()


@dataclass(frozen=True)
class MissingMarkJob:
    candidates: tuple[Mapping[str, object], ...]
    unreachable_root_ids: tuple[str, ...]
    unreachable_paths: tuple[str, ...]
    # The publication's transaction time: a file whose row was written after it was seen again.
    published_at: datetime


@dataclass(frozen=True)
class MissingMarks:
    """What a job's batches changed: the files of the batches that marked or removed anything, and their albums."""
    album_keys: tuple[str, ...]
    track_paths: tuple[str, ...]


def defer(candidates: Sequence[Mapping[str, object]]) -> bool:
    """Whether a scan's missing candidates are marked in the background rather than in its publication."""
    return len(candidates) > BATCH_FILES


def queue(config: Mapping[str, object], job: MissingMarkJob, *, connect: Callable[[], Any],
          after_batches: Callable[[MissingMarks], object] | None = None):
    """Queue the job; returns its future. ``connect`` opens a connection whose block commits on success."""
    global _PENDING_JOBS
    with _PENDING_LOCK:
        _PENDING_JOBS += 1
    try:
        future = _EXECUTOR.submit(run, job, connect=connect, after_batches=after_batches)
    except BaseException:
        _finished()
        raise
    future.add_done_callback(lambda _future: _finished())
    return future


def _finished() -> None:
    global _PENDING_JOBS
    with _PENDING_LOCK:
        _PENDING_JOBS -= 1


def in_progress() -> bool:
    """Whether a scan's missing marks are queued or running (the status reports it)."""
    with _PENDING_LOCK:
        return _PENDING_JOBS > 0


def batches(job: MissingMarkJob) -> Iterable[tuple[Mapping[str, object], ...]]:
    ordered = sorted(job.candidates, key=lambda row: int(row["id"]))
    for start in range(0, len(ordered), BATCH_FILES):
        yield tuple(ordered[start:start + BATCH_FILES])


def run(job: MissingMarkJob, *, connect: Callable[[], Any],
        mark_batch: Callable[..., Iterable[str] | None] | None = None,
        after_batches: Callable[[MissingMarks], object] | None = None,
        stop: Callable[[], bool] = runtime_shutdown_requested,
        step_aside: Callable[[], object] | None = None) -> dict[str, int]:
    """Mark the job's files in id order, one committed batch at a time. Returns the batches and files done."""
    if mark_batch is None:
        from music_app.services.scan_cache_persistence import mark_deferred_missing_batch as mark_batch
    if step_aside is None:
        from music_app.services.foreground_requests import step_aside
    done = {"batches": 0, "files": 0, "stopped": 0}
    album_keys, track_paths = set(), []
    for batch in batches(job):
        if stop():
            done["stopped"] = 1
            _LOGGER.info("Missing-file marking stopped for shutdown after %s batches", done["batches"])
            break
        step_aside()
        with connect() as connection:
            changed_albums = mark_batch(connection, batch, job)
        if changed_albums is not None:  # the batch marked or removed something
            album_keys.update(changed_albums)
            track_paths.extend(str(row["private_path"]) for row in batch)
        done["batches"] += 1
        done["files"] += len(batch)
    if done["batches"] and after_batches is not None:
        after_batches(MissingMarks(tuple(sorted(album_keys)), tuple(track_paths)))
    _LOGGER.info("Missing-file marking finished batches=%s files=%s", done["batches"], done["files"])
    return done
