"""Design slice 4: in worker mode web queues library scans for the worker and shows what the worker announces.

Unit cases with a fake control (no database); `test_library_scan_job_postgres.py` runs web and worker for real."""
import threading

import pytest

import json
from music_app.services import library_scan_job, library_watch_worker, state as state_service
from music_app.services.library_scan_job import SCAN_RUNS_IN_WORKER_KEY
from music_app.services.scan_state import QUEUED_ROOT_CHANGE_KEY


class _FakeControl:
    def __init__(self, *, running=True):
        self.running = running
        self.queued_job = 0
        self.job = None
        self.reads = 0
        self.enqueued: list[dict[str, object]] = []
        self.cancelled = 0

    def scan_worker_running(self):
        return self.running

    def enqueue(self, *, force, scan_mode, **options):
        self.enqueued.append({"force": force, "scan_mode": scan_mode, **options})
        return len(self.enqueued)

    def cancel(self):
        self.cancelled += 1
        return 1

    def latest_scan(self):
        self.reads += 1
        return self.job() if callable(self.job) else self.job


class _Logger:
    def __init__(self):
        self.warnings = []

    def warning(self, message, *args, **_kwargs):
        self.warnings.append(message % args if args else message)

    def info(self, *_args, **_kwargs):
        pass

    def exception(self, *_args, **_kwargs):
        pass


@pytest.fixture
def web_state(monkeypatch):
    submitted = []
    monkeypatch.setattr(state_service._SCAN_EXECUTOR, "submit", lambda *args, **kwargs: submitted.append(args))
    control = _FakeControl()
    library_state = state_service.empty_library_state()
    library_state[SCAN_RUNS_IN_WORKER_KEY] = control
    return library_state, control, submitted


def test_web_queues_the_scan_for_the_worker_and_runs_none_itself(web_state):
    library_state, control, submitted = web_state

    started = state_service.start_background_refresh_for_state(library_state, {}, _Logger(), force=True,
                                                               scan_mode="manual_full_rescan")

    assert started is True
    assert control.enqueued == [{"force": True, "scan_mode": "manual_full_rescan"}]
    assert submitted == [], "web runs no scan thread in worker mode"
    assert library_state["scan_in_progress"] is True and library_state["scan_mode"] == "manual_full_rescan"
    assert library_state["scan_outcome"] == "running" and library_state["scan_started_at"] > 0
    assert state_service.start_background_refresh_for_state(library_state, {}, _Logger()) is False, (
        "a second start while one runs is refused, as in process")
    assert len(control.enqueued) == 1


def test_what_the_user_asked_of_the_scan_goes_with_its_job_not_into_webs_memory(web_state):
    library_state, control, _submitted = web_state

    state_service.start_background_refresh_for_state(
        library_state, {}, _Logger(), force=True, scan_mode="manual_full_rescan",
        accepted_state_updates={"user_requested_cover_retry": True, "rescan_ignore_existing_cache": True})

    assert control.enqueued == [{"force": True, "scan_mode": "manual_full_rescan",
                                 "user_requested_cover_retry": True, "rescan_ignore_existing_cache": True}]
    assert not library_state.get("rescan_ignore_existing_cache") and not library_state.get("user_requested_cover_retry"), (
        "web runs no scan that would use them: left in its memory they would join a later, unrelated scan")


def test_without_a_scan_worker_web_starts_nothing_and_says_why(web_state):
    library_state, control, submitted = web_state
    control.running = False
    logger = _Logger()

    assert state_service.start_background_refresh_for_state(library_state, {}, logger) is False
    assert control.enqueued == [] and submitted == []
    assert library_state["scan_in_progress"] is False, "no scan shows as running when nothing would run it"
    assert logger.warnings == ["Library scan not started: no background worker runs the scan lane here."]


def test_a_scan_that_cannot_be_queued_is_not_left_running(web_state):
    library_state, control, _submitted = web_state

    def refuse(**_options):
        raise RuntimeError("database down")

    control.enqueue = refuse
    with pytest.raises(RuntimeError):
        state_service.start_background_refresh_for_state(library_state, {}, _Logger())
    assert library_state["scan_in_progress"] is False and library_state["scan_outcome"] == "failed"


def test_cancel_cancels_the_worker_job_and_shows_the_scan_cancelled(web_state):
    library_state, control, _submitted = web_state
    state_service.start_background_refresh_for_state(library_state, {}, _Logger())

    assert state_service.cancel_background_refresh_for_state(library_state) is True
    assert control.cancelled == 1
    assert library_state["scan_in_progress"] is False and library_state["scan_outcome"] == "cancelled"
    assert state_service.cancel_background_refresh_for_state(library_state) is False
    assert control.cancelled == 1, "nothing to cancel once it stopped"


def test_a_cover_saved_during_a_worker_scan_does_not_supersede_it(web_state):
    library_state, _control, _submitted = web_state
    state_service.start_background_refresh_for_state(library_state, {}, _Logger())
    generation = library_state["scan_generation"]

    result = state_service.run_authoritative_cover_commit_for_state(library_state, lambda: "saved")

    assert result == "saved"
    assert library_state["scan_in_progress"] is True and library_state["scan_generation"] == generation, (
        "the worker's publication adopts the cover; the scan goes on")
    assert state_service.take_cover_selection_interrupted_scan_mode_for_state(library_state) is None


def test_a_root_change_saved_during_a_worker_scan_queues_the_forced_scan_after_it(web_state, monkeypatch):
    library_state, control, _submitted = web_state
    marked = []
    monkeypatch.setattr(state_service, "select_scan_cache_adapter",
                        lambda _config: type("Adapter", (), {"mark_root_change_pending": staticmethod(marked.append)})())
    assert state_service.queue_root_change_scan_for_state(library_state, {}, _Logger(), "roots-b") is False, (
        "no scan runs: the caller starts one itself")
    state_service.start_background_refresh_for_state(library_state, {}, _Logger())

    assert state_service.queue_root_change_scan_for_state(library_state, {}, _Logger(), "roots-c") is True
    assert marked == ["roots-b", "roots-c"], "the pending root change is persisted first, as in process"
    assert control.enqueued[-1] == {"force": True, "scan_mode": "library_settings_update"}
    assert QUEUED_ROOT_CHANGE_KEY not in library_state, "the queue holds it, not web's memory"


@pytest.fixture
def running_scan(web_state):
    library_state, control, _submitted = web_state
    state_service.start_background_refresh_for_state(library_state, {}, _Logger(), force=True)
    return library_state, control, library_scan_job.scan_status_check(library_state, threading.Lock(), _Logger())


@pytest.mark.parametrize("job, outcome, error", [
    ({"id": 1, "state": "failed", "last_error": "RuntimeError: private detail"}, "failed",
     "The scan stopped before it finished."),
    ({"id": 1, "state": "succeeded", "last_error": None}, "completed", None),
    ({"id": 1, "state": "cancelled", "last_error": None}, "cancelled", None),
    (None, "failed", "The scan stopped before it finished."),
])
def test_a_scan_that_ended_without_telling_web_ends_there_too(running_scan, job, outcome, error):
    library_state, control, check = running_scan
    control.job = job

    check()

    assert library_state["scan_in_progress"] is False, "web shows a scan nobody runs"
    assert (library_state["scan_phase"], library_state["scan_outcome"]) == ("idle", outcome)
    assert library_state["last_error"] == error
    assert state_service.start_background_refresh_for_state(library_state, {}, _Logger()) is True


@pytest.mark.parametrize("state", ("queued", "running", "retry_wait"))
def test_a_scan_with_a_living_job_stays_running(running_scan, state):
    library_state, control, check = running_scan
    control.job = {"id": 1, "state": state, "last_error": None}

    for _ in range(4):
        check()

    assert library_state["scan_in_progress"] is True


def test_a_scan_whose_worker_is_gone_ends_at_the_second_check(running_scan):
    library_state, control, check = running_scan
    control.job, control.running = {"id": 1, "state": "running", "last_error": None}, False

    check()
    assert library_state["scan_in_progress"] is True, "a worker that is being restarted takes its scan up again"
    control.running = True
    check()
    control.running = False
    check()
    assert library_state["scan_in_progress"] is True, "the two checks are in a row"
    check()

    assert library_state["scan_in_progress"] is False and library_state["scan_outcome"] == "failed"
    assert library_state["last_error"] == "The background worker stopped before the scan finished."


def test_the_check_reads_nothing_while_no_scan_runs_or_one_is_being_queued(web_state):
    library_state, control, _submitted = web_state
    check = library_scan_job.scan_status_check(library_state, threading.Lock(), _Logger())
    check()
    control.enqueue = lambda **_options: check() or 7  # the row does not exist yet

    state_service.start_background_refresh_for_state(library_state, {}, _Logger())

    assert control.reads == 0 and control.queued_job == 7
    assert library_state["scan_in_progress"] is True


def test_a_scan_started_while_the_old_row_was_read_is_left_alone(running_scan):
    library_state, control, check = running_scan

    def old_row():
        library_state["scan_in_progress"] = False  # its end was announced, and the user starts another one
        state_service.start_background_refresh_for_state(library_state, {}, _Logger())
        return {"id": 1, "state": "succeeded", "last_error": None}

    control.job = old_row
    check()

    assert control.queued_job == 2 and library_state["scan_in_progress"] is True


def test_web_keeps_no_library_copy_in_worker_mode(web_state):
    """A save in web published its files and albums into web's copy. With the scan in the worker nothing ever
    loads that copy, so a save left a partial one: an album with only its saved tracks, a file count of one."""
    from music_app.services.edit_state import rebuild_affected_albums_in_state
    from music_app.services.library_album_index import (
        merge_file_cache_entries, publish_library_albums, replace_library_albums,
    )

    library_state, _control, _submitted = web_state
    entry = {"path": "C:/m/a/1.flac", "album": "A", "album_artist": "X", "artist": "X", "title": "one"}

    merged = merge_file_cache_entries(library_state, {"C:/m/a/1.flac": entry})
    rebuild_affected_albums_in_state(library_state, {}, merged, {"C:/m/a/1.flac"}, set())
    replace_library_albums(library_state, [], [object()], sort_key=id)
    publish_library_albums(library_state, [object()])

    assert merged == {"C:/m/a/1.flac": entry}, "the save still gets the entries it committed"
    assert library_state["file_cache"] == {} and library_state["albums"] == []

    own_state = state_service.empty_library_state()  # in process, and the worker's own scan state
    merge_file_cache_entries(own_state, {"C:/m/a/1.flac": entry})
    publish_library_albums(own_state, ["album"])
    assert own_state["file_cache"] == {"C:/m/a/1.flac": entry} and own_state["albums"] == ["album"]


def test_web_shutdown_leaves_the_worker_scan_running(web_state):
    from music_app.services.runtime_shutdown import _request_runtime_shutdown_for_state

    library_state, control, _submitted = web_state
    state_service.start_background_refresh_for_state(library_state, {}, _Logger())

    _request_runtime_shutdown_for_state(library_state)

    assert control.cancelled == 0


def test_web_copies_the_announced_scan_fields_and_runs_the_owners_it_keeps():
    library_state = state_service.empty_library_state()
    scheduled, recovered, handed = [], [], []

    class Scheduler:
        def schedule(self, reason):
            scheduled.append(reason)

    config = {
        "_MUSICBRAINZ_ENRICHMENT_SCHEDULER": Scheduler(),
        "_LIBRARY_WATCH_MANUAL_RECOVERY_CALLBACK": lambda **kwargs: recovered.append(kwargs),
    }
    handlers = library_scan_job.web_announcements(library_state, config, threading.Lock())
    generation = library_state["scan_generation"] = 7

    handlers[library_scan_job.SCAN_STATE_ANNOUNCEMENT]({"fields": {
        "scan_in_progress": True, "scan_phase": "reading", "scan_processed": 40, "scan_total": 100,
        "scan_progress_samples": [[1.0, 40, 0, 0.4]], "file_cache": {"x": 1}, "scan_generation": 99,
        "scan_stage_elapsed": {"discovering": [2.5, True], "reading": [1.0, False]},
    }})

    assert library_state["scan_in_progress"] is True and library_state["scan_phase"] == "reading"
    assert state_service.scan_percent_for_state(library_state) == 40
    assert library_state["file_cache"] == {}, "only the named scan fields are copied"
    assert library_state["scan_generation"] == generation, "web keeps its own generation"
    from music_app.services.library_indexing import resolve_scan_stage_elapsed_seconds

    elapsed = resolve_scan_stage_elapsed_seconds(library_state)
    assert elapsed["discovering"] == pytest.approx(2.5, abs=0.05)
    assert elapsed["reading"] >= 1.0

    handlers[library_scan_job.SCAN_MUSICBRAINZ_ANNOUNCEMENT]({"reason": "full_scan"})
    assert scheduled == ["full_scan"]
    assert recovered == [], "the watcher's recovery is the watching worker's job, never web's"
    assert "scan_watch_recovery" not in handlers

    library_state["relation_projection_rebuild_reason"] = "healthy"
    library_state["relation_projection_ready"] = True
    handlers[library_scan_job.SCAN_RELATION_CATCH_UP_ANNOUNCEMENT]({})
    assert library_state["relation_scan_handed_to"] == "ready", "web's own relation state decides the hand-off"


def test_web_reads_the_rules_again_once_a_scan_in_the_worker_published(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    url = "postgresql://unused"
    built = {(url, kind): {"built": kind} for kind in ("rules", "duplicate-absence", "relation-alias-maps")}
    for name in ("_UTILITY_PROJECTION_GENERATIONS", "_UTILITY_PROJECTION_REWARM"):
        monkeypatch.setattr(browse, name, {})
    monkeypatch.setattr(browse, "_UTILITY_PROJECTION_CACHE", dict(built))
    library_state = {**state_service.empty_library_state(), "last_scan": 100.0}
    announce = library_scan_job.web_announcements(library_state, {"ALBUM_HAVEN_APP_DATABASE_URL": url}, threading.Lock())[
        library_scan_job.SCAN_STATE_ANNOUNCEMENT]

    for processed in (10, 20, 30):
        announce({"fields": {"scan_in_progress": True, "scan_processed": processed, "last_scan": 100.0}})
    assert browse._UTILITY_PROJECTION_CACHE == built, "a scan's progress drops nothing"

    announce({"fields": {"scan_in_progress": False, "last_scan": 200.0}})
    assert {kind for _url, kind in browse._UTILITY_PROJECTION_CACHE} == {"duplicate-absence", "relation-alias-maps"}
    browse._UTILITY_PROJECTION_CACHE[(url, "rules")] = built[(url, "rules")]
    announce({"fields": {"scan_in_progress": False, "last_scan": 200.0}})
    assert browse._UTILITY_PROJECTION_CACHE == built, "once for each scan"


def test_the_worker_scan_announces_its_progress_and_web_owned_callbacks(monkeypatch):
    database = _FakeDatabase(job_state="running")
    monkeypatch.setattr(library_scan_job, "_connection", database.connection)
    monkeypatch.setattr(library_scan_job, "SYNC_SECONDS", 0.01)
    worker_state = state_service.empty_library_state()
    monkeypatch.setattr(library_scan_job, "_hydrated_library_state", lambda _config, _logger: worker_state)

    def scan(library_state, config, _logger, force, request_relation_catch_up=None):
        assert force is True and library_state["scan_in_progress"] is True
        library_state.update({"scan_processed": 5, "scan_total": 5, "scan_phase": "relations"})
        config["_MUSICBRAINZ_ENRICHMENT_SCHEDULER"].schedule("full_scan")
        config["_LIBRARY_WATCH_MANUAL_RECOVERY_CALLBACK"](scan_mode="manual_full_rescan", scan_started_at=1.0,
                                                          observed_root_ids={"root"})
        request_relation_catch_up()
        library_state.update({"scan_in_progress": False, "scan_outcome": "completed", "scan_phase": "idle"})

    monkeypatch.setattr(state_service, "_refresh_library_worker", scan)
    queued = []
    monkeypatch.setattr(library_watch_worker, "recover_after_scan",
                        lambda _config, **fields: queued.append(fields))
    context = _Context({"force": True, "scan_mode": "manual_full_rescan"})

    library_scan_job.run_scan_job(context)

    announced = database.announced
    kinds = [kind for kind, _fields in announced]
    assert kinds[:2] == [library_scan_job.SCAN_MUSICBRAINZ_ANNOUNCEMENT,
                         library_scan_job.SCAN_RELATION_CATCH_UP_ANNOUNCEMENT]
    # The watcher's recovery is queued for the worker that watches: one row, not an announcement to web.
    assert queued == [{"scan_mode": "manual_full_rescan", "scan_started_at": 1.0, "observed_root_ids": {"root"}}]
    last = [fields["fields"] for kind, fields in announced if kind == library_scan_job.SCAN_STATE_ANNOUNCEMENT][-1]
    assert last["scan_in_progress"] is False and last["scan_outcome"] == "completed"
    assert last["scan_processed"] == 5 and "file_cache" not in last
    assert context.recorded_progress["phase"] == "idle"


def test_the_worker_scan_runs_with_what_the_user_asked_of_it(monkeypatch):
    database = _FakeDatabase(job_state="running")
    monkeypatch.setattr(library_scan_job, "_connection", database.connection)
    monkeypatch.setattr(library_scan_job, "SYNC_SECONDS", 0.01)
    monkeypatch.setattr(library_scan_job, "_hydrated_library_state",
                        lambda _config, _logger: state_service.empty_library_state())
    seen = []

    def scan(library_state, _config, _logger, _force, request_relation_catch_up=None):
        seen.append((bool(library_state.get("rescan_ignore_existing_cache")),
                     bool(library_state.get("user_requested_cover_retry"))))
        library_state.update({"scan_in_progress": False, "scan_outcome": "completed", "scan_phase": "idle"})

    monkeypatch.setattr(state_service, "_refresh_library_worker", scan)

    library_scan_job.run_scan_job(_Context({"force": True, "scan_mode": "manual_full_rescan",
                                            "rescan_ignore_existing_cache": True, "user_requested_cover_retry": True}))
    library_scan_job.run_scan_job(_Context({"force": False, "scan_mode": "background"}))

    assert seen == [(True, True), (False, False)], "a Full Rescan reads every file again; a background scan does not"


def test_the_worker_scan_stops_when_web_cancels_its_job(monkeypatch):
    database = _FakeDatabase(job_state="cancelled")
    monkeypatch.setattr(library_scan_job, "_connection", database.connection)
    monkeypatch.setattr(library_scan_job, "SYNC_SECONDS", 0.01)
    worker_state = state_service.empty_library_state()
    monkeypatch.setattr(library_scan_job, "_hydrated_library_state", lambda _config, _logger: worker_state)
    stopped = threading.Event()

    def scan(library_state, _config, _logger, _force, request_relation_catch_up=None):
        generation = library_state["scan_generation"]
        while library_state["scan_generation"] == generation:  # the scan's own supersede check
            stopped.wait(0.01)
        stopped.set()

    monkeypatch.setattr(state_service, "_refresh_library_worker", scan)
    context = _Context({})

    library_scan_job.run_scan_job(context)

    assert stopped.is_set()
    assert worker_state["scan_outcome"] == "cancelled" and worker_state["scan_in_progress"] is False


class _Context:
    def __init__(self, payload):
        self.payload = payload
        self.config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
        self.logger = _Logger()
        self.lease_lost = False
        self.recorded_progress = {}
        self.job = type("Job", (), {"id": 1})()

    def stop_requested(self):
        return False

    def progress(self, **fields):
        self.recorded_progress = fields



class _FakeDatabase:
    """The worker's connection: the job's state for the sync loop's read, and every announcement sent."""

    def __init__(self, *, job_state):
        self.job_state = job_state
        self.announced = []

    def connection(self, _config):
        database = self

        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def execute(self, sql, params):
                if "pg_notify" in sql:
                    message = json.loads(params[1])
                    database.announced.append((message.pop("kind"), message))
                return type("Result", (), {"fetchone": lambda _self: {"state": database.job_state}})()

            def commit(self):
                pass

        return Connection()


def test_a_worker_stop_during_the_jobs_load_of_the_library_hands_the_job_back(monkeypatch):
    from music_app.services import foreground_requests
    from music_app.worker.runner import JobStopped

    database = _FakeDatabase(job_state="running")
    monkeypatch.setattr(library_scan_job, "_connection", database.connection)
    asked = []

    def load(_config, _logger):
        foreground_requests.pause()  # a pause point of the read: it asks the job
        pytest.fail("the read goes on after the stop")

    monkeypatch.setattr(library_scan_job, "_hydrated_library_state", load)
    monkeypatch.setattr(state_service, "_refresh_library_worker",
                        lambda *_a, **_k: pytest.fail("a job stopped while loading starts no scan"))
    context = _Context({"force": True})
    context.stop_requested = lambda: asked.append(True) or True

    with pytest.raises(JobStopped):
        library_scan_job.run_scan_job(context)

    assert asked, "the read asked whether the worker stops"
    assert database.announced == [], "nothing was announced for a scan that never started"


def _library_entries(albums: int, tracks: int = 10) -> dict[str, dict[str, object]]:
    return {
        path: {"path": path, "filename": f"{track}.mp3", "title": f"Track {track}", "track_number": track,
               "artist": f"Artist {album % 50}", "album_artist": f"Artist {album % 50}", "album": f"Album {album}",
               "year": 2000}
        for album in range(albums) for track in range(tracks)
        for path in [f"/music/Artist {album % 50}/Album {album}/{track}.mp3"]
    }


def test_a_stop_during_the_grouping_of_the_loaded_library_ends_it_at_its_next_pause():
    # A worker stopped while it grouped 160,000 loaded files answered only after the grouping, over 8 s later,
    # and was killed.
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.scan_cache_persistence import ScanCacheReadStopped, stoppable_snapshot_read

    entries = _library_entries(200)
    asked = []
    with stoppable_snapshot_read(lambda: asked.append(True) or False):
        assert len(build_albums_from_file_cache(entries)) == 200, "a grouping nobody stops is complete"
    pauses = len(asked)
    assert pauses >= 4 * len(entries) // 250, "every pass over the files asks"

    for stop_at in range(1, pauses + 1):
        asked.clear()
        with pytest.raises(ScanCacheReadStopped), stoppable_snapshot_read(
            lambda: asked.append(True) or len(asked) >= stop_at
        ):
            build_albums_from_file_cache(entries)
        assert len(asked) == stop_at, "nothing goes on after the pause that saw the stop"

    asked.clear()
    build_albums_from_file_cache(entries)
    assert asked == [], "outside the block nobody is asked"
