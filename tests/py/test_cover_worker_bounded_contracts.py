"""Bounded-interaction contracts for cover, preview, inventory and hydration workers.

Each contract runs the real worker over real files and counts filesystem and
media work; only Postgres collaborators are doubles.
"""

from __future__ import annotations

from concurrent.futures import Future
from copy import deepcopy
from dataclasses import asdict
import hashlib
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services import covers as covers_module
from music_app.services import library_roots as library_roots_module
from music_app.services.library_roots import normalize_library_root_settings
from tests.py.bounded_interactions import OperationCounts, assert_plateau, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.in_process_route_proofs import in_process_proof

_DATABASE_URL = "postgresql://album_haven_app@localhost/app"


@pytest.fixture(autouse=True)
def _postgres_connections_refused(monkeypatch):
    """No contract here connects to Postgres, on its own thread or a queued one: every attempt fails the test."""
    import psycopg

    from music_app.services.cache import _CACHE_WRITE_EXECUTOR

    attempts: list[str] = []

    def refuse(*_args, **_kwargs):
        attempts.append(threading.current_thread().name)
        raise psycopg.OperationalError("bounded worker contracts never connect to Postgres")

    monkeypatch.setattr(psycopg, "connect", refuse)
    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(lambda _cls, *args, **kwargs: refuse()))
    yield
    # Work the contract queued runs on the single cache-writer thread; settle it while the refusal holds.
    for _ in range(2):
        _CACHE_WRITE_EXECUTOR.submit(lambda: None).result(timeout=30)
    assert not attempts, f"Postgres connection attempted from threads {attempts}"


class _RootSettingsStore:
    settings: dict[str, object] = {}

    def __init__(self, _config):
        pass

    def load_settings(self, **_kwargs):
        return deepcopy(type(self).settings)


@pytest.fixture
def music_dir(tmp_path, monkeypatch):
    root = (tmp_path / "music").resolve()
    root.mkdir()
    _RootSettingsStore.settings = normalize_library_root_settings({}, fallback_main_root=root)
    monkeypatch.setattr(library_roots_module, "PostgresLibraryRootSettingsStore", _RootSettingsStore)
    return root


def _write_cover(path: Path, *, edge: int = 600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (edge, edge), "teal").save(path, format="JPEG")
    return path


def _seed_sibling_albums(music_dir: Path, album_count: int) -> None:
    for index in range(album_count):
        folder = music_dir / f"Artist {index:04d}" / f"Album {index:04d}"
        folder.mkdir(parents=True)
        (folder / "01.mp3").write_bytes(b"track")
        (folder / "cover.jpg").write_bytes(b"sibling cover")


def _counted(monkeypatch, action, *, media_modules=()) -> tuple[OperationCounts, object]:
    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts, media_modules=media_modules):
        result = action()
    return counts, result


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


def _write_covers_in_distinct_shards(paths: list[Path], *, max_size: int) -> list[Path]:
    """Writes covers whose previews land in distinct ``cover_variants/<key[:2]>`` shards.

    A preview key hashes the source path and mtime, so which covers share a
    shard directory changes from run to run; each shared shard costs one more
    ``Path.mkdir(exist_ok=True)`` stat. Nudging a colliding cover's mtime keeps
    the counted work identical on every run.
    """
    shards: set[str] = set()
    for path in paths:
        _write_cover(path)
        while True:
            shard = covers_module.build_cover_variant_base_path(path, cache_root=Path("."), max_size=max_size).parent.name
            if shard not in shards:
                shards.add(shard)
                break
            stat = path.stat()
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    return paths


def test_cover_preview_backfill_contract_settles_after_one_pass_over_production_cycles(tmp_path, monkeypatch):
    from music_app.services.cover_preview_backfill import _DISPLAY_COVER_SIZE, CoverPreviewBackfill

    album_count = 20
    sources = _write_covers_in_distinct_shards(
        [tmp_path / "music" / f"Artist {index:02d}" / "Album" / "cover.jpg" for index in range(album_count)],
        max_size=_DISPLAY_COVER_SIZE,
    )
    rows = [{"cover_path": str(source), "cover_revision": None} for source in sources]

    def run(cycles: int) -> OperationCounts:
        data_dir = tmp_path / f"appdata-{cycles}"
        per_cycle: list[dict[str, float]] = []  # counts when each pass starts
        worker = None

        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def execute(self, _sql):
                counts.sql_statements += 1
                if len(per_cycle) == cycles:
                    worker._stop_requested.set()
                    return _Rows([])
                per_cycle.append(asdict(counts))
                counts.returned_rows += len(rows)
                return _Rows(rows)

        worker = CoverPreviewBackfill(
            {"ALBUM_HAVEN_APP_DATABASE_URL": _DATABASE_URL, "DATA_DIR": data_dir},
            connect=lambda *_args, **_kwargs: Connection(),
            quiet_seconds=0,
            throttle_seconds=0,
            rescan_seconds=0.01,
        )
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers_module,)):
            worker._run_forever()
        assert len(per_cycle) == cycles
        assert len(list((data_dir / "display-cover-cache").rglob("*.jpg"))) == album_count
        # Every pass after the first finds every preview settled and touches no file.
        settled = [*per_cycle[1:], asdict(counts)]
        if len(settled) > 1:
            for metric in ("stat_calls", "open_calls", "media_parses"):
                assert_plateau([sample[metric] for sample in settled], label=f"backfill {metric} per settled pass")
        return counts

    measure_scale_pair(
        interaction_id="py:services/cover_preview_backfill.py#CoverPreviewBackfill._run_forever",
        small=1,
        large=100,
        run=run,
        # 24 stats per cover: existence and signature checks before and after rendering.
        budgets={"filesystem_enumerations": 0, "stat_calls": 24 * album_count, "open_calls": 20, "media_parses": 20},
        growth=("stat_calls", 0),
    )


@pytest.fixture
def background_admissions(monkeypatch):
    """Queues background admissions without starting drainers, then clears the scheduler."""
    submitted: list[dict[str, bool]] = []

    class RecordingExecutor:
        def submit(self, _fn, token):
            submitted.append(token)
            return Future()

    def clear() -> None:
        covers_module._COVER_VARIANT_ADMISSION_INFLIGHT.clear()
        covers_module._COVER_VARIANT_BACKGROUND_PENDING.clear()
        covers_module._COVER_VARIANT_BACKGROUND_RUNNING.clear()
        monkeypatch.setattr(covers_module, "_COVER_VARIANT_BACKGROUND_DRAINERS", 0)

    clear()
    monkeypatch.setattr(covers_module, "_COVER_VARIANT_ADMISSION_EXECUTOR", RecordingExecutor())
    yield submitted
    clear()


def test_background_cover_admission_drain_contract_handles_only_the_capacity_at_production_queue_size(
    tmp_path, monkeypatch, background_admissions,
):
    def run(requested: int) -> OperationCounts:
        cache_root = tmp_path / f"cache-{requested}"
        for index in range(requested):
            source = tmp_path / f"covers-{requested}" / f"{index:04d}.jpg"
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(b"cover")
            preview = covers_module.build_cover_variant_base_path(source, cache_root=cache_root, max_size=480).with_suffix(".jpg")
            preview.parent.mkdir(parents=True, exist_ok=True)
            preview.write_bytes(b"preview")
            covers_module.queue_cover_display_variant_generation(source, cache_root=cache_root, max_size=480)
        tokens = list(background_admissions)
        background_admissions.clear()
        counts, _ = _counted(monkeypatch, lambda: [covers_module._drain_background_cover_admissions(token) for token in tokens])
        assert not covers_module._COVER_VARIANT_BACKGROUND_PENDING
        return counts

    measure_scale_pair(
        interaction_id="py:services/covers.py#_drain_background_cover_admissions",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 20, "open_calls": 0, "media_parses": 0},
        growth=("stat_calls", 0),
    )


def test_preview_relocation_contract_moves_each_claimed_batch_with_fixed_work_at_production_inventory_size(tmp_path, monkeypatch):
    from music_app.services.generated_preview_relocation import GeneratedPreviewRelocationWorker

    batch_size = 20

    def run(preview_count: int) -> OperationCounts:
        source_root = tmp_path / f"album-previews-{preview_count}"
        target_root = tmp_path / f"custom-previews-{preview_count}"
        pending = []
        for index in range(preview_count):
            source = source_root / f"{index:04d}.jpg"
            source.parent.mkdir(parents=True, exist_ok=True)
            payload = f"preview {index}".encode()
            source.write_bytes(payload)
            pending.append({
                "id": index, "source_path": str(source), "target_path": str(target_root / f"{index:04d}.jpg"),
                "expected_bytes": len(payload), "expected_sha256": hashlib.sha256(payload).hexdigest(),
            })
        counts = OperationCounts()
        batches: list[dict[str, int]] = []
        completed = []
        worker = None

        class Repository:
            state = {"operation_id": "move-1", "operation_state": "running"}

            def load_state(self):
                return dict(self.state)

            def operation_lock(self):
                from contextlib import nullcontext
                return nullcontext(True)

            def recover_interrupted_items(self, **_kwargs):
                pass

            def claim_batch(self, *, operation_id, limit):
                batches.append(asdict(counts))
                claimed, pending[:limit] = pending[:limit], []
                return claimed

            def complete_item(self, **result):
                completed.append(result["status"])

            def finish_operation(self, _operation_id):
                self.state = {"operation_state": "completed"}
                worker._stop_requested.set()
                return dict(self.state)

        worker = GeneratedPreviewRelocationWorker(Repository(), batch_size=batch_size, sync_grace_seconds=0)
        worker.wake()
        with count_filesystem_and_media(monkeypatch, counts):
            worker._run()
        batches.append(asdict(counts))
        assert completed == ["completed"] * preview_count
        assert not any(source_root.iterdir())
        deltas = [
            {metric: after[metric] - before[metric] for metric in before}
            for before, after in zip(batches, batches[1:])
        ]
        busiest = max(deltas, key=lambda delta: delta["stat_calls"])
        return OperationCounts(**busiest)

    measure_scale_pair(
        interaction_id="py:services/generated_preview_relocation.py#GeneratedPreviewRelocationWorker._run",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 140, "open_calls": 40, "media_parses": 0},
        growth=("open_calls", 0),
    )


def test_preview_recorder_contract_writes_each_queued_preview_once_with_fixed_work_at_queue_capacity(tmp_path, monkeypatch):
    from music_app.services.generated_preview_storage import record_generated_preview
    from music_app.services.generated_preview_storage_postgres import PostgresGeneratedPreviewStorageRepository
    from music_app.services.preview_inventory_recorder import QUEUE_CAPACITY, PreviewInventoryRecorder

    def run(preview_count: int) -> OperationCounts:
        source = tmp_path / "music" / "Album" / "cover.jpg"
        previews = [
            source.parent / ".album-haven" / f"{preview_count}" / "v1" / "cover_variants" / "ab" / f"{index:04d}.jpg"
            for index in range(preview_count)
        ]
        previews[0].parent.mkdir(parents=True)
        for preview in previews:
            preview.write_bytes(b"preview")
        counts = OperationCounts()
        per_row: list[dict[str, float]] = []  # counts when each write starts

        class Connection:
            def __enter__(self):
                counts.pool_leases += 1
                return self

            def __exit__(self, *_exc):
                return False

            def execute(self, _sql, _params=None):
                counts.sql_statements += 1
                counts.affected_rows += 1
                return _Rows([{"id": 1, "move_pending": False}])

        repository = PostgresGeneratedPreviewStorageRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": _DATABASE_URL}, connect=lambda *_args, **_kwargs: Connection(),
        )

        def write(source_path, preview_path):
            per_row.append(asdict(counts))
            record_generated_preview(repository, source_path, preview_path)

        recorder = PreviewInventoryRecorder(write)
        recorder._thread = threading.current_thread()  # this test runs the loop itself, once everything is queued
        for _request in range(3):  # every cover is asked for three times
            for preview in previews:
                recorder(source, preview)
        recorder._stopping = True
        with count_filesystem_and_media(monkeypatch, counts):
            recorder._run()
        per_row.append(asdict(counts))
        assert len(per_row) - 1 == counts.affected_rows == preview_count
        deltas = [
            {metric: after[metric] - before[metric] for metric in before}
            for before, after in zip(per_row, per_row[1:])
        ]
        return OperationCounts(**max(deltas, key=lambda delta: (delta["sql_statements"], delta["stat_calls"])))

    measure_scale_pair(
        interaction_id="py:services/preview_inventory_recorder.py#PreviewInventoryRecorder._run",
        small=1,
        large=QUEUE_CAPACITY,
        run=run,
        budgets={"sql_statements": 1, "pool_leases": 1, "filesystem_enumerations": 0, "stat_calls": 1, "open_calls": 1, "media_parses": 0},
        growth=("sql_statements", 0),
    )


def test_cover_job_contract_reads_only_the_job_album_folder_at_production_library_size(music_dir, monkeypatch):
    from music_app.services.cover_refresh_execution import execute_cover_job

    def run(album_count: int) -> OperationCounts:
        library = music_dir / f"library-{album_count}"
        _seed_sibling_albums(library, album_count)
        folder = library / "Selected Artist" / "Selected Album"
        for number in range(1, 13):
            (folder / f"{number:02d}.mp3").parent.mkdir(parents=True, exist_ok=True)
            (folder / f"{number:02d}.mp3").write_bytes(b"track")
        cover = _write_cover(folder / "cover.jpg")
        counts, result = _counted(monkeypatch, lambda: execute_cover_job(
            job={"folder": folder, "artist": "Selected Artist", "album": "Selected Album"},
            image_extensions={".jpg", ".jpeg", ".png"},
            user_agent="AlbumHavenTests/1.0",
            cover_cache=None,
            force_search=False,
            allow_apple_web_fallback=False,
            allow_apple_web_fallback_when_has_cover=False,
            negative_cache_ttl_seconds=None,
            enabled_provider_groups=[],
        ), media_modules=(covers_module,))
        assert result[0] == cover
        return counts

    measure_scale_pair(
        interaction_id="py:services/cover_refresh_execution.py#execute_cover_job",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 6, "open_calls": 0, "media_parses": 2},
        growth=("stat_calls", 0),
    )


def test_missing_album_removal_contract_probes_only_the_album_files_at_production_library_size(music_dir, monkeypatch):
    from music_app.services import scoped_relation_projection
    from music_app.services.missing_album_removal_postgres import PostgresMissingAlbumRemovalService

    stale_tracks = 12
    # The relation journal's publication is Postgres work on the removal's own connection. The doubled
    # connection cannot run it, and a failed publication would be deferred with a logged traceback whose
    # formatting stats source files: work the contract would wrongly charge to the removal.
    published: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        scoped_relation_projection, "publish_affected_relation_projection",
        lambda _connection, *, album_keys, **_options: published.append(tuple(album_keys)) or {},
    )

    def run(album_count: int) -> OperationCounts:
        library = music_dir / f"library-{album_count}"
        _seed_sibling_albums(library, album_count)
        album_folder = library / "Removed Artist" / "Removed Album"
        # library.confirm_missing_album_removal returns only the locked album's
        # stale files and owning roots (migrations/postgres/0082).
        row = {
            "album_found": True, "active_file_count": 0, "unresolved_root_count": 0, "unhealthy_root_count": 0,
            "root_private_paths": [str(library)],
            "stale_private_paths": [str(album_folder / f"{number:02d}.mp3") for number in range(stale_tracks)],
            "removed_album_count": 1, "removed_album_key": "removed-album", "inventory_mutation_revision": 7,
        }

        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def transaction(self):
                return self

            def execute(self, _sql, _params=None):
                return _Rows([row])

        service = PostgresMissingAlbumRemovalService(
            {"ALBUM_HAVEN_APP_DATABASE_URL": _DATABASE_URL}, connect=lambda _url: Connection(),
        )
        counts, result = _counted(monkeypatch, lambda: service.confirm_removal("removed-album"))
        assert result == {"removed_album_key": "removed-album", "library_revision": 7}
        assert published.pop() == ("removed-album",)
        return counts

    measure_scale_pair(
        interaction_id="py:routes/api_wave_a_asgi_routes.py#confirm_missing_album_removal",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 1 + stale_tracks, "open_calls": 0},
        growth=("stat_calls", 0),
        registry=in_process_proof("py:routes/api_wave_a_asgi_routes.py#confirm_missing_album_removal")["registry"],
    )


def test_background_hydration_contract_publishes_the_inventory_without_probing_files_at_production_track_count(
    music_dir, monkeypatch,
):
    from music_app.services import library_hydration, state as state_module

    tracks_per_album = 16
    snapshot: dict[str, dict[str, object]] = {}

    class SnapshotAdapter:
        backend = "postgres"

        def load_snapshot_strict(self, _root_identity):
            return snapshot, 1.0, {}, 0.0, None

        load_snapshot = load_snapshot_strict

    class InlineExecutor:
        def submit(self, fn, *args, **kwargs):
            fn(*args, **kwargs)

    monkeypatch.setattr(library_hydration, "select_scan_cache_adapter", lambda _config: SnapshotAdapter())
    monkeypatch.setattr(library_hydration, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(
        library_hydration, "select_runtime_persistence_adapter",
        lambda seam_id, _config: SimpleNamespace(seam_id=seam_id, effective_backend="postgres"),
    )
    monkeypatch.setattr(state_module, "load_exception_overrides", lambda _config: {})
    monkeypatch.setattr(state_module, "resolve_media_host_history_scope", lambda _config: None)
    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", InlineExecutor())
    config = {
        "MUSIC_DIR": music_dir,
        "IMAGE_EXTENSIONS": {".jpg", ".png"},
        "ALBUM_HAVEN_APP_DATABASE_URL": _DATABASE_URL,
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    def run(track_count: int) -> OperationCounts:
        snapshot.clear()
        for index in range(track_count):
            album = index // tracks_per_album
            folder = music_dir / f"Artist {album % 997:03d}" / f"Album {album:05d}"
            path = str(folder / f"{index % tracks_per_album:02d}.mp3")
            snapshot[path] = {
                "path": path, "album": f"Album {album:05d}", "album_artist": f"Artist {album % 997:03d}",
                "artist": f"Artist {album % 997:03d}", "title": f"Track {index}",
                "track_number": index % tracks_per_album + 1, "cover_path": str(folder / "cover.jpg"),
            }
        library_state: dict[str, object] = {}
        counts, ready = _counted(
            monkeypatch,
            lambda: state_module.request_library_hydration_for_state(library_state, config, None),
            media_modules=(covers_module,),
        )
        assert ready is False and library_state["hydration_settled"] is True, library_state.get("last_error")
        assert len(library_state["albums"]) == -(-track_count // tracks_per_album)
        return counts

    measure_scale_pair(
        interaction_id="py:services/state.py#_hydrate_library_state_worker",
        small=20,
        large=160_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 3, "open_calls": 0, "media_parses": 0},
        growth=("stat_calls", 0),
    )


class _ProviderCacheTable:
    """Stands in for `library.cover_provider_cache_entries` behind the prune: each lease is one
    transaction, and the delete reads only expired rows, as the partial index on expires_at does."""

    def __init__(self, live: int, expired: int, counts: OperationCounts):
        self.rows = {f"live::{index}": 2_000.0 for index in range(live)}
        self.rows.update({f"stale::{index}": 500.0 + index / expired for index in range(expired)})
        self.counts = counts

    def __call__(self, _url):
        self.counts.pool_leases += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_exc):
        if exc_type is None:
            self.counts.transactions += 1
        return False

    def execute(self, sql, params):
        self.counts.sql_statements += 1
        assert "where expires_at is not null and expires_at <= now()" in " ".join(sql.split()), sql
        expired = sorted((expires, key) for key, expires in self.rows.items() if expires <= 1_000.0)
        batch = [key for _expires, key in expired[:params[0]]]
        for key in batch:
            del self.rows[key]
        self.counts.candidate_rows += len(batch)
        self.counts.affected_rows += len(batch)
        return SimpleNamespace(rowcount=len(batch))


class _OnePass:
    """The pruner's stop event: lets one interval pass run, then stops the loop."""

    def __init__(self):
        self._waits = 0

    def wait(self, _timeout):
        self._waits += 1
        return self._waits > 1

    def is_set(self):
        return False


def test_cover_provider_cache_prune_contract_keeps_each_pass_flat_as_the_table_grows():
    """One prune pass over a table holding 1,200 expired answers deletes them in three transactions of
    at most 500 rows, whether the table also holds 50 or 160,000 live answers."""
    from music_app.services.cover_provider_cache import CoverProviderCachePruner

    expired = 1_200

    def run(live_rows: int) -> OperationCounts:
        counts = OperationCounts()
        table = _ProviderCacheTable(live_rows, expired, counts)
        pruner = CoverProviderCachePruner({"ALBUM_HAVEN_APP_DATABASE_URL": _DATABASE_URL}, connect=table)
        pruner._stop_requested = _OnePass()

        pruner._prune_on_interval()

        assert len(table.rows) == live_rows
        return counts

    measure_scale_pair(
        interaction_id="py:services/cover_provider_cache.py#CoverProviderCachePruner._prune_on_interval",
        small=50,
        large=160_000,
        run=run,
        budgets={"sql_statements": 3, "pool_leases": 3, "transactions": 3, "affected_rows": 1_200, "candidate_rows": 1_200},
        growth=("sql_statements", 0),
    )


# --- The walk over existing covers that starts by itself ---

class _CoverStates:
    """Stands in for `library.album_cover_states` and the walk's one row behind `queue_next_existing_covers`: a batch
    reads the next `limit` rows after the cursor, as the primary key does, and every album of it waits for its look."""

    def __init__(self, albums: int, counts: OperationCounts):
        self.albums, self.counts = albums, counts
        self.walk: dict[str, object] | None = None
        self.looked_under: dict[int, int] = {}
        self.taken: list[int] = []

    def __call__(self, _url):
        self.counts.pool_leases += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def transaction(self):
        counts = self.counts

        class Transaction:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, *_exc):
                counts.transactions += exc_type is None
                return False
        return Transaction()

    def execute(self, sql, params=None):
        self.counts.sql_statements += 1
        statement, row = " ".join(sql.split()), None
        if statement.startswith("select rule_version, after_album_id"):
            row = self.walk and {**self.walk, "completed": self.walk["completed"]}
        elif statement.startswith("insert into library.existing_cover_pass"):
            if self.walk is None or self.walk["rule_version"] < params["rule"]:
                self.walk = {"rule_version": params["rule"], "after_album_id": 0, "walked": 0, "completed": False}
        elif statement.startswith("with batch as"):
            assert "where album_id > %(after)s order by album_id limit %(limit)s" in statement, sql
            batch = range(params["after"] + 1, min(params["after"] + params["limit"], self.albums) + 1)
            taken = [album for album in batch if self.looked_under.get(album) != params["rule"]]
            self.looked_under.update(dict.fromkeys(taken, params["rule"]))
            self.taken += taken
            self.counts.candidate_rows += len(batch)
            self.counts.affected_rows += len(taken)
            row = {"walked": len(batch), "last": batch[-1] if batch else None, "taken": len(taken)}
        elif statement.startswith("update library.existing_cover_pass set completed_at"):
            self.walk["completed"] = True
        else:
            assert statement.startswith("update library.existing_cover_pass set after_album_id"), sql
            self.walk.update(after_album_id=params["last"], walked=self.walk["walked"] + params["walked"])
            self.counts.affected_rows += 1
        return SimpleNamespace(fetchone=lambda: row)


def _walk(table: _CoverStates, **how):
    from music_app.services.cover_judgment_postgres import queue_next_existing_covers

    return queue_next_existing_covers({"ALBUM_HAVEN_APP_DATABASE_URL": _DATABASE_URL}, connect=table, **how)


def test_the_walk_over_existing_covers_takes_every_album_once_in_batches_and_then_ends():
    table = _CoverStates(120, OperationCounts())

    assert [_walk(table, limit=50) for _ in range(5)] == [50, 50, 20, None, None]

    assert table.taken == list(range(1, 121)) and table.walk == {"rule_version": 1, "after_album_id": 120, "walked": 120, "completed": True}


def test_the_walk_goes_on_from_its_cursor_after_a_stop_and_takes_nothing_twice():
    table = _CoverStates(120, OperationCounts())
    assert _walk(table, limit=50) == 50 and table.walk["after_album_id"] == 50
    # Another run of the app knows nothing but the stored row.
    assert [_walk(table, limit=50) for _ in range(3)] == [50, 20, None]
    assert table.taken == list(range(1, 121))


def test_a_higher_rule_version_begins_a_new_walk_and_a_lower_one_takes_nothing():
    table = _CoverStates(60, OperationCounts())
    assert [_walk(table, limit=50) for _ in range(3)] == [50, 10, None]
    assert _walk(table, rule=2, limit=50) == 50 and table.walk["rule_version"] == 2 and table.walk["walked"] == 50
    # An older version of the app that still runs leaves the newer walk alone.
    assert _walk(table, rule=1, limit=50) is None and table.walk["after_album_id"] == 50
    assert [_walk(table, rule=2, limit=50) for _ in range(2)] == [10, None] and len(table.taken) == 120


def test_existing_cover_walk_contract_takes_one_keyed_batch_whatever_the_library_holds():
    """One batch of the walk is three statements in one transaction and reads 50 rows by the primary key, whether
    the library holds 200 or 160,000 albums. Not an entrypoint of its own: the cover worker's loop runs it, after
    its other queues."""
    from music_app.services.cover_judgment_postgres import EXISTING_COVER_BATCH

    interaction_id = "py:services/cover_judgment_postgres.py#queue_next_existing_covers"
    budgets = {"sql_statements": 3, "pool_leases": 1, "transactions": 1, "candidate_rows": 50, "affected_rows": 51}

    def run(albums: int) -> OperationCounts:
        table = _CoverStates(albums, OperationCounts())
        assert _walk(table) == EXISTING_COVER_BATCH == 50  # The first batch also begins the walk, with its one count.
        table.counts = counts = OperationCounts()
        assert _walk(table) == 50
        return counts

    measure_scale_pair(
        interaction_id=interaction_id,
        small=200,
        large=160_000,
        run=run,
        budgets=budgets,
        growth=("sql_statements", 0),
        registry={"interactions": [{"id": interaction_id, "cardinalities": {"small": 200, "production": 160_000}, "budgets": budgets,
                                    "growth": {"metric": "sql_statements", "largeMinusSmallMax": 0}}]},
    )
