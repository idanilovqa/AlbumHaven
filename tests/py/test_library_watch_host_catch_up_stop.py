"""The supervisor's stop reaches the whole-root catch-up it is running (playback-media, PR Gates 2026-12-24)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from music_app.services import library_reachability, library_roots, library_watch_supervisor
from music_app.services.library_watch_host import LibraryWatchHost


class Reconciler:
    """The targeted reconciler's seam: each call's root, and what its file loop would answer."""

    def __init__(self, health=lambda interrupted: "healthy"):
        self.roots: list[str] = []
        self.scan_waits = 0
        self._health = health

    def reconcile(self, request, *, interrupted=None, **_kwargs):
        self.roots.append(request.root_id)
        return SimpleNamespace(health=self._health(interrupted))

    def wait_for_stop(self, _timeout):
        self.scan_waits += 1
        return False


def _host(monkeypatch, tmp_path, reconciler, *, scan_in_progress=lambda: False):
    roots = [{"id": root_id, "path": str(tmp_path / root_id)} for root_id in ("first", "second")]
    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: roots)
    monkeypatch.setattr(library_reachability, "folder_is_readable", lambda _path: True)
    host = LibraryWatchHost(
        SimpleNamespace(
            config={}, logger=logging.getLogger("test-catch-up-stop"), library_state={},
            library_watch_health_service=SimpleNamespace(recovery_publication_guard=lambda _started_at: None),
        ),
        after_commit=None, invalidate_cover_paths=None, scan_in_progress=scan_in_progress,
    )
    host.targeted_reconciler = reconciler
    return host


def test_a_stop_after_the_first_root_starts_no_second_root(monkeypatch, tmp_path):
    reconciler = Reconciler()
    host = _host(monkeypatch, tmp_path, reconciler)

    with pytest.raises(library_watch_supervisor.LibraryCatchUpStopped):
        host.catch_up_library_roots(frozenset({"first", "second"}), stopping=lambda: bool(reconciler.roots))

    assert reconciler.roots == ["first"]


def test_a_stop_ends_the_file_loop_of_the_root_being_read_without_waiting_for_a_scan(monkeypatch, tmp_path):
    stopping = []
    # The reconciler asks `interrupted` before every file and answers "deferred" once it is true.
    reconciler = Reconciler(lambda interrupted: stopping.append(True) or ("deferred" if interrupted() else "healthy"))
    host = _host(monkeypatch, tmp_path, reconciler)

    with pytest.raises(library_watch_supervisor.LibraryCatchUpStopped):
        host.catch_up_library_roots(frozenset({"first", "second"}), stopping=lambda: bool(stopping))

    assert reconciler.roots == ["first"]
    assert reconciler.scan_waits == 0


def test_a_stop_ends_the_wait_for_a_running_full_scan(monkeypatch, tmp_path):
    reconciler = Reconciler()
    host = _host(monkeypatch, tmp_path, reconciler, scan_in_progress=lambda: True)

    with pytest.raises(library_watch_supervisor.LibraryCatchUpStopped):
        host.catch_up_library_roots(frozenset({"first"}), stopping=lambda: reconciler.scan_waits >= 2)

    assert reconciler.roots == []
    assert reconciler.scan_waits == 2


def test_without_a_stop_a_root_deferred_to_a_full_scan_is_read_again_after_it(monkeypatch, tmp_path):
    scanning = []
    answers = iter(["deferred", "healthy", "healthy"])

    def deferred_once(_interrupted):
        answer = next(answers)
        if answer == "deferred":
            scanning.append(True)
        return answer

    reconciler = Reconciler(deferred_once)
    reconciler.wait_for_stop = lambda _timeout: scanning.clear() or False
    host = _host(monkeypatch, tmp_path, reconciler, scan_in_progress=lambda: bool(scanning))

    host.catch_up_library_roots(frozenset({"first", "second"}))

    assert reconciler.roots == ["first", "first", "second"]


def test_a_stop_during_a_roots_file_loop_records_no_missed_changes_and_the_next_start_catches_up_whole(
    monkeypatch, tmp_path,
):
    """Decision, 2026-12-24. Before, a shutdown that outlasted the supervisor's wait cancelled the root's file loop
    through the reconciler's own stop; the root's "cancelled" result was recorded as ``reconciliation_failed``, the
    state behind "Some library changes may have been missed", until the next start's recovery cleared it. A pass
    the supervisor stops records nothing: it missed nothing the next start does not read again, and that start
    runs the whole catch-up, journal-less roots included. The real supervisor, catch-up and host run here."""
    from threading import Event

    from music_app.services import (
        library_change_catch_up,
        library_folder_check,
        library_folder_check_postgres,
        library_watch_host,
        library_watch_recovery_postgres,
    )
    from music_app.services.ntfs_change_journal import ChangeJournalUnavailable

    reading, finished, passes = Event(), Event(), []

    def file_loop(interrupted):
        passes.append(len(passes) + 1)
        if passes[-1] == 1:
            reading.set()
            while not interrupted():  # the reconciler asks before every file
                finished.wait(0.01)
            return "deferred"
        finished.set()
        return "healthy"

    reconciler = Reconciler(file_loop)
    host = _host(monkeypatch, tmp_path, reconciler)
    host.runtime.library_watch_service = SimpleNamespace(supports_live_events=False)

    def unreadable_journal(_volume):
        raise ChangeJournalUnavailable("access_denied")

    real_catch_up = library_change_catch_up.LibraryChangeCatchUp

    class JournalLessCatchUp(real_catch_up):
        def __init__(self, **kwargs):
            super().__init__(**kwargs, open_journal=unreadable_journal, platform="win32")

    saved_checkpoints, problems = {}, []
    monkeypatch.setattr(library_change_catch_up, "LibraryChangeCatchUp", JournalLessCatchUp)
    monkeypatch.setattr(
        library_watch_recovery_postgres, "LibraryWatchRecoveryRepository", lambda _config: SimpleNamespace(
            load_checkpoints=dict, save_checkpoint=saved_checkpoints.__setitem__,
        ),
    )
    monkeypatch.setattr(library_folder_check_postgres, "LibraryFolderCheckRepository", lambda _config: None)
    monkeypatch.setattr(library_folder_check.LibraryFolderCheck, "start", lambda self: None)

    supervisor = library_watch_host.start_library_watch_supervisor(
        host.runtime, targeted_reconciler=reconciler, catch_up_library_roots=host.catch_up_library_roots,
        persist_library_watch_problem=problems.append, warmup_complete=lambda: True,
    )
    try:
        assert reading.wait(5.0)
        thread = supervisor._thread
        supervisor.stop(timeout=5.0)

        assert not thread.is_alive()
        assert reconciler.roots == ["first"]
        assert problems == []
        assert saved_checkpoints == {}

        supervisor.start()
        assert finished.wait(5.0)
    finally:
        supervisor.stop(timeout=5.0)

    assert reconciler.roots[:2] == ["first", "first"]
    assert problems == []


def test_a_root_whose_file_loop_the_reconcilers_own_stop_cancels_is_still_recorded_as_failed(monkeypatch, tmp_path):
    """Unchanged: without the supervisor's stop, a cancelled root is a failed root."""
    from music_app.services.targeted_reconciliation_scheduler import LibraryCatchUpRootsFailedError

    host = _host(monkeypatch, tmp_path, Reconciler(lambda _interrupted: "cancelled"))

    with pytest.raises(LibraryCatchUpRootsFailedError) as failed:
        host.catch_up_library_roots(frozenset({"first"}))

    assert failed.value.failed == frozenset({"first"})


def test_each_root_caught_up_leaves_one_line_with_its_counts_and_times_and_no_path(monkeypatch, tmp_path, caplog):
    reconciler = Reconciler()
    reconciler.reconcile = lambda _request, **_kwargs: SimpleNamespace(
        health="healthy", files=(("listed", 40), ("read", 2), ("reserved", 10)), timings=(("reserved_ms", 5.0),))
    host = _host(monkeypatch, tmp_path, reconciler)

    with caplog.at_level(logging.INFO, logger="test-catch-up-stop"):
        host.catch_up_library_roots(frozenset({"first"}), reason="no change journal")

    [line] = [record.getMessage() for record in caplog.records if "Library root catch-up finished" in record.getMessage()]
    for part in ("reason=no change journal", "elapsed_ms=", "cpu_ms=", "'listed': 40", "'reserved': 10", "'reserved_ms': 5.0"):
        assert part in line
    assert str(tmp_path) not in line
