"""Confirmed whole-folder removal for one exact duplicate album copy."""

from functools import partial
import hmac
import logging
from pathlib import Path
import shutil
from time import perf_counter
from uuid import uuid4

from music_app.services.duplicate_copy_preview import (
    DuplicateCopyPreviewConflict,
    DuplicateCopyPreviewService,
)
from music_app.services.duplicate_copy_retirement import (
    ConfirmedDuplicateCopyRemoval,
    DuplicateCopyRetirementConflict,
    PhysicalFileGeneration,
)
from music_app.services.library_watch_health import WATCH_HEALTH_MESSAGE, LibraryRootUnhealthyError
from music_app.services.rating_choice import AlbumRatingChoice
from music_app.services.save_tasks import (
    acquire_structural_tag_edit_reservation,
    structural_tag_edit_resource_keys,
)
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter


class DuplicateCopyRemovalConflict(ValueError):
    """The confirmed copy changed before removal."""


class DuplicateCopyRemovalRecoveryError(RuntimeError):
    """The staged folder could not be restored after publication failed."""


class DuplicateCopyRemovalCleanupPending(RuntimeError):
    """Inventory retirement committed but staged-folder cleanup failed."""


def _conflict():
    raise DuplicateCopyRemovalConflict(
        "The selected copy inventory changed. Refresh the copies before continuing."
    )


# The copy's root may have missed watcher events, so its folder is not deleted (sandbox1, 2026-12-09:
# the refusal reached the owner as a server error).
_UNHEALTHY_ROOT_MESSAGE = f"{WATCH_HEALTH_MESSAGE} The copy was not deleted; a Full Rescan clears this."


def _generation(row):
    return PhysicalFileGeneration(
        file_id=row["id"],
        track_id=row["track_id"],
        root_id=row["library_root_id"],
        modified_at=row["modified_at"],
        file_size_bytes=row["file_size_bytes"],
        last_seen_at=row["last_seen_at"],
    )


class DuplicateCopyRemovalService:
    def __init__(
        self,
        config,
        *,
        connect=None,
        publisher=None,
        reservation_acquirer=None,
        remove_tree=None,
        load_duplicate_sources=None,
        ratings=None,
    ):
        self._preview = DuplicateCopyPreviewService(
            config, connect=connect, load_duplicate_sources=load_duplicate_sources,
        )
        self._publisher = publisher or PostgresScanCacheAdapter(config)
        self._reservation_acquirer = (
            reservation_acquirer or partial(acquire_structural_tag_edit_reservation, caller="duplicate_removal")
        )
        self._remove_tree = remove_tree or shutil.rmtree
        self._ratings = ratings if ratings is not None else AlbumRatingChoice(config, connect=connect)

    @staticmethod
    def _matches_confirmation(prepared, confirmation_ref):
        expected = prepared.payload["confirmation_ref"]
        return (
            isinstance(confirmation_ref, str)
            and len(confirmation_ref) <= 128
            and hmac.compare_digest(confirmation_ref, expected)
        )

    def _prepare(self, **values):
        try:
            return self._preview.prepare(**values)
        except DuplicateCopyPreviewConflict as error:
            # A folder that no longer matches on disk is named; any other change keeps the generic message.
            raise DuplicateCopyRemovalConflict(str(error)) from error

    @staticmethod
    def _restore(source, staged, publication_error):
        if source.exists() or not staged.exists():
            raise DuplicateCopyRemovalRecoveryError(
                "Duplicate-copy publication failed and the album folder could not be restored."
            ) from publication_error
        try:
            staged.replace(source)
        except OSError as restore_error:
            raise DuplicateCopyRemovalRecoveryError(
                "Duplicate-copy publication failed and the album folder could not be restored."
            ) from restore_error

    @staticmethod
    def _extra_destinations(prepared):
        """Where each extra music file goes in the remaining copy's folder; a name already taken there, or a
        remaining folder that is gone, refuses the delete before anything moves."""
        target = prepared.extra_target
        if not prepared.extra_paths or target is None:
            return []
        if not target.is_dir():
            _conflict()
        moves = []
        for path in prepared.extra_paths:
            destination = target / Path(path).name
            if destination.exists():
                raise DuplicateCopyRemovalConflict(
                    f'"{destination.name}" is already in the folder "{target.name}". Nothing was deleted.'
                )
            moves.append((Path(path).relative_to(prepared.album_root), destination))
        return moves

    def remove(self, *, library_id, album_key, copy_ref, confirmation_ref, copy_extra_files=False,
               account_id=None, rating_choice=None):
        preview_values = dict(
            library_id=library_id,
            album_key=album_key,
            copy_ref=copy_ref,
        )
        # Per-step timings for the owner's "why is it so slow" (2026-11-16); logged with the result.
        phase_ms = self.last_phase_ms = {}
        started = mark = perf_counter()

        def lap(name):
            nonlocal mark
            now = perf_counter()
            phase_ms[name] = round((now - mark) * 1000, 1)
            mark = now

        # The confirmed copy's rows name the files to reserve; the disk is checked once, under the reservation.
        prepared = self._prepare(**preview_values, on_disk=False)
        if not self._matches_confirmation(prepared, confirmation_ref):
            _conflict()
        lap("prepare")
        all_paths = {
            str(row["private_path"])
            for row in (*prepared.selected_rows, *prepared.survivor_rows)
        }
        reservation = self._reservation_acquirer(
            structural_tag_edit_resource_keys(album_key, all_paths)
        )
        if reservation is None:
            _conflict()
        lap("reserve")
        staged = None
        try:
            prepared = self._prepare(**preview_values)
            if not self._matches_confirmation(prepared, confirmation_ref):
                _conflict()
            lap("prepare_again")
            extra_moves = self._extra_destinations(prepared) if copy_extra_files is True else []
            source = prepared.album_root
            staged = source.with_name(f".albumhaven-delete-{uuid4().hex}")
            if staged.exists() or not source.is_dir():
                _conflict()
            # The rating to keep, before the folder goes (RatingChoiceRequired refuses with nothing changed);
            # its Log History entry commits with it. The remaining files' rating tags stay as they are; a tag
            # write would go beside the extra-file copies below.
            applied = None if account_id is None else self._ratings.apply_to_copies(
                library_id=library_id, account_id=account_id, album_key=album_key,
                title=str(next(iter(prepared.rated_copies), {}).get("album") or ""),
                copies=prepared.rated_copies, choice=rating_choice, source="delete",
                deleted_ref=prepared.deleted_copy_ref)

            def put_back():
                # The folder is back where it was: nothing changed, so the choice goes too.
                if applied is not None:
                    try:
                        self._ratings.put_back(library_id=library_id, account_id=account_id, applied=applied)
                    except Exception:
                        logging.getLogger(__name__).exception("Delete changed nothing; its rating choice stayed")

            def restore(error):
                self._restore(source, staged, error)
                put_back()

            try:
                source.replace(staged)
            except OSError:
                put_back()
                _conflict()
            lap("stage_folder")
            confirmation = ConfirmedDuplicateCopyRemoval(
                library_id=library_id,
                selected_files=tuple(_generation(row) for row in prepared.selected_rows),
                survivor_files=tuple(_generation(row) for row in prepared.survivor_rows),
                physical_deletion_confirmed=True,
            )
            publication = dict(
                    root_id=prepared.configured_root_id,
                    active_file_entries={},
                    confirmed_duplicate_removal=confirmation,
                )
            try:
                result = self._publisher.persist_targeted_inventory_mutation(
                    **publication, caller="duplicate_removal",
                )
            except DuplicateCopyRetirementConflict as publication_error:
                restore(publication_error)
                _conflict()
            except LibraryRootUnhealthyError as publication_error:
                # A refusal, not an unknown outcome: replaying it only refuses again.
                restore(publication_error)
                raise DuplicateCopyRemovalConflict(_UNHEALTHY_ROOT_MESSAGE) from publication_error
            except Exception as publication_error:
                try:
                    result = self._publisher.persist_targeted_inventory_mutation(
                        **publication, caller="duplicate_removal",
                    )
                except DuplicateCopyRetirementConflict as retry_error:
                    restore(retry_error)
                    _conflict()
                except BaseException as retry_error:
                    restore(retry_error)
                    raise retry_error from publication_error
            except BaseException as publication_error:
                restore(publication_error)
                raise
            lap("retire_rows")
            try:
                for relative, destination in extra_moves:
                    shutil.copy2(staged / relative, destination)
            except OSError as copy_error:
                # The staged folder keeps every file: nothing is lost while the copy is retried by hand.
                raise DuplicateCopyRemovalCleanupPending(
                    "The duplicate copy was retired, but its extra music files could not be copied; "
                    "its folder was kept."
                ) from copy_error
            lap("copy_extra_files")
            try:
                self._remove_tree(staged)
            except OSError as cleanup_error:
                raise DuplicateCopyRemovalCleanupPending(
                    "The duplicate copy was retired, but final folder cleanup is still pending."
                ) from cleanup_error
            lap("delete_folder")
            phase_ms["total"] = round((perf_counter() - started) * 1000, 1)
            return result
        finally:
            reservation.release()
