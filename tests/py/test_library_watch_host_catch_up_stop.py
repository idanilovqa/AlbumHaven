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
