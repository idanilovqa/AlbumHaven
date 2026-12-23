from __future__ import annotations

from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)


class _Connection:
    def __init__(self, rows):
        self._rows = rows
        self.executed = []

    def execute(self, sql):
        self.executed.append(" ".join(str(sql).split()))
        return _Cursor(self._rows)


class _ConnectionContext:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, traceback):
        return False


def test_backfill_loads_distinct_database_cover_paths_and_uses_album_owned_storage(
    tmp_path,
):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    first = tmp_path / "Artist" / "One" / "cover.jpg"
    second = tmp_path / "Artist" / "Two" / "folder.png"
    connection = _Connection([
        {"cover_path": str(first)},
        {"cover_path": str(second)},
    ])
    generated = []
    worker = CoverPreviewBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library"},
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda source_path, **kwargs: generated.append(
            (Path(source_path), Path(kwargs["cache_root"]), kwargs["max_size"])
        ),
        throttle_seconds=0,
    )

    assert worker.run_once() == 2
    assert generated == [
        (first, first.parent / ".album-haven", 480),
        (second, second.parent / ".album-haven", 480),
    ]
    assert len(connection.executed) == 1
    assert "SELECT DISTINCT cover_path" in connection.executed[0]
    assert "FROM library.local_albums" in connection.executed[0]


def test_backfill_retries_a_failed_preview_until_a_later_pass_publishes_it(tmp_path):
    from PIL import Image

    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    source.parent.mkdir(parents=True)
    Image.new("RGB", (600, 600), "teal").save(source, format="JPEG")
    preview = tmp_path / "preview.jpg"
    connection = _Connection([{"cover_path": str(source)}])
    # The real generator answers with the source when a render fails.
    outcomes = [source, preview]
    calls = []

    def generate(source_path, **_kwargs):
        calls.append(source_path)
        return outcomes.pop(0)

    worker = CoverPreviewBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library"},
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=generate,
        throttle_seconds=0,
    )

    assert worker.run_once() == 1
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    assert calls == [source, source]


def test_backfill_settles_a_source_that_needs_no_preview(tmp_path):
    from PIL import Image

    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    source.parent.mkdir(parents=True)
    Image.new("RGB", (300, 300), "teal").save(source, format="JPEG")
    connection = _Connection([{"cover_path": str(source)}])
    worker = CoverPreviewBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library"},
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda source_path, **_kwargs: source_path,
        throttle_seconds=0,
    )

    assert worker.run_once() == 1
    assert worker.run_once() == 0


def test_backfill_uses_a_bounded_background_pool_checkout(tmp_path):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    connection = _Connection([])
    checkout_calls = []

    def connect(database_url, **kwargs):
        checkout_calls.append((database_url, kwargs))
        return _ConnectionContext(connection)

    worker = CoverPreviewBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library"},
        connect=connect,
    )

    assert worker.run_once() == 0
    assert checkout_calls == [
        (
            "postgresql://app@example/library",
            {"workload": "background", "checkout_timeout_seconds": 1.0},
        )
    ]


def test_backfill_keeps_previous_preview_directories_under_any_storage(tmp_path):
    """6.5 (8715d9d79 ruling): no backfill pass deletes anything under an album folder, also once previews
    live elsewhere. A one-time cleanup is a separate, owner-started feature."""
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    from music_app.services.generated_preview_storage import preview_storage_policy_from_mapping

    source = tmp_path / "album/cover.jpg"
    old = source.parent / ".album-haven"
    (old / "v1/cover_variants/ab").mkdir(parents=True)
    source.write_bytes(b"original art")
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
        "_GENERATED_PREVIEW_STORAGE_POLICY": preview_storage_policy_from_mapping({}),
    }
    connection = _Connection([{"cover_path": str(source)}])
    worker = CoverPreviewBackfill(
        config,
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda *_args, **_kwargs: None,
        throttle_seconds=0,
    )
    worker.run_once()
    assert old.exists()
    config["_GENERATED_PREVIEW_STORAGE_POLICY"] = preview_storage_policy_from_mapping(
        {"mode": "custom", "active_root": str(tmp_path / "ssd")}
    )
    worker.run_once()
    assert (old / "v1/cover_variants/ab").is_dir(), "custom storage deletes nothing in the album folder"
    assert source.read_bytes() == b"original art"


def test_backfill_keeps_album_folder_previews_once_previews_live_elsewhere(tmp_path):
    """6.5 (8715d9d79 ruling): previews written before a move to separate storage stay in the album folder;
    the backfill writes new previews to the separate location and deletes nothing."""
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    from music_app.services.generated_preview_storage import preview_storage_policy_from_mapping

    source = tmp_path / "Art Zoyd/1980 - Génération sans futur/cover.jpg"
    old = source.parent / ".album-haven"
    legacy = old / "cover_variants/ab/abcdef.webp"
    current = old / "v1/cover_variants/cd/cdef01.webp"
    for preview in (legacy, current):
        preview.parent.mkdir(parents=True)
        preview.write_bytes(b"generated preview")
    source.write_bytes(b"original art")
    track = source.parent / "01 - Génération sans futur.flac"
    track.write_bytes(b"audio")
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
        "_GENERATED_PREVIEW_STORAGE_POLICY": preview_storage_policy_from_mapping({}),
    }
    connection = _Connection([{"cover_path": str(source)}])
    generated = []
    worker = CoverPreviewBackfill(
        config,
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda path, **kwargs: generated.append(Path(kwargs["cache_root"])),
        throttle_seconds=0,
    )
    worker.run_once()
    assert legacy.exists() and current.exists(), "album-folder storage keeps its previews"

    custom_root = tmp_path / "ssd/previews"
    config["_GENERATED_PREVIEW_STORAGE_POLICY"] = preview_storage_policy_from_mapping(
        {"mode": "custom", "active_root": str(custom_root)}
    )
    worker.run_once()
    assert legacy.read_bytes() == b"generated preview" and current.read_bytes() == b"generated preview", (
        "no backfill pass deletes anything under the album folder"
    )
    assert generated[-1] == custom_root / "v1", "new previews are written to the separate location"
    assert source.read_bytes() == b"original art"
    assert track.read_bytes() == b"audio"


def _single_cover_backfill(tmp_path, *, generate, quiet_seconds):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    connection = _Connection([{"cover_path": str(source)}])
    return CoverPreviewBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library"},
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=generate,
        quiet_seconds=quiet_seconds,
        throttle_seconds=0,
        rescan_seconds=60,
    )


def test_backfill_pauses_for_foreground_activity_then_resumes(tmp_path):
    """Generation waits the whole quiet period after the foreground activity.
    Asserted by order on the backfill's own clock, not by a wall-clock window:
    a slow runner can only make generation later, never earlier."""
    quiet_seconds = 0.08
    generated_at: list[float] = []
    generated = threading.Event()

    def generate(*_args, **_kwargs):
        generated_at.append(time.monotonic())
        generated.set()

    worker = _single_cover_backfill(tmp_path, generate=generate, quiet_seconds=quiet_seconds)

    noted_at = time.monotonic()  # At or before the time the backfill records for the note.
    worker.note_foreground_activity()
    worker.start()
    try:
        assert generated.wait(timeout=5)
    finally:
        worker.stop(timeout_seconds=1)

    assert len(generated_at) == 1
    assert generated_at[0] - noted_at >= quiet_seconds


class _SteppedClock:
    """The backfill's `time.monotonic`, set by the test. It records each value
    the backfill's worker thread reads, which is each time the worker checks
    how long the foreground has been idle (and once when it generates)."""

    def __init__(self, now: float) -> None:
        self.now = now
        self._worker_reads: list[float] = []
        self._changed = threading.Condition()
        self._test_thread = threading.get_ident()

    def monotonic(self) -> float:
        now = self.now
        if threading.get_ident() != self._test_thread:
            with self._changed:
                self._worker_reads.append(now)
                self._changed.notify_all()
        return now

    def await_worker_reads(self, *, at_least: float, count: int = 1) -> None:
        with self._changed:
            assert self._changed.wait_for(
                lambda: sum(read >= at_least for read in self._worker_reads) >= count, timeout=5
            ), f"the worker never read the clock at {at_least} {count} time(s): {self._worker_reads}"


def test_backfill_pause_extends_from_the_last_foreground_activity(tmp_path, monkeypatch):
    """A second note during the pause restarts the quiet period: at the end of
    the first note's quiet period the worker checks again and keeps waiting,
    and it generates only a full quiet period after the last note. The test
    sets the backfill's clock and steps on the worker's own reads of it, so no
    step depends on how fast either thread runs."""
    from music_app.services import cover_preview_backfill

    quiet_seconds = 0.5  # Also the longest real wait between the worker's checks.
    clock = _SteppedClock(100.0)
    monkeypatch.setattr(cover_preview_backfill, "time", SimpleNamespace(monotonic=clock.monotonic))
    generated_at: list[float] = []
    generated = threading.Event()

    def generate(*_args, **_kwargs):
        generated_at.append(clock.monotonic())
        generated.set()

    worker = _single_cover_backfill(tmp_path, generate=generate, quiet_seconds=quiet_seconds)

    first_note = clock.now
    worker.note_foreground_activity()
    worker.start()
    try:
        clock.await_worker_reads(at_least=first_note)  # Paused: no time has passed since the note.

        clock.now = last_note = first_note + quiet_seconds / 2
        worker.note_foreground_activity()
        clock.await_worker_reads(at_least=last_note)

        clock.now = first_note + quiet_seconds
        # Two checks at the end of the first note's quiet period: the first of
        # them chose to wait again, or the worker would have generated instead.
        clock.await_worker_reads(at_least=clock.now, count=2)
        assert not generated.is_set()

        clock.now = last_note + quiet_seconds
        assert generated.wait(timeout=5)
    finally:
        worker.stop(timeout_seconds=1)

    assert generated_at == [last_note + quiet_seconds]


def test_backfill_stop_interrupts_foreground_pause_without_generation(tmp_path):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    connection = _Connection([{"cover_path": str(source)}])
    generated = []
    worker = CoverPreviewBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library"},
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda *_args, **_kwargs: generated.append(source),
        quiet_seconds=10,
        throttle_seconds=0,
    )

    worker.note_foreground_activity()
    worker.start()
    deadline = time.monotonic() + 1
    while not worker.is_running and time.monotonic() < deadline:
        time.sleep(0.005)
    worker.stop(timeout_seconds=1)

    assert generated == []
    assert worker.is_running is False


def test_backfill_uses_configured_data_dir_and_cover_revision(tmp_path):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    data_dir = tmp_path / "app-data"
    connection = _Connection(
        [{"cover_path": str(source), "cover_revision": "cover-sha256"}]
    )
    generated = []
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "DATA_DIR": str(data_dir),
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda source_path, **kwargs: generated.append(
            (
                Path(source_path),
                Path(kwargs["cache_root"]),
                kwargs.get("revision"),
            )
        ),
        throttle_seconds=0,
    )

    assert worker.run_once() == 1
    assert generated == [
        (source, data_dir / "display-cover-cache", "cover-sha256")
    ]
    assert "metadata ->> 'cover_revision'" in connection.executed[0]


@pytest.mark.parametrize("mode", ["album_folders", "custom"])
def test_backfill_honors_storage_policy_without_revision(tmp_path, mode):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    from music_app.services.generated_preview_storage import preview_storage_policy_from_mapping

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    data_dir = tmp_path / "app-data"
    connection = _Connection([{"cover_path": str(source), "cover_revision": None}])
    generated = []

    policy = preview_storage_policy_from_mapping({
        "mode": mode, "active_root": str(tmp_path / "ssd"),
    })

    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "DATA_DIR": str(data_dir),
            "_GENERATED_PREVIEW_STORAGE_POLICY": policy,
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": (recorder := object()),
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda source_path, **kwargs: generated.append(
            (Path(source_path), Path(kwargs["cache_root"]), kwargs.get("on_published"))
        ),
        throttle_seconds=0,
    )

    assert worker.run_once() == 1
    # The preview follows the storage policy, so its destination is the one recorded.
    assert generated == [(source, policy.write_cache_root(source), recorder)]


@pytest.mark.parametrize("mode", ["album_folders", "custom"])
def test_repeated_unrevisioned_backfill_records_only_policy_destination(tmp_path, mode):
    from PIL import Image
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    from music_app.services.covers import resolve_cover_display_variant
    from music_app.services.generated_preview_storage import (
        preview_storage_policy_from_mapping, record_generated_preview,
    )

    source = tmp_path / "album" / "cover.jpg"
    source.parent.mkdir()
    Image.new("RGB", (600, 600), "red").save(source)
    policy = preview_storage_policy_from_mapping({
        "mode": mode, "active_root": str(tmp_path / "ssd"),
    })
    recorded = []

    class Inventory:
        def record_inventory(self, **row):
            recorded.append(row)
            return {"move_pending": False}

    inventory = Inventory()
    connection = _Connection([{"cover_path": str(source), "cover_revision": None}])
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "DATA_DIR": str(tmp_path / "app-data"),
            "_GENERATED_PREVIEW_STORAGE_POLICY": policy,
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": lambda source, preview: record_generated_preview(
                inventory, source, preview,
            ),
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=resolve_cover_display_variant,
        throttle_seconds=0,
    )

    # A settled preview is not generated or recorded again on later passes.
    assert [worker.run_once() for _ in range(3)] == [1, 0, 0]
    assert len(recorded) == 1
    for row in recorded:
        relocation_target = (
            tmp_path / "ssd" / row["managed_relative_path"]
            if mode == "custom" else Path(row["album_preview_path"])
        )
        assert Path(row["current_path"]) == relocation_target
        assert relocation_target.is_file()
    assert not (tmp_path / "app-data" / "display-cover-cache").exists()


def test_inventory_existing_previews_records_album_folder_bytes(tmp_path):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    preview = source.parent / ".album-haven" / "cover_variants" / "aa" / "aabb.webp"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"preview")
    connection = _Connection([{"cover_path": str(source), "cover_revision": None}])
    recorded = []
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": (
                lambda source_path, preview_path: recorded.append(
                    (Path(source_path), Path(preview_path))
                )
            ),
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        throttle_seconds=0,
    )

    assert worker.inventory_existing_previews() == 1
    assert recorded == [(source, preview)]


def test_inventory_existing_previews_skips_a_folder_removed_during_the_walk(tmp_path):
    import shutil

    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    cache_root = source.parent / ".album-haven" / "cover_variants"
    previews = [cache_root / name / "preview.webp" for name in ("20", "30", "40")]
    for preview in previews:
        preview.parent.mkdir(parents=True)
        preview.write_bytes(b"preview")
    connection = _Connection([{"cover_path": str(source), "cover_revision": None}])
    recorded = []
    removed = []

    def record(_source_path, preview_path):
        recorded.append(Path(preview_path))
        if not removed:
            # Concurrent cover-variant cleanup removes one folder the walk has
            # already listed but not entered yet; the other must still be read.
            removed.append(next(p for p in previews if p != Path(preview_path)))
            shutil.rmtree(removed[0].parent)

    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": record,
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        throttle_seconds=0,
    )

    assert worker.inventory_existing_previews() == 2
    assert sorted(recorded) == sorted(p for p in previews if p != removed[0])


def test_inventory_existing_previews_skips_a_vanished_cache_directory(
    monkeypatch,
    tmp_path,
):
    import os

    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    cache_root = source.parent / ".album-haven" / "cover_variants"
    preview = cache_root / "aa" / "aabb.webp"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"preview")
    connection = _Connection([{"cover_path": str(source), "cover_revision": None}])
    recorded = []

    def walk(top, *args, **kwargs):
        assert Path(top) == cache_root
        kwargs["onerror"](FileNotFoundError(str(cache_root / "vanished")))
        yield str(preview.parent), [], [preview.name]

    monkeypatch.setattr(os, "walk", walk)
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": (
                lambda source_path, preview_path: recorded.append(
                    (Path(source_path), Path(preview_path))
                )
            ),
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        throttle_seconds=0,
    )

    assert worker.inventory_existing_previews() == 1
    assert recorded == [(source, preview)]


def test_inventory_existing_previews_propagates_other_walk_errors(
    monkeypatch,
    tmp_path,
):
    import os

    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    cache_root = source.parent / ".album-haven" / "cover_variants"
    cache_root.mkdir(parents=True)
    connection = _Connection([{"cover_path": str(source), "cover_revision": None}])
    denied = PermissionError(str(cache_root))

    def walk(_top, *args, **kwargs):
        kwargs["onerror"](denied)
        yield from ()

    monkeypatch.setattr(os, "walk", walk)
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": lambda *_args: None,
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        throttle_seconds=0,
    )

    try:
        worker.inventory_existing_previews()
    except PermissionError as error:
        assert error is denied
    else:
        raise AssertionError("Non-missing inventory errors must propagate")


def test_inventory_existing_previews_does_not_wait_for_foreground_idle(tmp_path):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    preview = source.parent / ".album-haven" / "cover_variants" / "aa" / "aabb.webp"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"preview")
    connection = _Connection([{"cover_path": str(source), "cover_revision": None}])
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": lambda *_args: None,
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        throttle_seconds=0,
    )
    worker._wait_until_idle = lambda: (_ for _ in ()).throw(
        AssertionError("explicit relocation discovery must not wait for HTTP silence")
    )

    assert worker.inventory_existing_previews() == 1


def test_backfill_writes_to_requested_preview_storage_during_relocation(tmp_path):
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    from music_app.services.generated_preview_storage import (
        PreviewStoragePolicy,
        PreviewStorageSnapshot,
    )

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    custom_root = tmp_path / "Generated Previews"
    connection = _Connection([{"cover_path": str(source)}])
    generated = []
    recorder = object()
    policy = PreviewStoragePolicy(
        PreviewStorageSnapshot(
            mode="album_folders",
            requested_mode="custom",
            requested_root=custom_root,
            operation_state="running",
        )
    )
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "_GENERATED_PREVIEW_STORAGE_POLICY": policy,
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": recorder,
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda source_path, **kwargs: generated.append(
            (source_path, kwargs["cache_root"], kwargs["on_published"])
        ),
        throttle_seconds=0,
    )

    assert worker.run_once() == 1
    assert generated == [(source, custom_root / "v1", recorder)]


def test_backfill_leaves_a_preview_that_a_running_move_has_not_reached_yet(tmp_path):
    """Regenerating it at the destination would repoint its inventory row before
    the move stages it and strand the source copy outside the move."""
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    from music_app.services.covers import build_cover_variant_base_path
    from music_app.services.generated_preview_storage import (
        PreviewStoragePolicy,
        PreviewStorageSnapshot,
    )

    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    revision = "a" * 64
    custom_root = tmp_path / "Generated Previews"
    policy = PreviewStoragePolicy(
        PreviewStorageSnapshot(
            mode="custom",
            active_root=custom_root,
            requested_mode="album_folders",
            operation_state="running",
        )
    )
    pending = build_cover_variant_base_path(
        source, cache_root=custom_root / "v1", max_size=480, revision=revision
    ).with_suffix(".jpg")
    pending.parent.mkdir(parents=True)
    pending.write_bytes(b"not yet moved")
    connection = _Connection([{"cover_path": str(source), "cover_revision": revision}])
    generated = []
    worker = CoverPreviewBackfill(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@example/library",
            "_GENERATED_PREVIEW_STORAGE_POLICY": policy,
        },
        connect=lambda *_args, **_kwargs: _ConnectionContext(connection),
        generate=lambda source_path, **kwargs: generated.append(source_path),
        throttle_seconds=0,
    )

    assert worker.run_once() == 0
    assert generated == []
