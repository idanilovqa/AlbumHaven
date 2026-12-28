from __future__ import annotations

import asyncio
from contextlib import nullcontext
import hashlib
import os
import time
from pathlib import Path

import pytest

from music_app.services import generated_preview_relocation as relocation
from music_app.services.generated_preview_relocation import (
    GeneratedPreviewRelocationWorker,
)


def item(source: Path, target: Path, content: bytes, **overrides):
    values = {
        "id": 1,
        "source_path": str(source),
        "target_path": str(target),
        "expected_bytes": len(content),
        "expected_sha256": hashlib.sha256(content).hexdigest(),
        "status": "running",
    }
    values.update(overrides)
    return values


class FakeRepository:
    def __init__(self, items, *, operation_state="running"):
        self.items = list(items)
        self.operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
        self.operation_state = operation_state
        self.mode = "album_folders"
        self.active_root = None
        self.completed = []
        self.finished = []
        self.recovered = []
        self.claims = 0
        self.staged = []
        self.cleanup_failures = []

    def load_state(self):
        return {
            "mode": self.mode,
            "active_root": self.active_root,
            "operation_id": self.operation_id,
            "operation_state": self.operation_state,
            "cancel_requested": self.operation_state == "cancel_requested",
        }

    def operation_lock(self):
        return nullcontext(True)

    def covered_source_paths(self, *, operation_id):
        return []

    def stage_inventory(self, *, operation_id):
        self.staged.append(operation_id)

    def claim_batch(self, *, operation_id, limit):
        assert operation_id == self.operation_id
        self.claims += 1
        claimed, self.items = self.items[:limit], self.items[limit:]
        return claimed

    def recover_interrupted_items(self, *, operation_id):
        assert operation_id == self.operation_id
        self.recovered.append(operation_id)

    def complete_item(self, **result):
        self.completed.append(result)

    def fail_item_cleanup(self, **result):
        self.cleanup_failures.append(result)

    def record_inventory(self, **row):
        self.inventoried = [*getattr(self, "inventoried", []), row]
        return row

    def finish_operation(self, operation_id):
        self.finished.append(operation_id)
        self.operation_state = "completed"
        return self.load_state()


def run_worker(repository):
    worker = GeneratedPreviewRelocationWorker(
        repository,
        batch_size=2,
        sync_grace_seconds=0,
    )
    worker.start()
    worker.wake()
    deadline = time.monotonic() + 3
    while not repository.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    asyncio.run(worker.stop(timeout_seconds=2))
    assert repository.finished == [repository.operation_id]


def test_an_idle_worker_reads_the_storage_row_alone():
    from music_app.services.generated_preview_storage_postgres import PostgresGeneratedPreviewStorageRepository

    statements = []

    class Connection:
        def execute(self, sql, _params=None):
            statements.append(" ".join(sql.split()))
            return self

        def fetchone(self):
            return {"mode": "album_folders", "operation_id": None, "operation_state": "idle", "requested_mode": None}

    repository = PostgresGeneratedPreviewStorageRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _url: nullcontext(Connection()),
    )

    GeneratedPreviewRelocationWorker(repository)._drain()

    assert statements == ["select * from app.generated_preview_storage where storage_key = 1;"]


def test_a_move_lets_the_queued_previews_be_recorded_before_it_searches_and_stages():
    steps = []
    repository = FakeRepository([])
    stage_inventory, claim_batch = repository.stage_inventory, repository.claim_batch
    repository.stage_inventory = lambda **options: (steps.append("stage"), stage_inventory(**options))[1]
    repository.claim_batch = lambda **options: (steps.append("claim"), claim_batch(**options))[1]
    worker = GeneratedPreviewRelocationWorker(
        repository, sync_grace_seconds=0,
        discover_inventory=lambda: steps.append("search") or 0,
        flush_recordings=lambda: steps.append("flush") or 0,
    )

    worker._drain()

    assert steps[:4] == ["flush", "search", "stage", "claim"]


@pytest.mark.parametrize(
    ("final_state", "cache_removed"),
    [("completed", True), ("completed_with_failures", False)],
)
def test_finished_move_off_a_custom_root_clears_only_its_preview_cache(
    tmp_path, final_state, cache_removed,
):
    root = tmp_path / "custom"
    late_copy = root / "v1/cover_variants/ab/late.webp"
    late_copy.parent.mkdir(parents=True)
    late_copy.write_bytes(b"late")
    unrelated = root / "keep.txt"
    unrelated.write_bytes(b"keep")
    repository = FakeRepository([])
    repository.mode = "custom"
    repository.active_root = str(root)
    finish_operation = repository.finish_operation

    def finish_with_new_root(operation_id):
        repository.mode = "album_folders"
        repository.active_root = None
        finish_operation(operation_id)
        repository.operation_state = final_state
        return repository.load_state()

    repository.finish_operation = finish_with_new_root

    run_worker(repository)

    assert late_copy.exists() is not cache_removed
    assert unrelated.exists()


def test_same_volume_move_is_atomic_and_checkpointed(tmp_path):
    content = b"preview-bytes"
    source = tmp_path / "source.webp"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.webp"
    source.write_bytes(content)
    repository = FakeRepository([item(source, target, content)])

    run_worker(repository)

    assert target.read_bytes() == content
    assert not source.exists()
    assert repository.completed[0]["status"] == "completed"


def test_relocation_removes_empty_album_preview_tree_and_preserves_music(tmp_path):
    album = tmp_path / "album"
    source = album / ".album-haven/cover_variants/ab/preview.webp"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"preview")
    music = album / "song.mp3"
    music.write_bytes(b"music")
    target = tmp_path / "ssd/v1/cover_variants/ab/preview.webp"
    repository = FakeRepository([item(source, target, b"preview")])
    run_worker(repository)
    assert target.read_bytes() == b"preview"
    assert not (album / ".album-haven").exists()
    assert music.read_bytes() == b"music"


def test_relocation_prunes_only_moved_preview_ancestors_without_scanning_siblings(tmp_path, monkeypatch):
    root = tmp_path / "album/.album-haven"
    source = root / "cover_variants/ab/preview.webp"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"preview")
    sibling = root / "cover_variants/cd/keep.webp"
    sibling.parent.mkdir(parents=True)
    sibling.write_bytes(b"keep")
    target = tmp_path / "ssd/preview.webp"

    def unexpected_listing(_path):
        raise AssertionError("Relocating one preview must not enumerate cache siblings")

    monkeypatch.setattr(Path, "iterdir", unexpected_listing)
    run_worker(FakeRepository([item(source, target, b"preview")]))
    assert not source.parent.exists()
    assert sibling.read_bytes() == b"keep"
    assert target.read_bytes() == b"preview"


@pytest.mark.parametrize("same_volume", [True, False])
def test_pruning_failure_preserves_verified_relocation(tmp_path, monkeypatch, caplog, same_volume):
    source = tmp_path / "album/.album-haven/cover_variants/ab/preview.webp"
    source.parent.mkdir(parents=True)
    content = b"verified-preview"
    source.write_bytes(content)
    target = tmp_path / "ssd/preview.webp"
    repository = FakeRepository([item(source, target, content)])
    monkeypatch.setattr(relocation, "_same_volume", lambda _source, _target: same_volume)

    def fail_pruning(directory, *, emptied_directory):
        assert directory == source.parents[2]
        assert emptied_directory == source.parent
        assert not source.exists()
        assert target.read_bytes() == content
        raise PermissionError("empty preview directory is locked")

    monkeypatch.setattr(relocation, "remove_empty_album_preview_directories", fail_pruning)
    run_worker(repository)

    assert not source.exists()
    assert target.read_bytes() == content
    assert repository.completed == [{
        "operation_id": repository.operation_id,
        "item_id": 1,
        "status": "completed",
        "byte_count": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "error": None,
    }]
    assert "empty preview directory is locked" in caplog.text


def test_relocation_preserves_unrecognized_files_in_preview_directory(tmp_path):
    source = tmp_path / "album/.album-haven/cover_variants/ab/preview.webp"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"preview")
    keep = source.parents[2] / "keep.txt"
    keep.write_text("keep")
    target = tmp_path / "ssd/preview.webp"
    run_worker(FakeRepository([item(source, target, b"preview")]))
    assert keep.read_text() == "keep"
    assert not source.parent.exists()


def test_previous_relocation_empty_directories_are_pruned(tmp_path):
    from music_app.services.generated_preview_storage import remove_empty_album_preview_directories
    root = tmp_path / "album/.album-haven"
    (root / "v1/cover_variants/ab").mkdir(parents=True)
    remove_empty_album_preview_directories(root)
    assert not root.exists()
    assert root.parent.exists()


def test_same_volume_move_preserves_source_recreated_after_terminal_checkpoint(tmp_path):
    content = b"preview-recreated-during-relocation"
    source = tmp_path / "source.webp"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.webp"
    source.write_bytes(content)
    repository = FakeRepository([item(source, target, content)])
    original_complete = repository.complete_item

    def complete_item(**result):
        original_complete(**result)
        source.write_bytes(content)

    repository.complete_item = complete_item

    run_worker(repository)

    assert target.read_bytes() == content
    assert source.read_bytes() == content
    assert repository.completed[0]["status"] == "completed"
    assert repository.cleanup_failures == []


def test_cross_volume_copy_deletes_source_before_terminal_checkpoint(tmp_path, monkeypatch):
    content = b"cross-volume-preview"
    source = tmp_path / "source.webp"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.webp"
    source.write_bytes(content)
    repository = FakeRepository([item(source, target, content)])
    original_complete = repository.complete_item

    def complete_item(**result):
        assert target.read_bytes() == content
        assert not source.exists()
        original_complete(**result)

    repository.complete_item = complete_item
    monkeypatch.setattr(relocation, "_same_volume", lambda _source, _target: False)

    run_worker(repository)

    assert not source.exists()
    assert repository.completed[0]["status"] == "completed"


def _png(color) -> bytes:
    from io import BytesIO
    from PIL import Image
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, format="PNG")
    return buffer.getvalue()


# Owner (11-09, UI-8): previews are regenerable, so a stale inventory checksum never fails the owner's move.
def test_stale_checksum_preview_moves_with_its_current_checksum(tmp_path):
    recorded, regenerated = _png("red"), _png("blue")
    source = tmp_path / "source.png"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.png"
    source.write_bytes(regenerated)
    repository = FakeRepository([item(source, target, recorded)])

    run_worker(repository)

    assert target.read_bytes() == regenerated
    assert not source.exists()
    result = repository.completed[0]
    assert result["status"] == "completed" and result["error"] is None
    assert (result["byte_count"], result["sha256"]) == (len(regenerated), hashlib.sha256(regenerated).hexdigest())


def _other_spelling(path: Path, tmp_path: Path, spelling: str) -> str:
    """The same file, written another way."""
    if spelling == "slashes":
        return path.as_posix()
    if spelling == "case":
        if os.path.normcase("A") != "a":
            pytest.skip("This system tells upper from lower case in file names.")
        return str(path).upper()
    if spelling == "dots":
        return os.path.join(str(path.parent), "..", path.parent.name, path.name)
    return str(_link_to(path.parent, tmp_path / "alias") / path.name)


def _link_to(folder: Path, alias: Path) -> Path:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(folder), str(alias))
    else:
        alias.symlink_to(folder, target_is_directory=True)
    return alias


@pytest.mark.parametrize("record_is_stale", [False, True])
@pytest.mark.parametrize("spelling", ["slashes", "case", "dots", "link"])
def test_a_preview_moved_onto_itself_stays_and_its_record_is_brought_up_to_date(tmp_path, spelling, record_is_stale):
    content = _png("red")
    preview = tmp_path / "custom/v1/cover_variants/ab/preview.png"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(content)
    recorded = b"what the preview held when it was recorded" if record_is_stale else content
    target = _other_spelling(preview, tmp_path, spelling)
    repository = FakeRepository([{**item(preview, preview, recorded), "target_path": target}])

    run_worker(repository)

    assert preview.read_bytes() == content
    (result,) = repository.completed
    assert (result["status"], result["error"]) == ("completed", None)
    assert (result["byte_count"], result["sha256"]) == (len(content), hashlib.sha256(content).hexdigest())


def test_a_folder_requested_again_in_another_spelling_keeps_its_previews(tmp_path):
    root = tmp_path / "custom"
    preview = root / "v1/cover_variants/ab/preview.png"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"preview")
    before = {"mode": "custom", "active_root": str(root)}

    for spelling in (root.as_posix(), str(root) + os.sep, os.path.join(str(root), "v1", "..")):
        relocation._remove_superseded_custom_previews(
            before, {"mode": "custom", "active_root": spelling, "operation_state": "completed"},
        )
        assert preview.read_bytes() == b"preview", spelling


@pytest.mark.parametrize("through_a_link", [False, True])
@pytest.mark.parametrize("below", ["", "new", "new/deeper"])
def test_a_new_folder_inside_the_old_preview_folder_keeps_its_previews(tmp_path, below, through_a_link):
    old_root = tmp_path / "custom"
    new_root = old_root / "v1/cover_variants" / below
    preview = new_root / "v1/cover_variants/ab/preview.png"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"preview")
    requested = _link_to(new_root, tmp_path / "alias") if through_a_link else new_root

    relocation._remove_superseded_custom_previews(
        {"mode": "custom", "active_root": str(old_root)},
        {"mode": "custom", "active_root": str(requested), "operation_state": "completed"},
    )

    assert preview.read_bytes() == b"preview"


def test_a_folder_in_place_of_a_moved_preview_is_never_removed(tmp_path):
    kept = tmp_path / "source.png/keep.txt"
    kept.parent.mkdir()
    kept.write_bytes(b"keep")

    with pytest.raises(OSError):
        relocation._delete_moved_preview(kept.parent, tmp_path / "target.png")

    assert kept.read_bytes() == b"keep"


@pytest.mark.parametrize("content", ["valid", "broken"])
def test_the_cleanup_of_an_album_folder_that_is_the_new_folder_deletes_nothing(tmp_path, content):
    cache = tmp_path / "album/.album-haven"
    preview = cache / "v1/cover_variants/ab/preview.png"
    preview.parent.mkdir(parents=True)
    held = _png("red") if content == "valid" else b"broken"
    preview.write_bytes(held)

    relocation.clean_album_preview_folders([cache], cache, operation_id="operation")

    assert preview.read_bytes() == held


def test_missing_source_preview_is_left_to_be_regenerated(tmp_path):
    source = tmp_path / "missing.png"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.png"
    repository = FakeRepository([item(source, target, _png("red"))])

    run_worker(repository)

    assert not target.exists()
    assert repository.completed[0]["status"] == "skipped"
    assert repository.completed[0]["byte_count"] == 0
    assert repository.completed[0]["error"] is None


def test_corrupt_source_preview_is_left_to_be_regenerated_without_publishing_it(tmp_path):
    source = tmp_path / "source.png"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.png"
    source.write_bytes(b"not an image")
    repository = FakeRepository([item(source, target, _png("red"))])

    run_worker(repository)

    assert source.read_bytes() == b"not an image"
    assert not target.exists()
    assert repository.completed[0]["status"] == "skipped"


def test_a_different_file_at_the_destination_is_refused(tmp_path):
    recorded, regenerated, other = _png("red"), _png("blue"), _png("green")
    source = tmp_path / "source.png"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.png"
    source.write_bytes(regenerated)
    target.parent.mkdir(parents=True)
    target.write_bytes(other)
    repository = FakeRepository([item(source, target, recorded)])

    run_worker(repository)

    assert source.read_bytes() == regenerated
    assert target.read_bytes() == other
    assert repository.completed[0]["status"] == "failed"
    assert "different file already exists" in repository.completed[0]["error"]


def test_restart_accepts_verified_target_when_source_already_disappeared(tmp_path):
    content = b"already-published"
    source = tmp_path / "missing.webp"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.webp"
    target.parent.mkdir(parents=True)
    target.write_bytes(content)
    repository = FakeRepository([item(source, target, content)])

    run_worker(repository)

    assert target.read_bytes() == content
    assert repository.completed[0]["status"] == "completed"


def test_interrupted_partial_copy_is_replaced_and_unrelated_files_survive(
    tmp_path, monkeypatch
):
    content = b"complete-preview"
    source = tmp_path / "source.webp"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.webp"
    unrelated = target.parent / "keep.txt"
    source.write_bytes(content)
    target.parent.mkdir(parents=True)
    unrelated.write_text("keep", encoding="utf-8")
    repository = FakeRepository([item(source, target, content)])
    temp = target.with_name(
        f".{target.name}.relocating-{repository.operation_id}"
    )
    temp.write_bytes(b"partial")
    monkeypatch.setattr(relocation, "_same_volume", lambda _source, _target: False)

    run_worker(repository)

    assert target.read_bytes() == content
    assert unrelated.read_text(encoding="utf-8") == "keep"
    assert not temp.exists()


def test_source_cleanup_failure_is_durable_and_retryable(tmp_path, monkeypatch):
    content = b"already-published"
    source = tmp_path / "source.webp"
    target = tmp_path / "target.webp"
    source.write_bytes(content)
    target.write_bytes(content)
    repository = FakeRepository([item(source, target, content)])
    original_unlink = Path.unlink

    def fail_source_unlink(path, *args, **kwargs):
        if path == source:
            raise PermissionError("source is locked")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_source_unlink)
    run_worker(repository)

    assert source.exists()
    assert target.read_bytes() == content
    assert repository.completed[0]["status"] == "failed"
    assert repository.completed[0]["error"] == "source is locked"
    assert repository.cleanup_failures == []


def test_cancellation_stops_at_file_boundary_without_claiming(tmp_path):
    content = b"preview"
    source = tmp_path / "source.webp"
    target = tmp_path / "target.webp"
    source.write_bytes(content)
    repository = FakeRepository(
        [item(source, target, content)], operation_state="cancel_requested"
    )

    run_worker(repository)

    assert repository.claims == 0
    assert repository.completed == []
    assert source.read_bytes() == content
    assert not target.exists()


def test_worker_recovers_interrupted_claims_before_resuming():
    repository = FakeRepository([])

    run_worker(repository)

    assert repository.recovered == [repository.operation_id]


def test_worker_does_not_recover_or_claim_without_database_operation_lock():
    repository = FakeRepository([])
    repository.operation_lock = lambda: nullcontext(False)
    worker = GeneratedPreviewRelocationWorker(
        repository,
        retry_seconds=0.01,
        sync_grace_seconds=0,
    )
    worker.start()
    time.sleep(0.03)
    asyncio.run(worker.stop(timeout_seconds=2))

    assert repository.recovered == []
    assert repository.claims == 0


def test_worker_discovers_existing_previews_before_claiming(tmp_path):
    content = b"existing-preview"
    source = tmp_path / "source.webp"
    target = tmp_path / "target.webp"
    source.write_bytes(content)
    repository = FakeRepository([])
    discovered = []

    def discover():
        discovered.append(True)
        repository.items.append(item(source, target, content))

    worker = GeneratedPreviewRelocationWorker(
        repository,
        discover_inventory=discover,
        retry_seconds=0.01,
        sync_grace_seconds=0,
    )
    worker.start()
    deadline = time.monotonic() + 2
    while not repository.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    asyncio.run(worker.stop(timeout_seconds=2))

    assert discovered == [True]
    assert repository.staged == [repository.operation_id]
    assert target.read_bytes() == content


def test_worker_retries_finish_without_rescanning_existing_previews():
    class FinishConflictRepository(FakeRepository):
        def __init__(self):
            super().__init__([])
            self.finish_attempts = 0

        def finish_operation(self, operation_id):
            self.finish_attempts += 1
            if self.finish_attempts == 1:
                raise RuntimeError("finish conflict")
            return super().finish_operation(operation_id)

    repository = FinishConflictRepository()
    discoveries = []
    worker = GeneratedPreviewRelocationWorker(
        repository,
        discover_inventory=lambda: discoveries.append(True),
        retry_seconds=0.01,
        sync_grace_seconds=0,
    )
    worker.start()
    deadline = time.monotonic() + 2
    while not repository.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    asyncio.run(worker.stop(timeout_seconds=2))

    assert repository.finished == [repository.operation_id]
    assert discoveries == [True]
    assert repository.staged == [repository.operation_id, repository.operation_id]


def test_worker_sweeps_previews_published_while_finishing(tmp_path):
    content = b"late-preview"
    source = tmp_path / "source.webp"
    target = tmp_path / "managed/v1/cover_variants/ab/abcdef.webp"
    late_item = item(source, target, content)

    class LatePublishRepository(FakeRepository):
        published = False

        def claim_batch(self, *, operation_id, limit):
            claimed = super().claim_batch(operation_id=operation_id, limit=limit)
            if not claimed and not self.published:
                source.write_bytes(content)
                self.items.append(late_item)
                self.published = True
            return claimed

    repository = LatePublishRepository([])

    worker = GeneratedPreviewRelocationWorker(
        repository,
        retry_seconds=0.01,
        sync_grace_seconds=0,
    )
    worker.start()
    deadline = time.monotonic() + 2
    while not repository.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    asyncio.run(worker.stop(timeout_seconds=2))

    assert repository.finished == [repository.operation_id]
    assert target.read_bytes() == content
    assert not source.exists()


def test_cancellation_during_inventory_discovery_stops_before_claiming():
    repository = FakeRepository([])

    def discover():
        repository.operation_state = "cancel_requested"

    worker = GeneratedPreviewRelocationWorker(
        repository,
        discover_inventory=discover,
        retry_seconds=0.01,
        sync_grace_seconds=0,
    )
    worker.start()
    deadline = time.monotonic() + 2
    while not repository.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    asyncio.run(worker.stop(timeout_seconds=2))

    assert repository.claims == 0
    assert repository.finished == [repository.operation_id]


def test_idle_worker_refreshes_policy_changed_by_another_process():
    repository = FakeRepository([], operation_state="idle")
    observed = []
    worker = GeneratedPreviewRelocationWorker(
        repository,
        on_state=lambda state: observed.append(state["mode"]),
        refresh_seconds=0.01,
        sync_grace_seconds=0,
    )
    worker.start()
    deadline = time.monotonic() + 1
    while not observed and time.monotonic() < deadline:
        time.sleep(0.005)
    repository.mode = "custom"
    deadline = time.monotonic() + 1
    while "custom" not in observed and time.monotonic() < deadline:
        time.sleep(0.005)
    asyncio.run(worker.stop(timeout_seconds=2))

    assert "custom" in observed


def test_worker_recovers_requested_location_left_before_operation_start():
    class InterruptedRequestRepository(FakeRepository):
        def __init__(self):
            super().__init__([], operation_state="idle")
            self.operation_id = None
            self.started = []

        def load_state(self):
            return {
                "operation_id": self.operation_id,
                "operation_state": self.operation_state,
                "requested_mode": "custom",
                "requested_root": "C:/previews",
                "cancel_requested": False,
            }

        def begin_operation(self, *, operation_id):
            self.started.append(operation_id)
            self.operation_id = operation_id
            self.operation_state = "queued"
            return self.load_state()

    repository = InterruptedRequestRepository()

    run_worker(repository)

    assert len(repository.started) == 1
    assert repository.finished == [repository.operation_id]


# Owner (11-09): "application should clean them during such a preview move". A move to a custom folder leaves no
# .album-haven folders behind in the album folders it covered.
def _album_cache(tmp_path, name):
    cache = tmp_path / "music" / name / ".album-haven"
    (cache / "cover_variants" / "ab").mkdir(parents=True)
    return cache


def test_cleanup_moves_a_newer_preview_and_removes_the_folder(tmp_path):
    cache = _album_cache(tmp_path, "Album")
    late = cache / "cover_variants" / "ab" / "abcdef.png"
    late.write_bytes(_png("red"))
    root = tmp_path / "custom"

    summary = relocation.clean_album_preview_folders([cache], root, operation_id="op")

    assert summary == {"cleaned": 1, "kept": [], "left": []}
    assert (root / "v1" / "cover_variants" / "ab" / "abcdef.png").read_bytes() == _png("red")
    assert not cache.exists()
    assert (tmp_path / "music" / "Album").is_dir(), "the album folder itself stays"


def test_cleanup_removes_an_empty_cache_folder(tmp_path):
    cache = _album_cache(tmp_path, "Empty")

    summary = relocation.clean_album_preview_folders([cache], tmp_path / "custom", operation_id="op")

    assert summary["cleaned"] == 1
    assert not cache.exists()


def test_cleanup_keeps_and_reports_a_folder_with_other_files(tmp_path):
    cache = _album_cache(tmp_path, "Notes")
    (cache / "notes.txt").write_text("mine", encoding="utf-8")
    (cache / "cover_variants" / "ab" / "abcdef.png").write_bytes(_png("blue"))
    root = tmp_path / "custom"

    summary = relocation.clean_album_preview_folders([cache], root, operation_id="op")

    assert summary == {"cleaned": 0, "kept": [str(cache)], "left": []}
    assert (cache / "notes.txt").read_text(encoding="utf-8") == "mine", "user files are never deleted"
    assert (root / "v1" / "cover_variants" / "ab" / "abcdef.png").exists(), "the app's own preview still moves"
    assert not (cache / "cover_variants").exists()


def test_cleanup_keeps_a_preview_when_the_destination_holds_a_different_file(tmp_path):
    cache = _album_cache(tmp_path, "Conflict")
    late = cache / "cover_variants" / "ab" / "abcdef.png"
    late.write_bytes(_png("red"))
    published = tmp_path / "custom" / "v1" / "cover_variants" / "ab" / "abcdef.png"
    published.parent.mkdir(parents=True)
    published.write_bytes(_png("green"))

    summary = relocation.clean_album_preview_folders([cache], tmp_path / "custom", operation_id="op")

    assert summary["kept"] == [str(cache)]
    assert late.read_bytes() == _png("red")
    assert published.read_bytes() == _png("green")


def test_cleanup_leaves_an_unreachable_drive_for_later(tmp_path, monkeypatch):
    cache = _album_cache(tmp_path, "Offline")
    monkeypatch.setattr(relocation, "_drive_reachable", lambda _directory: False)

    summary = relocation.clean_album_preview_folders([cache], tmp_path / "custom", operation_id="op")

    assert summary == {"cleaned": 0, "kept": [], "left": [str(cache)]}
    assert cache.exists()


def test_finishing_a_custom_move_cleans_its_album_folders_and_retries_unreachable_ones(tmp_path, monkeypatch):
    moved = _album_cache(tmp_path, "Moved")
    offline = _album_cache(tmp_path, "Offline")
    root = tmp_path / "custom"

    class CustomMove(FakeRepository):
        def load_state(self):
            return {**super().load_state(), "requested_mode": "custom", "requested_root": str(root)}

        def covered_source_paths(self, *, operation_id):
            assert operation_id == self.operation_id
            return [str(moved / "cover_variants" / "ab" / "one.png"), str(offline / "cover_variants" / "ab" / "two.png")]

    reachable = {"offline": False}
    monkeypatch.setattr(relocation, "_drive_reachable", lambda directory: directory != offline or reachable["offline"])
    repository = CustomMove([])
    worker = GeneratedPreviewRelocationWorker(repository, batch_size=2, sync_grace_seconds=0)

    worker._drain()

    assert not moved.exists()
    assert offline.exists()
    assert worker.cleanup_summary == {"cleaned_count": 1, "kept_count": 0, "left_count": 1}

    # Once the drive is back, a later pass cleans it.
    reachable["offline"] = True
    worker._next_cleanup_at = 0.0
    repository.operation_state = "completed"
    worker._drain()

    assert not offline.exists()
    assert worker.cleanup_summary == {"cleaned_count": 1, "kept_count": 0, "left_count": 0}


class _CustomMoveOfOnePreview(FakeRepository):
    """A move to a custom folder whose only preview sits in one album's cache folder."""

    def __init__(self, items, *, source, root):
        super().__init__(items)
        self._source = source
        self._root = root

    def load_state(self):
        return {**super().load_state(), "requested_mode": "custom", "requested_root": str(self._root)}

    def covered_source_paths(self, *, operation_id):
        assert operation_id == self.operation_id
        return [str(self._source)]


def _png_bytes():
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (2, 2), (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _album_preview(tmp_path, content):
    cache = _album_cache(tmp_path, "Album")
    source = cache / "cover_variants" / "ab" / "abcdef.webp"
    source.write_bytes(content)
    root = tmp_path / "custom"
    return cache, source, root, root / "v1" / "cover_variants" / "ab" / "abcdef.webp"


def test_a_normal_move_does_not_count_the_cache_folder_it_simply_emptied(tmp_path):
    """FTC-PREVIEW-STORAGE-001: "cleaned up" counts what the cleanup had to clean, not folders the move emptied."""
    preview = _png_bytes()
    cache, source, root, target = _album_preview(tmp_path, preview)
    repository = _CustomMoveOfOnePreview([item(source, target, preview)], source=source, root=root)
    worker = GeneratedPreviewRelocationWorker(repository, batch_size=2, sync_grace_seconds=0)

    worker._drain()

    assert target.read_bytes() == preview
    assert not cache.exists(), "the move removed the folder it emptied"
    assert worker.cleanup_summary == {"cleaned_count": 0, "kept_count": 0, "left_count": 0}


def test_a_retried_move_counts_the_cache_folder_it_emptied_as_cleaned_up(tmp_path):
    """FTC-PREVIEW-STORAGE-001: a failed preview kept its folder; Retry moves it and the folder is cleaned up."""
    preview = _png_bytes()
    cache, source, root, target = _album_preview(tmp_path, preview)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"a different file")
    repository = _CustomMoveOfOnePreview([item(source, target, preview)], source=source, root=root)
    worker = GeneratedPreviewRelocationWorker(repository, batch_size=2, sync_grace_seconds=0)

    worker._drain()

    assert repository.completed[-1]["status"] == "failed"
    assert worker.cleanup_summary == {"cleaned_count": 0, "kept_count": 1, "left_count": 0}

    target.unlink()
    repository.items = [item(source, target, preview)]
    repository.operation_state = "running"
    worker._drain()

    assert not cache.exists()
    assert worker.cleanup_summary == {"cleaned_count": 1, "kept_count": 0, "left_count": 0}


def test_cleanup_reports_each_leftover_preview_it_moved(tmp_path):
    """FTC-PREVIEW-STORAGE-001: a preview written after the move passed its folder is moved by the cleanup and
    reported, so it is inventoried and a later move back to album folders brings it back."""
    cache = _album_cache(tmp_path, "Album")
    late = cache / "cover_variants" / "ee" / ("e" * 40 + ".webp")
    late.parent.mkdir(parents=True)
    late.write_bytes(_png("red"))
    root = tmp_path / "custom"
    moved = []

    relocation.clean_album_preview_folders(
        [cache], root, operation_id="op", record_moved=lambda *args: moved.append(args),
    )

    relative = Path("v1", "cover_variants", "ee", "e" * 40 + ".webp")
    assert moved == [(late, root / relative, relative)]


def test_the_worker_inventories_a_leftover_preview_its_cleanup_moved(tmp_path):
    cache = _album_cache(tmp_path, "Album")
    late = cache / "cover_variants" / "ee" / ("e" * 40 + ".webp")
    late.parent.mkdir(parents=True)
    late.write_bytes(_png("red"))
    root = tmp_path / "custom"
    repository = _CustomMoveOfOnePreview([], source=late, root=root)
    worker = GeneratedPreviewRelocationWorker(repository, batch_size=2, sync_grace_seconds=0)

    worker._drain()

    target = root / "v1" / "cover_variants" / "ee" / ("e" * 40 + ".webp")
    assert target.read_bytes() == _png("red")
    assert repository.inventoried == [{
        "current_path": str(target),
        "album_preview_path": str(late),
        "managed_relative_path": f"v1/cover_variants/ee/{'e' * 40}.webp",
        "byte_count": len(_png("red")),
        "sha256": hashlib.sha256(_png("red")).hexdigest(),
    }]
