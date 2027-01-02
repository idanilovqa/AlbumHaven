from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
from pathlib import Path
import shutil
import stat
import threading
import time
from typing import Iterable, Mapping
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from music_app.services.generated_preview_storage import (
    managed_preview_relative_path,
    remove_empty_album_preview_directories,
)


class GeneratedPreviewRelocationWorker:
    def __init__(
        self,
        repository,
        *,
        batch_size: int = 20,
        logger=None,
        on_state=None,
        discover_inventory=None,
        flush_recordings=None,
        retry_seconds: float = 5.0,
        refresh_seconds: float = 5.0,
        sync_grace_seconds: float = 1.0,
    ) -> None:
        self._repository = repository
        self._batch_size = max(1, min(int(batch_size), 100))
        self._logger = logger or logging.getLogger("music_app")
        self._on_state = on_state
        self._discover_inventory = discover_inventory
        self._flush_recordings = flush_recordings
        self._retry_seconds = max(0.01, float(retry_seconds))
        self._refresh_seconds = max(0.01, float(refresh_seconds))
        self._sync_grace_seconds = max(0.0, float(sync_grace_seconds))
        self._wake_requested = threading.Event()
        self._stop_requested = threading.Event()
        self._thread: threading.Thread | None = None
        # The last album-folder cleanup (owner, 11-09), shown on the Server page, and a pending pass for folders on
        # drives that were unreachable; the first pass after start also covers a move finished before a restart.
        self.cleanup_summary: dict[str, object] | None = None
        self._cleanup_pending: tuple[str, str] | None = None
        self._cleanup_checked_at_start = False
        self._next_cleanup_at = 0.0
        self._discovered_operation_id: str | None = None
        # The album cache folders this move emptied and removed as their last preview moved, and the folders an
        # earlier cleanup of the move had to keep or leave. A folder a cleanup could not clean that a later pass
        # of the move (a Retry) emptied counts as cleaned up; a folder the move simply emptied does not.
        self._move_removed_folders: tuple[str, set[str]] = ("", set())
        self._uncleaned_folders: tuple[str, set[str]] = ("", set())

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run,
            name="albumhaven-preview-relocation",
            daemon=True,
        )
        self._thread.start()
        self.wake()

    @property
    def running(self) -> bool:
        """Whether this worker moves previews. A host may switch relocation off by never starting it."""
        return self._thread is not None and self._thread.is_alive()

    def wake(self) -> None:
        self._wake_requested.set()

    async def stop(self, *, timeout_seconds: float = 30.0) -> None:
        self._stop_requested.set()
        self._wake_requested.set()
        if self._thread is None:
            return
        await asyncio.to_thread(self._thread.join, timeout_seconds)
        if self._thread.is_alive():
            raise TimeoutError("Generated preview relocation did not stop in time.")

    def _run(self) -> None:
        while not self._stop_requested.is_set():
            self._wake_requested.wait(timeout=self._refresh_seconds)
            self._wake_requested.clear()
            if self._stop_requested.is_set():
                return
            try:
                retry = self._drain()
            except Exception:
                self._logger.exception("Generated preview relocation failed.")
                retry = True
            if retry and not self._stop_requested.wait(self._retry_seconds):
                self._wake_requested.set()

    def _drain(self) -> bool:
        state = self._repository.load_state()
        if self._on_state is not None:
            self._on_state(state)
        operation_id = str(state.get("operation_id") or "").strip()
        operation_state = str(state.get("operation_state") or "idle")
        self._run_pending_cleanup(state, operation_id, operation_state)
        if (
            not operation_id
            and state.get("requested_mode")
            and operation_state == "idle"
        ):
            state = self._repository.begin_operation(operation_id=str(uuid4()))
            if self._on_state is not None:
                self._on_state(state)
            operation_id = str(state.get("operation_id") or "").strip()
            operation_state = str(state.get("operation_state") or "idle")
        if not operation_id or operation_state not in {
            "queued",
            "running",
            "cancel_requested",
        }:
            return False
        with self._repository.operation_lock() as acquired:
            if not acquired:
                return True
            self._logger.info(
                "Generated preview relocation acquired the operation lock.",
                extra={"operation_id": operation_id, "operation_state": operation_state},
            )
            if operation_state == "queued" and self._sync_grace_seconds:
                if self._stop_requested.wait(self._sync_grace_seconds):
                    return False
                state = self._repository.load_state()
                operation_state = str(state.get("operation_state") or "idle")
                if self._on_state is not None:
                    self._on_state(state)
            if operation_state == "running":
                self._repository.recover_interrupted_items(operation_id=operation_id)
            if state.get("cancel_requested") or operation_state == "cancel_requested":
                state = self._repository.finish_operation(operation_id)
                if self._on_state is not None:
                    self._on_state(state)
                return False
            if self._flush_recordings is not None:
                # The search below does not cover a custom folder, which is cleared once the move ends: previews
                # still waiting for their inventory row are recorded first (bounded).
                unrecorded = self._flush_recordings()
                if unrecorded:
                    self._logger.warning(
                        "Generated preview relocation started with %s previews not yet recorded.", unrecorded,
                    )
            if (
                self._discover_inventory is not None
                and self._discovered_operation_id != operation_id
            ):
                discovered_count = self._discover_inventory()
                self._discovered_operation_id = operation_id
            else:
                discovered_count = 0
            if self._discover_inventory is not None:
                staged_count = self._repository.stage_inventory(operation_id=operation_id)
                self._logger.info(
                    "Generated preview relocation staged inventory.",
                    extra={
                        "operation_id": operation_id,
                        "discovered_count": discovered_count,
                        "staged_count": staged_count,
                    },
                )
                state = self._repository.load_state()
                if (
                    state.get("cancel_requested")
                    or state.get("operation_state") == "cancel_requested"
                ):
                    state = self._repository.finish_operation(operation_id)
                    if self._on_state is not None:
                        self._on_state(state)
                    return False
            quiet_sweep_complete = False
            while not self._stop_requested.is_set():
                items = self._repository.claim_batch(
                    operation_id=operation_id,
                    limit=self._batch_size,
                )
                self._logger.info(
                    "Generated preview relocation claimed a batch.",
                    extra={"operation_id": operation_id, "claimed_count": len(items)},
                )
                if not items:
                    if not quiet_sweep_complete:
                        if self._sync_grace_seconds and self._stop_requested.wait(
                            self._sync_grace_seconds
                        ):
                            return False
                        quiet_sweep_complete = True
                        continue
                    previous_state = state
                    state = self._repository.load_state()
                    if state.get("requested_mode") == "custom" and state.get("requested_root"):
                        self._clean_album_folders(operation_id, str(state["requested_root"]))
                    state = self._repository.finish_operation(operation_id)
                    if self._on_state is not None:
                        self._on_state(state)
                    _remove_superseded_custom_previews(previous_state, state)
                    return False
                quiet_sweep_complete = False
                for item in items:
                    result = _relocate_item(item, operation_id=operation_id)
                    source_to_delete = result.pop("source_to_delete", None)
                    target = Path(str(item["target_path"]))
                    # The source is deleted only while it still holds exactly the bytes that were published.
                    if source_to_delete is not None and _matches(
                        source_to_delete,
                        int(result["byte_count"]),
                        str(result["sha256"]),
                    ):
                        try:
                            _delete_moved_preview(source_to_delete, target)
                        except OSError as exc:
                            result["status"] = "failed"
                            result["error"] = str(exc)
                            self._logger.exception(
                                "Generated preview source cleanup failed for %s.",
                                source_to_delete,
                            )
                    if result["status"] == "completed" and source_to_delete is not None:
                        for parent in source_to_delete.parents:
                            if parent.name == ".album-haven":
                                try:
                                    remove_empty_album_preview_directories(
                                        parent, emptied_directory=source_to_delete.parent,
                                    )
                                    if not parent.exists():
                                        self._record_move_removed_folder(operation_id, parent)
                                except OSError as exc:
                                    self._logger.warning(
                                        "Generated preview moved, but empty directory cleanup failed: %s",
                                        exc,
                                    )
                                break
                    self._repository.complete_item(operation_id=operation_id, **result)
                    if self._stop_requested.is_set():
                        return False
                state = self._repository.load_state()
                if state.get("cancel_requested"):
                    state = self._repository.finish_operation(operation_id)
                    if self._on_state is not None:
                        self._on_state(state)
                    return False
        return False


    def _run_pending_cleanup(self, state, operation_id: str, operation_state: str) -> None:
        if not self._cleanup_checked_at_start:
            self._cleanup_checked_at_start = True
            if (operation_id and state.get("mode") == "custom" and state.get("active_root")
                    and operation_state in {"completed", "completed_with_failures"}):
                self._cleanup_pending = (operation_id, str(state["active_root"]))
        if self._cleanup_pending is None or time.monotonic() < self._next_cleanup_at:
            return
        if operation_state in {"queued", "running", "cancel_requested"}:
            return
        pending_operation, root = self._cleanup_pending
        self._clean_album_folders(pending_operation, root)

    def _clean_album_folders(self, operation_id: str, root: str) -> None:
        directories = [
            directory for directory in (
                album_cache_directory(path)
                for path in self._repository.covered_source_paths(operation_id=operation_id)
            ) if directory is not None
        ]
        removed_operation, removed_folders = self._move_removed_folders
        uncleaned_operation, uncleaned_folders = self._uncleaned_folders
        summary = clean_album_preview_folders(
            directories, Path(root), operation_id=operation_id, stop_requested=self._stop_requested.is_set,
            removed_by_move=(
                removed_folders & uncleaned_folders
                if removed_operation == operation_id and uncleaned_operation == operation_id else set()
            ),
            record_moved=self._record_leftover_preview,
        )
        self._uncleaned_folders = (operation_id, {
            os.path.normcase(folder) for folder in (*summary["kept"], *summary["left"])
        })
        self.cleanup_summary = {
            "cleaned_count": summary["cleaned"],
            "kept_count": len(summary["kept"]),
            "left_count": len(summary["left"]),
        }
        self._logger.info(
            "Generated preview relocation cleaned album folders: %s cleaned, %s kept (%s), %s left for later (%s).",
            summary["cleaned"], len(summary["kept"]), "; ".join(summary["kept"][:5]),
            len(summary["left"]), "; ".join(summary["left"][:5]),
        )
        # Folders on a drive that was unreachable are cleaned on a later pass.
        self._cleanup_pending = (operation_id, root) if summary["left"] else None
        self._next_cleanup_at = time.monotonic() + _CLEANUP_RETRY_SECONDS


    def _record_leftover_preview(self, source: Path, target: Path, relative: Path) -> None:
        """A leftover preview the cleanup moved is inventoried where it now is, so a later move (back to album
        folders) moves it too instead of leaving it in a folder that is then cleared."""
        fingerprint = _fingerprint(target)
        if fingerprint is None:
            return
        try:
            self._repository.record_inventory(
                current_path=str(target),
                album_preview_path=str(source),
                managed_relative_path=relative.as_posix(),
                byte_count=fingerprint[0],
                sha256=fingerprint[1],
            )
        except Exception:
            self._logger.exception("A moved leftover preview could not be inventoried: %s", target)

    def _record_move_removed_folder(self, operation_id: str, folder: Path) -> None:
        recorded_operation, folders = self._move_removed_folders
        if recorded_operation != operation_id:
            folders = set()
            self._move_removed_folders = (operation_id, folders)
        folders.add(os.path.normcase(str(folder)))


_CLEANUP_RETRY_SECONDS = 300.0


def _remove_superseded_custom_previews(
    previous_state: Mapping[str, object],
    state: Mapping[str, object],
) -> None:
    """A finished move leaves this regenerable cache unreachable, including any late copy."""
    previous_root = previous_state.get("active_root")
    if (
        previous_state.get("mode") == "custom"
        and previous_root
        and state.get("operation_state") == "completed"
    ):
        _delete_moved_preview(
            _preview_folder(previous_root),
            _preview_folder(state["active_root"]) if state.get("active_root") else None,
            whole_folder=True,
        )


def _preview_folder(root: object) -> Path:
    return Path(str(root)) / "v1" / "cover_variants"


def _delete_moved_preview(moved: Path, destination: Path | None, *, whole_folder: bool = False) -> None:
    """Every deletion of a preview, or of the whole folder a move emptied, goes through here: never the one that is
    also the destination or holds it, however either path is written."""
    if destination is not None:
        kept = [destination]
        if whole_folder:
            resolved = Path(os.path.realpath(destination))
            kept += [resolved, *resolved.parents]
        if any(_is_same_file(moved, path) for path in kept):
            return
    if whole_folder:
        shutil.rmtree(moved, ignore_errors=True)
    else:
        moved.unlink(missing_ok=True)


def _is_same_file(first: Path, second: Path) -> bool:
    if os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second)):
        return True
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return False


# Owner (2026-12-05): a failed move says why in plain words. A failure keeps its raw error (it names paths);
# this reads it, so older failures are told too. The first matching marker wins.
_FAILURE_REASONS = (
    (("checksum verification",), "the copy did not match the original"),
    (("already exists at the preview destination",), "a different file is already in the new folder"),
    (("winerror 32", "being used by another process"), "another program had it open"),
    (("winerror 5]", "access is denied", "permission denied"), "Album Haven was not allowed to change it"),
    (("winerror 112", "no space left", "not enough space"), "the drive is full"),
    (("winerror 3]", "path specified", "winerror 21", "winerror 53"), "its folder was not found"),
    (("winerror 2]", "no such file", "file specified"), "the file was not found"),
)


def preview_move_failure_reason(error: object) -> str:
    text = str(error or "").casefold()
    for markers, reason in _FAILURE_REASONS:
        if any(marker in text for marker in markers):
            return reason
    return "an unexpected error"


def _relocate_item(item: Mapping[str, object], *, operation_id: str) -> dict[str, object]:
    source = Path(str(item["source_path"]))
    target = Path(str(item["target_path"]))
    expected_bytes = int(item["expected_bytes"])
    expected_sha256 = str(item["expected_sha256"]).casefold()
    result = {
        "item_id": int(item["id"]),
        "byte_count": expected_bytes,
        "sha256": expected_sha256,
        "error": None,
        "source_to_delete": None,
    }
    try:
        if _matches(target, expected_bytes, expected_sha256):
            result["status"] = "completed"
            result["source_to_delete"] = source
            return result
        # Owner (11-09, UI-8): previews are regenerable, so an inventory checksum that went stale (the preview was
        # regenerated after it was recorded) must not fail the owner's move. A valid preview moves with its current
        # checksum, which the move records; a missing or unreadable one is left to be regenerated.
        if _matches(source, expected_bytes, expected_sha256):
            current = (expected_bytes, expected_sha256)
        else:
            current = _fingerprint(source) if _is_valid_image(source) else None
        published = _fingerprint(target)
        if published is not None and published != current:
            # A copy this move published before a restart (its source already gone) is accepted as is.
            if current is None and _is_valid_image(target):
                result.update(status="completed", byte_count=published[0], sha256=published[1])
                return result
            raise ValueError("A different file already exists at the preview destination.")
        if current is None:
            result.update(status="skipped", byte_count=0)
            return result
        expected_bytes, expected_sha256 = current
        result.update(byte_count=expected_bytes, sha256=expected_sha256)
        target.parent.mkdir(parents=True, exist_ok=True)
        if _same_volume(source, target):
            try:
                source.replace(target)
                result["source_to_delete"] = source
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                _copy_publish(source, target, operation_id, expected_bytes, expected_sha256)
                result["source_to_delete"] = source
        else:
            _copy_publish(source, target, operation_id, expected_bytes, expected_sha256)
            result["source_to_delete"] = source
        if not _matches(target, expected_bytes, expected_sha256):
            raise OSError("Published preview failed checksum verification.")
        result["status"] = "completed"
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = str(exc)
        result["source_to_delete"] = None
    return result


def _copy_publish(
    source: Path,
    target: Path,
    operation_id: str,
    expected_bytes: int,
    expected_sha256: str,
) -> None:
    temporary = target.with_name(f".{target.name}.relocating-{operation_id}")
    try:
        with source.open("rb") as source_file, temporary.open("wb") as target_file:
            shutil.copyfileobj(source_file, target_file, length=1024 * 1024)
            target_file.flush()
            os.fsync(target_file.fileno())
        if not _matches(temporary, expected_bytes, expected_sha256):
            raise OSError("Copied preview failed checksum verification.")
        temporary.replace(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _matches(path: Path, expected_bytes: int, expected_sha256: str) -> bool:
    # One stat answers both "a regular file?" and "the expected size?".
    try:
        status = path.stat()
    except OSError:
        return False
    if not stat.S_ISREG(status.st_mode) or status.st_size != expected_bytes:
        return False
    return _digest(path) == (expected_bytes, expected_sha256)


def _fingerprint(path: Path) -> tuple[int, str] | None:
    """The file's size and SHA-256, or None when it is missing or unreadable."""
    return _digest(path) if path.is_file() else None


def _digest(path: Path) -> tuple[int, str] | None:
    """The size and SHA-256 of a path already known to be a regular file, or None when unreadable."""
    try:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
        return size, digest.hexdigest()
    except OSError:
        return None


def _is_valid_image(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            image.verify()
        return True
    except (OSError, UnidentifiedImageError, ValueError, SyntaxError):
        return False


def _same_volume(source: Path, target: Path) -> bool:
    if source.drive or target.drive:
        return source.drive.casefold() == target.drive.casefold()
    existing_parent = target.parent
    while not existing_parent.exists() and existing_parent != existing_parent.parent:
        existing_parent = existing_parent.parent
    return source.stat().st_dev == existing_parent.stat().st_dev


def album_cache_directory(source_path: object) -> Path | None:
    """The album folder's ``.album-haven`` directory that holds a preview, if it is one."""
    path = Path(str(source_path or ""))
    for parent in path.parents:
        if parent.name.casefold() == ".album-haven":
            return parent
    return None


def clean_album_preview_folders(
    cache_directories: Iterable[Path],
    target_root: Path,
    *,
    operation_id: str,
    stop_requested=None,
    removed_by_move: Iterable[str] = (),
    record_moved=None,
) -> dict[str, object]:
    """Owner (11-09): a move to a custom folder leaves no ``.album-haven`` folders behind in the album folders it
    covered. App previews still there (written after the move passed) move to the custom folder with the move's
    checksum handling; a broken one is dropped (it is regenerated); empty folders are removed. A folder holding
    anything else is kept and reported, and an unreachable drive is left for a later pass. User files are never
    deleted."""
    summary: dict[str, object] = {"cleaned": 0, "kept": [], "left": []}
    seen: set[str] = set()
    # Folders an earlier pass could not clean that the move has since emptied and removed (normcased).
    removed = set(removed_by_move)
    for directory in cache_directories:
        if stop_requested is not None and stop_requested():
            break
        key = os.path.normcase(str(directory))
        if key in seen:
            continue
        seen.add(key)
        try:
            if not _drive_reachable(directory):
                summary["left"].append(str(directory))
                continue
            if not directory.is_dir():
                if key in removed and not directory.exists():
                    summary["cleaned"] += 1
                continue
            if _is_link(directory):
                continue
            keep = False
            for file_path in _iter_regular_files(directory):
                relative = managed_preview_relative_path(file_path)
                if relative is None:
                    keep = True
                else:
                    outcome = _move_leftover_preview(file_path, target_root / relative, operation_id)
                    if outcome == "conflict":
                        keep = True
                    elif outcome == "moved" and record_moved is not None:
                        record_moved(file_path, target_root / relative, relative)
            remove_empty_album_preview_directories(directory)
            if directory.exists():
                summary["kept"].append(str(directory))
            elif not keep:
                summary["cleaned"] += 1
        except OSError:
            summary["left"].append(str(directory))
    return summary


def _drive_reachable(directory: Path) -> bool:
    return Path(directory.anchor or str(directory)).exists()


def _is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _iter_regular_files(directory: Path):
    # Never follow a link or junction out of the cache folder.
    for child in list(directory.iterdir()):
        if _is_link(child):
            continue
        if child.is_dir():
            yield from _iter_regular_files(child)
        elif child.is_file():
            yield child


def _move_leftover_preview(source: Path, target: Path, operation_id: str) -> str:
    current = _fingerprint(source)
    if current is None:
        return "gone"
    if not _is_valid_image(source):
        _delete_moved_preview(source, target)
        return "dropped"
    published = _fingerprint(target)
    if published is not None:
        if published != current:
            return "conflict"
        _delete_moved_preview(source, target)
        return "moved"
    target.parent.mkdir(parents=True, exist_ok=True)
    if _same_volume(source, target):
        source.replace(target)
    else:
        _copy_publish(source, target, operation_id, *current)
        if _matches(source, *current):
            _delete_moved_preview(source, target)
    return "moved"
