"""Records generated previews in the inventory after their covers have answered.

A preview's file is complete before its row is written, and a cover's response needs only the file. Run
51244957368: covers waited 5.6 s for the commit of their own row, or for the row another cover was recording.

A row that is lost (a failed write, a full queue, a crash) is not retried here. Two existing paths record its
preview again: the cover preview backfill after the next start, and a storage move's search of the album folders.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import logging
from pathlib import Path
from threading import Condition, Thread
from time import monotonic

# Rows waiting to be written; one is two paths. A gallery page shows far fewer new covers than this.
QUEUE_CAPACITY = 1000
# A stop, and a move that starts, wait at most this long for the queued rows.
FLUSH_SECONDS = 5.0


class PreviewInventoryRecorder:
    """Called with a source and its published preview; one thread writes the rows in order, one at a time.

    `write` leases a pooled connection for its own row, so none is held while the queue is empty. No log line
    here names a path."""

    def __init__(
        self, write: Callable[[Path, Path], object], *, logger: logging.Logger | None = None,
        capacity: int = QUEUE_CAPACITY,
    ) -> None:
        self._write = write
        self._logger = logger or logging.getLogger("music_app")
        self._capacity = capacity
        self._changed = Condition()
        # Keyed by preview, so a cover asked for again while its row waits is not queued twice.
        self._pending: OrderedDict[str, tuple[Path, Path]] = OrderedDict()
        self._writing = False
        self._stopping = False
        self._dropped = 0
        self._thread: Thread | None = None

    def __call__(self, source_path: Path, preview_path: Path) -> None:
        key = str(preview_path)
        with self._changed:
            if key in self._pending:
                return
            if self._stopping or len(self._pending) >= self._capacity:
                self._dropped += 1
                first_drop = self._dropped == 1
            else:
                self._pending[key] = (source_path, preview_path)
                if self._thread is None:
                    self._thread = Thread(target=self._run, name="albumhaven-preview-inventory", daemon=True)
                    self._thread.start()
                self._changed.notify_all()
                return
        if first_drop:
            self._log_dropped(1)

    def flush(self, *, timeout_seconds: float = FLUSH_SECONDS) -> int:
        """Waits until every queued row was written or tried, at most `timeout_seconds`; returns how many are left."""
        deadline = monotonic() + timeout_seconds
        with self._changed:
            while (left := len(self._pending) + self._writing) and (remaining := deadline - monotonic()) > 0:
                self._changed.wait(remaining)
            return left

    def stop(self, *, timeout_seconds: float = FLUSH_SECONDS) -> int:
        """Takes no more rows, writes the queued ones within the limit and ends the thread; returns how many are left."""
        deadline = monotonic() + timeout_seconds
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        left = self.flush(timeout_seconds=timeout_seconds)
        with self._changed:
            self._pending.clear()
        if left:
            self._logger.warning("%s generated previews were not recorded before the stop.", left)
        elif self._thread is not None:
            self._thread.join(max(0.0, deadline - monotonic()))
        return left

    def _run(self) -> None:
        while True:
            with self._changed:
                while not (self._pending or self._dropped or self._stopping):
                    self._changed.wait()
                dropped = 0
                if not self._pending:
                    dropped, self._dropped = self._dropped, 0
            # Logged without the lock: a slow log must not hold back a cover that queues its row.
            if dropped:
                self._log_dropped(dropped)
            with self._changed:
                if not self._pending:
                    if self._stopping:
                        return
                    continue
                _key, (source_path, preview_path) = self._pending.popitem(last=False)
                self._writing = True
            try:
                self._write(source_path, preview_path)
            except Exception as error:
                self._logger.warning("A generated preview was not recorded: %s.", type(error).__name__)
            finally:
                with self._changed:
                    self._writing = False
                    self._changed.notify_all()

    def _log_dropped(self, count: int) -> None:
        self._logger.warning("%s generated previews were not recorded: the queue is full or the app is stopping.", count)
