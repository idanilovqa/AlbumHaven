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
        while (state := repository.load())["requested_mode"] is not None and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        asyncio.run(worker.stop(timeout_seconds=20))
        gate.set()
        recorder.stop(timeout_seconds=20)

    assert state["operation_state"] == "completed"
    moved = {new_root / "v1" / "cover_variants" / name / f"{name}{name}.jpg" for name in names}
    assert {path for path in moved if path.is_file()} == moved
    assert _recorded_paths(setup_url) == moved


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
