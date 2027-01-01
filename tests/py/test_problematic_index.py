"""Unit cases of the persisted Problematic Files index that need no database."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import problematic_index


def _failing_repository(database_url):
    def connect():
        raise PermissionError("permission denied for table problematic_index_items")

    return SimpleNamespace(
        _config={problematic_index.ENABLED_KEY: "1"},
        _use_shared_connection_pool=True,
        _database_url=database_url,
        _connect_to_database=connect,
    )


def test_only_the_index_batch_reads_musicbrainz_labels_with_its_scope():
    """A save's scope answers three columns. The labels are the index batch's: read by a save too, they made its
    scope statement three to four times slower, and the save threw them away."""
    save, batch = (" ".join(sql.split()) for sql in (problematic_index._SCOPE_SQL, problematic_index._STORED_SCOPE_SQL))

    assert "musicbrainz" not in save.lower()
    assert "as musicbrainz_labels from scoped" in batch
    for sql in (save, batch):
        assert "select scoped.id as album_id, albums.album_key, coalesce(array(" in sql
        assert "{labels}" not in sql and "{old_identities}" not in sql


def test_a_failed_maintenance_pass_backs_off_instead_of_restarting_on_every_poll(monkeypatch):
    """sandbox2 (11-19): a backfill without DELETE on its table restarted on each 2 s poll,
    re-evaluating ~2,700 albums every time."""
    repository = _failing_repository("postgresql://fixture/backoff")
    submitted = []
    monkeypatch.setattr(problematic_index._EXECUTOR, "submit", lambda function, *args: submitted.append(args))
    clock = [1000.0]
    monkeypatch.setattr(problematic_index.time, "monotonic", lambda: clock[0])

    problematic_index._maintain(repository)  # the failing pass
    problematic_index.queue_maintenance(repository)
    clock[0] += problematic_index.RETRY_AFTER_FAILURE_SECONDS - 1
    problematic_index.queue_maintenance(repository)
    assert submitted == [], "No new pass while the back-off lasts."

    clock[0] += 2
    problematic_index.queue_maintenance(repository)
    assert len(submitted) == 1, "A pass is queued again once the back-off has passed."
    problematic_index._QUEUED.discard(repository._database_url)
    problematic_index._RETRY_NOT_BEFORE.pop(repository._database_url, None)


def test_an_inline_refresh_drains_albums_and_loose_groups_on_leases_of_their_own(monkeypatch):
    """Case 55: a read that finds marked albums and marked loose groups drains each on its own lease. On one
    lease (not autocommit) the loose-group drain ran inside the transaction the album drain left open, its SET
    TRANSACTION ISOLATION LEVEL failed, and Problematic Files stayed "indexing" after a stray joined an album or
    an artist was renamed."""
    from contextlib import contextmanager

    leases, drained = [], []

    class Lease:
        def __init__(self):
            self.committed = False

        def __enter__(self):
            leases.append(self)
            return self

        def __exit__(self, exc_type, *_exc):
            self.committed = exc_type is None
            return False

    class Browse:
        def execute(self, sql, params=None):
            if "problematic_index_dirty_albums" in sql:
                return SimpleNamespace(fetchall=lambda: [{"album_id": 7, "marked_xid": "1"}])
            return SimpleNamespace(fetchall=lambda: [{"item_key": "loose", "root_id": 1, "folder": "f",
                                                      "marked_xid": "1"}])

    @contextmanager
    def browse_lease():
        yield Browse()

    repository = SimpleNamespace(
        _config={problematic_index.ENABLED_KEY: "1"},
        _use_shared_connection_pool=True,
        _database_url="postgresql://fixture/refresh-leases",
        _browse_connection_context=browse_lease,
        _connect_to_database=Lease,
    )
    monkeypatch.setattr(problematic_index, "_library_id", lambda _connection: 1)
    monkeypatch.setattr(problematic_index, "_state", lambda *_args: "ready")
    monkeypatch.setattr(problematic_index, "_library_and_state", lambda _connection: (1, "ready"))
    monkeypatch.setattr(problematic_index, "_drain",
                        lambda _repository, connection, *_a, **_k: drained.append(("albums", connection)))
    monkeypatch.setattr(problematic_index, "_drain_groups",
                        lambda _repository, connection, *_a, **_k: drained.append(("groups", connection)))

    assert problematic_index.refresh(repository) is True

    assert [kind for kind, _connection in drained] == ["albums", "groups"]
    assert drained[0][1] is not drained[1][1], "the two drains never share one lease's implicit transaction"
    assert all(lease.committed for lease in leases), "each drain's lease is committed when it ends"
    problematic_index._READY.discard(repository._database_url)


class _WorkerConnection:
    """The worker's own connection: records its statements and whether it was closed."""

    def __init__(self, acquired):
        self.acquired, self.statements, self.closed = acquired, [], False

    def __enter__(self):
        return self

    def __exit__(self, *_failure):
        self.closed = True
        return False

    def execute(self, sql, _params=None):
        self.statements.append(sql)
        return SimpleNamespace(fetchone=lambda: {"locked": self.acquired} if "advisory" in sql else None)


@pytest.mark.parametrize("acquired", [True, False])
@pytest.mark.parametrize("pass_fails", [False, True])
@pytest.mark.parametrize("caller", ["maintenance", "deploy step"])
def test_the_evaluation_lock_lives_on_the_workers_own_connection_and_is_released_on_every_path(
    monkeypatch, acquired, pass_fails, caller,
):
    """BI-15 (6.5, hosted run 45209596512): the evaluation lock is a session advisory lock, so the function
    that takes it opens the connection nobody borrows next itself; a helper taking it on whatever connection
    a caller passes cannot prove that. Maintenance and the deploy step unlock whether their pass ends or
    raises, and close the connection."""
    connections = []

    def worker_connection(_repository):
        connections.append(_WorkerConnection(acquired))
        return connections[-1]

    def bring_up_to_date(*_args, **_kwargs):
        if pass_fails:
            raise RuntimeError("evaluation pass failed")
        return 0, 0

    monkeypatch.setattr(problematic_index, "_worker_connection", worker_connection)
    monkeypatch.setattr(problematic_index, "_library_id", lambda _connection: 1)
    monkeypatch.setattr(problematic_index, "_bring_up_to_date", bring_up_to_date)
    repository = SimpleNamespace(_database_url=f"postgresql://fixture/evaluation-lock-{caller}",
                                 build_problematic_file_detail_payload=lambda _key: None)

    if caller == "maintenance":
        problematic_index._maintain(repository)  # a failed pass is logged and retried later
        problematic_index._RETRY_NOT_BEFORE.pop(repository._database_url, None)
    elif not acquired:
        with pytest.raises(problematic_index.PreparationError, match="Another process"):
            problematic_index.prepare_for_serving(repository)
    elif pass_fails:
        with pytest.raises(RuntimeError, match="evaluation pass failed"):
            problematic_index.prepare_for_serving(repository)
    else:
        problematic_index.prepare_for_serving(repository)

    assert len(connections) == 1 and connections[0].closed
    unlocks = [sql for sql in connections[0].statements if "pg_advisory_unlock" in sql]
    assert unlocks == (["select pg_advisory_unlock(%s, %s::integer)"] if acquired else [])


def test_every_session_lock_is_taken_in_the_function_that_opens_the_workers_own_connection(tmp_path):
    """BI-15 (6.5, hosted run 45209596512): the freeze guard rejects a session advisory lock taken by a helper
    on a caller's connection, since nothing there proves that connection is one nobody borrows next."""
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "bounded_interaction_discovery.py"
    spec = importlib.util.spec_from_file_location("bounded_interaction_discovery", path)
    discovery = sys.modules.get(spec.name) or importlib.util.module_from_spec(spec)
    if spec.name not in sys.modules:
        sys.modules[spec.name] = discovery
        spec.loader.exec_module(discovery)
    module = tmp_path / "music_app" / "services" / "problematic_index.py"
    module.parent.mkdir(parents=True)
    module.write_text(Path(problematic_index.__file__).read_text(encoding="utf-8"), encoding="utf-8")

    hazards = [hazard for hazard in discovery.analyze_python_repository(tmp_path)["hazards"]
               if hazard["rule"] == "BI-15" and "session-state" in hazard["operation"]]

    assert [(hazard["function"], hazard["line"]) for hazard in hazards] == []


def _marked_index_repository(pending, opened):
    """A ready index with ``pending`` marked albums; evaluating them opens a connection of its own."""
    from contextlib import contextmanager

    class Browse:
        def execute(self, sql, params=None):
            if sql == problematic_index._WAITING_MARKS_SQL:
                return SimpleNamespace(fetchone=lambda: {"marked": pending > 0})
            if "problematic_index_dirty_albums" in sql and "limit" in sql:
                rows = [{"album_id": index + 1, "marked_xid": "1"} for index in range(pending)]
                return SimpleNamespace(fetchall=lambda: rows[:params[-1]], fetchone=lambda: rows[0] if rows else None)
            if "problematic_loose_groups" in sql and "limit" in sql:
                return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)
            return SimpleNamespace(fetchone=lambda: {"marked": pending > 0}, fetchall=lambda: [])

    @contextmanager
    def browse_lease():
        yield Browse()

    @contextmanager
    def own_connection():
        opened.append("connection")
        yield SimpleNamespace(execute=lambda *_a, **_k: SimpleNamespace(fetchone=lambda: None, fetchall=lambda: []))

    return SimpleNamespace(
        _config={problematic_index.ENABLED_KEY: "1"},
        _use_shared_connection_pool=True,
        _database_url=f"postgresql://fixture/scan-aware-{pending}-{id(opened)}",
        _browse_connection_context=browse_lease,
        _connect_to_database=own_connection,
    )


def _ready_index(monkeypatch, evaluations, queued):
    monkeypatch.setattr(problematic_index, "_library_id", lambda _connection: 1)
    monkeypatch.setattr(problematic_index, "_state", lambda *_args: "ready")
    monkeypatch.setattr(problematic_index, "_library_and_state", lambda _connection: (1, "ready"))
    monkeypatch.setattr(problematic_index, "_duplicate_results_state", lambda _connection, _library_id: "ready")
    monkeypatch.setattr(problematic_index, "_drain", lambda *_a, **_k: evaluations.append("albums") or 0)
    monkeypatch.setattr(problematic_index, "_drain_groups", lambda *_a, **_k: evaluations.append("groups") or 0)
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda repository: queued.append(repository))


def test_web_hearing_the_ready_announcement_counts_every_backfill_done(monkeypatch):
    """The worker announces ready once its pass has filled the index, the duplicate results and the reason counts
    (`_bring_up_to_date`). Web, in its own process, has only that announcement: it must count all three done, or
    /status stays pending and each poll that finds no live job queues another pass."""
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture/ready-announcement", problematic_index.ENABLED_KEY: "1"}
    for seen in ("_READY", "_DUPLICATES_READY", "_REASON_COUNTS_READY"):
        monkeypatch.setattr(problematic_index, seen, set())
    queued = []
    monkeypatch.setattr(problematic_index, "_available", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_in_worker", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_live_job", lambda _repository: None)
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda repository: queued.append(repository))
    repository = SimpleNamespace(_config=config, _database_url="postgresql://fixture/ready-announcement")

    problematic_index.web_announcements(config)[problematic_index.READY_ANNOUNCEMENT]({"first_item_key": None})

    assert not problematic_index.in_progress(repository), "web still reports Problematic Files work pending"
    assert queued == [], "a status poll queued another pass after the worker said the index is ready"


def _forget(repository):
    for seen in (problematic_index._DUPLICATES_READY, problematic_index._READY):
        seen.discard(repository._database_url)


def test_a_card_read_during_a_library_scan_leaves_the_marks_to_the_background_pass(monkeypatch):
    """Search during a scan (owner, 11-29): a scan marks albums as it publishes; with 50 or fewer waiting,
    every gallery or search read evaluated them inline (0.4-1 s per search). While a scan runs, a read
    serves the stored results and queues the marks."""
    evaluations, opened, queued = [], [], []
    repository = _marked_index_repository(20, opened)
    _ready_index(monkeypatch, evaluations, queued)
    try:
        with problematic_index.library_scan(repository):
            queued.clear()
            assert problematic_index.duplicate_results_readable(repository) is True
            assert (evaluations, opened) == ([], []), "a card read evaluated marks while a scan ran"
            assert queued == [repository], "the waiting marks were not handed to the background pass"
    finally:
        _forget(repository)


@pytest.mark.parametrize("job, evaluated", [({"state": "running"}, []), ({"state": "queued"}, ["albums"]), (None, ["albums"])])
def test_a_card_read_during_the_workers_library_scan_leaves_the_marks_to_the_background_pass(monkeypatch, job, evaluated):
    """In worker mode the scan runs in the other process: only its job row says so here."""
    evaluations, opened, queued, asked = [], [], [], []
    repository = _marked_index_repository(20, opened)
    _ready_index(monkeypatch, evaluations, queued)
    monkeypatch.setattr(problematic_index, "_in_worker", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_live_job", lambda _repository, kind: asked.append(kind) or job)
    try:
        assert problematic_index.duplicate_results_readable(repository) is True
    finally:
        _forget(repository)
    assert asked == ["library.scan"], "the scan's job is read once"
    assert evaluations == evaluated


def test_a_card_read_with_no_library_scan_still_evaluates_a_saves_few_marks_inline(monkeypatch):
    """FTC-TAGS-015 stays as it was: with no scan running, the next card read evaluates the few
    albums a save marked, so a pair it formed or broke shows on both cards at once."""
    evaluations, opened, queued = [], [], []
    repository = _marked_index_repository(20, opened)
    _ready_index(monkeypatch, evaluations, queued)
    try:
        assert problematic_index.duplicate_results_readable(repository) is True
    finally:
        _forget(repository)
    assert evaluations == ["albums"], "with no scan running, the read no longer evaluates the marks inline"


def test_the_end_of_a_library_scan_hands_its_marks_to_the_background_pass(monkeypatch):
    """However the scan ends (finished, cancelled or failed), its marks are evaluated by the background pass,
    and reads evaluate inline again."""
    evaluations, opened, queued = [], [], []
    repository = _marked_index_repository(20, opened)
    _ready_index(monkeypatch, evaluations, queued)
    try:
        with pytest.raises(RuntimeError):
            with problematic_index.library_scan(repository):
                queued.clear()
                raise RuntimeError("the scan failed")
        assert queued == [repository], "the end of the scan queued no background pass"
        assert problematic_index.duplicate_results_readable(repository) is True
        assert evaluations == ["albums"], "reads did not evaluate inline again after the scan ended"
    finally:
        _forget(repository)


def test_a_library_scan_registers_itself_for_the_whole_refresh(monkeypatch):
    """The scan worker is the owner of the signal: card reads see it for exactly the scan's run."""
    from music_app.services import state

    seen = []
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture/scan-worker"}
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    monkeypatch.setattr(state, "refresh_library_state", lambda *_a, **_k: seen.append(
        problematic_index.library_scan_running(config["ALBUM_HAVEN_APP_DATABASE_URL"])))

    state.refresh_library_for_state({}, config, SimpleNamespace())

    assert seen == [True], "card reads did not see the running scan"
    assert problematic_index.library_scan_running(config["ALBUM_HAVEN_APP_DATABASE_URL"]) is False


def test_an_inline_evaluation_failure_keeps_serving_the_ready_index_and_hands_the_marks_to_the_pass(monkeypatch):
    """PR #159 review M5: a failed inline drain never turns a ready list into "indexing 0/0"."""
    from contextlib import contextmanager

    queued = []

    class Browse:
        def execute(self, sql, params=None):
            if "problematic_index_dirty_albums" in sql:
                return SimpleNamespace(fetchall=lambda: [{"album_id": 7, "marked_xid": "1"}])
            return SimpleNamespace(fetchall=lambda: [])

    @contextmanager
    def lease():
        yield Browse()

    def failing_drain(*_args, **_kwargs):
        raise RuntimeError("inline evaluation failed")

    repository = SimpleNamespace(
        _config={problematic_index.ENABLED_KEY: "1"}, _use_shared_connection_pool=True,
        _database_url="postgresql://fixture/inline-failure", _browse_connection_context=lease,
        _connect_to_database=lease,
    )
    monkeypatch.setattr(problematic_index, "_library_id", lambda _connection: 1)
    monkeypatch.setattr(problematic_index, "_state", lambda *_args: "ready")
    monkeypatch.setattr(problematic_index, "_library_and_state", lambda _connection: (1, "ready"))
    monkeypatch.setattr(problematic_index, "_drain", failing_drain)
    monkeypatch.setattr(problematic_index, "queue_maintenance", queued.append)

    assert problematic_index.refresh(repository) is True, "the ready index stays readable"
    assert queued == [repository], "the background pass evaluates the marks the inline drain could not"
    problematic_index._READY.discard(repository._database_url)


def test_a_failed_backfill_parks_for_its_builder_version_until_an_explicit_retry(monkeypatch):
    """PR #159 review M5: a failed whole-library backfill is not rerun every 300 s from /status polls; it parks,
    logged and visible in /status, until an explicit retry (the owner's prepare step or a restart)."""
    repository = SimpleNamespace(
        _config={problematic_index.ENABLED_KEY: "1"}, _use_shared_connection_pool=True,
        _database_url="postgresql://fixture/parked-backfill", build_problematic_file_detail_payload=lambda _key: None,
    )
    submitted, connections = [], []

    def worker_connection(_repository):
        connections.append(_WorkerConnection(True))
        return connections[-1]

    def failing_backfill(*_args, **_kwargs):
        raise PermissionError("permission denied for table problematic_index_items")

    monkeypatch.setattr(problematic_index._EXECUTOR, "submit", lambda function, *args: submitted.append(args))
    monkeypatch.setattr(problematic_index, "_worker_connection", worker_connection)
    monkeypatch.setattr(problematic_index, "_library_id", lambda _connection: 1)
    monkeypatch.setattr(problematic_index, "_state", lambda *_args: None)
    monkeypatch.setattr(problematic_index, "_library_and_state", lambda _connection: (1, None))
    monkeypatch.setattr(problematic_index, "_backfill", failing_backfill)
    clock = [1000.0]
    monkeypatch.setattr(problematic_index.time, "monotonic", lambda: clock[0])
    try:
        problematic_index._maintain(repository)

        parked = problematic_index.parked_backfill(repository)
        assert parked == {"builder_version": problematic_index.BUILDER_VERSION,
                          "error": "PermissionError"}, "the failure is named only, never a driver's message"
        clock[0] += problematic_index.RETRY_AFTER_FAILURE_SECONDS * 10
        assert problematic_index.in_progress(repository) is False, "a parked backfill is not running work"
        problematic_index.queue_maintenance(repository)
        assert submitted == [], "no /status poll or request reruns the whole-library pass"
        assert len(connections) == 1, "the backfill ran once"
    finally:
        problematic_index._QUEUED.discard(repository._database_url)
        problematic_index._PARKED_BACKFILLS.pop(repository._database_url, None)
        problematic_index._RETRY_NOT_BEFORE.pop(repository._database_url, None)


def test_the_library_status_shows_a_parked_problematic_files_backfill():
    source = (Path(__file__).resolve().parents[2] / "music_app/routes/api_read_asgi_routes.py").read_text(encoding="utf-8")
    assert 'payload["problematic_index_parked"] = problematic_index.parked_backfill(repository)' in source


def test_loose_tracks_problem_icon_names_the_track_reasons_its_group_still_lists(monkeypatch):
    """Owner (2026-12-01, "Own + shared folder"): a Loose Tracks "!" names that track's own problems plus the
    folder's shared ones (Missing year, Missing cover art), never another track's own. An album item, or a group
    indexed before its tracks' reasons were, names the entry's reasons. Pages never send the per-track map."""
    import json
    from contextlib import contextmanager

    loose = {"key": "loose::untagged", "track_paths": ["U/01.mp3", "U/02.mp3", "U/03.mp3"],
             "problem_reasons": ["Missing year", "Missing artist and album", "Missing title", "Missing cover art"],
             "track_problem_reasons": {"U/01.mp3": ["Missing artist and album", "Ignored meanwhile"],
                                       "U/02.mp3": ["Missing title"]}}
    legacy = {"key": "loose::legacy", "track_paths": ["L/01.mp3"], "problem_reasons": ["Missing album"]}
    album = {"key": "a::b", "track_paths": ["A/01.mp3"], "problem_reasons": ["Missing cover art"]}

    class Browse:
        def execute(self, sql, params=None):
            return SimpleNamespace(fetchall=lambda: [{"item": json.dumps(item)} for item in (loose, legacy, album)])

    @contextmanager
    def browse_lease():
        yield Browse()

    repository = SimpleNamespace(_browse_connection_context=browse_lease)
    monkeypatch.setattr(problematic_index, "refresh", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_with_pending_ignores", lambda _r, _c, items, _marked=None: items)

    assert problematic_index.listed_track_problems(
        repository, ["U/01.mp3", "U/02.mp3", "U/03.mp3", "L/01.mp3", "A/01.mp3"],
    ) == {
        "U/01.mp3": {"key": "loose::untagged",
                     "problem_reasons": ["Missing year", "Missing artist and album", "Missing cover art"]},
        "U/02.mp3": {"key": "loose::untagged", "problem_reasons": ["Missing year", "Missing title", "Missing cover art"]},
        "U/03.mp3": {"key": "loose::untagged", "problem_reasons": ["Missing year", "Missing cover art"]},
        "L/01.mp3": {"key": "loose::legacy", "problem_reasons": ["Missing album"]},
        "A/01.mp3": {"key": "a::b", "problem_reasons": ["Missing cover art"]},
    }
    page, _reasons, _revision = problematic_index._read(repository, limit=None, after=None, needle="", reasons=(),
                                             with_reason_types=False)
    assert all("track_problem_reasons" not in item for item in page)


@pytest.mark.parametrize("marked_album_id", [99, None])
def test_a_page_read_while_the_pass_holds_a_saves_mark_shows_the_album_as_its_rows_are_now(
    monkeypatch, marked_album_id,
):
    """FTC-UTIL-PROBLEMS-007: a save that repaired an album marks it, and the background pass it queued holds
    that mark, so the read's inline evaluation cannot take it. The page must still not list what the save
    repaired: a page album still marked is built again from its own rows (no problem left: it leaves the page),
    while an album no change marked is served from the index as stored."""
    import json
    from contextlib import contextmanager

    from music_app.services import library_browse_postgres, rule_state_postgres

    repaired = {"key": "ддт::студийные записи::year::1988", "track_paths": ["D/01.mp3"],
                "problem_reasons": ["Incomplete track order: 14, 15"]}
    other = {"key": "z::other", "track_paths": ["Z/01.mp3"], "problem_reasons": ["Missing cover art"]}
    page_rows = [
        {"item": json.dumps(repaired), "marked_album_id": marked_album_id, "reason_types": None},
        {"item": json.dumps(other), "marked_album_id": None, "reason_types": None},
    ]
    built_from_rows: list[list[int]] = []

    class Browse:
        def execute(self, sql, params=None):
            return SimpleNamespace(fetchall=lambda: page_rows)

    @contextmanager
    def browse_lease():
        yield Browse()

    def load_rows(*, connection, album_ids, leave_seqscan_off):
        built_from_rows.append(album_ids)
        return [{"album_id": album_id} for album_id in album_ids]

    repository = SimpleNamespace(
        _browse_connection_context=browse_lease,
        _load_problematic_file_rows=load_rows,
        # The repaired album's own rows now hold no problem.
        _build_problematic_files_payload_from_rows=lambda **_options: {"items": []},
    )
    monkeypatch.setattr(problematic_index, "refresh", lambda _repository: True)
    monkeypatch.setattr(rule_state_postgres, "pending_ignored_repairs", lambda _connection, _identities=None: None)
    monkeypatch.setattr(library_browse_postgres, "_lay_pending_ignored_repairs", lambda rows, _connection: rows)

    page, _reasons, _revision = problematic_index._read(repository, limit=50, after=None, needle="", reasons=(),
                                             with_reason_types=False)

    if marked_album_id is None:
        assert [item["key"] for item in page] == [repaired["key"], other["key"]]
        assert built_from_rows == []
    else:
        assert [item["key"] for item in page] == [other["key"]]
        assert built_from_rows == [[marked_album_id]]


@pytest.mark.parametrize(("limit", "after", "needle", "listed"), [
    # The first page lists the new album in its place.
    (50, None, "", ["a::first", "m::watcher rule gone album", "z::other"]),
    # A full page holds it in its place: the item after it moves to the next page.
    (1, None, "", ["a::first", "m::watcher rule gone album"]),
    # A page after it, or a search it does not match, does not list it.
    (50, ("n", "", "", ""), "", ["z::other"]),
    (50, None, "other", ["z::other"]),
])
def test_a_page_read_while_the_pass_holds_a_new_albums_mark_lists_that_album(
    monkeypatch, limit, after, needle, listed,
):
    """FTC-UTIL-PROBLEMS-023 (heavy-gate run 48192538540): the watcher indexed a new album with a problem and
    marked it; the background pass held the mark, so the read's inline evaluation could not take it, and the
    index had no item for the album yet. The page must still list it where it sorts: a marked album the index
    does not list is built from its own rows, at most the inline-evaluation limit."""
    import json
    from contextlib import contextmanager

    from music_app.services import library_browse_postgres, rule_state_postgres

    first = {"key": "a::first", "name": "A First", "track_paths": ["A/01.mp3"], "problem_reasons": ["Missing cover art"]}
    other = {"key": "z::other", "name": "Z Other", "track_paths": ["Z/01.mp3"], "problem_reasons": ["Missing cover art"]}
    new = {"key": "m::watcher rule gone album", "name": "M Watcher Rule Gone Album", "track_paths": ["M/01.mp3"],
           "problem_reasons": ["Missing track number"]}
    # The page as the index serves it: limit + 1 rows when more follow.
    stored = [item for item in (first, other) if after is None or item["name"].lower() > after[0]]
    if needle:
        stored = [item for item in stored if needle in problematic_index.search_text(item)]
    page_rows = [{"item": json.dumps(item), "marked_album_id": None, "reason_types": None,
                  "marked_unlisted_album_ids": [0, 401]} for item in stored[:limit + 1]]
    built_from_rows: list[list[int]] = []

    class Browse:
        def execute(self, sql, params=None):
            return SimpleNamespace(fetchall=lambda: page_rows)

    @contextmanager
    def browse_lease():
        yield Browse()

    def load_rows(*, connection, album_ids, leave_seqscan_off):
        built_from_rows.append(album_ids)
        return [{"album_id": album_id} for album_id in album_ids]

    repository = SimpleNamespace(
        _browse_connection_context=browse_lease,
        _load_problematic_file_rows=load_rows,
        _build_problematic_files_payload_from_rows=lambda **_options: {"items": [new]},
    )
    monkeypatch.setattr(problematic_index, "refresh", lambda _repository: True)
    monkeypatch.setattr(rule_state_postgres, "pending_ignored_repairs", lambda _connection, _identities=None: None)
    monkeypatch.setattr(library_browse_postgres, "_lay_pending_ignored_repairs", lambda rows, _connection: rows)

    page, _reasons, _revision = problematic_index._read(repository, limit=limit, after=after, needle=needle, reasons=(),
                                             with_reason_types=False)

    assert [item["key"] for item in page] == listed
    assert built_from_rows == [[401]]


@pytest.mark.parametrize(("ready", "marked", "scanning", "queued"), [
    (True, False, False, 0),
    (True, True, False, 1),
    (True, True, True, 0),  # the scan's end queues the pass
    (False, True, False, 0),  # readiness queues it (in_progress)
])
def test_the_status_revision_hands_a_waiting_change_to_the_pass_in_one_statement(
    monkeypatch, ready, marked, scanning, queued,
):
    """Every open page polls it. A scan in the worker process: test_problematic_index_worker_postgres.py."""
    statements, passes = [], []

    @contextmanager
    def browse_lease():
        yield SimpleNamespace(execute=lambda sql: statements.append(sql) or SimpleNamespace(
            fetchone=lambda: {"revision": "7", "marked": marked} if ready else None))

    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", "inprocess")
    monkeypatch.setattr(problematic_index, "queue_maintenance", passes.append)
    repository = SimpleNamespace(
        _config={problematic_index.ENABLED_KEY: "1"}, _use_shared_connection_pool=True,
        _database_url="postgresql://fixture/revision", _browse_connection_context=browse_lease,
    )
    if scanning:
        monkeypatch.setitem(problematic_index._SCANNING, repository._database_url, 1)

    assert problematic_index.revision(repository) == ("7" if ready else None)
    assert len(statements) == 1
    assert passes == [repository] * queued
