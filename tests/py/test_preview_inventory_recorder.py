"""The queue between a generated preview and its inventory row: a cover never waits for that row."""

from __future__ import annotations

import logging
from pathlib import Path
import threading

import pytest

from music_app.services.preview_inventory_recorder import PreviewInventoryRecorder

SOURCE = Path("music/Private Artist/Private Album/cover.jpg")


class _Writes:
    """Records what was written; `gate` holds every write until it is set."""

    def __init__(self, *, held: bool = False, fail=()):
        self.written: list[str] = []
        self.threads: set[str] = set()
        self.started = threading.Event()
        self.gate = threading.Event()
        self._fail = set(fail)
        if not held:
            self.gate.set()

    def __call__(self, _source, preview):
        self.threads.add(threading.current_thread().name)
        self.started.set()
        assert self.gate.wait(30), "the test never released the write"
        if preview.name in self._fail:
            raise ConnectionError(f"no database for {preview}")
        self.written.append(preview.name)


@pytest.fixture
def queue(caplog):
    caplog.set_level(logging.INFO)
    made = []

    def make(writes, **options):
        recorder = PreviewInventoryRecorder(writes, logger=logging.getLogger("music_app.test"), **options)
        made.append((recorder, writes))
        return recorder

    yield make
    for recorder, writes in made:
        writes.gate.set()
        recorder.stop(timeout_seconds=10)


def _preview(name: str) -> Path:
    return Path("previews/Private Album") / name


def test_a_recording_returns_while_an_earlier_one_is_still_being_written(queue):
    writes = _Writes(held=True)
    recorder = queue(writes)

    recorder(SOURCE, _preview("a.jpg"))
    assert writes.started.wait(10)
    recorder(SOURCE, _preview("b.jpg"))
    recorder(SOURCE, _preview("c.jpg"))

    assert writes.written == []
    writes.gate.set()
    assert recorder.flush(timeout_seconds=10) == 0
    assert writes.written == ["a.jpg", "b.jpg", "c.jpg"]
    assert len(writes.threads) == 1, "one thread writes every row"


def test_a_preview_waiting_to_be_recorded_is_queued_once(queue):
    writes = _Writes(held=True)
    recorder = queue(writes)
    recorder(SOURCE, _preview("first.jpg"))
    assert writes.started.wait(10)

    for _ in range(50):
        recorder(SOURCE, _preview("same.jpg"))

    writes.gate.set()
    assert recorder.flush(timeout_seconds=10) == 0
    assert writes.written == ["first.jpg", "same.jpg"]


def test_a_failed_write_is_logged_without_a_path_and_the_next_one_is_still_written(queue, caplog):
    writes = _Writes(fail={"lost.jpg"})
    recorder = queue(writes)

    recorder(SOURCE, _preview("lost.jpg"))
    recorder(SOURCE, _preview("kept.jpg"))

    assert recorder.flush(timeout_seconds=10) == 0
    assert writes.written == ["kept.jpg"], "a failed write is not retried and does not end the thread"
    failures = [record.getMessage() for record in caplog.records if "ConnectionError" in record.getMessage()]
    assert len(failures) == 1
    assert "Private" not in caplog.text and "lost.jpg" not in caplog.text


def test_a_full_queue_drops_new_rows_and_logs_their_count_without_a_path(queue, caplog):
    writes = _Writes(held=True)
    recorder = queue(writes, capacity=2)
    recorder(SOURCE, _preview("writing.jpg"))
    assert writes.started.wait(10)

    for name in ("one.jpg", "two.jpg", "three.jpg", "four.jpg", "five.jpg"):
        recorder(SOURCE, _preview(name))

    writes.gate.set()
    assert recorder.stop(timeout_seconds=10) == 0
    assert writes.written == ["writing.jpg", "one.jpg", "two.jpg"]
    dropped = [record.getMessage() for record in caplog.records if "queue is full" in record.getMessage()]
    assert len(dropped) == 2, "the first drop is logged at once, the total once the queue is empty"
    assert dropped[-1].startswith("3 ")
    assert "Private" not in caplog.text


def test_a_stop_writes_what_is_queued(queue, caplog):
    writes = _Writes()
    recorder = queue(writes)
    for name in ("a.jpg", "b.jpg"):
        recorder(SOURCE, _preview(name))

    assert recorder.stop(timeout_seconds=10) == 0
    assert writes.written == ["a.jpg", "b.jpg"]
    assert "not recorded" not in caplog.text


def test_a_stop_gives_up_at_its_limit_and_logs_how_many_rows_are_left(queue, caplog):
    writes = _Writes(held=True)
    recorder = queue(writes)
    recorder(SOURCE, _preview("held.jpg"))
    assert writes.started.wait(10)
    recorder(SOURCE, _preview("waiting.jpg"))

    assert recorder.stop(timeout_seconds=0.05) == 2
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("2 ")]
    writes.gate.set()
    recorder.flush(timeout_seconds=10)
    assert writes.written == ["held.jpg"], "a row given up on is not written after the stop"
    assert "Private" not in caplog.text


# The route, the gallery's own generation and the app's wiring.

@pytest.fixture
def app(tmp_path, monkeypatch):
    from tests.py.asgi_testing import create_test_asgi_app, runtime_app_from_asgi_app

    from music_app.services.library_roots import normalize_library_root_settings

    app = runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"

    class LibraryRoots:
        def __init__(self, _config):
            pass

        def load_settings(self):
            return normalize_library_root_settings({}, fallback_main_root=Path(app.config["MUSIC_DIR"]).resolve())

    monkeypatch.setattr("music_app.services.library_roots.PostgresLibraryRootSettingsStore", LibraryRoots)
    return app


def _cover(app, name: str) -> Path:
    from PIL import Image

    path = app.config["MUSIC_DIR"] / "Artist" / name / "cover.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 640), "teal").save(path)
    return path


def _answer(asgi_app, cover_path: Path):
    """The cover's answer; a request that waits for the held row fails here instead of hanging."""
    from concurrent.futures import ThreadPoolExecutor

    from tests.py.asgi_testing import cover_reference_url, run_asgi_request

    url = cover_reference_url(asgi_app, cover_path)
    pool = ThreadPoolExecutor(1)
    try:
        return pool.submit(run_asgi_request, asgi_app, "GET", url, query={"size": "480"}).result(timeout=20)
    finally:
        pool.shutdown(wait=False)


def _assert_preview_answer(answer, cover_path: Path) -> None:
    status, _headers, body = answer
    assert status == 200
    assert body != cover_path.read_bytes()
    previews = [path for path in (cover_path.parent / ".album-haven").rglob("*.jpg")]
    assert [path.read_bytes() for path in previews] == [body]


def _join_of_a_gallery_generated_preview(monkeypatch, config, cover_path: Path):
    """Starts the gallery's own generation of `cover_path` and holds its render until a /cover request joined it."""
    from music_app.services import covers
    from music_app.services.library_browse_postgres import _queue_display_cover_variants_for_groups

    rendering, joined = threading.Event(), threading.Event()
    render, queue_generation = covers._render_cover_variant, covers._queue_cover_variant_generation

    def held_render(source_path, **options):
        if source_path == cover_path:
            rendering.set()
            assert joined.wait(20), "the /cover request never joined the gallery's render"
        return render(source_path, **options)

    def observed_queue(source_path, **options):
        result = queue_generation(source_path, **options)
        if source_path == cover_path and rendering.is_set():
            joined.set()
        return result

    monkeypatch.setattr(covers, "_render_cover_variant", held_render)
    monkeypatch.setattr(covers, "_queue_cover_variant_generation", observed_queue)
    _queue_display_cover_variants_for_groups(config, [{"albums": [{"cover_path": str(cover_path)}]}])
    assert rendering.wait(20)


def _wire(asgi_app, recorder, *, mode="album_folders", active_root=None):
    """What the application's start wires: the route, the gallery's generation and the storage policy."""
    from music_app.services.generated_preview_storage import preview_storage_policy_from_mapping

    policy = preview_storage_policy_from_mapping({"mode": mode, "active_root": active_root})
    asgi_app.state.generated_preview_storage_policy = policy
    asgi_app.state.generated_preview_inventory_recorder = recorder
    asgi_app.state.config["_GENERATED_PREVIEW_STORAGE_POLICY"] = policy
    asgi_app.state.config["_GENERATED_PREVIEW_INVENTORY_QUEUE"] = recorder


def test_covers_answer_while_a_recording_is_held_open(app, asgi_app, monkeypatch, queue):
    writes = _Writes(held=True)
    recorder = queue(writes)
    _wire(asgi_app, recorder)
    first, second, third = (_cover(app, name) for name in ("First", "Second", "Third"))

    _assert_preview_answer(_answer(asgi_app, first), first)
    assert writes.started.wait(10)
    _assert_preview_answer(_answer(asgi_app, second), second)
    _join_of_a_gallery_generated_preview(monkeypatch, asgi_app.state.config, third)
    _assert_preview_answer(_answer(asgi_app, third), third)

    assert writes.written == [], "every cover answered before any row was written"
    writes.gate.set()
    assert recorder.flush(timeout_seconds=10) == 0
    assert len(writes.written) == 3


@pytest.mark.parametrize("with_preview", [False, True], ids=["new preview", "existing preview"])
def test_a_slow_cover_line_says_when_its_source_and_its_preview_were_ready(
    app, asgi_app, monkeypatch, queue, caplog, with_preview,
):
    from music_app.services import foreground_requests

    _wire(asgi_app, queue(_Writes()))
    cover_path = _cover(app, "Private Album")
    if with_preview:
        _answer(asgi_app, cover_path)
    caplog.clear()
    monkeypatch.setattr(foreground_requests, "SLOW_REQUEST_LOG_SECONDS", -1)

    _assert_preview_answer(_answer(asgi_app, cover_path), cover_path)

    [line] = [r.getMessage() for r in caplog.records if r.name == foreground_requests.__name__]
    assert line.startswith("Slow request GET /cover/{reference} status=200 ")
    steps = ["handler_started", "cover_source_found", "cover_preview_ready", "response_started"]
    assert [step for step in steps if f"'{step}'" in line] == steps
    assert "Private" not in line


@pytest.fixture
def preview_database():
    """The isolated database, its storage row as a fresh installation has it, before and after the test."""
    import os

    import psycopg

    from tests.e2e.support import isolatedPostgres

    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs are not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)

    def reset():
        with psycopg.connect(setup_url) as connection:
            connection.execute("delete from app.generated_preview_relocation_items")
            connection.execute("delete from app.generated_preview_inventory")
            isolatedPostgres._reset_generated_preview_storage(connection)

    reset()
    yield setup_url, runtime_url
    reset()


def _rows_read(connection, table: str) -> int:
    """The rows of one generated preview table this connection's open transaction has read."""
    row = connection.execute(
        "select coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows_read"
        " from pg_stat_xact_user_tables where relid = %s::regclass", (f"app.generated_preview_{table}",)
    ).fetchone()
    return int(row["rows_read"])


def _recorded_paths(setup_url: str) -> set[Path]:
    import psycopg

    with psycopg.connect(setup_url) as connection:
        return {Path(row[0]) for row in connection.execute("select current_path from app.generated_preview_inventory")}


def _repository(runtime_url: str):
    from music_app.services.generated_preview_storage_postgres import PostgresGeneratedPreviewStorageRepository

    return PostgresGeneratedPreviewStorageRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})


def test_covers_answer_while_another_transaction_holds_the_storage_row(app, asgi_app, monkeypatch, preview_database):
    # Real Postgres. Run 51244957368: a cover waited 5.6 s for the transaction recording another one.
    import psycopg

    from music_app.services.generated_preview_storage import record_generated_preview

    setup_url, runtime_url = preview_database
    repository = _repository(runtime_url)
    recorder = PreviewInventoryRecorder(lambda source, preview: record_generated_preview(repository, source, preview))
    _wire(asgi_app, recorder)
    covers = [_cover(app, name) for name in ("First", "Second", "Third")]
    with psycopg.connect(setup_url) as recording:
        recording.execute("select 1 from app.generated_preview_storage where storage_key = 1 for update")
        for cover_path in covers[:2]:
            _assert_preview_answer(_answer(asgi_app, cover_path), cover_path)
        _join_of_a_gallery_generated_preview(monkeypatch, asgi_app.state.config, covers[2])
        _assert_preview_answer(_answer(asgi_app, covers[2]), covers[2])
        assert _recorded_paths(setup_url) == set(), "the held row kept every recording waiting"
        recording.rollback()

    assert recorder.stop(timeout_seconds=20) == 0
    assert _recorded_paths(setup_url) == {
        next((cover_path.parent / ".album-haven").rglob("*.jpg")) for cover_path in covers
    }


def test_a_move_off_a_custom_folder_takes_the_previews_still_queued_when_it_starts(tmp_path, preview_database):
    # Real Postgres. A custom folder is not searched for unrecorded previews, and is cleared once its move ends.
    import asyncio
    import time
    from uuid import uuid4

    import psycopg

    from music_app.services.generated_preview_relocation import GeneratedPreviewRelocationWorker
    from music_app.services.generated_preview_storage import record_generated_preview

    setup_url, runtime_url = preview_database
    repository = _repository(runtime_url)
    old_root, new_root = tmp_path / "old", tmp_path / "new"
    with psycopg.connect(setup_url) as connection:
        connection.execute("update app.generated_preview_storage set mode = 'custom', active_root = %s", (str(old_root),))
    gate = threading.Event()

    def write(source, preview):
        assert gate.wait(30)
        record_generated_preview(repository, source, preview)

    recorder = PreviewInventoryRecorder(write)
    names = [f"{index:02x}" for index in range(5)]
    for name in names:
        preview = old_root / "v1" / "cover_variants" / name / f"{name}{name}.jpg"
        preview.parent.mkdir(parents=True)
        _write_image(preview, index=int(name, 16))
        recorder(tmp_path / "music" / name / "cover.jpg", preview)

    def flush_recordings():
        gate.set()  # the rows are written only once the move asks for them
        return recorder.flush(timeout_seconds=20)

    revision = repository.load()["revision"]
    repository.request_location(mode="custom", root=str(new_root), expected_revision=revision)
    repository.begin_operation(operation_id=str(uuid4()))
    worker = GeneratedPreviewRelocationWorker(
        repository, sync_grace_seconds=0, discover_inventory=lambda: 0, flush_recordings=flush_recordings,
    )
    worker.start()
    try:
        deadline = time.monotonic() + 60
        while (state := repository.load_state())["requested_mode"] is not None and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        asyncio.run(worker.stop(timeout_seconds=20))
        gate.set()
        recorder.stop(timeout_seconds=20)

    assert state["operation_state"] == "completed"
    moved = {new_root / "v1" / "cover_variants" / name / f"{name}{name}.jpg" for name in names}
    assert {path for path in moved if path.is_file()} == moved
    assert _recorded_paths(setup_url) == moved


def test_an_idle_worker_and_a_batch_of_a_move_read_no_more_inventory_rows_in_a_production_inventory(
    tmp_path, preview_database, record_property,
):
    # Real Postgres. The worker counted the whole inventory every 5 seconds while idle and after each batch.
    from contextlib import contextmanager
    import hashlib
    from uuid import uuid4

    import psycopg
    from psycopg.rows import dict_row

    from music_app.services.generated_preview_relocation import GeneratedPreviewRelocationWorker
    from music_app.services.generated_preview_storage_postgres import PostgresGeneratedPreviewStorageRepository

    setup_url, runtime_url = preview_database
    batch = 20
    reads: list[tuple[str, int]] = []  # each statement's text and the inventory rows its connection read so far

    @contextmanager
    def counted_connection(url):
        with psycopg.connect(url, row_factory=dict_row) as connection:
            connection.execute("select 1")  # one transaction, so its own statistics cover the whole lease
            seen = []

            class Counted:
                transaction = connection.transaction

                def execute(self, sql, params=None):
                    seen.append(" ".join(sql.split()))
                    return connection.execute(sql, params)

            yield Counted()
            rows_read = _rows_read(connection, "inventory")
            reads.extend((sql, rows_read if index == 0 else 0) for index, sql in enumerate(seen))

    def work(inventory_size: int) -> dict[str, tuple[int, int, int]]:
        repository = PostgresGeneratedPreviewStorageRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=counted_connection)
        worker = GeneratedPreviewRelocationWorker(repository, batch_size=batch, sync_grace_seconds=0)
        source_root, target_root = tmp_path / f"from-{inventory_size}", tmp_path / f"to-{inventory_size}"
        source_root.mkdir()
        payload = b"preview"
        digest = hashlib.sha256(payload).hexdigest()
        with psycopg.connect(setup_url) as connection:
            connection.execute("delete from app.generated_preview_relocation_items")
            connection.execute("delete from app.generated_preview_inventory")
            connection.execute("update app.generated_preview_storage set mode = 'album_folders', active_root = null,"
                               " requested_mode = null, requested_root = null, operation_id = null, operation_state = 'idle'")
            connection.execute(
                "insert into app.generated_preview_inventory"
                " (current_path, album_preview_path, managed_relative_path, byte_count, sha256)"
                " select path, path, 'v1/cover_variants/ab/' || lpad(to_hex(n), 8, '0') || '.jpg', %s, %s"
                " from (select n, %s || '/' || n || '.jpg' as path from generate_series(1, %s) n) rows",
                (len(payload), digest, source_root.as_posix(), inventory_size))

        def measured() -> tuple[int, int, int]:
            reads.clear()
            worker._drain()
            naming = [sql for sql, _rows in reads if "generated_preview_inventory" in sql]
            return len(reads), len(naming), sum(rows for _sql, rows in reads)

        with psycopg.connect(setup_url, autocommit=True) as connection:
            connection.execute("analyze app.generated_preview_inventory")
            # The contract measures the batch's reads, not the table's history: no dead rows of earlier tests.
            connection.execute("vacuum app.generated_preview_inventory")
        idle = measured()
        operation_id = str(uuid4())
        with psycopg.connect(setup_url) as connection:
            connection.execute(
                "update app.generated_preview_storage set requested_mode = 'custom', requested_root = %s,"
                " operation_id = %s, operation_state = 'running', total_count = %s, total_bytes = %s,"
                " completed_count = 0, completed_bytes = 0, failed_count = 0",
                (str(target_root), operation_id, batch, batch * len(payload)))
            connection.execute(
                "insert into app.generated_preview_relocation_items"
                " (operation_id, inventory_id, source_path, target_path, expected_bytes, expected_sha256)"
                " select %s, id, current_path, %s || '/' || managed_relative_path, byte_count, sha256"
                " from app.generated_preview_inventory order by id limit %s",
                (operation_id, target_root.as_posix(), batch))
            for (path,) in connection.execute(
                "select source_path from app.generated_preview_relocation_items").fetchall():
                Path(path).write_bytes(payload)
        moved = measured()
        # The inventory rows each connection of the batch read, with the statement it began with.
        record_property(f"inventory_rows_read_by_connection_at_{inventory_size}",
                        str([(rows, sql[:60]) for sql, rows in reads if rows]))
        assert repository.load_state()["operation_state"] == "completed"
        assert len(list(target_root.rglob("*.jpg"))) == batch
        return {"idle": idle, "batch": moved}

    small, production = work(batch), work(20_000)

    print("statements, statements naming the inventory, inventory rows read:", small, production)
    assert small["idle"] == production["idle"] == (1, 0, 0)
    # A move's batch names the inventory once per moved preview, to update that preview's own row.
    assert small["batch"][:2] == production["batch"][:2]
    assert production["batch"][1] == batch
    assert production["batch"][2] <= 2 * batch


def _begin_move(connection, previews: int, *, still_to_move: int) -> str:
    """A running move of the first `previews` previews, with only the last `still_to_move` still to be done."""
    from uuid import uuid4

    operation_id = str(uuid4())
    connection.execute(
        "update app.generated_preview_storage set requested_mode = 'custom', requested_root = '/to',"
        " operation_id = %s, operation_state = 'running', total_count = %s, total_bytes = %s,"
        " completed_count = %s, completed_bytes = %s, failed_count = 0",
        (operation_id, previews, previews * 7, previews - still_to_move, (previews - still_to_move) * 7))
    connection.execute(
        "insert into app.generated_preview_relocation_items"
        " (operation_id, inventory_id, source_path, target_path, expected_bytes, expected_sha256, status)"
        " select %s, id, current_path, '/to/' || %s || '/' || managed_relative_path, byte_count, sha256,"
        " case when row_number() over (order by id) > %s then 'pending' else 'completed' end"
        " from app.generated_preview_inventory order by id limit %s",
        (operation_id, operation_id, previews - still_to_move, previews))
    return operation_id


def _fill_inventory(connection, previews: int) -> None:
    connection.execute(
        "insert into app.generated_preview_inventory"
        " (current_path, album_preview_path, managed_relative_path, byte_count, sha256)"
        " select path, path, 'v1/cover_variants/ab/' || lpad(to_hex(n), 8, '0') || '.jpg', 7, repeat('a', 64)"
        " from (select n, '/from/' || n || '.jpg' as path from generate_series(1, %s) n) rows", (previews,))


@pytest.mark.parametrize(("earlier", "moved", "still_to_move"), [
    pytest.param(20, 20_000, 20, id="late-after-a-smaller-move"),
    pytest.param(20_000, 2_000, 2_000, id="first-batch-after-a-larger-move"),
    pytest.param(None, 2_000, 2_000, id="first-batch-fresh-statistics"),
])
def test_a_batch_of_a_move_reads_its_own_rows_whatever_the_statistics_say(preview_database, earlier, moved, still_to_move):
    # Real Postgres. A claim or a completion could read every item of the move, and a completion the inventory from its
    # first row up to its own preview.
    from contextlib import contextmanager

    import psycopg
    from psycopg.rows import dict_row

    from music_app.services.generated_preview_storage_postgres import PostgresGeneratedPreviewStorageRepository

    setup_url, runtime_url = preview_database
    batch = 20
    reads: list[tuple[int, int]] = []  # the inventory rows and the items each call read

    @contextmanager
    def counted_connection(url):
        with psycopg.connect(url, row_factory=dict_row) as connection:
            connection.execute("select 1")  # one transaction, so its own statistics cover the whole lease
            yield connection
            reads.append((_rows_read(connection, "inventory"), _rows_read(connection, "relocation_items")))

    with psycopg.connect(setup_url, autocommit=True) as connection:
        # The statistics stay as they are set here: no automatic analyze in between.
        connection.execute("alter table app.generated_preview_relocation_items set (autovacuum_enabled = false)")
        try:
            _fill_inventory(connection, 20_000)
            connection.execute("vacuum (analyze) app.generated_preview_inventory")
            if earlier:
                _begin_move(connection, earlier, still_to_move=0)
                connection.execute("analyze app.generated_preview_relocation_items")
            operation_id = _begin_move(connection, moved, still_to_move=still_to_move)
            if not earlier:
                connection.execute("analyze app.generated_preview_relocation_items")

            repository = PostgresGeneratedPreviewStorageRepository(
                {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=counted_connection)
            items = repository.claim_batch(operation_id=operation_id, limit=batch)
            [claim] = reads
            reads.clear()
            for item in items:
                repository.complete_item(
                    operation_id=operation_id, item_id=item["id"], status="completed", byte_count=7, sha256="a" * 64)

            print("items read by the claim:", claim[1], "inventory rows and items read by each completion:", reads)
            assert len(items) == len(reads) == batch
            assert claim[1] <= 4 * batch
            assert sum(inventory for inventory, _items in reads) <= 2 * batch
            assert sum(items_read for _inventory, items_read in reads) <= 2 * batch
            # The first ones still to be moved were claimed, and each completion moved its own preview and no other.
            assert [item["inventory_id"] for item in items] == [row[0] for row in connection.execute(
                "select id from app.generated_preview_inventory order by id offset %s limit %s",
                (moved - still_to_move, batch)).fetchall()]
            at_target = connection.execute(
                "select id from app.generated_preview_inventory where current_path like '/to/%' order by id").fetchall()
            assert at_target == [(item["inventory_id"],) for item in items]
        finally:
            connection.execute("alter table app.generated_preview_relocation_items reset (autovacuum_enabled)")


def test_two_claims_at_once_share_no_item_and_two_completions_of_one_count_once(preview_database):
    # Real Postgres, two connections, the second one's work done while the first one's is not committed yet.
    from concurrent.futures import ThreadPoolExecutor

    import psycopg
    from psycopg.rows import dict_row

    from music_app.services import generated_preview_storage_postgres as storage

    setup_url, runtime_url = preview_database
    with psycopg.connect(setup_url) as connection:
        _fill_inventory(connection, 60)
        operation_id = _begin_move(connection, 60, still_to_move=60)
        wanted = [row[0] for row in connection.execute(
            "select id from app.generated_preview_relocation_items order by id limit 50").fetchall()]

    def complete(connection, item_id, operation=operation_id):
        return connection.execute(storage._complete_item_sql(), {
            "operation_id": operation, "item_id": item_id, "status": "completed", "byte_count": 7, "sha256": "a" * 64,
            "last_error": None}).fetchall()

    with psycopg.connect(runtime_url, row_factory=dict_row) as one, psycopg.connect(
            runtime_url, row_factory=dict_row) as two, psycopg.connect(setup_url, autocommit=True) as watcher:
        two.execute("set lock_timeout = '20s'")
        two.commit()
        claimed = [sorted(row["id"] for row in connection.execute(
            storage._claim_batch_sql(), {"operation_id": operation_id, "limit": 25}).fetchall()) for connection in (one, two)]
        one.commit()
        two.commit()
        assert claimed == [wanted[:25], wanted[25:]]

        item_id = wanted[0]
        assert complete(two, item_id, operation="10e2fc89-439a-4f74-a508-97596cf20771") == [], "another move's item"
        two.commit()
        assert [row["id"] for row in complete(one, item_id)] == [item_id]
        with ThreadPoolExecutor(max_workers=1) as pool:
            second = pool.submit(complete, two, item_id)
            while not second.done() and not watcher.execute(
                    "select cardinality(pg_blocking_pids(%s))", (two.info.backend_pid,)).fetchone()[0]:
                pass
            assert not second.done(), "the second completion waits for the first"
            one.commit()
            assert second.result(timeout=30) == []
        two.commit()
        assert watcher.execute(
            "select completed_count, completed_bytes from app.generated_preview_storage").fetchone() == (1, 7)


def test_a_recording_reports_a_move_only_while_one_is_requested_or_running(tmp_path, preview_database):
    # Real Postgres.
    from uuid import uuid4

    import psycopg

    from music_app.services.generated_preview_storage import record_generated_preview

    setup_url, runtime_url = preview_database
    repository = _repository(runtime_url)
    source = tmp_path / "music" / "Album" / "cover.jpg"
    root = tmp_path / "custom"

    def record(name: str, *, under: Path = source.parent / ".album-haven") -> bool:
        preview = under / "cover_variants" / name / f"{name}{name}.jpg"
        preview.parent.mkdir(parents=True, exist_ok=True)
        _write_image(preview, index=int(name, 16))
        return record_generated_preview(repository, source, preview)

    def set_state(state: str, mode=None, requested_root=None, operation_id=None) -> None:
        with psycopg.connect(setup_url) as connection:
            connection.execute(
                "update app.generated_preview_storage set operation_state = %s, requested_mode = %s, requested_root = %s,"
                " operation_id = %s", (state, mode, requested_root, operation_id))

    assert record("01") is False, "no move"
    set_state("idle", "custom", str(root))
    assert record("02") is True, "requested, not begun"
    for state in ("queued", "running", "cancel_requested"):
        set_state(state, "custom", str(root), str(uuid4()))
        assert record("03") is True, state
    for state in ("canceled", "failed", "completed_with_failures"):
        set_state(state, "custom", str(root), str(uuid4()))
        assert record("04") is False, f"{state}: it waits for its Retry"
    set_state("completed", operation_id=str(uuid4()))
    assert record("05") is False
    # A preview found outside the active location asks for a move of its own.
    assert record("06", under=root / "v1") is True


def _write_image(path: Path, *, index: int) -> None:
    from PIL import Image

    Image.new("RGB", (8, 8), (index, 0, 0)).save(path)
