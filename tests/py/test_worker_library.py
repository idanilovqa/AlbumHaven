"""Design slice 4 part 2: in worker mode the worker keeps the one library state and runs every cover run on it;
web queues the start and the stop and shows the cover fields the worker announces.

Unit cases with fakes (no database)."""
import threading
import time

import pytest

from music_app.services import library_scan_job, state as state_service, worker_library
from music_app.services.cover_refresh_runtime import (
    build_cover_progress_status, cancel_cover_refresh_status, start_manual_cover_refresh_request,
)
from music_app.services.worker_library import COVERS_RUN_IN_WORKER_KEY


class _FakeControl:
    def __init__(self, *, running=True):
        self.running = running
        self.calls: list[tuple] = []

    def cover_worker_running(self):
        return self.running

    def refresh(self, *, force_search):
        self.calls.append(("refresh", force_search))

    def watcher(self, track_paths, affected_album_keys):
        self.calls.append(("watcher", sorted(track_paths), tuple(affected_album_keys)))

    def cancel(self):
        self.calls.append(("cancel",))


class _Logger:
    def info(self, *_args, **_kwargs): pass
    def warning(self, *_args, **_kwargs): pass
    def exception(self, *_args, **_kwargs): pass


@pytest.fixture
def web_state():
    control = _FakeControl()
    library_state = state_service.empty_library_state()
    library_state[COVERS_RUN_IN_WORKER_KEY] = control
    return library_state, control


def _start_from_web(library_state, *, force_search=False):
    def never(*_args, **_kwargs):
        raise AssertionError("web plans and runs no cover batch in worker mode")

    return start_manual_cover_refresh_request(
        cache_lock=state_service._CACHE_LOCK, config={}, logger=_Logger(), get_state=lambda: library_state,
        get_file_cache_snapshot=never, submit_cover_job=never, refresh_unsuccessful_cover_artwork=never,
        force_search=force_search, defer_preparation=True,
    )


def test_fetch_covers_queues_the_batch_for_the_worker_and_shows_it_preparing(web_state):
    library_state, control = web_state

    result = _start_from_web(library_state, force_search=True)

    assert result == {"started": True, "already_running": False, "queued_after_indexing": False,
                      "queued_count": 0, "current_folder": ""}
    assert control.calls == [("refresh", True)]
    status = build_cover_progress_status(library_state)
    assert status["covers_in_progress"] is True and status["covers_phase"] == "preparing"
    assert status["covers_run_mode"] == "manual-bulk"
    assert _start_from_web(library_state)["already_running"] is True
    assert control.calls == [("refresh", True)], "a second request while one runs queues nothing"


def test_fetch_covers_during_a_scan_waits_for_the_scan_in_the_worker(web_state):
    library_state, control = web_state
    library_state["scan_in_progress"] = True

    result = _start_from_web(library_state)

    assert result["started"] is True and result["queued_after_indexing"] is True
    assert control.calls == [("refresh", False)], "the worker's own state decides when it runs"
    assert library_state["pending_cover_refresh_after_scan"] is True and not library_state["covers_in_progress"]


def test_fetch_covers_without_a_cover_worker_says_so_and_shows_nothing_running(web_state):
    library_state, control = web_state
    control.running = False

    with pytest.raises(RuntimeError, match="No background worker runs cover work here"):
        _start_from_web(library_state)
    assert control.calls == [] and not library_state["covers_in_progress"]


def test_a_batch_that_cannot_be_queued_is_not_left_running(web_state):
    library_state, control = web_state

    def refuse(**_options):
        raise RuntimeError("database down")

    control.refresh = refuse
    with pytest.raises(RuntimeError):
        _start_from_web(library_state)
    assert library_state["covers_in_progress"] is False and library_state["covers_outcome"] == "failed"


def test_cancel_shows_the_run_cancelled_and_tells_the_worker(web_state):
    library_state, control = web_state
    _start_from_web(library_state)

    status = cancel_cover_refresh_status(get_state=lambda: library_state, cache_lock=state_service._CACHE_LOCK)

    assert status == {"cancelled": True, "covers_in_progress": False}
    assert control.calls[-1] == ("cancel",)


def test_web_shutdown_leaves_the_workers_cover_run_alone(web_state):
    from music_app.services.runtime_shutdown import _request_runtime_shutdown_for_state

    library_state, control = web_state
    _start_from_web(library_state)

    _request_runtime_shutdown_for_state(library_state)

    assert ("cancel",) not in control.calls


def test_tracks_a_reconcile_added_get_their_lookup_in_the_worker(web_state):
    library_state, control = web_state

    state_service.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state, {}, _Logger(), {"C:/m/b/2.flac", "C:/m/b/1.flac", ""}, affected_album_keys=("album-b",))

    assert control.calls == [("watcher", ["C:/m/b/1.flac", "C:/m/b/2.flac"], ("album-b",))]
    assert "_watcher_cover_refresh_pending_track_paths" not in library_state, "web keeps no lookup queue"


def test_a_large_reconcile_is_queued_in_bounded_jobs(monkeypatch):
    import music_app.worker as worker

    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda config, kind, **options: queued.append((kind, options)) or 1)
    paths = [f"C:/m/a/{index:04d}.flac" for index in range(worker_library.WATCHER_PATHS_PER_JOB * 2 + 1)]

    worker_library.WorkerCoverControl({}).watcher(paths, ["album-a"])

    assert [kind for kind, _options in queued] == [worker_library.WATCHER_JOB_KIND] * 3
    assert [len(options["payload"]["track_paths"]) for _kind, options in queued] == [200, 200, 1]
    assert sum((options["payload"]["track_paths"] for _kind, options in queued), []) == paths
    assert all(options["payload"]["affected_album_keys"] == ["album-a"] for _kind, options in queued)


def test_web_shows_the_cover_fields_the_worker_announces():
    library_state = state_service.empty_library_state()
    library_state["inventory_mutation_revision"] = 40
    handler = worker_library.web_announcements(library_state, state_service._CACHE_LOCK)[
        worker_library.COVER_STATE_ANNOUNCEMENT]
    revision = int(library_state.get("covers_change_revision") or 0)

    def announce(**fields):
        handler({"fields": {
            "covers_in_progress": True, "covers_outcome": "running", "covers_run_mode": "background",
            "covers_processed": 3, "covers_completed": 2, "covers_total": 10, "covers_downloaded": 1,
            "covers_current_folder": "C:/m/a", "covers_started_monotonic": 30.0,
            "covers_execution_started_monotonic": 20.0, "covers_finished_monotonic": None,
            "covers_change_revision": 5, "inventory_mutation_revision": 41, "file_cache": {"x": 1}, **fields,
        }})

    announce()
    status = build_cover_progress_status(library_state)
    assert status["covers_in_progress"] is True and status["covers_phase"] == "fetching"
    assert (status["covers_processed"], status["covers_completed"], status["covers_total"]) == (3, 2, 10)
    assert status["covers_elapsed_seconds"] == pytest.approx(30.0, abs=1.0), "clocks differ per process"
    assert status["covers_estimated_remaining_seconds"] == pytest.approx(80.0, abs=4.0)
    assert status["covers_current_folder_name"] == "a"
    assert library_state["file_cache"] == {}, "only the named cover fields are copied"
    assert int(library_state.get("covers_change_revision") or 0) == revision, "the first message only says where the worker stands"
    assert library_state["inventory_mutation_revision"] == 41, "open pages refresh to what the run committed"

    announce(covers_change_revision=6, inventory_mutation_revision=39)
    assert int(library_state.get("covers_change_revision") or 0) == revision + 1, "a cover the worker saved reloads open pages"
    assert library_state["inventory_mutation_revision"] == 41, "the revision never goes back"

    announce(covers_change_revision=6, covers_in_progress=False, covers_outcome="completed",
             covers_finished_monotonic=0.5)
    status = build_cover_progress_status(library_state)
    assert status["covers_in_progress"] is False and status["covers_phase"] == "finished"
    assert int(library_state.get("covers_change_revision") or 0) == revision + 1


class _Announced:
    def __init__(self, monkeypatch):
        import music_app.worker as worker
        from music_app.services import postgres_connections

        self.messages: list[tuple[str, dict]] = []

        class Connection:
            def __enter__(self): return self
            def __exit__(self, *_exc): return False
            def commit(self): pass

        monkeypatch.setattr(postgres_connections, "leased_connection", lambda *_args, **_kwargs: Connection())
        monkeypatch.setattr(worker, "announce_to_web",
                            lambda _connection, kind, **fields: self.messages.append((kind, fields)))


@pytest.fixture
def worker_state(monkeypatch):
    library_state = state_service.empty_library_state()
    monkeypatch.setattr(worker_library, "_STATE", library_state)
    monkeypatch.setattr(worker_library, "_ANNOUNCER", None)
    yield library_state
    announcer = worker_library._ANNOUNCER
    if announcer is not None:
        announcer.stop()


def test_the_worker_announces_its_cover_fields_only_when_they_change(monkeypatch, worker_state):
    announced = _Announced(monkeypatch)
    announcer = worker_library._CoverStateAnnouncer({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, _Logger())
    worker_state.update({"covers_in_progress": True, "covers_total": 4, "covers_started_monotonic": time.monotonic() - 12,
                         "file_cache": {"C:/m/a/1.flac": {}}})

    connection = type("Connection", (), {"commit": lambda self: None})()
    sent = announcer.announce_if_changed(connection, None)
    assert announcer.announce_if_changed(connection, sent) == sent
    assert len(announced.messages) == 1, "an unchanged state sends nothing"
    kind, message = announced.messages[0]
    assert kind == worker_library.COVER_STATE_ANNOUNCEMENT
    assert message["fields"]["covers_total"] == 4 and "file_cache" not in message["fields"]
    assert message["fields"]["covers_started_monotonic"] == pytest.approx(12.0, abs=1.0), "sent as seconds ago"
    assert message["fields"]["covers_finished_monotonic"] is None

    worker_state["covers_processed"] = 1
    announcer.announce_if_changed(connection, sent)
    announcer.announce_if_changed(connection, sent, force=True)
    assert len(announced.messages) == 3, "a change is sent; so is the answer to a command from web"


def test_the_worker_keeps_one_state_so_a_cover_run_outlives_the_scan_that_started_it(monkeypatch, worker_state):
    loads = iter([{"C:/m/a/1.flac": {"album": "A"}}, {"C:/m/a/1.flac": {"album": "A"}, "C:/m/b/1.flac": {"album": "B"}}])

    def hydrate(library_state, _config, **_options):
        assert not library_state.get("file_cache"), "each scan loads the library afresh"
        library_state["file_cache"] = next(loads)
        library_state["albums"] = list(library_state["file_cache"])
        return True

    monkeypatch.setattr(state_service, "hydrate_library_state_for_config", hydrate)
    monkeypatch.setattr("music_app.services.scan_state.stored_library_revisions", lambda _config: ("roots", 1, 1))

    first = library_scan_job._hydrated_library_state({}, _Logger())
    lookup = object()
    first.update({"covers_in_progress": True, "cover_generation": 3, "covers_run_mode": "background",
                  "scan_generation": 2, "_scan_cover_lookup": lookup,
                  "_watcher_cover_refresh_pending_track_paths": {"C:/m/c/1.flac"}})
    second = library_scan_job._hydrated_library_state({}, _Logger())

    assert second is first is worker_state, "cover runs hold this state: it is never replaced"
    assert len(second["file_cache"]) == 2 and len(second["albums"]) == 2, "what web saved since the last scan is in it"
    assert second["covers_in_progress"] is True and second["cover_generation"] == 3
    assert second["scan_generation"] == 2 and second["_scan_cover_lookup"] is lookup
    assert second["_watcher_cover_refresh_pending_track_paths"] == {"C:/m/c/1.flac"}


class _Context:
    def __init__(self, payload=None):
        self.payload = payload or {}
        self.config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
        self.logger = _Logger()


def test_the_cancel_job_stops_the_cover_run_on_the_workers_state(monkeypatch, worker_state):
    announced = _Announced(monkeypatch)
    monkeypatch.setattr(worker_library, "SYNC_SECONDS", 0.01)
    worker_state.update({"covers_in_progress": True, "cover_generation": 3, "covers_run_mode": "manual-bulk"})

    worker_library.run_cancel_job(_Context())

    assert worker_state["covers_in_progress"] is False and worker_state["covers_outcome"] == "cancelled"
    assert worker_state["cover_generation"] == 4, "the run's jobs stop at their next generation check"
    deadline = time.monotonic() + 5
    # The announcer may send the state as it stood before the cancel first; the cancelled one follows.
    def cancel_announced():
        return bool(announced.messages) and announced.messages[-1][1]["fields"]["covers_outcome"] == "cancelled"

    while not cancel_announced() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert cancel_announced(), announced.messages


def test_the_watcher_job_queues_the_lookup_on_the_workers_state(monkeypatch, worker_state):
    _Announced(monkeypatch)
    queued = []
    monkeypatch.setattr(state_service, "queue_watcher_cover_refresh_for_track_paths_for_state",
                        lambda library_state, config, logger, paths, *, affected_album_keys: queued.append(
                            (library_state, paths, affected_album_keys, config.get("_LOCAL_COVER_INVENTORY"))))

    worker_library.run_watcher_job(_Context({"track_paths": ["C:/m/b/1.flac"], "affected_album_keys": ["album-b"]}))

    assert queued[0][0] is worker_state and queued[0][1:3] == ({"C:/m/b/1.flac"}, ("album-b",))
    assert queued[0][3] is not None, "web's cover inventory hears of the folders the run writes to"


def test_the_refresh_job_starts_the_batch_on_the_workers_state_as_webs_route_does_in_process(monkeypatch, worker_state):
    _Announced(monkeypatch)
    submitted = []
    monkeypatch.setattr(state_service._COVER_EXECUTOR, "submit", lambda *args, **kwargs: submitted.append(args))

    worker_library.run_refresh_job(_Context({"force_search": True}))

    assert len(submitted) == 1, "the batch is prepared and run on the cover executor, not in the job"
    assert worker_state["covers_in_progress"] is True and worker_state["covers_run_mode"] == "manual-bulk"

    # The batch checks its albums against the worker's state before it writes: a cover web saved since the
    # worker's last scan is read into it with the batch's own candidates, not taken for a conflict.
    worker_state["file_cache"] = {"C:/m/a/1.flac": {"cover_path": "C:/m/a/old.jpg"}, "C:/m/z/1.flac": {"title": "kept"}}
    monkeypatch.setattr(state_service, "unsuccessful_cover_candidate_entries",
                        lambda _config: {"C:/m/a/1.flac": {"cover_path": "C:/m/a/saved-in-web.jpg"}})
    start = submitted[0][0]
    assert start.keywords["get_file_cache_snapshot"]() == {"C:/m/a/1.flac": {"cover_path": "C:/m/a/saved-in-web.jpg"}}
    assert worker_state["file_cache"] == {"C:/m/a/1.flac": {"cover_path": "C:/m/a/saved-in-web.jpg"},
                                          "C:/m/z/1.flac": {"title": "kept"}}

    worker_state.update({"covers_in_progress": False, "scan_in_progress": True})
    worker_library.run_refresh_job(_Context({"force_search": True}))
    assert len(submitted) == 1 and worker_state["pending_cover_refresh_after_scan"] is True, (
        "asked for during a scan, it runs when that scan ends")
    assert worker_state["pending_cover_refresh_force_search"] is True


def test_a_stopping_worker_stops_its_scan_and_cover_runs(monkeypatch, worker_state):
    worker_state.update({"covers_in_progress": True, "scan_in_progress": True, "scan_generation": 1})

    worker_library.stop_worker_library()

    assert worker_state["covers_in_progress"] is False and worker_state["scan_in_progress"] is False


def test_the_workers_scan_and_cover_runs_mark_changed_cover_folders_in_postgres():
    """In process web's cover inventory hears of every scan change and saved cover. The worker has no such
    inventory: without the marks, Cover Look Up kept showing a folder's old artwork listing."""
    calls = []

    class Repository:
        def invalidate_paths(self, paths, *, context_changed, subtree_paths):
            if "C:/broken/1.flac" in paths:
                raise RuntimeError("database down")
            calls.append(("paths", paths, context_changed, subtree_paths))

        def invalidate_all(self, roots, pinned):
            calls.append(("all", roots, pinned))

    inventory = worker_library.WorkerCoverInventory({}, repository=Repository(), logger=_Logger())

    inventory.invalidate_paths(("C:/m/a/1.flac",))
    assert inventory.invalidate_or_retry(["C:/m/gone/1.flac"], context_changed=True) is True
    assert inventory.invalidate_or_retry(["C:/broken/1.flac"]) is False, "the scan checks these changes again"
    inventory.rescan(["C:/m"], configured=["C:/m", "D:/offline"])
    inventory.rescan([], configured=["D:/offline"])

    from music_app.services.local_cover_inventory import root_key

    assert calls == [
        ("paths", ["C:/m/a/1.flac"], False, []),
        ("paths", ["C:/m/gone/1.flac"], True, []),
        ("all", (root_key("C:/m"),), tuple(sorted((root_key("C:/m"), root_key("D:/offline"))))),
    ]
    assert worker_library.worker_cover_config({}).get("_LOCAL_COVER_INVENTORY") is None, "no database, no marks"
    assert isinstance(
        worker_library.worker_cover_config({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})["_LOCAL_COVER_INVENTORY"],
        worker_library.WorkerCoverInventory)


@pytest.mark.parametrize("stop_times_out, exit_code", [(False, 0), (True, 1)])
def test_the_worker_process_stops_its_library_as_it_exits_even_when_its_lanes_do_not_stop(
    monkeypatch, stop_times_out, exit_code,
):
    """The cover announcer and the cover runs belong to no job, so only the process's own exit ends them."""
    import signal
    from types import SimpleNamespace

    import music_app
    from music_app import worker
    from music_app.services import problematic_index
    from music_app.worker import __main__ as worker_main

    order: list[str] = []
    handlers: list = []

    class _Runner:
        def start(self) -> None:
            handlers[0](signal.SIGINT, None)  # the stop arrives as soon as the worker runs

        def stop(self) -> None:
            order.append("lanes")
            if stop_times_out:
                raise TimeoutError("a lane did not stop")

    monkeypatch.setattr(music_app, "_create_asgi_runtime_state", lambda: SimpleNamespace(config={}))
    monkeypatch.setattr(worker, "worker_roles", lambda _config: ("covers",))
    monkeypatch.setattr(worker, "build_runner", lambda *_args, **_kwargs: _Runner())
    monkeypatch.setattr(problematic_index, "refuse_to_serve_until_ready", lambda _config: None)
    monkeypatch.setattr(signal, "signal", lambda _signum, handler: handlers.append(handler))
    monkeypatch.setattr(worker_library, "announce_cover_state", lambda *_args: order.append("announce"))
    monkeypatch.setattr(worker_library, "stop_worker_library", lambda: order.append("library"))

    assert worker_main.main(["--normal-priority"]) == exit_code
    # A new worker says what its cover runs do, so web stops showing the run of one that died. At the end the lanes
    # stop first, so a running scan hands its job back.
    assert order == ["announce", "lanes", "library"]


def test_the_worker_library_cleanup_is_torn_down_before_monkeypatch_undoes_its_patches(request):
    """Tests patch ``_ANNOUNCER`` to None; were monkeypatch undone first, the announcer they start would never
    be stopped. The cleanup fixture pins the order by depending on monkeypatch."""
    cleanup = request.session._fixturemanager.getfixturedefs("_no_worker_library_outlives_its_test", request.node)
    assert cleanup and "monkeypatch" in cleanup[-1].argnames
