from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import unicodedata
import logging
import os
from pathlib import Path
from time import perf_counter, sleep
import threading
from typing import Any, Literal, Protocol

from config import PERSISTENCE_BACKEND_POSTGRES
from music_app.services import deferred_missing_marks, foreground_requests
from music_app.services.album_local_cover_integrity import (
    inferred_local_cover_belongs_to_track,
    split_folder_covers,
)
from music_app.services.album_local_membership import (
    KEPT_LOOSE_LABEL,
    keeps_loose_album,
    missing_album_identity_tags,
    physical_album_folder,
    physical_album_folder_sql,
    physical_album_root,
)
from music_app.services.album_ratings_postgres import PostgresAlbumRatingsService
from music_app.services.file_lock_keys import local_path_key
from music_app.services.publication_cancellation import NO_CANCELLATION
from music_app.services.library_reachability import MISSING_DELETED, missing_reasons
from music_app.services.missing_album_auto_removal import remove_untouched_deleted, untouched_deleted
from music_app.services.moved_track_files import (
    PictureRead, PicturesSoFar, adopt_moved_files, files_now_elsewhere, move_chosen_covers, pictures_of,
    pictures_of_moves, reads_moved_pictures, reported_sources,
)
from music_app.services.musicbrainz_album_filing import FILED, not_filed_sql
from music_app.services.album_ratings_postgres import tag_disc_rating_candidates
from music_app.services.untagged_folder_albums import (
    BY_MATCH,
    BY_NAMES,
    held_after_edit,
    held_album,
    in_its_folders_album,
    in_their_folders_albums,
    with_folder_albums,
)
from music_app.services.artist_credits import deduplicate_repeated_album_artist_members, track_artist_credit_members
from music_app.services.chosen_cover_files import (
    ChosenCoverDisk, CoverProof, absent_cover_path, choice_state, file_stamp, followed_cover_stamp, is_plainly_missing,
    own_cover_places,
)
from music_app.services.cover_mutation import (
    CoverMutationEffect, CoverMutationFinalizationError, CoverMutationCommitUncertainError,
    cover_source_keys, assert_ordered_sources_untouched, PreparedCoverTarget,
)
from music_app.services.ordered_cover_sources import load_source_owners
from music_app.services.cue_program import CueProgram, index_one_frame
from music_app.services.artist_family_postgres import (
    replace_artist_family_projection_in_transaction,
)
from music_app.services.bulk_save_statistics import FIRST_REFRESH_ROWS, BulkSaveStatistics
from music_app.services.cache import (
    _AUTHORITATIVE_COVER_FIELDS,
    deserialize_file_entry,
    deserialize_relation_views,
    serialize_file_entry,
    serialize_relation_views,
)
from music_app.services.album_separation_postgres import (
    edit_tags_move_keeps_nothing,
    record_edit_tags_keep_together,
)
from music_app.services.empty_local_album_retirement import (
    HOLDS_ALBUM_IDENTITY_SQL, SONG_ORIGIN_CTES, read_emptied_albums, remember_song_origins, retire_emptied_albums,
    retire_vacated_local_albums, song_origin_parameters)
from music_app.services.emptied_album_choices import follow_renamed_album
from music_app.services.library import (
    _is_various_artist,
    _album_bucket_metadata,
    _track_album_container,
    album_separate_release_key,
    build_albums_from_file_cache,
    safe_int,
    split_album_artist_members,
    split_release_artists,
)
from music_app.services.duplicate_copy_retirement import (
    ConfirmedDuplicateCopyRemoval, prepare_confirmed_duplicate_retirement,
    retire_confirmed_duplicate_rows,
)
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.library_roots import build_root_provenance_payload, summarize_root_provenance_payloads
from music_app.services.metadata import normalize_exception_value
from music_app.services.music_identity_matching import same_artist_credit_spelling
from music_app.services.non_album_view_payloads import _album_container, infer_blank_album_membership
from music_app.services.ordered_cover_references import (
    OrderedCoverSelectionConflict,
    project_selected_cover_metadata,
)
from music_app.services.persistence_selection import select_runtime_persistence_adapter
from music_app.services.runtime_shutdown import runtime_shutdown_requested
from music_app.services.edit_tag_timings import collect_persistence_stages, persistence_lap, persistence_stage
from music_app.services.reread_album_names import rename_reread_albums
from music_app.services.relation_projection_postgres import (
    RELATION_PROJECTION_BUILDER_VERSION,
    RELATION_PROJECTION_METADATA_KEY,
    TargetedRelationPatchUnsupported,
    build_ready_relation_projection_metadata,
    build_relation_views_from_postgres_rows,
    inventory_publication_advisory_lock_sql as _inventory_publication_advisory_lock_sql,
    load_relation_source_rows_sql,
    patch_artist_search_projection_in_transaction,
    patch_structural_relation_views,
    relation_projection_advisory_lock_sql,
    relation_projection_structure_complete,
    relation_source_fingerprint,
    replace_artist_search_projection_in_transaction,
)
from music_app.services.postgres_connections import MAINTENANCE_WORKLOAD
from music_app.services.postgres_connections import leased_connection as _leased_connection
from music_app.services.postgres_connections import session_connection
from music_app.services.tag_edit_catch_up import retry_waiting_catch_ups

try:  # pragma: no cover - exercised only when the optional runtime driver exists.
    import psycopg
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - keeps migration and diagnostic imports available.
    psycopg = None
    Jsonb = None


ScanCacheSnapshot = tuple[dict[str, dict[str, object]], float, dict[str, object], float, str | None]
_LOGGER = logging.getLogger(__name__)
_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_SOURCE = "runtime_scan_cache"
# A full rescan reads its file cache this many entries a page, one statement each.
_SNAPSHOT_PAGE_ROWS = 5_000
# A page's rows become objects this many at a time, a few ms, and between two such steps requests in flight go
# first, for this long at most: a request takes the interpreter many times for one answer, and against a page
# converted in one piece it waited each time. The read holds its transaction open, so all its waits together are
# never longer than the time it worked, and a little at its start: requests without a gap at most double it.
_SNAPSHOT_STEP_ROWS = 100
_SNAPSHOT_STEP_WAIT_SECONDS = 0.05
_SNAPSHOT_FIRST_WAITS_SECONDS = 0.25


class ScanCacheReadStopped(RuntimeError):
    """The read of the whole scan cache, or the grouping of what it read, was asked to stop; it returns nothing."""


@contextmanager
def stoppable_snapshot_read(stop_requested: Callable[[], bool]) -> Iterator[None]:
    """Inside the block, a whole read of the scan cache on this thread asks `stop_requested()` at each pause
    point (one call, no statement), and so does the grouping of its entries into albums; both raise
    `ScanCacheReadStopped` once it answers True. A scan uses it so that a stop or a Cancel does not wait for the
    rest of work whose result is thrown away."""
    def end_if_stopped() -> None:
        if stop_requested():
            raise ScanCacheReadStopped()

    with foreground_requests.checking_at_pauses(end_if_stopped):
        yield


_SYNCHRONIZED_FEATURED_ARTIST_SOURCES = [
    _SOURCE,
    "repair_featured_artist_backfill",
]
_PIPELINE_BATCH_SIZE = 1_000
_MISSING_STRUCTURAL_VALUE = object()
_ALBUM_COVER_AUTHORITY_FIELDS = (
    "cover_selection_origin", "cover_selection_provenance", "local_cover_width", "local_cover_height",
    "remote_cover_url", "remote_cover_thumbnail_url", "remote_cover_source",
    "remote_cover_source_label", "remote_cover_album_url",
    "remote_cover_width", "remote_cover_height",
)
_ORDERED_COVER_METADATA_FIELDS = (
    "selected_covers", "selected_covers_revision", "selected_covers_last_request",
)
_ALBUM_COVER_METADATA_FIELDS = (
    "cover_revision",
    "selected_local_cover_source_path",
    "cover_selection_repair_previous",
    *_ALBUM_COVER_AUTHORITY_FIELDS,
)
_ORDERED_COVER_IDENTITY_EDIT_FIELDS = frozenset(
    {"album", "artist", "album_artist", "year", "edition", "exception_type"}
)
@contextmanager
def _commit_timed(transaction: Any) -> Iterator[Any]:
    """The transaction's own block, with the COMMIT that leaving it makes (deferred triggers included) in the
    save's "commit" stage."""
    with ExitStack() as leaving:
        connection = leaving.enter_context(transaction)
        yield connection
        with persistence_stage("commit"):
            leaving.close()


class SaveTransactionHook:
    """A structural save's ``before_commit`` with work that must come first in the same transaction: right after
    the save takes its inventory lock, before any track moves or any album is retired."""

    def __init__(self, after_inventory_lock: Callable[[Any], object], before_commit: Callable[[Any], object]):
        self.after_inventory_lock = after_inventory_lock
        self._before_commit = before_commit

    def __call__(self, connection: Any) -> object:
        return self._before_commit(connection)


_TARGETED_INVENTORY_EDIT_FIELDS = frozenset(
    {"title", "genre", "track_number", "disc_number", "total_discs", "disc_subtitle", "album_type", "album_rating"}
)
_TARGETED_MEDIA_EDIT_FIELDS = _TARGETED_INVENTORY_EDIT_FIELDS | {
    "album", "artist", "album_artist", "year", "edition",
}
_TARGETED_TAG_EDIT_FIELDS = _TARGETED_MEDIA_EDIT_FIELDS | {"exception_type", "custom_collection_name"}
TARGETED_TAG_EDIT_FIELDS = _TARGETED_TAG_EDIT_FIELDS


# Edits always save (6.5, 11-23, rows B2 and B4): the longest a user's save waits for the inventory
# lock, which a scan's or startup build's publication holds while it writes.
EDIT_SAVE_LOCK_WAIT_SECONDS = 60.0


def edit_save_lock_wait_seconds(config: Mapping[str, object] | None) -> float:
    try:
        return max(0.1, float((config or {}).get("EDIT_TAGS_LOCK_WAIT_SECONDS") or EDIT_SAVE_LOCK_WAIT_SECONDS))
    except (TypeError, ValueError):
        return EDIT_SAVE_LOCK_WAIT_SECONDS


def set_local_lock_wait(connection: Any, seconds: float) -> None:
    """Bound this transaction's lock waits (SET LOCAL: it ends with the transaction)."""
    connection.execute(f"set local lock_timeout = '{max(1, int(seconds * 1000))}ms'")


class EditSaveLockBusy(RuntimeError):
    """A user's save waited its whole ceiling for the inventory lock. Its files are written and its
    intent is stored: the save is finishing, never lost or rolled back (6.5, 11-23, row B2)."""


# The bound on the next structural save's inventory-lock wait in this context; None waits as long as
# the publication holding the lock takes (the background completion of a finishing save).
_edit_save_lock_wait: ContextVar[float | None] = ContextVar("album_haven_edit_save_lock_wait", default=None)


@contextmanager
def edit_save_lock_wait(seconds: float | None):
    token = _edit_save_lock_wait.set(seconds)
    try:
        yield
    finally:
        _edit_save_lock_wait.reset(token)


_edit_save_actor: ContextVar[int | None] = ContextVar("album_haven_edit_save_actor", default=None)
# True while this thread persists an Edit Tags save, whether or not the save names an account.
_edit_tags_save: ContextVar[bool] = ContextVar("album_haven_edit_tags_save", default=False)


@contextmanager
def edit_save_actor(account_id: int | None):
    """The account whose Edit Tags save this thread persists: its keep-together decisions name it."""
    token = _edit_save_actor.set(account_id)
    save_token = _edit_tags_save.set(True)
    try:
        yield
    finally:
        _edit_tags_save.reset(save_token)
        _edit_save_actor.reset(token)


def _take_inventory_lock_for_a_save(connection: Any) -> None:
    seconds = _edit_save_lock_wait.get()
    if seconds is None:
        connection.execute(_inventory_publication_advisory_lock_sql(caller="tag_edit"))
        return
    set_local_lock_wait(connection, seconds)
    try:
        connection.execute(_inventory_publication_advisory_lock_sql(caller="tag_edit"))
    except Exception as error:
        if getattr(error, "sqlstate", None) == "55P03":  # lock_not_available
            raise EditSaveLockBusy("The library is publishing a scan; the save finishes when it ends.") from error
        raise
    # Only the inventory lock wait is bounded; the save's own row locks wait as before.
    connection.execute("set local lock_timeout to default")


class CoverSelectionWithoutAlbum(RuntimeError):
    """The tracks a cover was chosen for belong to no album (loose tracks); nothing was saved."""


@dataclass(frozen=True, slots=True)
class CueReconciliationResult:
    preserved_track_ids: tuple[int, ...]
    new_track_ids: tuple[int, ...]
    retired_track_ids: tuple[int, ...]
    active_revision_sha256: str | None


def _cue_identity_text(value: object) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def _cue_track_rows(program: CueProgram) -> list[dict[str, object]]:
    """Build stable logical identities without physical paths or positions."""
    rows: list[dict[str, object]] = []
    duplicate_counts: dict[tuple[object, ...], int] = {}
    seen_musicbrainz_ids: set[str] = set()
    for program_ordinal, track in enumerate(program.tracks):
        if track.mode != "AUDIO":
            continue
        if track.start_frame is None or track.end_frame is None:
            raise ValueError("CUE tracks must have a resolved timeline before persistence.")
        musicbrainz_id = next((
            item[2].strip().casefold()
            for item in track.provenance
            if len(item) >= 3 and item[:2] == ("REM", "MUSICBRAINZ_TRACKID") and item[2].strip()
        ), None)
        if musicbrainz_id:
            if musicbrainz_id in seen_musicbrainz_ids:
                raise ValueError("CUE tracks must not reuse one MusicBrainz track identity.")
            seen_musicbrainz_ids.add(musicbrainz_id)
            identity_values: list[object] = ["musicbrainz", musicbrainz_id]
        else:
            evidence = (
                _cue_identity_text(program.album_title),
                _cue_identity_text(track.performer or program.performer),
                _cue_identity_text(track.title),
                # From the sheet's INDEX 01, so track 1 keeps its identity when a short pregap folds into it.
                track.end_frame - index_one_frame(track),
            )
            duplicate_ordinal = duplicate_counts.get(evidence, 0)
            duplicate_counts[evidence] = duplicate_ordinal + 1
            identity_values = [*evidence, duplicate_ordinal]
        identity = json.dumps(identity_values, ensure_ascii=False, separators=(",", ":"))
        rows.append({
            "track_key": f"cue:{hashlib.sha256(identity.encode('utf-8')).hexdigest()}",
            "title": str(track.title or f"Track {track.number:02d}"),
            "artist": str(track.performer or program.performer or "Unknown Artist"),
            # The CUE's own performer for this track; None leaves the audio file's artist.
            "performer": track.performer or program.performer,
            "track_number": track.number,
            "duration_frames": track.end_frame - track.start_frame,
            "program_ordinal": program_ordinal,
            "source_ref": track.source_ref,
            "start_frame": track.start_frame,
            "end_frame": track.end_frame,
            "pregap_frames": track.pregap_frames or 0,
            "postgap_frames": track.postgap_frames or 0,
            "provenance": track.provenance,
            "internal_indexes": [
                {"number": index.number, "frame": index.frame}
                for index in track.indexes
                if index.number >= 2
            ],
        })
    return rows


def _cue_media_path_for_ref(source_ref: object, media_paths: tuple[Path, ...]) -> str:
    normalized_ref = str(source_ref or "").replace("\\", "/").casefold().lstrip("/")
    matches = [
        path for path in media_paths
        if str(path).replace("\\", "/").casefold().endswith(f"/{normalized_ref}")
        or str(path).replace("\\", "/").casefold() == normalized_ref
    ]
    if len(matches) != 1:
        raise ValueError("CUE track source must resolve to exactly one contained media file.")
    return str(matches[0])


def _prepare_cue_program_revision(root_id: str, candidate: object) -> tuple:
    """Validate a CUE candidate before any connection is opened."""
    normalized_root_id = str(root_id or "").strip()
    if not normalized_root_id:
        raise ValueError("CUE persistence requires a root id.")
    program = getattr(candidate, "program", None)
    if not isinstance(program, CueProgram):
        raise ValueError("CUE persistence requires a parsed program.")
    source_kind = str(getattr(candidate, "source_kind", "") or "").strip()
    source_identity = str(getattr(candidate, "source_identity", "") or "").strip()
    source_bytes = getattr(candidate, "source_bytes", None)
    revision = str(getattr(candidate, "revision_sha256", "") or "").strip().casefold()
    media_paths = tuple(Path(path) for path in (getattr(candidate, "media_paths", ()) or ()))
    if source_kind not in {"external", "embedded"} or not source_identity:
        raise ValueError("CUE persistence requires a valid private source identity.")
    if not isinstance(source_bytes, bytes) or len(revision) != 64:
        raise ValueError("CUE persistence requires bounded source bytes and a SHA-256 revision.")
    if revision != program.revision_sha256.casefold():
        raise ValueError("CUE persistence parsed revision does not match the source candidate.")

    track_rows = [] if program.problems else _cue_track_rows(program)
    for row in track_rows:
        row["media_path"] = _cue_media_path_for_ref(row["source_ref"], media_paths)
    track_keys = [str(row["track_key"]) for row in track_rows]
    return (normalized_root_id, program, source_kind, source_identity, source_bytes, revision,
            media_paths, track_rows, track_keys)


def _log_skipped_cue_source(source_identity: str, reason: object) -> None:
    """One CUE that cannot be persisted is named in the log (its path relative to its root) and skipped."""
    _LOGGER.warning("CUE source skipped: %s (%s)", source_identity or "unnamed CUE source", reason)


# A CUE track belongs to the album of the image it plays, so a sheet whose image has no album cannot persist.
CUE_AUDIO_WITHOUT_ALBUM = "The audio file this CUE sheet plays has no album in the library."


class ScanCachePublicationSuperseded(RuntimeError):
    """Raised when a newer inventory mutation makes a prepared scan stale."""


class ScanCacheInventorySuperseded(ScanCachePublicationSuperseded):
    """A watcher or tag edit published files while the full scan was prepared."""


class StructuralTagEditTracksNotCurrent(RuntimeError):
    """Changed paths the library holds no current file row for: the edit is refused before anything is written."""

    def __init__(self, paths: Iterable[str]):
        super().__init__("Structural tag persistence must resolve every changed path.")
        self.paths = sorted(paths)


def _raise_unresolved_changed_paths(connection: Any, changed_paths: list[str]) -> None:
    """Refuse a validated edit whose paths did not all resolve, naming the paths without a current file row
    (one keyed read, on the refusal only)."""
    current = {str(_row_mapping(row).get("private_path") or "") for row in connection.execute(
        """select private_path from library.local_track_files
           where private_path = any(%s::text[]) and scan_cache_stale is false""", (changed_paths,)).fetchall()}
    not_current = set(changed_paths) - current
    if not_current:
        raise StructuralTagEditTracksNotCurrent(not_current)
    raise RuntimeError("Structural tag persistence must resolve every changed path.")


class StructuralTagEditDestinationConflict(RuntimeError):
    """Raised when a structural tag edit would collide with another album."""


class ScanCacheAdapter(Protocol):
    backend: str

    def load_snapshot(self, root_identity: object) -> ScanCacheSnapshot:
        ...

    def save_snapshot(
        self,
        file_cache: dict[str, dict[str, object]],
        root_identity: object,
        last_scan: float,
        *,
        relation_views: dict[str, object] | None = None,
        relations_last_built: float | None = None,
        separate_release_keys: set[str] | None = None,
        publication_commit_guard: Callable[[Callable[[], object]], object] | None = None,
        before_commit: Callable[[Any], object] | None = None,
        expected_cover_mutation_revision: int | None = None,
        expected_inventory_mutation_revision: int | None = None,
        rebuild_relation_projection: bool = False,
        observed_library_root_ids: set[str] | None = None,
        unreachable_scope: dict[str, object] | None = None,
        publish_paths: set[str] | None = None,
        cover_inventory_checked_at: dict[str, float] | None = None,
        completes_root_change: bool = False,
        after_missing_marks: Callable[[int, deferred_missing_marks.MissingMarks], object] | None = None,
        cancellation: Any = NO_CANCELLATION,
    ) -> dict[str, object] | None:
        ...

    def load_cover_mutation_revision(self) -> int:
        ...

    def load_inventory_mutation_revision(self) -> int:
        ...

    def persist_cue_program_revision(
        self, *, root_id: str, candidate: object,
    ) -> CueReconciliationResult:
        ...

    def load_file_entries(
        self, paths: set[str], *, include_siblings: bool = False,
    ) -> dict[str, dict[str, object]]:
        ...

    def load_folder_entries(
        self, paths: set[str], *, gone_paths: Iterable[str] = (), gone_folders: Iterable[str] = (),
    ) -> tuple[dict[str, dict[str, object]], bool]:
        ...

    def persist_targeted_inventory_mutation(
        self,
        *,
        root_id: str,
        active_file_entries: dict[str, dict[str, object]],
        deleted_paths: tuple[str, ...] = (),
        deleted_subtrees: tuple[str, ...] = (),
        moves: tuple[dict[str, object], ...] = (),
        publication_guard: Callable | None = None,
        confirmed_duplicate_removal: ConfirmedDuplicateCopyRemoval | None = None,
        expected_cover_mutation_revision: int | None = None,
        expected_inventory_mutation_revision: int | None = None,
        before_commit: Callable[[Any], object] | None = None,
        rebase_under_lock: Callable[[dict[str, dict[str, object]]], dict[str, dict[str, object]]] | None = None,
        still_deleted: Callable[[str], bool] | None = None,
        touches_user_covers: bool = True,
        caller: str = "unnamed",
    ) -> dict[str, object]:
        ...

    def assert_legacy_cover_mutation_allowed(
        self, *, track_paths: set[str], deleting_source_path: Path | None = None,
    ) -> dict[str, object]:
        ...

    def prepare_single_cover_save(self, *, track_paths: set[str]) -> None:
        ...

    def demote_single_ordered_cover_selection(self, *, track_paths: set[str]) -> bool:
        ...

    def run_cover_mutation(
        self, *, track_paths, album_root, source_paths, mutate,
        affected_paths=(), selection_options=None, allow_ordered_selection=False,
        expected_inventory_mutation_revision=None, expected_album_id=None, commit_guard=None,
        reserve_variant_bytes=None,
    ) -> dict[str, object]:
        ...

    def persist_moved_album_inventory(
        self,
        *,
        root_id: str,
        active_file_entries: dict[str, dict[str, object]],
        moves: tuple[dict[str, object], ...],
    ) -> dict[str, object]:
        ...

    def persist_cover_selection(
        self,
        *,
        track_paths: set[str],
        selected_cover_path: Path | None,
        selected_local_cover_source_path: Path | None = None,
        cover_revision: str | None = None,
        remote_cover_url: str | None = None,
        remote_cover_thumbnail_url: str | None = None,
        remote_cover_source: str | None = None,
        remote_cover_source_label: str | None = None,
        remote_cover_album_url: str | None = None,
        remote_cover_width: int | None = None,
        remote_cover_height: int | None = None,
        cover_selection_origin: str | None = None,
        explicit_selection: bool = False,
        reject_if_explicit_selection: bool = False,
        local_cover_width: int | None = None,
        local_cover_height: int | None = None,
        reject_if_user_controlled: bool = False,
        reject_if_mixed_album_folder: bool = False,
        replaced_cover_paths: tuple[str, ...] = (),
        replacement_is_same_art: bool = False,
        clear_selection: bool = False,
        expected_cover_selection_origin: str | None = None,
        expected_cover_revision: str | None = None,
        expected_cover_state: tuple[str | None, str | None] | None = None,
        expected_inventory_mutation_revision: int | None = None,
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
        automatic_file_write: bool = False,
        accepted_order: int | Literal["now"] | None = None,
        cover_file_written: bool = False,
    ) -> dict[str, object]:
        ...

    def persist_cover_selection_in_shared_transaction(self, **options) -> dict[str, object]:
        ...

    def persist_structural_tag_edit(
        self,
        *,
        changed_paths: set[str],
        previous_file_entries: dict[str, dict[str, object]],
        updated_file_entries: dict[str, dict[str, object]],
        changed_field_names: set[str],
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
        before_commit: Callable[[Any], object] | None = None,
        rebuild_relation_projection: bool = False,
        blank_album_evidence: Callable[[set[str]], Mapping[str, dict[str, object]]] | None = None,
    ) -> dict[str, object]:
        ...

    def validate_structural_tag_edit(
        self,
        *,
        changed_paths: set[str],
        previous_file_entries: dict[str, dict[str, object]],
        updated_file_entries: dict[str, dict[str, object]],
        changed_field_names: set[str],
        allow_targeted_identity: bool = True,
    ) -> list[tuple[str, str]] | None:
        ...


_METADATA_REPAIR_LEASE_KEY = "album-haven:file-metadata-repair"


class MetadataRepairLease:
    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def release(self) -> None:
        connection, self._connection = self._connection, None
        if connection is None:
            return
        try:
            connection.execute(
                "select pg_advisory_unlock(hashtextextended(%(key)s, 0))",
                {"key": _METADATA_REPAIR_LEASE_KEY},
            )
        finally:
            connection.close()


class PostgresScanCacheAdapter:
    backend = PERSISTENCE_BACKEND_POSTGRES

    def __init__(
        self,
        config: dict[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
        build_albums: Callable[[dict[str, dict[str, object]], set[str] | None], list[object]] = build_albums_from_file_cache,
    ) -> None:
        self._config = config
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or _connect
        self._build_albums = build_albums

    def _root_identity_matches(self, stored: object, root_identity: object) -> bool:
        stored_identity = str(stored or "")
        if stored_identity == str(root_identity):
            return True
        # A snapshot of the same roots published by a build that still hashed
        # the corrections setting (see library_root_cache_identities).
        same_roots = getattr(root_identity, "same_roots", None)
        if same_roots is not None:
            return stored_identity in same_roots
        from music_app.services.library_roots import library_root_cache_identities, library_root_cache_identity
        try:
            if str(root_identity) != library_root_cache_identity(self._config):
                return False
            return stored_identity in library_root_cache_identities(self._config)
        except Exception:
            return False

    def load_last_scan(self, root_identity: object) -> float:
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(_load_scan_snapshot_sql(metadata_only=True)))
        payload = _row_mapping(row) if row is not None else {}
        if not self._root_identity_matches(payload.get("library_root_identity"), root_identity):
            return 0.0
        return _float_or_zero(payload.get("last_scan"))

    def try_acquire_metadata_repair_lease(self) -> "MetadataRepairLease | None":
        """Hold a database-wide session lock so one instance repairs at a time.

        Several app instances may share one library database. The lease lives on
        its own connection until released (or until that process exits), so a
        second instance sees it as held and skips its own repair scan. That
        connection is a session lease nobody borrows next (BI-15), never the
        adapter's pooled lease; closing it ends the session and the lock.
        """
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for Postgres scan_cache persistence.")
        connection = (
            session_connection(self._database_url) if self._connect is _connect
            else self._connect_to_database()  # a test's own connection
        )
        try:
            if hasattr(connection, "autocommit"):
                connection.autocommit = True
            row = _first_row(connection.execute(
                "select pg_try_advisory_lock(hashtextextended(%(key)s, 0)) as acquired",
                {"key": _METADATA_REPAIR_LEASE_KEY},
            ))
            if row is not None and bool(_row_mapping(row).get("acquired")):
                return MetadataRepairLease(connection)
        except Exception:
            connection.close()
            raise
        connection.close()
        return None

    def has_outdated_file_metadata(self) -> bool:
        """True when an active file entry was read by an older metadata reader."""
        from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION

        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(
                """
                select exists (
                  select 1
                  from library.local_track_files
                  where scan_cache_stale is false
                    and scan_file_entry_is_object is true
                    and metadata #> '{scan_cache,file_entry}' ? 'path'
                    and (
                      coalesce(metadata #>> '{scan_cache,file_entry,metadata_schema_version}', '')
                        <> %(schema_version)s
                      or not (metadata #> '{scan_cache,file_entry}' ? 'release_date')
                    )
                ) as outdated
                """,
                {"schema_version": str(FILE_METADATA_SCHEMA_VERSION)},
            ))
        return bool(_row_mapping(row).get("outdated")) if row is not None else False

    def load_lost_text_candidate_entries(self) -> dict[str, dict[str, object]]:
        """Active file entries whose stored text may hold lost or mis-decoded characters, read through 0350's
        partial index (about a hundred rows at 163k files)."""
        with self._connect_to_database() as connection:
            rows = connection.execute(
                _load_file_entries_sql(lost_text_candidates=True), {"source": _SOURCE},
            ).fetchall()
        return dict(
            hydrated for row in rows if (hydrated := _hydrated_file_entry(_row_mapping(row))) is not None
        )

    def count_published_files_by_root(self) -> dict[str, int]:
        """Active published track files per configured root id."""
        with self._connect_to_database() as connection:
            rows = connection.execute(
                """
                select coalesce(nullif(roots.metadata ->> 'root_id', ''),
                                files.metadata ->> 'library_root_id') as root_id,
                       count(*)::integer as file_count
                from library.local_track_files files
                join library.library_roots roots on roots.id = files.library_root_id
                where files.scan_cache_stale is false
                group by 1
                """
            ).fetchall()
        return {
            str(payload.get("root_id") or ""): int(payload.get("file_count") or 0)
            for payload in map(_row_mapping, rows)
            if payload.get("root_id")
        }

    def load_snapshot(self, root_identity: object) -> ScanCacheSnapshot:
        try:
            return self.load_snapshot_strict(root_identity)
        except ScanCacheReadStopped:
            raise  # a stop is not a read error
        except Exception as exc:
            return {}, 0.0, {}, 0.0, f"Could not read Postgres scan cache: {exc}"

    def load_cover_mutation_revision(self) -> int:
        with self._connect_to_database() as connection:
            _ensure_bootstrap_context(connection)
            return _load_cover_mutation_revision(connection)

    def load_cover_selections(self, album_ids: set[int]) -> dict[int, dict[str, object]]:
        if not album_ids:
            return {}
        with self._connect_to_database() as connection:
            rows = connection.execute(_load_cover_selections_sql(), {
                "album_ids": sorted(album_ids), "source": _SOURCE,
            }).fetchall()
        return {
            int(payload["album_id"]): {
                **project_selected_cover_metadata(payload.get("selected_cover_metadata", {})),
                "selected_cover_path": str(payload.get("cover_path") or "").strip() or None,
                "cover_selection_origin": str(payload.get("cover_selection_origin") or "").strip() or None,
                **({"cover_selection_provenance": "explicit"} if payload.get("cover_selection_provenance") == "explicit" else {}),
                **({"cover_revision": payload["cover_revision"]} if payload.get("cover_revision") else {}),
                **(
                    {"selected_local_cover_source_path": payload["selected_local_cover_source_path"]}
                    if payload.get("selected_local_cover_source_path")
                    else {}
                ),
                **({key: payload[key] for key in ("remote_cover_url", "remote_cover_width", "remote_cover_height") if payload.get(key) is not None} if payload.get("remote_cover_url") else {}),
            }
            for row in rows
            if (payload := _row_mapping(row))
        }

    def assert_legacy_cover_mutation_allowed(
        self, *, track_paths: set[str], deleting_source_path: Path | None = None,
    ) -> dict[str, object]:
        """Reject incompatible media work against the current persisted selection.

        This read is a preflight, not a lock across subsequent filesystem work.
        The singular writer must still enforce its transactional metadata guard.
        """
        paths = sorted({str(path or "").strip() for path in track_paths if str(path or "").strip()})
        if not paths:
            raise ValueError("Cover selection requires at least one track path.")
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(
                _load_legacy_cover_mutation_scope_sql(), {"track_paths": paths},
            ))
        if row is None:
            raise ValueError("Album cover selection could not be resolved.")
        payload = _row_mapping(row)
        metadata = payload.get("metadata")
        if not isinstance(metadata, Mapping) or "selected_covers" not in metadata:
            return payload
        conflict = "Reload this album and use the full cover selection to change its artwork."
        if deleting_source_path is None:
            raise OrderedCoverSelectionConflict(conflict)
        try:
            selection = project_selected_cover_metadata(metadata)
            source = Path(deleting_source_path).resolve()
            protected = [
                item["path"] for item in selection["selected_covers"]
                if item["kind"] == "local"
            ]
            if payload.get("cover_path"):
                protected.append(payload["cover_path"])
            selected_source = any(Path(path).resolve() == source for path in protected)
        except (ValueError, OSError, RuntimeError) as exc:
            raise OrderedCoverSelectionConflict(conflict) from exc
        if selected_source:
            raise OrderedCoverSelectionConflict(conflict)
        return payload

    def prepare_single_cover_save(self, *, track_paths: set[str]) -> None:
        """A single-cover save's ordered-selection guard and demotion in one read of the album.

        A saved selection of at most one cover gives way, as `demote_single_ordered_cover_selection` does; a
        stack of two or three covers raises OrderedCoverSelectionConflict, and files naming no one album raise
        ValueError, as `assert_legacy_cover_mutation_allowed` does. When another save changed the selection
        first, the demotion matches nothing and the guard reads the album again. Only a demotion waits for a
        publication, as the save after it does: the inventory lock comes before the album's row.
        """
        paths = sorted({str(path or "").strip() for path in track_paths if str(path or "").strip()})
        if not paths:
            raise ValueError("Cover selection requires at least one track path.")
        conflict = "Reload this album and use the full cover selection to change its artwork."
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(
                _load_legacy_cover_mutation_scope_sql(), {"track_paths": paths},
            ))
            if row is None:
                raise ValueError("Album cover selection could not be resolved.")
            payload = _row_mapping(row)
            metadata = payload.get("metadata")
            if not isinstance(metadata, Mapping) or "selected_covers" not in metadata:
                return
            try:
                selection = project_selected_cover_metadata(metadata)
            except ValueError as exc:
                raise OrderedCoverSelectionConflict(conflict) from exc
            if len(selection["selected_covers"]) > 1:
                raise OrderedCoverSelectionConflict(conflict)
            connection.execute(_inventory_publication_advisory_lock_sql(shared=True, caller="cover_write"))
            updated = _first_row(connection.execute(_demote_single_ordered_cover_selection_sql(), {
                "album_id": payload["album_id"],
                "expected_revision": selection["selected_covers_revision"],
            }))
            connection.commit()
        if updated is None:
            self.assert_legacy_cover_mutation_allowed(track_paths=track_paths)

    def demote_single_ordered_cover_selection(self, *, track_paths: set[str]) -> bool:
        """Let a single-cover save replace a saved selection of at most one cover (owner, 2026-12-05).

        Such a selection already publishes its one cover (or the "no cover" choice) through the album's
        single-cover fields, so removing the ordered list leaves the album showing exactly what it showed;
        the single-cover save that follows then owns the album's artwork, as it did before ordered
        selections existed. A stack of two or three covers is never touched: only its own save changes it.
        """
        paths = sorted({str(path or "").strip() for path in track_paths if str(path or "").strip()})
        if not paths:
            return False
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(
                _load_legacy_cover_mutation_scope_sql(), {"track_paths": paths},
            ))
            metadata = _row_mapping(row).get("metadata") if row is not None else None
            if not isinstance(metadata, Mapping) or "selected_covers" not in metadata:
                return False
            try:
                selection = project_selected_cover_metadata(metadata)
            except ValueError:
                return False
            if len(selection["selected_covers"]) > 1:
                return False
            connection.execute(_inventory_publication_advisory_lock_sql(shared=True, caller="cover_write"))
            updated = _first_row(connection.execute(_demote_single_ordered_cover_selection_sql(), {
                "album_id": _row_mapping(row)["album_id"],
                "expected_revision": selection["selected_covers_revision"],
            }))
            connection.commit()
        return updated is not None

    def load_cover_changes_since(self, revision: int) -> tuple[int, dict[str, dict[str, object]]]:
        """The stored cover of every file whose album's cover changed after `revision` (0322), and the revision now.

        Read in that order, a change committed between the two reads is adopted early and checked again.
        """
        with self._connect_to_database() as connection:
            _ensure_bootstrap_context(connection)
            current = _load_cover_mutation_revision(connection)
            rows = connection.execute(_load_cover_changes_since_sql(), {"revision": int(revision)}).fetchall()
        changes: dict[str, dict[str, object]] = {}
        for row in rows:
            payload = _row_mapping(row)
            metadata = payload.get("album_metadata") if isinstance(payload.get("album_metadata"), dict) else {}
            changes[str(payload["private_path"])] = {
                "cover_path": payload.get("cover_path"),
                **{field: metadata.get(field) for field in _ALBUM_COVER_METADATA_FIELDS},
            }
        return current, changes

    def load_inventory_mutation_revision(self) -> int:
        with self._connect_to_database() as connection:
            _ensure_bootstrap_context(connection)
            return _load_inventory_mutation_revision(connection)

    def persist_cue_program_revision(
        self, *, root_id: str, candidate: object,
    ) -> CueReconciliationResult:
        prepared = _prepare_cue_program_revision(root_id, candidate)
        with self._connect_to_database() as connection:
            return self._write_cue_program_revision(connection, prepared)

    def _write_cue_program_revision(self, connection, prepared: tuple, *, commit: bool = True) -> CueReconciliationResult:
        """Write one validated CUE program revision in its own transaction on the caller's connection; with no
        ``commit``, in the caller's transaction, which commits it."""
        (normalized_root_id, program, source_kind, source_identity, source_bytes, revision,
         media_paths, track_rows, track_keys) = prepared
        # CUE tracks are inventory rows: written under the inventory publication lock like every other writer.
        connection.execute(_inventory_publication_advisory_lock_sql(caller="cue"))
        context = _row_mapping(_first_row(connection.execute("""
            /* cue_persistence_context */
            select lib.id as library_id, root.id as library_root_id,
                   physical.album_id, physical.artist_id
            from app.bootstrap_owners owner
            join library.libraries lib
              on lib.owner_account_id = owner.account_id
             and lib.name = 'Local Library' and lib.library_kind = 'local'
            join library.library_roots root
              on root.library_id = lib.id and root.is_active is true
             and coalesce(nullif(root.metadata ->> 'root_id', ''), root.id::text) = %(root_id)s
            left join lateral (
              select track.album_id, track.artist_id
              from library.local_track_files file
              join library.local_tracks track on track.id = file.track_id
              where track.library_id = lib.id
                and file.private_path = any(%(media_paths)s::text[])
              order by file.id limit 1
            ) physical on true
            where owner.owner_key = 'local-bootstrap-owner'
            limit 1;
        """, {"root_id": normalized_root_id, "media_paths": [str(path) for path in media_paths]})))
        if not context:
            raise ValueError("CUE persistence could not resolve the active library root.")
        problems = tuple(program.problems)
        if not problems and context.get("album_id") is None:
            # Its image is untagged, a non-album exception or withheld (sandbox5 2026-12-09). The sheet is stored
            # with the problem, as a sheet whose audio is missing; the pass that indexes the album persists it.
            problems = (CUE_AUDIO_WITHOUT_ALBUM,)
            _log_skipped_cue_source(source_identity, CUE_AUDIO_WITHOUT_ALBUM)

        previous =_row_mapping(_first_row(connection.execute("""
            /* cue_previous_program */
            select program.id, program.revision_sha256
            from library.cue_programs program
            where program.library_id = %(library_id)s
              and program.library_root_id = %(library_root_id)s
              and program.is_active is true
              and (
                (program.source_kind = %(source_kind)s and program.source_identity = %(source_identity)s)
                or (
                  cardinality(%(track_keys)s::text[]) > 0
                  and cardinality(%(track_keys)s::text[]) = (
                    select count(*) from library.cue_track_segments segment
                    join library.local_tracks track on track.id = segment.track_id
                    where segment.program_id = program.id
                      and track.track_key = any(%(track_keys)s::text[])
                  )
                  and cardinality(%(track_keys)s::text[]) = (
                    select count(*) from library.cue_track_segments segment
                    where segment.program_id = program.id
                  )
                )
              )
            order by (program.source_kind = %(source_kind)s and program.source_identity = %(source_identity)s) desc,
                     program.updated_at desc
            limit 1;
        """, {**context, "source_kind": source_kind, "source_identity": source_identity, "track_keys": track_keys})))

        existing_rows = connection.execute("""
            /* cue_existing_tracks */
            select id, track_key from library.local_tracks
            where library_id = %(library_id)s and track_key = any(%(track_keys)s::text[]);
        """, {"library_id": context["library_id"], "track_keys": track_keys}).fetchall()
        existing_by_key = {
            str(payload["track_key"]): int(payload["id"])
            for row in existing_rows if (payload := _row_mapping(row))
        }

        program_row = _row_mapping(_first_row(connection.execute("""
            insert into library.cue_programs (
              library_id, library_root_id, source_kind, source_identity, source_bytes,
              revision_sha256, is_valid, is_active, problems, last_valid_program_id
            ) values (
              %(library_id)s, %(library_root_id)s, %(source_kind)s, %(source_identity)s,
              %(source_bytes)s, %(revision)s, %(is_valid)s, false, %(problems)s::jsonb,
              %(last_valid_program_id)s
            )
            on conflict (library_id, library_root_id, source_kind, source_identity, revision_sha256)
            do update set source_bytes = excluded.source_bytes, is_valid = excluded.is_valid,
                          problems = excluded.problems,
                          last_valid_program_id = excluded.last_valid_program_id,
                          -- A stored revision the scan meets again was found: one found missing is online
                          -- again (Problematic Files lists an inactive one's problem only while it is online).
                          source_status = case when library.cue_programs.is_active
                            then library.cue_programs.source_status else 'online' end,
                          source_problems = case when library.cue_programs.is_active
                            then library.cue_programs.source_problems else '[]'::jsonb end,
                          updated_at = now()
            returning id;
        """, {
            **context, "source_kind": source_kind, "source_identity": source_identity,
            "source_bytes": source_bytes, "revision": revision, "is_valid": not problems,
            "problems": json.dumps(list(problems)),
            "last_valid_program_id": previous.get("id"),
        })))
        program_id = int(program_row["id"])
        if problems:
            if previous.get("id"):
                connection.execute("""
                    /* cue_mark_source_failure */
                    update library.cue_programs
                       set source_status = %(source_status)s,
                           source_problems = %(source_problems)s::jsonb,
                           updated_at = now()
                     where id = %(program_id)s and is_active is true;
                """, {
                    "program_id": int(previous["id"]),
                    "source_status": "invalid",
                    "source_problems": json.dumps(list(problems)),
                })
            if commit:
                connection.commit()
            return CueReconciliationResult((), (), (), str(previous.get("revision_sha256") or "") or None)

        media_ids: dict[str, int] = {}
        media_discs: dict[str, int | None] = {}
        for private_path in dict.fromkeys(str(path) for path in media_paths):
            # A segment reference converts CUE frames (1/75 s) to the media's samples, so the source keeps
            # the sample rate the scan read from its indexed file; a pass that cannot read one keeps the last.
            media = _row_mapping(_first_row(connection.execute("""
                insert into library.cue_media_sources (
                  library_id, library_root_id, private_path, sample_rate, last_seen_at
                ) values (%(library_id)s, %(library_root_id)s, %(private_path)s, (
                  select (file.metadata #>> '{scan_cache,file_entry,sample_rate}')::integer
                  from library.local_track_files file
                  join library.local_tracks track on track.id = file.track_id
                  where track.library_id = %(library_id)s and file.private_path = %(private_path)s
                    and file.metadata #>> '{scan_cache,file_entry,sample_rate}' ~ '^[1-9][0-9]{0,8}$'
                  order by file.id limit 1
                ), now())
                on conflict (library_id, private_path)
                do update set library_root_id = excluded.library_root_id,
                              sample_rate = coalesce(excluded.sample_rate, library.cue_media_sources.sample_rate),
                              last_seen_at = now()
                -- The image's own disc: every track of the sheet that plays it is on that disc.
                returning id, private_path, (
                  select track.disc_number
                  from library.local_track_files file
                  join library.local_tracks track on track.id = file.track_id
                  where track.library_id = %(library_id)s and file.private_path = %(private_path)s
                  order by file.id limit 1
                ) as disc_number;
            """, {**context, "private_path": private_path})))
            media_ids[str(media["private_path"])] = int(media["id"])
            media_discs[str(media["private_path"])] = media.get("disc_number")

        # Each CUE track is credited to its own PERFORMER (compilations name one per track).
        performer_ids: dict[str, int] = {}
        for performer in dict.fromkeys(str(row["performer"]) for row in track_rows if row.get("performer")):
            artist_key = _key(performer)
            connection.execute(_upsert_local_artist_sql(), {
                "artist_key": artist_key, "name": performer, "sort_name": performer.casefold(),
                "metadata": _jsonb({"source": _SOURCE}),
            })
            performer_ids[performer] = int(_row_mapping(_first_row(connection.execute("""
                /* cue_performer_artist */
                select id from library.local_artists
                where library_id = %(library_id)s and artist_key = %(artist_key)s;
            """, {"library_id": context["library_id"], "artist_key": artist_key})))["id"])

        persisted_ids: list[int] = []
        for row in track_rows:
            persisted = _row_mapping(_first_row(connection.execute("""
                insert into library.local_tracks (
                  library_id, album_id, artist_id, track_key, title, disc_number, track_number,
                  duration_seconds, evidence_source, first_seen_at, last_seen_at, metadata
                ) values (
                  %(library_id)s, %(album_id)s, %(artist_id)s, %(track_key)s, %(title)s,
                  %(disc_number)s, %(track_number)s, %(duration_seconds)s, 'cue_program', now(), now(),
                  jsonb_build_object('cue_source_kind', %(source_kind)s::text)
                )
                on conflict (library_id, track_key)
                do update set album_id = excluded.album_id, artist_id = excluded.artist_id,
                              title = excluded.title, disc_number = excluded.disc_number,
                              track_number = excluded.track_number,
                              duration_seconds = excluded.duration_seconds,
                              evidence_source = excluded.evidence_source,
                              last_seen_at = now(), metadata = library.local_tracks.metadata || excluded.metadata
                returning id, track_key;
            """, {
                **context, **row, "duration_seconds": row["duration_frames"] / 75,
                "source_kind": source_kind, "disc_number": media_discs[str(row["media_path"])],
                "artist_id": performer_ids.get(str(row.get("performer") or ""), context.get("artist_id")),
            })))
            track_id = int(persisted["id"])
            persisted_ids.append(track_id)
            connection.execute("""
                insert into library.cue_track_segments (
                  track_id, program_id, media_source_id, program_ordinal, start_frame,
                  end_frame, pregap_frames, postgap_frames, internal_indexes,
                  source_revision_sha256, provenance, updated_at
                ) values (
                  %(track_id)s, %(program_id)s, %(media_source_id)s, %(program_ordinal)s,
                  %(start_frame)s, %(end_frame)s, %(pregap_frames)s, %(postgap_frames)s,
                  %(internal_indexes)s::jsonb, %(revision)s, %(provenance)s::jsonb, now()
                )
                on conflict (track_id) do update set
                  program_id = excluded.program_id, media_source_id = excluded.media_source_id,
                  program_ordinal = excluded.program_ordinal, start_frame = excluded.start_frame,
                  end_frame = excluded.end_frame, pregap_frames = excluded.pregap_frames,
                  postgap_frames = excluded.postgap_frames,
                  internal_indexes = excluded.internal_indexes,
                  source_revision_sha256 = excluded.source_revision_sha256,
                  provenance = excluded.provenance, updated_at = now();
            """, {
                **row, "track_id": track_id, "program_id": program_id,
                "media_source_id": media_ids[str(row["media_path"])], "revision": revision,
                "internal_indexes": json.dumps(row["internal_indexes"]),
                # The column holds a JSON object (migration 0181), so the CUE commands go under one key.
                "provenance": json.dumps({"commands": [
                    list(item) for item in (*program.provenance, *row["provenance"])
                ]}),
            })

        # One image, one track set: another active program that plays this program's media (the image's embedded
        # sheet once its external sheet wins) is retired with its segments, in the same statement.
        retired_rows = connection.execute("""
            /* cue_retired_tracks */
            with superseded as (
              select distinct segment.program_id
              from library.cue_track_segments segment
              join library.cue_programs program on program.id = segment.program_id and program.is_active is true
              where segment.media_source_id = any(%(media_source_ids)s::bigint[])
                and segment.program_id not in (%(program_id)s, %(previous_program_id)s)
            ), superseded_programs as (
              update library.cue_programs set is_active = false, updated_at = now()
              where id in (select program_id from superseded)
            ), retired as (
              delete from library.cue_track_segments
              where (program_id = %(previous_program_id)s and track_id <> all(%(active_track_ids)s::bigint[]))
                 or program_id in (select program_id from superseded)
              returning track_id
            ) select track_id from retired order by track_id;
        """, {
            "previous_program_id": previous.get("id") or program_id,
            "program_id": program_id,
            "media_source_ids": list(media_ids.values()),
            "active_track_ids": persisted_ids,
        }).fetchall()
        retired_ids = tuple(int(_row_mapping(row)["track_id"]) for row in retired_rows)
        if retired_ids:
            # A track left with no segment and no file has nothing to play: it goes, unless the owner gave it
            # something (migration 0431).
            connection.execute("""
                /* cue_retire_unplayable_tracks */
                select library.retire_unplayable_cue_tracks(%(track_ids)s::bigint[]);
            """, {"track_ids": list(retired_ids)})
        connection.execute("""
            /* cue_deactivate_program */
            update library.cue_programs
               set is_active = false, updated_at = now()
             where id = %(previous_program_id)s and id <> %(program_id)s;
        """, {
            "previous_program_id": previous.get("id") or program_id,
            "program_id": program_id,
        })
        connection.execute("""
            /* cue_activate_program */
            update library.cue_programs
               set is_active = true, is_valid = true,
                   source_status = 'online', source_problems = '[]'::jsonb,
                   last_valid_program_id = %(last_valid_program_id)s, updated_at = now()
             where id = %(program_id)s;
        """, {
            "previous_program_id": previous.get("id") or program_id,
            "program_id": program_id,
            "last_valid_program_id": previous.get("id") if previous.get("id") != program_id else None,
        })
        if commit:
            connection.commit()

        preserved = tuple(track_id for key, track_id in existing_by_key.items() if key in track_keys)
        new = tuple(track_id for track_id in persisted_ids if track_id not in set(preserved))
        return CueReconciliationResult(tuple(sorted(preserved)), tuple(sorted(new)), retired_ids, revision)

    def reconcile_cue_sources(
        self, *, root_id: str, candidates: tuple[object, ...], changed_paths: tuple[str, ...] = (),
    ) -> tuple[CueReconciliationResult, ...]:
        prepared = []
        for candidate in candidates:
            try:
                prepared.append(_prepare_cue_program_revision(root_id, candidate))
            except ValueError as error:
                _log_skipped_cue_source(str(getattr(candidate, "source_identity", "") or ""), error)
        written: list[CueReconciliationResult] = []
        if prepared:
            # One connection writes every program, each in its own transaction. One CUE that cannot be persisted
            # (its audio not indexed in this pass, say) is rolled back and logged; it never fails the pass
            # (Sandbox1 2026-12-07: a whole scan failed in finalizing). The next pass that sees it retries.
            with self._connect_to_database() as connection:
                for item in prepared:
                    try:
                        written.append(self._write_cue_program_revision(connection, item))
                    except ValueError as error:
                        connection.rollback()
                        _log_skipped_cue_source(item[3], error)
        results = tuple(written)
        missing_paths = sorted({
            str(Path(path).resolve(strict=False))
            for path in changed_paths
            if not Path(path).exists()
        })
        if missing_paths:
            with self._connect_to_database() as connection:
                _mark_missing_cue_sources(connection, root_id, missing_paths)
                connection.commit()
        return results

    def write_cue_sources_in(self, connection, *, root_id: str, candidates: tuple[object, ...],
                             missing_paths: tuple[str, ...] = ()) -> tuple[tuple[CueReconciliationResult, ...], int]:
        """The CUE programs of ``candidates`` written, and the sheets at ``missing_paths`` (already resolved: gone
        from disk) retired with their songs, in the caller's transaction, which commits them: the app's own CUE sheet
        step publishes its sheet with its record and its album at once. Reads no file; a program that cannot be
        persisted raises ValueError, so nothing of the step is kept. Returns the programs written and how many songs
        left their album: none of either changed no album."""
        results = tuple(self._write_cue_program_revision(connection, _prepare_cue_program_revision(root_id, candidate),
                                                         commit=False) for candidate in candidates)
        left = _retire_removed_cue_sheets(connection, root_id, sorted(missing_paths)) if missing_paths else 0
        return results, left

    def mark_root_change_pending(self, root_identity: str) -> None:
        """Remember across a restart that a saved root change still waits for its scan."""
        with self._connect_to_database() as connection:
            connection.execute(_mark_root_change_pending_sql(), {"root_identity": str(root_identity)})
            connection.commit()

    def load_pending_root_change(self) -> str | None:
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(_load_pending_root_change_sql()))
        pending = _row_mapping(row).get("root_identity") if row is not None else None
        return str(pending) if pending else None

    def load_cover_inventory_checked_at(self) -> dict[str, float]:
        """When the last published scan that could read each root started."""
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(_load_cover_inventory_checked_at_sql()))
        checked_at = _row_mapping(row).get("checked_at") if row is not None else None
        return dict(checked_at) if isinstance(checked_at, dict) else {}

    def load_inventory_published_since(self, since_epoch: float) -> tuple[dict[str, dict[str, object]], set[str]]:
        """Files another publication wrote or removed after a full scan started."""
        with self._connect_to_database() as connection:
            rows = connection.execute(
                """
                select files.private_path, files.scan_cache_stale,
                  files.metadata #> '{scan_cache,file_entry}' as file_entry
                from library.local_track_files files
                join library.library_roots roots on roots.id = files.library_root_id and roots.is_active
                join library.libraries libraries on libraries.id = roots.library_id
                join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
                where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
                  and libraries.library_kind = 'local'
                  and files.last_seen_at >= to_timestamp(%(since)s)
                """,
                {"since": float(since_epoch)},
            ).fetchall()
        published: dict[str, dict[str, object]] = {}
        removed: set[str] = set()
        for row in rows:
            payload = _row_mapping(row)
            path = str(payload["private_path"])
            entry = payload.get("file_entry")
            if payload.get("scan_cache_stale") or not isinstance(entry, dict):
                removed.add(path)
                continue
            try:
                published[path] = {**deserialize_file_entry(entry), "path": path}
            except Exception:
                published[path] = {**entry, "path": path}
        return published, removed

    def load_removed_unpublished_paths(self, paths: Iterable[str]) -> set[str]:
        """Scanned files no longer in the library and no longer on disk.

        Another writer removed them after the scan read them, such as the automatic removal
        of an untouched album whose files were deleted. Republishing them would bring the
        album back.
        """
        candidates = sorted({str(path) for path in paths})
        if not candidates:
            return set()
        with self._connect_to_database() as connection:
            known = {
                str(_row_mapping(row)["private_path"])
                for row in connection.execute(
                    """
                    select files.private_path
                    from library.local_track_files files
                    join unnest(%(paths)s::text[]) as scanned(private_path)
                      on scanned.private_path = files.private_path
                    """,
                    {"paths": candidates},
                ).fetchall()
            }
        return {path for path in candidates if path not in known and not os.path.exists(path)}

    def load_file_entries(
        self, paths: set[str], *, include_siblings: bool = False,
    ) -> dict[str, dict[str, object]]:
        """Load the active scan-cache entries of exactly these track paths, or
        with ``include_siblings`` also every entry of their album containers."""
        if include_siblings:
            with self._connect_to_database() as connection:
                return _load_selected_file_entries(connection, paths, include_siblings=True)
        if not paths:
            return {}
        with self._connect_to_database() as connection:
            rows = connection.execute(
                _load_file_entries_sql(targeted_paths=True),
                {"source": _SOURCE, "paths": sorted(paths)},
            ).fetchall()
        return dict(
            hydrated
            for row in rows
            if (hydrated := _hydrated_file_entry(_row_mapping(row))) is not None
        )

    def load_folder_entries(
        self, paths: set[str], *, gone_paths: Iterable[str] = (), gone_folders: Iterable[str] = (),
    ) -> tuple[dict[str, dict[str, object]], bool]:
        """`load_file_entries` of a pass's files and, in the same statement, whether an album that holds a stored file
        at one of them, at a path that is gone or in a folder that is gone has a cover the user chose."""
        ranges = _folder_ranges(("", folder) for folder in gone_folders)
        in_gone_folder = tuple(ranges["lower_bounds"])  # such a file is found with its folder
        with self._connect_to_database() as connection:
            rows = [_row_mapping(row) for row in connection.execute(_load_folder_entries_sql(), {
                "source": _SOURCE, "paths": sorted(paths),
                "touched_paths": sorted(path for path in {*paths, *gone_paths} if not path.startswith(in_gone_folder)),
                "lower_bounds": ranges["lower_bounds"], "upper_bounds": ranges["upper_bounds"],
            }).fetchall()]
        entries = dict(
            hydrated for row in rows
            if row["private_path"] is not None and (hydrated := _hydrated_file_entry(row)) is not None
        )
        return entries, bool(rows[0]["touches_user_covers"])

    def load_targeted_subtree_track_paths(
        self, subtrees_by_root: dict[str, set[str]],
    ) -> tuple[str, ...]:
        """Resolve source reservation keys, including retained stale members."""
        subtrees = [(root_id, path) for root_id, paths in subtrees_by_root.items() for path in sorted(paths)]
        if not subtrees:
            return ()
        with self._connect_to_database() as connection:
            rows = connection.execute(
                _load_targeted_subtree_track_paths_sql(), _subtree_track_paths_params(subtrees),
            ).fetchall()
        return tuple(str(_row_mapping(row)["private_path"]) for row in rows)

    def load_subtree_files_to_mark_missing(
        self, subtrees_by_root: dict[str, set[str]], present_paths: set[str],
    ) -> tuple[str, ...]:
        """The folders' stored files a pass did not find on disk, without those already marked missing for the reason
        that holds now: their albums need no publication. An untouched New Arrivals album already marked deleted is
        named again, for its removal: that refuses while the root has a warning, which a catch-up mostly runs for."""
        subtrees = [(root_id, path) for root_id, paths in subtrees_by_root.items() for path in sorted(paths)]
        if not subtrees:
            return ()
        with self._connect_to_database() as connection:
            rows = [_row_mapping(row) for row in connection.execute(
                _load_targeted_subtree_track_paths_sql(absent=True),
                {**_subtree_track_paths_params(subtrees), "present_paths": sorted(present_paths)},
            ).fetchall()]
        reasons = missing_reasons(
            (str(row["private_path"]), str(row["root_id"]), str(row["root_path"] or "")) for row in rows)
        to_mark, marked_arrivals = [], []
        for row, reason in zip(rows, reasons):
            if not row["scan_cache_stale"] or row["missing_reason"] != reason:
                to_mark.append(str(row["private_path"]))
            elif reason == MISSING_DELETED and row["root_kind"] == "new_arrivals":
                marked_arrivals.append(row)
        if marked_arrivals:
            with self._connect_to_database() as connection:
                removable = untouched_deleted(connection, (int(row["file_id"]) for row in marked_arrivals))
            album_keys, track_ids = set(removable.album_keys), set(removable.loose_track_ids)
            to_mark += [
                str(row["private_path"]) for row in marked_arrivals
                if row["album_key"] in album_keys or row["track_id"] in track_ids
            ]
        return tuple(to_mark)

    def persist_moved_album_inventory(
        self,
        *,
        root_id: str,
        active_file_entries: dict[str, dict[str, object]],
        moves: tuple[dict[str, object], ...],
    ) -> dict[str, object]:
        return self.persist_targeted_inventory_mutation(
            root_id=root_id,
            active_file_entries=active_file_entries,
            moves=moves,
            caller="album_move",
        )

    def _prove_covers_of_changed_files(
        self, file_entries: Mapping[str, dict[str, object]], stale_by_root: Mapping[str, Mapping[str, set[str]]],
        pictures: dict[str, PictureRead] | None = None,
    ) -> dict[int, CoverProof]:
        """The proofs a reconciliation's publication needs; ``pictures`` as in ChosenCoverDisk. No connection is held
        while the disk answers."""
        stale_paths = {path for stale in stale_by_root.values() for path in stale["paths"]}
        ranges = _folder_ranges(
            (root_id, folder) for root_id, stale in stale_by_root.items() for folder in stale["subtrees"])
        left, arriving = tuple(ranges["lower_bounds"]), None

        def read_batch(after: int) -> list[dict[str, object]]:
            nonlocal arriving
            with self._connect_to_database() as connection:
                rows = _user_cover_batch(connection, after, by_files=True, params={
                    "touched_paths": sorted({*file_entries, *stale_paths}),
                    "lower_bounds": ranges["lower_bounds"], "upper_bounds": ranges["upper_bounds"],
                })
                separate_release_keys = _load_separate_release_keys(connection) if rows and arriving is None else ()
            if rows and arriving is None:  # the songs this publication brings, by the album it puts them in
                entries = _file_cache_with_inferred_blank_album_memberships(
                    {path: dict(entry) for path, entry in file_entries.items()})
                albums = self._build_albums(entries, separate_release_keys)
                arriving = _track_paths_by_album(_inventory_rows_from_albums(entries, albums)[3])
            return rows

        def track_paths(row: Mapping[str, object]) -> list[str]:
            return [*arriving.get(str(row["album_key"]), ()), *(
                path for path in row["live_paths"] if path not in stale_paths and not path.startswith(left))]

        def library_roots() -> list[str]:
            with self._connect_to_database() as connection:
                return _load_library_root_paths(connection)

        return _prove_user_covers(read_batch, track_paths, library_roots, pictures=pictures)

    @reads_moved_pictures
    def persist_targeted_inventory_mutation(
        self,
        *,
        root_id: str,
        active_file_entries: dict[str, dict[str, object]],
        deleted_paths: tuple[str, ...] = (),
        deleted_subtrees: tuple[str, ...] = (),
        moves: tuple[dict[str, object], ...] = (),
        publication_guard: Callable | None = None,
        confirmed_duplicate_removal: ConfirmedDuplicateCopyRemoval | None = None,
        expected_cover_mutation_revision: int | None = None,
        expected_inventory_mutation_revision: int | None = None,
        before_commit: Callable[[Any], object] | None = None,
        rebase_under_lock: Callable[[dict[str, dict[str, object]]], dict[str, dict[str, object]]] | None = None,
        still_deleted: Callable[[str], bool] | None = None,
        touches_user_covers: bool = True,
        caller: str = "unnamed",
        moved_pictures: Mapping[str, PictureRead] | None = None,
    ) -> dict[str, object]:
        """Publish one targeted inventory mutation without rebuilding relations.

        The same transaction patches only the affected albums' relations
        (owner 2026-11-21), so no library-wide relation rebuild is left pending.
        Expected revisions reject a mutation prepared before a newer cover or
        inventory commit; `before_commit` runs inside its transaction.

        ``rebase_under_lock`` (edits always save, row A11) instead takes the
        latest persisted entries of the mutation's paths, loaded under the
        inventory lock, and returns the entries to publish. Every inventory and
        cover writer takes that lock, so nothing can land between that load and
        this write, and the mutation is never superseded. With it, an expected
        cover revision that has moved keeps each path's newer stored cover
        choice instead of rejecting the mutation.

        ``still_deleted`` is asked under the lock for each of ``deleted_paths``, which the caller decided before
        it: a file that came back in between stays.

        ``touches_user_covers`` false: the caller's own read (`load_folder_entries`) found no chosen cover in the
        albums it touches, so there is none to prove. One chosen since then stays until a later pass proves it.
        """
        normalized_root_id = str(root_id or "").strip()
        if not normalized_root_id:
            raise ValueError("Targeted inventory mutation requires a root id.")
        if confirmed_duplicate_removal is not None and (
            active_file_entries or deleted_paths or deleted_subtrees or moves
        ):
            raise ValueError("Confirmed copy retirement cannot be combined with another inventory mutation.")
        file_cache = _without_nul_file_entries({
            str(path): dict(entry)
            for path, entry in active_file_entries.items()
            if str(path).strip() and isinstance(entry, dict)
        })
        incoming_track_paths = set(file_cache)
        stale_by_root: dict[str, dict[str, set[str]]] = {
            normalized_root_id: {
                "paths": {str(path) for path in deleted_paths if str(path)},
                "subtrees": {
                    str(path) for path in deleted_subtrees if str(path)
                },
            }
        }
        active_paths_by_root: dict[str, set[str]] = {}
        for path, entry in file_cache.items():
            active_root_id = str(
                entry.get("library_root_id") or normalized_root_id
            ).strip()
            active_paths_by_root.setdefault(active_root_id, set()).add(path)
        for move in moves:
            source_root_id = str(
                move.get("source_root_id") or normalized_root_id
            ).strip()
            source_path = str(move.get("source_path") or "").strip()
            if not source_root_id or not source_path:
                continue
            target = stale_by_root.setdefault(
                source_root_id,
                {"paths": set(), "subtrees": set()},
            )
            target["subtrees" if move.get("is_directory") else "paths"].add(
                source_path
            )

        lap = persistence_lap()
        cover_proofs: dict[int, CoverProof] | None = None
        pictures = PicturesSoFar() if moved_pictures is None else dict(moved_pictures)
        if caller == "reconciliation":  # it reports what changed on the disk; the other callers write what they know
            cover_proofs = (self._prove_covers_of_changed_files(file_cache, stale_by_root, pictures)
                            if touches_user_covers else {})
            lap("targeted.user_covers")
        with self._connect_to_database() as connection, ExitStack() as publication_stack:
            lap("targeted.connect")
            connection.execute(_inventory_publication_advisory_lock_sql(caller=caller))
            connection.execute(relation_projection_advisory_lock_sql())
            publication_stack.enter_context(foreground_requests.holding_a_lock())
            if still_deleted is not None:
                stale_paths = stale_by_root[normalized_root_id]["paths"]
                stale_paths.intersection_update([path for path in stale_paths if still_deleted(path)])
            lap("targeted.locks")
            from music_app.services import library_file_changes

            # A file step's handed-off paths (0468): skipped, or its proven step applied whole.
            handed, gallery_context_before = library_file_changes.handed_off_with_gallery_context(
                connection, file_cache, config=self._config)
            if handed.ready:
                # An apply moves the gallery generation: the context is read again after it.
                expected_inventory_mutation_revision = library_file_changes.apply_ready(
                    connection, handed, expected_inventory_mutation_revision, config=self._config)
                from music_app.services.gallery_projection_postgres import gallery_projection_context
                gallery_context_before = gallery_projection_context(connection)
            if handed.skip:
                file_cache = {path: entry for path, entry in file_cache.items() if path not in handed.skip}
                incoming_track_paths = set(file_cache)
                for paths in active_paths_by_root.values():
                    paths.difference_update(handed.skip)
            if gallery_context_before is None:
                # The context row names the bootstrap library; only its absence needs the explicit check.
                _ensure_bootstrap_context(connection)
            if rebase_under_lock is not None:
                latest_rows = connection.execute(
                    _load_file_entries_sql(targeted_paths=True),
                    {"source": _SOURCE, "paths": sorted(incoming_track_paths)},
                ).fetchall()
                latest = dict(
                    hydrated for row in latest_rows
                    if (hydrated := _hydrated_file_entry(_row_mapping(row))) is not None
                )
                file_cache = _without_nul_file_entries({
                    str(path): dict(entry)
                    for path, entry in rebase_under_lock(latest).items()
                    if str(path).strip() and isinstance(entry, dict)
                })
                if (
                    file_cache and expected_cover_mutation_revision is not None
                    and _load_cover_mutation_revision(connection) != expected_cover_mutation_revision
                ):
                    # A cover saved after the caller read these entries wins over the older read (the cover
                    # lookup runs during scans): take its choice, as the full scan save does (P9-CI-033).
                    file_cache = _with_newer_cover_selections(file_cache, dict(
                        hydrated
                        for row in connection.execute(
                            _load_file_entries_sql(targeted_paths=True, cover_changed_after=True),
                            {
                                "source": _SOURCE, "paths": sorted(file_cache),
                                "cover_changed_after": expected_cover_mutation_revision,
                            },
                        ).fetchall()
                        if (hydrated := _hydrated_file_entry(_row_mapping(row))) is not None
                    ))
                if set(file_cache) - incoming_track_paths:
                    raise ValueError("A rebased targeted mutation may only publish its own paths.")
                incoming_track_paths = set(file_cache)
                active_paths_by_root = {}
                for path, entry in file_cache.items():
                    active_root_id = str(entry.get("library_root_id") or normalized_root_id).strip()
                    active_paths_by_root.setdefault(active_root_id, set()).add(path)
            elif (
                expected_cover_mutation_revision is not None
                and _load_cover_mutation_revision(connection) != expected_cover_mutation_revision
            ) or (
                expected_inventory_mutation_revision is not None
                and _load_inventory_mutation_revision(connection) != expected_inventory_mutation_revision
            ):
                raise ScanCachePublicationSuperseded(
                    "Cover or inventory changed while the targeted mutation was being prepared."
                )
            retirement = None
            if confirmed_duplicate_removal is not None:
                retirement = prepare_confirmed_duplicate_retirement(
                    connection, confirmed_duplicate_removal, normalized_root_id,
                )
                if not retirement.selected_rows:
                    return {"inventory_mutation_revision": 0, "affected_album_keys": [],
                            "new_track_paths": [], "retired_file_count": 0}
                stale_by_root[normalized_root_id]["paths"].update(retirement.paths)
            if any(target["paths"] or target["subtrees"] for target in stale_by_root.values()):
                from music_app.services.library_watch_health import guard_destructive_library_publication

                affected_roots = set(stale_by_root) | set(active_paths_by_root)
                if retirement is not None:
                    affected_roots.update(row["configured_root_id"] for row in retirement.survivor_rows)
                affected_roots.update(
                    str(move.get("destination_root_id") or normalized_root_id)
                    for move in moves
                )
                publication_stack.enter_context(
                    (publication_guard or guard_destructive_library_publication)(connection, sorted(affected_roots))
                )
            separate_release_keys = _load_separate_release_keys(connection)
            lap("targeted.prepare")
            context_seed_paths = set(file_cache)
            stale_context_paths: set[str] = set()
            for stale_targets in stale_by_root.values():
                context_seed_paths.update(stale_targets["paths"])
                stale_context_paths.update(stale_targets["paths"])
            stale_subtrees = [
                (stale_root_id, subtree)
                for stale_root_id, stale_targets in stale_by_root.items()
                for subtree in sorted(stale_targets["subtrees"])
            ]
            if stale_subtrees:
                stale_subtree_paths = {
                    str(_row_mapping(row).get("private_path") or "")
                    for row in connection.execute(
                        _load_targeted_subtree_track_paths_sql(), _subtree_track_paths_params(stale_subtrees),
                    ).fetchall()
                }
                stale_subtree_paths.discard("")
                context_seed_paths.update(stale_subtree_paths)
                stale_context_paths.update(stale_subtree_paths)
                context_seed_paths.discard("")
            # A deleted file another path already holds under a record of its own: that path is published with it,
            # so the file's first record takes it over.
            heirs = files_now_elsewhere(connection, stale_context_paths - file_cache.keys()) if retirement is None else {}
            if heirs.keys() - file_cache.keys():
                for row in connection.execute(
                    _load_file_entries_sql(targeted_paths=True), {"source": _SOURCE, "paths": sorted(heirs.keys() - file_cache.keys())},
                ).fetchall():
                    if (hydrated := _hydrated_file_entry(_row_mapping(row))) is not None:
                        file_cache[hydrated[0]] = hydrated[1]
                        active_paths_by_root.setdefault(
                            str(hydrated[1].get("library_root_id") or normalized_root_id).strip(), set(),
                        ).add(hydrated[0])
                context_seed_paths.update(file_cache)
            existing_memberships = [
                _row_mapping(row)
                for row in connection.execute(
                    _load_targeted_album_memberships_sql(),
                    {"active_paths": sorted(context_seed_paths)},
                ).fetchall()
            ]
            prior_album_ids = {int(row['album_id'] or 0) for row in existing_memberships if 'album_id' in row}
            existing_track_paths = {
                str(row.get("private_path") or "").strip()
                for row in existing_memberships
                if str(row.get("private_path") or "").strip()
            }
            # A moved file's rows take its new path before the rows below are built, so this publication and every
            # later one see the file as it always was there. Only a path without a present row, one whose row is of
            # another file, or one a move reported can be one: a save of files the library holds asks nothing.
            reported = {**reported_sources(file_cache, moves), **{
                path: old_path for path, old_path in heirs.items() if path in file_cache}}
            stored_identities = {
                str(row.get("private_path") or ""): (int(row["file_volume_id"]), int(row["file_object_id"]))
                for row in existing_memberships if row.get("file_object_id") is not None
            }
            moved_entries = [
                {**entry, "path": path} for path, entry in file_cache.items()
                if path in reported or path not in existing_track_paths or (
                    entry.get("file_object_id") is not None and path in stored_identities
                    and stored_identities[path] != (int(entry["file_volume_id"]), int(entry["file_object_id"])))
            ]
            moved_covers: Mapping[tuple[str, str], str] = {}
            if moved_entries and retirement is None:
                adopted = adopt_moved_files(
                    connection, moved_entries, reported=reported, moved_pictures=pictures)
                existing_track_paths |= adopted.paths
                for path, exception in adopted.exceptions.items():
                    file_cache[path] = {**file_cache[path], "exception_type": exception or None}
                moved_covers = adopted.covers.places
            # Reads the files' rows by path: only now do the moved ones have theirs.
            file_cache = with_folder_albums(connection, file_cache)
            move_destination_paths: set[str] = set()
            for move in moves:
                destination_path = str(move.get("destination_path") or "").strip()
                if not destination_path:
                    continue
                if move.get("is_directory"):
                    destination = Path(destination_path)
                    move_destination_paths.update(
                        path
                        for path in incoming_track_paths
                        if Path(path) == destination
                        or Path(path).is_relative_to(destination)
                    )
                else:
                    move_destination_paths.add(destination_path)
            new_track_paths = sorted(
                incoming_track_paths - existing_track_paths - move_destination_paths,
                key=str.casefold,
            )
            # A watcher batch is not a complete physical album. Compare against
            # its persisted source siblings before classifying partial copies.
            from music_app.services.album_local_membership import physical_album_root

            incoming_album_identities = sorted(
                {
                    "\x1f".join(
                        " ".join(str(value or "").lower().split())
                        for value in (artist, album)
                    )
                    for artist, album in (
                        *(
                            (
                                entry.get("album_artist") or entry.get("artist"),
                                entry.get("album"),
                            )
                            for entry in in_their_folders_albums(file_cache).values()
                        ),
                        *(
                            (
                                row.get("album_artist") or row.get("artist_key"),
                                row.get("album_title"),
                            )
                            for row in existing_memberships
                        ),
                    )
                    if artist and album
                }
            )
            context_paths = {
                str(path)
                for path in (
                    *(entry.get("path") for entry in file_cache.values()),
                    *(row.get("private_path") for row in existing_memberships),
                )
                if path
            }
            physical_roots = sorted({physical_album_root(path).replace('\\', '/') for path in context_paths})
            membership_context = {}
            # An identity match in another folder brings its folder along (one more keyed read, never
            # transitive): rebuilt without its neighbours, a guest's song there would become an album of its own.
            # That read takes only the folders newly reached. A file at a move's source is the moved file before
            # its move: the folder it leaves is not brought along.
            moved_from = [Path(str(move.get("source_path") or "").strip()) for move in moves
                          if str(move.get("source_path") or "").strip()]
            identities = incoming_album_identities
            for _hop in range(2):
                for raw_row in connection.execute(_targeted_membership_context_sql(), {
                    "source": _SOURCE, "album_identities": identities,
                    "identity_artists": sorted({identity.split("\x1f", 1)[0] for identity in identities}),
                    "identity_albums": sorted({identity.split("\x1f", 1)[1] for identity in identities}),
                    "physical_roots": physical_roots,
                }).fetchall():
                    context_row = _row_mapping(raw_row)
                    context_entry = context_row.get("file_entry") or _fallback_file_entry(context_row)
                    if isinstance(context_entry, dict) and context_entry.get("path"):
                        membership_context[str(context_entry["path"])] = dict(context_entry)
                reached = {physical_album_root(path).replace('\\', '/') for path in membership_context
                           if not any(Path(path) == source or Path(path).is_relative_to(source)
                                      for source in moved_from)}
                physical_roots, identities = sorted(reached - {*physical_roots}), []
                if not physical_roots:
                    break
            lap("targeted.membership_context")
            file_cache = _restore_structurally_inherited_covers(
                file_cache,
                membership_context,
            )
            file_cache = _with_kept_loose_albums(file_cache, membership_context)
            incoming_entries = dict(file_cache)
            # With the songs beside them: how many of a folder's are untagged decides whether its names count.
            file_cache = with_folder_albums(
                connection, {**membership_context, **file_cache}, stored=membership_context)
            existing_memberships = [
                _row_mapping(row)
                for row in connection.execute(
                    _load_targeted_album_memberships_sql(),
                    {"active_paths": sorted(file_cache)},
                ).fetchall()
            ]
            prior_album_ids.update(int(row['album_id'] or 0) for row in existing_memberships if 'album_id' in row)
            file_cache = {
                path: entry
                for path, entry in file_cache.items()
                if path not in stale_context_paths or path in incoming_track_paths
            }
            from music_app.services.user_titled_albums import titles_set_by_user_for_build

            # One keyed read of the titles a user set in Edit Tags, among those being built: never joined as typos.
            with titles_set_by_user_for_build(connection, file_cache.values()):
                albums = self._build_albums(
                    _file_cache_with_inferred_blank_album_memberships(file_cache),
                    separate_release_keys,
                )
            (
                artist_rows,
                album_rows,
                featured_artist_rows,
                track_rows,
                track_file_rows,
            ) = _inventory_rows_from_albums(
                file_cache,
                albums,
            )
            lap("targeted.build_rows")
            album_memberships = [row for row in existing_memberships if row.get('album_key')]
            _remap_targeted_album_identity_rows(
                album_rows=album_rows,
                featured_artist_rows=featured_artist_rows,
                track_rows=track_rows,
                existing_memberships=album_memberships,
                separate_release_keys=separate_release_keys,
                preferred_paths=_targeted_preferred_paths(
                    incoming_entries=incoming_entries,
                    context_entries=membership_context,
                    existing_memberships=album_memberships,
                ),
                excluded_paths=stale_context_paths,
            )
            if retirement is None:
                # Confirmed retirement has no incoming files. Re-ingesting its
                # surviving context could change physical generations or move
                # semantic identities that the confirmed manifest must retain.
                _follow_existing_year_split_album_keys(
                    connection,
                    album_rows=album_rows,
                    featured_artist_rows=featured_artist_rows,
                    track_rows=track_rows,
                )
                rename_reread_albums(
                    connection, album_rows, track_rows, file_cache,
                    store_artists=lambda keys: _execute_pipeline_batches(
                        connection, _upsert_local_artist_sql(preserve_existing_identity=True),
                        [row for row in artist_rows if row["artist_key"] in keys],
                    ),
                )
                _execute_semantic_local_album_key_adoptions(
                    connection,
                    album_rows,
                    dependent_rows=(featured_artist_rows, track_rows),
                )
            affected_album_keys = {
                str(row.get("album_key") or "").strip()
                for row in (*album_rows, *existing_memberships)
                if str(row.get("album_key") or "").strip()
            }
            if retirement is not None:
                affected_album_keys.update(
                    row["album_key"] for row in (*retirement.selected_rows, *retirement.survivor_rows)
                )
            lap("targeted.identity_remap")
            identity_conflicts: list[dict[str, object]] = []
            ordered_selection_present: bool | None = None
            ordered_checked_keys: set[str] = set()
            if retirement is None:
                _execute_pipeline_batches(
                    connection, _upsert_local_artist_sql(preserve_existing_identity=True), artist_rows,
                )
                # The ordered-cover membership check rides the identity-conflict read when there is one.
                ordered_checked_keys = set(affected_album_keys)
                incoming_memberships = _ordered_cover_incoming_memberships(track_rows, track_file_rows)
                ordered_probe = (
                    {"incoming_memberships": incoming_memberships, "album_keys": ordered_checked_keys}
                    if incoming_memberships is not None else None
                )
                identity_conflicts = _withhold_semantic_identity_conflicts(
                    connection,
                    album_rows=album_rows,
                    featured_artist_rows=featured_artist_rows,
                    track_rows=track_rows,
                    track_file_rows=track_file_rows,
                    separate_release_keys=separate_release_keys,
                    ordered_probe=ordered_probe,
                )
                withheld_album_keys = {entry["album_key"] for entry in identity_conflicts}
                affected_album_keys.difference_update(withheld_album_keys)
                if ordered_probe is not None and "result" in ordered_probe:
                    ordered_selection_present = _ordered_cover_membership_result(
                        ordered_probe["result"], withheld_album_keys=withheld_album_keys,
                    )
                else:
                    ordered_selection_present = _assert_ordered_cover_album_membership_preserved(
                        connection, track_rows, track_file_rows, album_keys=ordered_checked_keys,
                    )
                prevented_aliases = _withhold_file_aliases(
                    connection,
                    album_rows=album_rows,
                    featured_artist_rows=featured_artist_rows,
                    track_rows=track_rows,
                    track_file_rows=track_file_rows,
                )
                if prevented_aliases:
                    affected_album_keys.intersection_update(
                        {str(row.get("album_key") or "") for row in album_rows}
                        | {str(row.get("album_key") or "") for row in existing_memberships}
                    )
                _name_moved_covers(album_rows, moved_covers)
                _execute_pipeline_batches(
                    connection,
                    _upsert_local_album_sql(preserve_existing_cover_authority=True),
                    album_rows,
                )
                _execute_pipeline_batches(
                    connection,
                    _upsert_local_album_featured_artist_sql(),
                    featured_artist_rows,
                )
                _upsert_local_tracks_and_retire_vacated_albums(connection, track_rows)
                _execute_set_based_batches(
                    connection,
                    _upsert_local_track_file_sql(),
                    track_file_rows,
                )
                _record_prevented_file_aliases(
                    connection, prevented_aliases,
                    cleared_paths={path for targets in stale_by_root.values() for path in targets["paths"]},
                    cleared_subtrees={path for targets in stale_by_root.values() for path in targets["subtrees"]},
                )
            lap("targeted.upserts")
            retired_file_count = (
                retire_confirmed_duplicate_rows(connection, retirement)
                if retirement is not None else 0
            )
            inventory_changed = bool(file_cache) or bool(retired_file_count)
            missing_file_ids: list[int] = []
            for stale_root_id, stale_targets in sorted(stale_by_root.items()):
                if retirement is not None:
                    # Confirmed physical generations are retired, not classified
                    # as an external disappearance or a Missing Album.
                    continue
                paths = sorted(stale_targets["paths"])
                subtrees = sorted(stale_targets["subtrees"])
                if not paths and not subtrees:
                    continue
                candidates = connection.execute(
                    _targeted_missing_candidates_sql(),
                    {
                        "root_id": stale_root_id,
                        "deleted_paths": paths,
                        **_folder_ranges((stale_root_id, subtree) for subtree in subtrees),
                        "active_paths": sorted(
                            active_paths_by_root.get(stale_root_id, ())
                        ),
                        "source": _SOURCE,
                    },
                ).fetchall()
                missing_file_ids.extend(int(_row_mapping(row)["id"]) for row in candidates)
                stale_rows = _mark_missing_track_files(connection, candidates)
                inventory_changed = inventory_changed or bool(stale_rows)
                affected_album_keys.update(
                    str(_row_mapping(row).get("affected_album_key") or "").strip()
                    for row in stale_rows
                    if str(
                        _row_mapping(row).get("affected_album_key") or ""
                    ).strip()
                )
            auto_removed = remove_untouched_deleted(connection, missing_file_ids)
            affected_album_keys.update(auto_removed.album_keys)
            inventory_changed = inventory_changed or bool(auto_removed)
            retired = connection.execute(
                _retire_placeholder_albums_sql(), {"album_ids": sorted(prior_album_ids - {0})},
            ).fetchall()
            inventory_changed = inventory_changed or bool(retired)
            affected_album_keys.update(str(_row_mapping(row)["album_key"]) for row in retired)
            if not inventory_changed:
                if before_commit is not None:
                    before_commit(connection)
                return {
                    "inventory_mutation_revision": 0,
                    "affected_album_keys": [],
                    "new_track_paths": new_track_paths,
                    **({"identity_conflicts": identity_conflicts} if identity_conflicts else {}),
                }
            lap("targeted.missing_and_retire")
            published_albums = _publish_album_credits(
                connection, self._build_albums, separate_release_keys, affected_album_keys,
                with_cover_and_year=True, cover_proofs=cover_proofs, moved_covers=moved_covers,
                folders_answered=confirmed_duplicate_removal is not None,
            )
            # The aggregate never moves an ordered selection's primary; its files show that primary. The
            # membership check already read whether any of these albums holds one.
            if ordered_selection_present is not False or not affected_album_keys <= ordered_checked_keys:
                connection.execute(
                    _synchronize_album_cover_file_entries_sql(ordered_only=True),
                    {"album_keys": sorted(affected_album_keys)},
                )
            _seed_missing_tag_ratings(connection, self._config, published_albums)
            revision_row = _row_mapping(_first_row(
                connection.execute(_increment_inventory_mutation_revision_sql(separation_marked=True))
            ))
            revision = int(revision_row.get("inventory_mutation_revision") or 0)
            lap("targeted.album_credits_and_ratings")
            from music_app.services.album_separation_drain import decide_own_marks
            from music_app.services.scoped_relation_projection import publish_affected_relation_projection_or_defer
            # Separated in this transaction, so a deferred publication's albums are already decided too (0464).
            if revision_row.get("separation_marked"):
                affected_album_keys = set(affected_album_keys) | set(decide_own_marks(connection, self._config))
            publish_affected_relation_projection_or_defer(
                connection, album_keys=affected_album_keys,
                album_ids=prior_album_ids,
                track_paths=context_seed_paths | set(file_cache), reason="targeted_reconciliation",
                config=self._config,
                expected_gallery_generation=(gallery_context_before or {}).get("generation"),
            )
            lap("targeted.relation_publication")
            if retirement is not None:
                retirement.revalidate_files()
            if before_commit is not None:
                before_commit(connection)
            connection.commit()
            retry_waiting_catch_ups()
            lap("targeted.commit")
            return {
                "inventory_mutation_revision": revision,
                "affected_album_keys": sorted(affected_album_keys),
                "new_track_paths": new_track_paths,
                **({"retired_file_count": retired_file_count} if retirement is not None else {}),
                **({"identity_conflicts": identity_conflicts} if identity_conflicts else {}),
            }

    def load_snapshot_strict(self, root_identity: object) -> ScanCacheSnapshot:
        """The scan cache a full rescan starts from. Its file entries are read in keyed pages of
        _SNAPSHOT_PAGE_ROWS (by private path, the unique index's order) inside one repeatable-read
        transaction, so every page sees the same snapshot: nothing is missed or read twice. After every
        _SNAPSHOT_STEP_ROWS entries the scan steps aside for requests in flight: read whole, the library's
        160,000 entries held the database and the interpreter away from searches and /status."""
        with self._connect_to_database() as connection:
            connection.execute("set transaction isolation level repeatable read, read only")
            _ensure_bootstrap_context(connection)
            snapshot_row = _first_row(connection.execute(_load_scan_snapshot_sql()))
            snapshot_payload = _row_mapping(snapshot_row).get("scan_cache") if snapshot_row is not None else None
            if not isinstance(snapshot_payload, dict):
                return {}, 0.0, {}, 0.0, None
            if not self._root_identity_matches(snapshot_payload.get("library_root_identity"), root_identity):
                return {}, 0.0, {}, 0.0, None
            # Each page walks the private-path index from where the last one stopped.
            connection.execute("set local enable_seqscan = off")
            connection.execute("set local enable_sort = off")
            file_cache: dict[str, dict[str, object]] = {}
            after = ""
            started, pages, paused = perf_counter(), 0, 0.0
            while True:
                pages += 1
                page_rows = 0
                cursor = connection.execute(_load_file_entry_page_sql(), {
                    "source": _SOURCE, "after": after, "limit": _SNAPSHOT_PAGE_ROWS,
                })
                while rows := cursor.fetchmany(_SNAPSHOT_STEP_ROWS):
                    page_rows += len(rows)
                    last_row = rows[-1]
                    for row in rows:
                        mapped = _row_mapping(row)
                        if mapped["private_path"] is None:
                            continue  # the walk met it; the read leaves it out
                        if (hydrated := _hydrated_file_entry(mapped)) is not None:
                            file_cache[hydrated[0]] = hydrated[1]
                    worked = perf_counter() - started - paused
                    allowed = _SNAPSHOT_FIRST_WAITS_SECONDS + worked - paused
                    paused += foreground_requests.pause(max(0.0, min(_SNAPSHOT_STEP_WAIT_SECONDS, allowed)))
                if page_rows < _SNAPSHOT_PAGE_ROWS:
                    break
                after = _row_mapping(last_row)["walked_path"]
            _LOGGER.info("Scan cache read pages=%d entries=%d paused_ms=%.0f elapsed_ms=%.0f",
                         pages, len(file_cache), paused * 1000, (perf_counter() - started) * 1000)

        relation_views = deserialize_relation_views(snapshot_payload.get("relation_views"))
        return (
            file_cache,
            _float_or_zero(snapshot_payload.get("last_scan")),
            relation_views,
            _float_or_zero(snapshot_payload.get("relations_last_built")),
            None,
        )

    def persist_ordered_cover_selection(
        self, *, track_paths, album_root, expected_album_id, expected_revision,
        mutation_id, references, commit_guard=None, downloads=None, settle_written=None,
    ):
        from music_app.services.ordered_cover_selection import (
            prepare_selection, primary_cover_revision, primary_projection, validate_save_request,
        )

        request = validate_save_request(
            expected_album_id=expected_album_id, expected_revision=expected_revision,
            mutation_id=mutation_id, references=references,
        )
        prior_selections = self.load_cover_selections({expected_album_id})
        if expected_album_id not in prior_selections:
            raise OrderedCoverSelectionConflict("The concrete album is no longer available. Reload and retry.")
        prior = prior_selections[expected_album_id]
        sources = [Path(item["path"]) for item in prior.get("selected_covers", []) if item["kind"] == "local"]
        sources.extend(Path(item["path"]) for item in references if item.get("kind") == "local")
        sources.extend(Path(path) for path in (downloads or {}).values())
        if any(item.get("retain_current") is True for item in references) and prior.get("selected_cover_path"):
            sources.append(Path(prior["selected_cover_path"]))

        def select(scope):
            patch, value = prepare_selection(
                metadata=scope.get("metadata"), expected_revision=expected_revision,
                request=request, references=references, config=self._config,
                album_root=Path(album_root) if album_root is not None else None, track_paths=set(track_paths),
                snapshot=scope.get("cover_candidate_snapshot"),
                configured_roots=scope.get("configured_cover_roots"),
                cover_path=scope.get("cover_path"), album_id=scope["album_id"],
                library_id=scope.get("library_id"), downloads=downloads,
            )
            value["inventory_mutation_revision"] = scope["inventory_mutation_revision"]
            canonical = scope.get("metadata") or {}
            value["cover_revision"] = (
                primary_cover_revision(value["selected_covers"]) if value["changed"] else canonical.get("cover_revision")
            )
            if value["replayed"]:
                cover_path, projection = primary_projection(
                    value["selected_covers"], cover_revision=value["cover_revision"],
                )
                # A replay of an unchanged Save must preserve legacy primary
                # provenance just as its original transaction did. Only recover
                # a primary that the database actually published explicitly.
                value["replay_publication_required"] = (
                    scope.get("cover_path") == cover_path
                    and all(canonical.get(key) == field for key, field in projection.items())
                )
            return CoverMutationEffect(ordered_selection=patch, value=value)

        def guard(commit, effect):
            def commit_result():
                commit()
                return effect.value
            return commit_guard(commit_result)

        def refuse_the_second_artboxs_picture(connection, scope):
            # Owner 2026-12-08: one statement on this connection; a picture already saved here stays allowed.
            from music_app.services.artbox_same_picture import refuse_repeated_picture

            refuse_repeated_picture(
                connection, album_id=scope["album_id"], album_root=album_root, into_first=True,
                chosen=[item.get("path") for item in references if item.get("kind") == "local"],
            )

        result = self.run_cover_mutation(
            track_paths=track_paths, album_root=album_root, source_paths=sources,
            mutate=select, allow_ordered_selection=True, expected_album_id=expected_album_id,
            include_cover_candidates=any(item.get("kind") == "remote" for item in references),
            ordered_reference_save=True, check_scope=refuse_the_second_artboxs_picture,
            validate_cover_roots=bool(downloads) or any(item.get("kind") == "local" for item in references),
            commit_guard=guard if commit_guard else None, settle_written=settle_written,
        )
        return result["value"]

    def run_cover_mutation(
        self, *, track_paths, album_root, source_paths, mutate,
        affected_paths=(), selection_options=None, allow_ordered_selection=False,
        expected_inventory_mutation_revision=None, expected_album_id=None,
        commit_guard=None, reserve_variant_bytes=None, include_cover_candidates=False,
        ordered_reference_save=False, validate_cover_roots=False, check_scope=None, settle_written=None,
    ) -> dict[str, object]:
        """Own one connection from source locks through compensation or commit.

        `source_paths` declares all read/selected local sources; `affected_paths`
        declares files replaced or removed. Ordered metadata is rejected unless
        explicitly allowed for a non-primary effect such as unrelated deletion.
        `settle_written` is (source paths this save wrote, callback): under the locks the callback puts a
        file back that an automatic write replaced meanwhile. Only those files may have changed while waiting.
        No callback may acquire another DB transaction or folder lock. A runtime
        guard receives only commit + the completed effect, never media work.
        """
        from music_app.services.cover_workflow import run_serialized_cover_selection
        from music_app.services.covers import plan_existing_cover_variant

        paths = sorted({str(path).strip() for path in track_paths if str(path).strip()})
        if not paths:
            raise ValueError("Cover selection requires at least one track path.")
        options = dict(selection_options or {})
        _validate_cover_mutation_options(options)
        affected = tuple(Path(path) for path in affected_paths)
        reserved_path = None
        prepared_target = None
        if reserve_variant_bytes is not None:
            if album_root is None or not isinstance(reserve_variant_bytes, bytes):
                raise ValueError("Cover backup planning requires a folder and prepared bytes.")
            prepared_target = PreparedCoverTarget.capture(Path(album_root) / "cover.jpg")
            reserved_path = plan_existing_cover_variant(Path(album_root), reserve_variant_bytes)
            if reserved_path is not None:
                affected = (*affected, reserved_path)
        declared = tuple(dict.fromkeys(Path(path) for path in (*source_paths, *affected)))
        identities = {path: cover_source_keys(path) for path in declared}
        written_paths, settle = settle_written or ((), None)
        written_paths = {Path(path) for path in written_paths} & identities.keys()
        # The album folder lock comes first, then the database locks, in the same order as every other cover
        # writer, so two writers can never wait on each other.
        def locked():
            with self._connect_to_database() as connection:
                connection.execute(_bounded_cover_mutation_inventory_lock_sql())
                _ensure_bootstrap_context(connection)
                identities.update({path: cover_source_keys(path) for path in written_paths})
                for key in sorted(set().union(*identities.values())):
                    connection.execute(
                        "select pg_advisory_xact_lock(hashtextextended(%(source_key)s, 0));",
                        {"source_key": "album-haven:cover-source:" + key},
                    )
                if settle is not None:
                    settle(connection)
                    identities.update({path: cover_source_keys(path) for path in written_paths})
                if any(cover_source_keys(path) != identity for path, identity in identities.items()):
                    raise OrderedCoverSelectionConflict("An image source changed while waiting. Reload and retry.")
                row = _first_row(connection.execute(
                    _load_legacy_cover_mutation_scope_sql(lock=True), {"track_paths": paths},
                ))
                if row is None:
                    raise OrderedCoverSelectionConflict("Album cover selection could not be resolved. Reload and retry.")
                scope = _row_mapping(row)
                if reserve_variant_bytes is not None:
                    scope["reserved_cover_variant_path"] = reserved_path
                if expected_album_id is not None and scope.get("album_id") != expected_album_id:
                    raise OrderedCoverSelectionConflict("Album identity changed while artwork was prepared. Reload and retry.")
                if expected_inventory_mutation_revision is not None and _load_inventory_mutation_revision(connection) != int(expected_inventory_mutation_revision):
                    raise ScanCachePublicationSuperseded("Inventory changed while cover selection was prepared.")
                metadata = scope.get("metadata")
                metadata = metadata if isinstance(metadata, Mapping) else {}
                if "selected_covers" in metadata:
                    try:
                        project_selected_cover_metadata(metadata)
                    except ValueError as exc:
                        raise OrderedCoverSelectionConflict("The saved cover selection is invalid. Reload this album.") from exc
                    if not allow_ordered_selection:
                        raise OrderedCoverSelectionConflict("Reload this album and use the full cover selection to change its artwork.")
                blocked = _cover_mutation_blocked(metadata, options)
                if blocked:
                    return {"album_rows_updated": 0, "track_file_rows_updated": 0, blocked: True}

                if validate_cover_roots:
                    from music_app.services.library_roots import load_library_root_settings, _roots_with_category
                    # Read once on this connection: a source check never opens another (see the docstring).
                    root_settings = load_library_root_settings(self._config, connection=connection)
                    scope["configured_cover_roots"] = _roots_with_category(root_settings)
                if ordered_reference_save:
                    scope["inventory_mutation_revision"] = _load_inventory_mutation_revision(connection)
                if check_scope is not None:
                    check_scope(connection, scope)  # on this connection, before any write
                if include_cover_candidates:
                    scope["cover_candidate_snapshot"] = _row_mapping(_first_row(connection.execute(
                        _load_ordered_cover_candidates_sql(), {"album_id": scope["album_id"]},
                    )))

                def perform():
                    effect = None
                    committed = False
                    commit_uncertain = False
                    media_started = False
                    result = {}
                    try:
                        # Revalidate aliases after any process-local folder wait too.
                        if any(cover_source_keys(path) != identity for path, identity in identities.items()):
                            raise OrderedCoverSelectionConflict("An image source changed while waiting. Reload and retry.")
                        if reserve_variant_bytes is not None and plan_existing_cover_variant(Path(album_root), reserve_variant_bytes) != reserved_path:
                            raise OrderedCoverSelectionConflict("The image backup destination changed while waiting. Retry the selection.")
                        if affected:
                            # Only the albums whose saved sources match these files, by key (migration 0381).
                            owners = [_row_mapping(row) for row in load_source_owners(connection, affected)]
                            assert_ordered_sources_untouched(owners, affected)
                        if prepared_target is not None:
                            prepared_target.revalidate()
                        media_started = True
                        effect = mutate(scope)
                        if not isinstance(effect, CoverMutationEffect):
                            raise TypeError("Cover mutation must return a structured effect.")
                        if effect.ordered_selection is not None:
                            if effect.selection is not None or affected or not allow_ordered_selection:
                                raise ValueError("Reference Save cannot include a physical media mutation.")
                            for item in effect.ordered_selection["selected_covers"]:
                                if item["kind"] == "local" and not any(
                                    cover_source_keys(Path(item["path"])) & cover_source_keys(path) for path in declared
                                ):
                                    raise OrderedCoverSelectionConflict("The saved source set changed. Reload and retry.")
                            from music_app.services.ordered_cover_selection import primary_projection
                            cover_path, projection = primary_projection(
                                effect.ordered_selection["selected_covers"], cover_revision=effect.value.get("cover_revision"),
                            )
                            if not effect.value["changed"]:
                                cover_path, projection = scope.get("cover_path"), {}
                            updated = _first_row(connection.execute(_persist_ordered_cover_selection_sql(), {
                                "album_id": scope["album_id"],
                                "expected_revision": metadata.get("selected_covers_revision", 0),
                                "cover_path": cover_path,
                                "metadata": _jsonb({**projection, **effect.ordered_selection}),
                            }))
                            if updated is None:
                                raise OrderedCoverSelectionConflict("The cover selection changed. Reload and retry.")
                            if effect.value["changed"]:
                                connection.execute(_synchronize_album_cover_file_entries_sql(by_album_ids=True), {
                                    "album_ids": [scope["album_id"]], "active_paths": [],
                                    "cover_inherited_from_structural_edit": False,
                                })
                        if effect.selection is not None:
                            if "selected_covers" in metadata:
                                raise OrderedCoverSelectionConflict("A physical deletion cannot change an ordered selection.")
                            selection = {**options, **effect.selection}
                            selected = selection.get("selected_cover_path")
                            if selected is not None:
                                selected_keys = cover_source_keys(Path(selected))
                                if not any(selected_keys & cover_source_keys(path) for path in declared):
                                    raise ValueError("The selected cover was not declared before source locking.")
                            result = self._persist_cover_selection_in_connection(
                                connection, track_paths=set(paths), **selection,
                            )
                            if result.get("blocked_by_user_selection") or result.get("blocked_by_expected_cover_state"):
                                raise OrderedCoverSelectionConflict("Cover selection changed before persistence.")
                        ordered_changed = effect.ordered_selection is not None and effect.value["changed"]
                        # A single-cover write increments the revision and records its album itself (0322).
                        if effect.selection is None and (affected or ordered_changed):
                            connection.execute(_increment_cover_mutation_revision_sql())
                            # Recorded like a single-cover write (0322): a scan running meanwhile adopts this album's
                            # new cover instead of publishing what it read, and an ordered Save is the user's save.
                            record_album_cover_changes(
                                connection, [scope["album_id"]], accepted_order="now" if ordered_changed else None,
                            )

                        def commit():
                            nonlocal committed, commit_uncertain
                            if committed:
                                raise RuntimeError("Cover mutation commit was invoked more than once.")
                            try:
                                connection.commit()
                            except BaseException as exc:
                                status = getattr(getattr(connection, "info", None), "transaction_status", None)
                                # psycopg TransactionStatus INTRANS=2 / INERROR=3:
                                # the transaction is still open, so it did not commit.
                                if status not in (2, 3):
                                    commit_uncertain = True
                                    raise CoverMutationCommitUncertainError(effect) from exc
                                raise
                            committed = True

                        if commit_guard is not None:
                            commit_guard(commit, effect)
                            if not committed:
                                raise RuntimeError("Cover mutation guard did not commit.")
                        else:
                            commit()
                        if effect.complete is not None:
                            effect.complete()
                        return {**result, "value": effect.value, "selection": effect.selection}
                    except BaseException as exc:
                        if commit_uncertain:
                            raise
                        if committed:
                            raise CoverMutationFinalizationError(effect) from exc
                        if effect is not None and effect.rollback is not None:
                            effect.rollback()
                        if media_started and prepared_target is not None:
                            prepared_target.restore_compensated_timestamps()
                        raise

                return perform()

        return run_serialized_cover_selection(Path(album_root), locked) if album_root is not None else locked()

    def persist_cover_selection(self, **options) -> dict[str, object]:
        """Commit one album's cover selection over its own new connection."""
        return self._persist_cover_selection(self._connect_to_database, **options)

    def persist_cover_selection_in_shared_transaction(self, **options) -> dict[str, object]:
        """Commit one album's cover selection as one transaction on the cover
        run's shared connection (see `shared_scan_cache_connection`)."""
        shared = _SHARED_CONNECTION.get()
        if shared is None or shared.database_url != self._database_url:
            raise RuntimeError("Cover selections in a cover run commit through the run's shared connection.")
        return self._persist_cover_selection(shared.transaction, **options)

    def _persist_cover_selection(
        self,
        open_transaction: Callable[[], Any],
        *,
        track_paths: set[str],
        selected_cover_path: Path | None,
        selected_local_cover_source_path: Path | None = None,
        cover_revision: str | None = None,
        remote_cover_url: str | None = None,
        remote_cover_thumbnail_url: str | None = None,
        remote_cover_source: str | None = None,
        remote_cover_source_label: str | None = None,
        remote_cover_album_url: str | None = None,
        remote_cover_width: int | None = None,
        remote_cover_height: int | None = None,
        cover_selection_origin: str | None = None,
        explicit_selection: bool = False,
        reject_if_explicit_selection: bool = False,
        local_cover_width: int | None = None,
        local_cover_height: int | None = None,
        reject_if_user_controlled: bool = False,
        reject_if_mixed_album_folder: bool = False,
        replaced_cover_paths: tuple[str, ...] = (),
        replacement_is_same_art: bool = False,
        clear_selection: bool = False,
        expected_cover_selection_origin: str | None = None,
        expected_cover_revision: str | None = None,
        expected_cover_state: tuple[str | None, str | None] | None = None,
        expected_inventory_mutation_revision: int | None = None,
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
        prepare_selection: Callable[[Any], object] | None = None,
        automatic_file_write: bool = False,
        accepted_order: int | Literal["now"] | None = None,
        cover_file_written: bool = False,
        caller_transaction: bool = False,
    ) -> dict[str, object]:
        normalized_track_paths = sorted(
            {str(path or "").strip() for path in track_paths if str(path or "").strip()}
        )
        if not normalized_track_paths:
            raise ValueError("Cover selection requires at least one track path.")
        normalized_origin = str(cover_selection_origin or "").strip().casefold() or None
        if normalized_origin is not None and normalized_origin not in {"user", "automatic"}:
            raise ValueError("cover_selection_origin must be 'user' or 'automatic'.")
        if explicit_selection and normalized_origin != "user":
            raise ValueError("Explicit cover selection requires user ownership.")
        if reject_if_user_controlled and normalized_origin != "automatic":
            raise ValueError("Only automatic cover persistence may reject user-controlled albums.")
        normalized_expected_origin = str(
            expected_cover_selection_origin or ""
        ).strip().casefold() or None
        normalized_expected_revision = str(expected_cover_revision or "").strip() or None
        if normalized_expected_origin is not None and normalized_expected_origin not in {
            "user",
            "automatic",
        }:
            raise ValueError("expected_cover_selection_origin must be 'user' or 'automatic'.")
        if expected_cover_state is not None:
            if expected_cover_selection_origin is not None or expected_cover_revision is not None:
                raise ValueError("Explicit expected cover state cannot be combined with legacy expected fields.")
            if (
                not isinstance(expected_cover_state, tuple)
                or len(expected_cover_state) != 2
                or any(value is not None and not isinstance(value, str) for value in expected_cover_state)
            ):
                raise ValueError("Explicit expected cover state requires a pair of nullable strings.")
            normalized_expected_origin = (expected_cover_state[0] or "").strip().casefold()
            normalized_expected_revision = (expected_cover_state[1] or "").strip()
            if normalized_expected_origin not in {"", "user", "automatic"}:
                raise ValueError("Expected cover selection origin must be empty, 'user' or 'automatic'.")
        elif (normalized_expected_origin is None) != (normalized_expected_revision is None):
            raise ValueError(
                "Expected cover state requires both selection origin and cover revision."
            )
        if reject_if_explicit_selection and expected_cover_state is None and normalized_expected_origin is None:
            raise ValueError("Rejecting explicit selections requires an expected cover state.")
        has_local_dimensions = local_cover_width is not None or local_cover_height is not None
        if has_local_dimensions and (
            type(local_cover_width) is not int or type(local_cover_height) is not int
            or local_cover_width <= 0 or local_cover_height <= 0
            or selected_cover_path is None or clear_selection
        ):
            raise ValueError("Local cover dimensions require a selected local image and two positive integers.")
        resolved_cover_path = Path(selected_cover_path) if selected_cover_path is not None else None
        resolved_source_path = (
            Path(selected_local_cover_source_path)
            if selected_local_cover_source_path is not None
            else None
        )
        normalized_remote_url = str(remote_cover_url or "").strip() or None
        if clear_selection and (resolved_cover_path is not None or normalized_remote_url is not None):
            raise ValueError("Clearing a cover selection cannot include a replacement cover.")
        if resolved_cover_path is None and normalized_remote_url is None and not clear_selection:
            raise ValueError("Cover selection requires a local path or linked remote URL.")
        if resolved_cover_path is not None and normalized_remote_url is not None:
            raise ValueError("Cover selection cannot persist local and linked remote covers together.")
        if resolved_source_path is not None and (
            resolved_cover_path is None or normalized_remote_url is not None or clear_selection
        ):
            raise ValueError("A selected local cover source requires a selected local cover.")
        if resolved_cover_path is not None and not cover_revision:
            from music_app.services.cover_workflow import cover_revision_for_path

            cover_revision = cover_revision_for_path(resolved_cover_path)
        linked_remote = normalized_remote_url is not None
        remote_params = (
            {
                "remote_cover_url": normalized_remote_url,
                "remote_cover_thumbnail_url": str(remote_cover_thumbnail_url or "").strip() or normalized_remote_url,
                "remote_cover_source": str(remote_cover_source or "").strip() or None,
                "remote_cover_source_label": str(remote_cover_source_label or "").strip() or None,
                "remote_cover_album_url": str(remote_cover_album_url or "").strip() or None,
                "remote_cover_width": int(remote_cover_width) if remote_cover_width is not None else None,
                "remote_cover_height": int(remote_cover_height) if remote_cover_height is not None else None,
            }
            if linked_remote
            else {}
        )
        with open_transaction() as connection:
            if not caller_transaction:
                connection.execute(_inventory_publication_advisory_lock_sql(caller="cover_write"))
                _ensure_bootstrap_context(connection)

            def settle() -> None:
                # A blocked write keeps what it settled before the block; a caller's transaction
                # (run_cover_mutation) commits or rolls back itself.
                if not caller_transaction:
                    connection.commit()

            if (
                expected_inventory_mutation_revision is not None
                and _load_inventory_mutation_revision(connection)
                != int(expected_inventory_mutation_revision)
            ):
                raise ScanCachePublicationSuperseded(
                    "Inventory changed while cover selection was prepared."
                )
            # Newest accepted save wins (0322). "now": a user's save accepted here, under the lock.
            from music_app.services.user_cover_choice import NewerCoverSaveApplied, claim_cover_file

            if accepted_order not in (None, "now") and _row_mapping(_first_row(connection.execute(
                _newer_album_cover_save_sql(),
                {"track_paths": normalized_track_paths, "accepted_order": int(accepted_order)},
            ))).get("newer"):
                raise NewerCoverSaveApplied()  # the album already shows a pick accepted after this one
            if accepted_order is not None and cover_file_written and resolved_cover_path is not None:
                # The save wrote this file before it waited: a newer accepted pick of the file keeps its bytes.
                accepted_order, newer_claim = claim_cover_file(
                    connection, resolved_cover_path, None if accepted_order == "now" else int(accepted_order),
                )
                if newer_claim:
                    raise NewerCoverSaveApplied()
            written_back_album_ids: tuple[int, ...] = ()
            if prepare_selection is not None:
                # A user save settles the image it read before it waited; it names the albums it wrote back.
                written_back_album_ids = tuple(prepare_selection(connection) or ())
            # Read here, under the publication lock: a targeted run's file cache never holds the folder's other album.
            if reject_if_mixed_album_folder and _row_mapping(_first_row(connection.execute(
                _mixed_album_folder_sql(), {"track_paths": normalized_track_paths},
            ))).get("mixed"):
                settle()
                return {
                    "album_rows_updated": 0,
                    "track_file_rows_updated": 0,
                    "blocked_by_mixed_album_folder": True,
                }
            # Owner rule: different art never replaces a user's choice, and no art replaces another album's.
            if replaced_cover_paths:
                choices = _row_mapping(_first_row(connection.execute(_user_cover_choices_sql(), {
                    "track_paths": normalized_track_paths, "cover_paths": list(replaced_cover_paths),
                })))
                if choices.get("another_albums_choice") or (
                    choices.get("own_second_artbox") and not replacement_is_same_art
                ):
                    settle()
                    return {
                        "album_rows_updated": 0,
                        "track_file_rows_updated": 0,
                        "blocked_by_user_selection": True,
                    }
            expected_cover_state_guard = expected_cover_state is not None or normalized_expected_origin is not None
            increments_after_update = reject_if_user_controlled or expected_cover_state_guard
            if not increments_after_update:
                connection.execute(_increment_cover_mutation_revision_sql())
            result_row = _first_row(
                connection.execute(
                    _persist_local_cover_selection_sql(
                        include_origin=normalized_origin is not None,
                        include_linked_remote=linked_remote,
                        include_expected_cover_state=expected_cover_state_guard,
                        include_clear_selection=clear_selection,
                        include_explicit_selection=explicit_selection,
                        include_reject_explicit_selection=reject_if_explicit_selection,
                        include_local_dimensions=has_local_dimensions,
                        include_selected_local_source=resolved_source_path is not None,
                        include_automatic_write=automatic_file_write,
                    ),
                    {
                        "track_paths": normalized_track_paths,
                        # The changed rows carry the cover revision this write produces
                        # (current, plus the increment that follows a guarded update), so
                        # a scan saving meanwhile keeps this newer cover (save_snapshot).
                        # The advisory lock above orders cover writes.
                        "cover_revision_after_write_offset": int(increments_after_update),
                        "selected_cover_path": str(resolved_cover_path) if resolved_cover_path else None,
                        "selected_local_cover_source_path": (
                            str(resolved_source_path) if resolved_source_path else None
                        ),
                        "cover_revision": str(cover_revision) if cover_revision else None,
                        **({"local_cover_width": local_cover_width, "local_cover_height": local_cover_height} if has_local_dimensions else {}),
                        **remote_params,
                        **(
                            {
                                "expected_cover_selection_origin": normalized_expected_origin,
                                "expected_cover_revision": normalized_expected_revision,
                            }
                            if expected_cover_state_guard
                            else {}
                        ),
                        **(
                            {
                                "cover_selection_origin": normalized_origin,
                                "reject_if_user_controlled": bool(reject_if_user_controlled),
                            }
                            if normalized_origin is not None
                            else {}
                        ),
                    },
                )
            )
            result = _row_mapping(result_row)
            if result.get("blocked_by_ordered_selection"):
                raise OrderedCoverSelectionConflict(
                    "This album has an ordered cover selection and cannot be changed by a single-cover writer."
                )
            input_path_count = int(result.get("input_path_count") or 0)
            resolved_path_count = int(result.get("resolved_path_count") or 0)
            selected_album_count = int(result.get("selected_album_count") or 0)
            album_track_file_count = int(result.get("album_track_file_count") or 0)
            album_rows_updated = int(result.get("album_rows_updated") or 0)
            track_file_rows_updated = int(result.get("track_file_rows_updated") or 0)
            blocked_by_user_selection = bool(result.get("blocked_by_user_selection"))
            blocked_by_expected_cover_state = bool(
                result.get("blocked_by_expected_cover_state")
            )
            if blocked_by_user_selection:
                # A guarded automatic cover write must never run when the
                # persisted user-selection check rejected this transaction.
                settle()
                return {
                    "album_rows_updated": 0,
                    "track_file_rows_updated": 0,
                    "blocked_by_user_selection": True,
                }
            if blocked_by_expected_cover_state:
                settle()
                return {
                    "album_rows_updated": 0,
                    "track_file_rows_updated": 0,
                    "blocked_by_expected_cover_state": True,
                }
            if increments_after_update:
                connection.execute(_increment_cover_mutation_revision_sql())
            if (
                input_path_count != len(normalized_track_paths)
                or resolved_path_count != input_path_count
                or selected_album_count != 1
                or album_rows_updated != 1
                or album_track_file_count < resolved_path_count
                or track_file_rows_updated != album_track_file_count
            ):
                failure = CoverSelectionWithoutAlbum if selected_album_count == 0 else RuntimeError
                raise failure(
                    "Targeted cover persistence did not update the complete selected album inventory."
                    f" expected_path_count={len(normalized_track_paths)}"
                    f" input_path_count={input_path_count}"
                    f" resolved_path_count={resolved_path_count}"
                    f" selected_album_count={selected_album_count}"
                    f" album_track_file_count={album_track_file_count}"
                    f" album_rows_updated={album_rows_updated}"
                    f" track_file_rows_updated={track_file_rows_updated}"
                )
            record_album_cover_changes(connection, written_back_album_ids)
            record_album_cover_changes(connection, track_paths=normalized_track_paths, accepted_order=accepted_order)
            if commit_guard is not None:
                commit_guard(connection.commit)
        return {
            "album_rows_updated": album_rows_updated,
            "track_file_rows_updated": track_file_rows_updated,
        }

    def _persist_cover_selection_in_connection(self, connection: Any, **options) -> dict[str, object]:
        """One album's single cover selection written inside a cover mutation's transaction
        (run_cover_mutation), which already holds its locks and commits or rolls back."""
        return self._persist_cover_selection(lambda: nullcontext(connection), caller_transaction=True, **options)

    def _persist_blank_album_tag_edit(
        self,
        *,
        normalized_paths: list[str],
        previous_entries: dict[str, dict[str, object]],
        updated_file_entries: dict[str, dict[str, object]],
        commit_guard: Callable[[Callable[[], object]], object] | None,
        before_commit: Callable[[Any], object] | None,
        rebuild_relation_projection: bool,
        blank_album_evidence: Callable[[set[str]], Mapping[str, dict[str, object]]] | None,
        delta_fields_by_path=None,
        identity_repairs_by_path=None,
        vacated_album_moves: list[tuple[int, int | None]] | None = None,
    ) -> dict[str, object]:
        # Membership is kept only on sibling evidence: every entry sharing an
        # edited track's album container, the edited tracks' own entries updated.
        # The caller's loaded inventory serves when it holds them; otherwise the store does
        # (a runtime that defers scan-cache hydration holds no entries, FTC-NON-ALBUM-013).
        sibling_entries = (
            blank_album_evidence(set(normalized_paths))
            if blank_album_evidence is not None
            else {}
        ) or self.load_file_entries(set(normalized_paths), include_siblings=True)
        evidence = {**sibling_entries, **updated_file_entries}
        retain_album_membership = _retains_blank_album_membership(
            normalized_paths, previous_entries, updated_file_entries, evidence,
        )
        delta_fields = delta_fields_by_path or _structural_changed_fields(previous_entries, updated_file_entries)
        identity_repairs = identity_repairs_by_path or {}
        input_rows = [
            {
                "private_path": path,
                "file_entry": {
                    **_structural_file_entry_delta(
                        previous_entries[path],
                        updated_file_entries[path],
                        required_fields=delta_fields[path],
                    ),
                    **identity_repairs.get(path, {}),
                    # Album membership can be detached either by clearing TALB
                    # or by applying a non-album exception. Persist the current
                    # Album value explicitly so the scan-cache metadata remains
                    # accurate while local_tracks.album_id is null.
                    "album": str(
                        updated_file_entries[path].get("album") or ""
                    ),
                },
            }
            for path in normalized_paths
        ]
        with self._connect_to_database() as connection:
            connection.execute(_inventory_publication_advisory_lock_sql(caller="tag_edit"))
            connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
            _assert_ordered_cover_structural_identity_preserved(
                connection, changed_paths=normalized_paths,
                retain_album_membership=retain_album_membership,
            )
            from music_app.services.gallery_projection_postgres import gallery_projection_context
            gallery_context_before = gallery_projection_context(connection)
            result = _row_mapping(_first_row(connection.execute(
                _persist_blank_album_tag_edit_sql(),
                {
                    "changed_paths": normalized_paths,
                    "input_rows": _jsonb(input_rows),
                    "retain_album_membership": retain_album_membership,
                    "source": _SOURCE,
                },
            )))
            input_path_count = int(result.get("input_path_count") or 0)
            resolved_path_count = int(result.get("resolved_path_count") or 0)
            source_album_count = int(result.get("source_album_count") or 0)
            source_album_track_file_count = int(result.get("source_album_track_file_count") or 0)
            track_rows_updated = int(result.get("track_rows_updated") or 0)
            track_file_rows_updated = int(result.get("track_file_rows_updated") or 0)
            inventory_mutation_revision = int(result.get("inventory_mutation_revision") or 0)
            destination_album_id = int(result.get("destination_album_id") or result.get("source_album_id") or 0)
            if input_path_count != len(normalized_paths) or resolved_path_count != input_path_count:
                raise RuntimeError("Structural tag persistence must resolve every changed path.")
            if source_album_count > 1 or (
                source_album_count == 1
                and source_album_track_file_count < input_path_count
            ):
                raise RuntimeError("Structural tag persistence requires one source album.")
            if (
                track_rows_updated != int(result.get("resolved_track_count") or input_path_count)
                or track_file_rows_updated != input_path_count
                or inventory_mutation_revision < 1
            ):
                raise RuntimeError("Targeted blank Album persistence did not update the selected inventory.")
            inventory_mutation_revision = max(inventory_mutation_revision,
                _persist_additional_track_tags(connection, self._build_albums, normalized_paths,
                    previous_entries, updated_file_entries, delta_fields))
            committed_relation_state = (
                _patch_structural_relation_projection(
                    connection,
                    config=self._config,
                    expected_gallery_generation=(gallery_context_before or {}).get("generation"),
                    affected_album_ids=(int(result.get("source_album_id") or 0), destination_album_id),
                    previous_entries=previous_entries,
                    updated_entries={
                        path: updated_file_entries[path]
                        for path in normalized_paths
                    },
                    source_album_vacated=(
                        source_album_count == 1
                        and source_album_track_file_count == input_path_count
                    ),
                )
                if rebuild_relation_projection
                else None
            )
            source_album_id = int(result.get("source_album_id") or 0)
            if source_album_id and not retain_album_membership:
                # Blanked tracks leave for Loose Tracks: the row they emptied goes with them, unless it holds a
                # user decision (the scan's own rule, in the same transaction; a multi-group save's last group).
                if vacated_album_moves is None:
                    retire_vacated_local_albums(connection, [(source_album_id, None)])
                else:
                    vacated_album_moves.append((source_album_id, None))
            if before_commit is not None:
                before_commit(connection)
            if commit_guard is not None:
                with persistence_stage("commit"):
                    commit_guard(connection.commit)

        persistence_result: dict[str, object] = {
            "album_rows_updated": 0,
            "destination_album_id": destination_album_id,
            "track_rows_updated": track_rows_updated,
            "track_file_rows_updated": track_file_rows_updated,
            "inventory_mutation_revision": inventory_mutation_revision,
            "retained_album_membership": retain_album_membership,
        }
        if committed_relation_state is not None:
            persistence_result.update(committed_relation_state)
        return persistence_result

    def _detached_album_restore_projection(
        self,
        updated_entries: dict[str, dict[str, object]],
    ) -> object:
        # Restoration resolves the selected owner without persisted release splits.
        return _structural_destination_album_projection(
            self._build_albums, updated_entries, frozenset({"album"}),
        )

    def _persist_detached_album_restore(
        self,
        *,
        normalized_paths: list[str],
        previous_entries: dict[str, dict[str, object]],
        updated_entries: dict[str, dict[str, object]],
        commit_guard: Callable[[Callable[[], object]], object] | None,
        before_commit: Callable[[Any], object] | None,
        rebuild_relation_projection: bool,
        delta_fields_by_path=None,
        identity_repairs_by_path=None,
    ) -> dict[str, object]:
        destination_album = self._detached_album_restore_projection(updated_entries)
        destination_album_key = str(
            getattr(destination_album, "key", "") or ""
        ).strip()
        if not destination_album_key:
            raise RuntimeError(
                "Structural tag persistence could not derive the destination album key."
            )
        (
            artist_rows,
            album_rows,
            featured_artist_rows,
            _track_rows,
            _track_file_rows,
        ) = _inventory_rows_from_albums(
            updated_entries,
            [destination_album],
        )
        delta_fields = delta_fields_by_path or _structural_changed_fields(previous_entries, updated_entries)
        identity_repairs = identity_repairs_by_path or {}
        input_rows = [
            {
                "private_path": path,
                "file_entry": {**_structural_file_entry_delta(
                    previous_entries[path],
                    updated_entries[path],
                    required_fields=delta_fields[path],
                ), **identity_repairs.get(path, {})},
            }
            for path in normalized_paths
        ]
        if len(album_rows) != 1 or len(input_rows) != len(normalized_paths):
            raise RuntimeError(
                "Detached Album restoration did not project the complete selected inventory."
            )

        committed_relation_state: dict[str, object] | None = None
        with self._connect_to_database() as connection:
            connection.execute(_inventory_publication_advisory_lock_sql(caller="tag_edit"))
            connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
            _assert_ordered_cover_structural_identity_preserved(
                connection, changed_paths=normalized_paths,
                destination_album=destination_album,
            )
            from music_app.services.gallery_projection_postgres import gallery_projection_context
            gallery_context_before = gallery_projection_context(connection)
            for row in artist_rows:
                connection.execute(_upsert_local_artist_sql(preserve_existing_identity=True), row)
            _execute_semantic_local_album_key_adoptions(connection, album_rows)
            for row in album_rows:
                connection.execute(_upsert_local_album_sql(), row)
            for row in featured_artist_rows:
                connection.execute(_upsert_local_album_featured_artist_sql(), row)
            result = _row_mapping(_first_row(connection.execute(
                _finalize_detached_album_restore_sql(),
                {
                    "changed_paths": normalized_paths,
                    "input_rows": _jsonb(input_rows),
                    "destination_album_key": destination_album_key,
                    "source": _SOURCE,
                },
            )))
            input_path_count = int(result.get("input_path_count") or 0)
            resolved_path_count = int(result.get("resolved_path_count") or 0)
            destination_album_count = int(
                result.get("destination_album_count") or 0
            )
            track_rows_updated = int(result.get("track_rows_updated") or 0)
            track_file_rows_updated = int(
                result.get("track_file_rows_updated") or 0
            )
            inventory_mutation_revision = int(
                result.get("inventory_mutation_revision") or 0
            )
            destination_album_id = int(result.get("destination_album_id") or 0)
            if (
                input_path_count != len(normalized_paths)
                or resolved_path_count != input_path_count
                or destination_album_count != 1
                or track_rows_updated != int(result.get("resolved_track_count") or input_path_count)
                or track_file_rows_updated != input_path_count
                or inventory_mutation_revision < 1
                or destination_album_id < 1
            ):
                raise RuntimeError(
                    "Detached Album restoration did not update the complete album inventory."
                )
            merged_albums = _execute_semantic_local_album_reconciliation(
                connection,
                target_album_ids=(destination_album_id,),
            )
            if destination_album_id in merged_albums:
                destination_album_id = int(merged_albums[destination_album_id]["canonical_album_id"])
            retired_album_keys = sorted(str(merged["redundant_album_key"]) for merged in merged_albums.values())
            inventory_mutation_revision = max(inventory_mutation_revision,
                _persist_additional_track_tags(connection, self._build_albums, normalized_paths,
                    previous_entries, updated_entries, delta_fields))
            committed_relation_state = (
                _patch_structural_relation_projection(
                    connection,
                    config=self._config,
                    expected_gallery_generation=(gallery_context_before or {}).get("generation"),
                    affected_album_ids=(int(result.get("source_album_id") or 0), destination_album_id),
                    previous_entries=previous_entries,
                    updated_entries=updated_entries,
                    source_album_vacated=False,
                )
                if rebuild_relation_projection
                else None
            )
            if before_commit is not None:
                before_commit(connection)
            if commit_guard is not None:
                with persistence_stage("commit"):
                    commit_guard(connection.commit)

        persistence_result: dict[str, object] = {
            "album_rows_updated": 1,
            "destination_album_id": destination_album_id,
            "track_rows_updated": track_rows_updated,
            "track_file_rows_updated": track_file_rows_updated,
            "inventory_mutation_revision": inventory_mutation_revision,
            "retained_album_membership": False,
        }
        if retired_album_keys:
            persistence_result["retired_album_keys"] = retired_album_keys
        if committed_relation_state is not None:
            persistence_result.update(committed_relation_state)
        return persistence_result

    def persist_structural_tag_edit(self, *, changed_paths, previous_file_entries,
            updated_file_entries, changed_field_names, commit_guard=None,
            before_commit=None, rebuild_relation_projection=False, blank_album_evidence=None):
        result = self._persist_structural_tag_edit_transaction(changed_paths=changed_paths,
            previous_file_entries=previous_file_entries, updated_file_entries=updated_file_entries,
            changed_field_names=changed_field_names, commit_guard=commit_guard,
            before_commit=before_commit, rebuild_relation_projection=rebuild_relation_projection,
            blank_album_evidence=blank_album_evidence)
        try:
            from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
            with persistence_stage("gallery_refresh_scheduling"):
                # The journal's owner drains what the save left (R3): it realigns a header behind the
                # journal's floor itself, then publishes the albums kept for it.
                queue_journaled_relation_drain(self._config, connect=self._connect, **replay_connect_options(self._connect))
        except Exception:
            _LOGGER.exception("Unable to schedule scoped gallery refresh after tag edit")
        return result

    def _persist_structural_tag_edit_transaction(self, *, changed_paths, previous_file_entries,
            updated_file_entries, changed_field_names, commit_guard=None,
            before_commit=None, rebuild_relation_projection=False, blank_album_evidence=None):
        previous_file_entries = {path: dict(previous_file_entries[path]) for path in changed_paths
                                 if isinstance(previous_file_entries.get(path), dict)}
        updated_file_entries = {path: dict(updated_file_entries[path]) for path in changed_paths
                                if isinstance(updated_file_entries.get(path), dict)}
        # Every save path below runs this once on this connection, as its last work before
        # the commit: after any relation patch, so after any stray ownership it moved.
        caller_before_commit = before_commit

        def before_commit(connection):
            from music_app.services.saved_duplicate_results import write_saved_duplicate_results

            write_saved_duplicate_results(connection, self._config)
            if "album" in changed_field_names and _edit_tags_save.get():
                # The user's own save set these titles: the typo rule never joins them again (0494).
                from music_app.services.user_titled_albums import record_titles_set_by_a_save

                with persistence_stage("titles"):
                    record_titles_set_by_a_save(connection, previous_file_entries, updated_file_entries,
                                                account_id=_edit_save_actor.get())
            if caller_before_commit is not None:
                with persistence_stage("hook"):
                    caller_before_commit(connection)

        with _commit_timed(self._connect_to_database()) as connection:
            with persistence_stage("inventory_lock_wait"):
                _take_inventory_lock_for_a_save(connection)
            if isinstance(caller_before_commit, SaveTransactionHook):
                with persistence_stage("hook"):
                    caller_before_commit.after_inventory_lock(connection)
            with persistence_stage("edit_grouping"):
                _partition_edited_physical_copies(connection, changed_paths, previous_file_entries,
                                                 updated_file_entries, apply=True)
                groups, source_ids, source_keys, delta_fields, identity_repairs = _structural_tag_edit_groups(
                    connection, changed_paths, previous_file_entries, updated_file_entries, changed_field_names)
            scoped = PostgresScanCacheAdapter(self._config, connect=lambda _url: nullcontext(connection),
                                             build_albums=self._build_albums)
            if len(groups) <= 1:
                return scoped._persist_structural_tag_edit_group(
                    changed_paths=changed_paths, previous_file_entries=previous_file_entries,
                    updated_file_entries=updated_file_entries, changed_field_names=changed_field_names,
                    commit_guard=commit_guard, before_commit=before_commit,
                    rebuild_relation_projection=rebuild_relation_projection, delta_fields_by_path=delta_fields,
                    identity_repairs_by_path=identity_repairs, blank_album_evidence=blank_album_evidence)
            from music_app.services.gallery_projection_postgres import gallery_projection_context
            connection.execute(relation_projection_advisory_lock_sql())
            baseline = gallery_projection_context(connection)
            base_revision = int(_row_mapping(_first_row(connection.execute(
                _load_inventory_mutation_revision_sql()))).get("inventory_mutation_revision") or 0)
            results = []
            inherited_destination_ids = set()
            # A group that moves a whole source album carries its Cover Look Up cards, as a one-group save does.
            # Whole is judged before any group moves a file (a later group of a split album would otherwise see
            # its remainder as whole); the cards are rebound after the last group, with the final tracks.
            whole_source_groups = _whole_source_album_groups(connection, groups)
            cover_lookup_rebinds = []
            vacated_album_moves = []
            for index, paths in enumerate(groups):
                group_fields = set(changed_field_names) & set().union(*(delta_fields[path] for path in paths))
                result = scoped._persist_structural_tag_edit_group(
                    changed_paths=set(paths),
                    previous_file_entries={path: previous_file_entries[path] for path in paths},
                    updated_file_entries={path: updated_file_entries[path] for path in paths},
                    changed_field_names=group_fields, commit_guard=lambda _commit: None,
                    rebuild_relation_projection=False, rebind_cover_lookup_tasks=index in whole_source_groups,
                    cover_lookup_rebinds=cover_lookup_rebinds, vacated_album_moves=vacated_album_moves,
                    pending_file_entries=updated_file_entries, delta_fields_by_path=delta_fields,
                    unchanged_group=not group_fields, identity_repairs_by_path=identity_repairs,
                    blank_album_evidence=blank_album_evidence)
                results.append(result)
                if result.get("cover_inherited_from_structural_edit") and result.get("inserted_destination_album"):
                    inherited_destination_ids.add(int(result["destination_album_id"]))
            # An album this save makes or renames was not there under its name: it holds no songs of its own, so
            # the albums emptied into it end, and their notifications and ratings go with their songs.
            named_anew = {int(result["destination_album_id"]) for result in results if (
                result.get("inserted_destination_album")
                or result.get("source_album_id") == result.get("destination_album_id")
                and result.get("source_album_key") != result.get("destination_album_key"))}
            joined_rebinds = []
            for rebind in cover_lookup_rebinds:
                joined_album_id = rebind.pop("joined_album_id")
                if joined_album_id is None or joined_album_id in named_anew:
                    connection.execute(_rebind_cover_lookup_tasks_after_structural_edit_sql(), rebind)
                else:
                    joined_rebinds.append(rebind)
            # Every move is given, as an album's tracks may have gone to several; none is, where no group emptied an
            # album. A group whose tracks leave for Loose Tracks does not say whether it did.
            if any(result.get("retired_album_keys") or "retained_album_membership" in result for result in results):
                # The files are named only where an album that was there under its name took them; songs that stay
                # in their album join none.
                with persistence_stage("vacated_albums"):
                    emptied = read_emptied_albums(connection, vacated_album_moves, moved_paths=[
                        path for paths, result in zip(groups, results) for path in paths
                        if result.get("source_album_id") != result.get("destination_album_id")
                        and int(result["destination_album_id"]) not in named_anew])
                    # An album that joined one that was there and is not kept for its songs (they went home, or
                    # the other held none) ended: its notifications go with its songs, as for a new name, before
                    # its row goes and would take them along.
                    for rebind in joined_rebinds:
                        if rebind["source_album_id"] not in emptied.kept:
                            connection.execute(_rebind_cover_lookup_tasks_after_structural_edit_sql(), rebind)
                    retire_emptied_albums(connection, emptied)
            # Songs that left an album which keeps songs: where they came from is kept.
            emptied_keys = {key for result in results for key in result.get("retired_album_keys") or ()}
            remember_song_origins(connection, [
                (path, int(result["source_album_id"]), int(result["destination_album_id"]))
                for paths, result in zip(groups, results) for path in paths
                if result.get("source_album_id") and result.get("destination_album_id")
                and result["source_album_id"] != result["destination_album_id"]
                and result.get("source_album_key") not in emptied_keys])
            affected_ids = source_ids | {int(result[field]) for result in results
                for field in ("source_album_id", "destination_album_id") if result.get(field)}
            selected_paths = {str(Path(value)) for path in changed_paths
                              for value in (path, str(updated_file_entries[path].get("path") or path))}
            selected_paths.update(str(value) for path in changed_paths
                                  for value in (path, updated_file_entries[path].get("path") or path))
            retained = connection.execute("""
                with affected as (
                  select unnest(%(album_ids)s::bigint[]) as album_id
                  union select tracks.album_id from library.local_track_files files
                    join library.local_tracks tracks on tracks.id=files.track_id
                    where files.private_path=any(%(paths)s::text[])
                )
                select files.private_path, albums.id as album_id, albums.album_key
                from affected join library.local_albums albums on albums.id=affected.album_id
                join library.local_tracks tracks on tracks.album_id=albums.id
                join library.local_track_files files on files.track_id=tracks.id
                where files.scan_cache_stale is false
            """, {"album_ids": sorted(affected_ids), "paths": sorted(selected_paths)}).fetchall()
            affected_ids.update(int(row["album_id"]) for row in retained)
            destination_ids = {int(row["album_id"]) for row in retained
                               if str(Path(row["private_path"])) in selected_paths}
            inherited_members = {str(Path(row["private_path"])) for row in retained
                                 if int(row["album_id"]) in inherited_destination_ids}
            inherited_paths = {path for path in changed_paths if str(Path(path)) in inherited_members}
            if inherited_paths:
                connection.execute(_moved_cover_entries_sql(len(inherited_paths)), {
                    "active_paths": sorted(inherited_paths),
                    "cover_inherited_from_structural_edit": True,
                })
            combined = {field: sum(int(result.get(field) or 0) for result in results)
                        for field in ("album_rows_updated", "track_rows_updated", "track_file_rows_updated")}
            combined.update(
                inventory_mutation_revision=max(int(result.get("inventory_mutation_revision") or 0) for result in results),
                source_album_ids=sorted(value for value in source_ids if value > 0),
                destination_album_ids=sorted(destination_ids),
                affected_album_ids=sorted(value for value in affected_ids if value > 0),
                affected_album_keys=sorted(source_keys | {str(row["album_key"]) for row in retained}),
                affected_track_paths=sorted({str(row["private_path"]) for row in retained}),
                separate_release_keys=sorted({str(result["separate_release_key"]) for result in results if result.get("separate_release_key")}),
                cover_inherited_paths=sorted(inherited_paths),
                relation_patch_base_revision=base_revision,
            )
            # Each group reports the albums it emptied or merged away; a later group can refill one.
            retired_album_keys = sorted(
                {key for result in results for key in result.get("retired_album_keys") or ()}
                - {str(row["album_key"]) for row in retained}
            )
            if retired_album_keys:
                combined["retired_album_keys"] = retired_album_keys
            if len(destination_ids) == 1:
                combined["destination_album_id"] = next(iter(destination_ids))
            if rebuild_relation_projection:
                combined.update(_patch_structural_relation_projection(connection, config=self._config,
                    previous_entries=previous_file_entries, updated_entries=updated_file_entries,
                    source_album_vacated=False, affected_album_ids=affected_ids,
                    expected_gallery_generation=(baseline or {}).get("generation")))
            if before_commit is not None:
                before_commit(connection)
            if commit_guard is not None:
                with persistence_stage("commit"):
                    commit_guard(connection.commit)
            return combined

    def _persist_structural_tag_edit_group(
        self,
        *,
        changed_paths: set[str],
        previous_file_entries: dict[str, dict[str, object]],
        updated_file_entries: dict[str, dict[str, object]],
        changed_field_names: set[str],
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
        before_commit: Callable[[Any], object] | None = None,
        rebuild_relation_projection: bool = False,
        blank_album_evidence: Callable[[set[str]], Mapping[str, dict[str, object]]] | None = None,
        rebind_cover_lookup_tasks: bool = True,
        cover_lookup_rebinds: list[dict[str, object]] | None = None,
        vacated_album_moves: list[tuple[int, int | None]] | None = None,
        pending_file_entries: dict[str, dict[str, object]] | None = None,
        delta_fields_by_path=None,
        unchanged_group: bool = False,
        identity_repairs_by_path=None,
    ) -> dict[str, object]:
        normalized_paths = sorted(
            {str(path or "").strip() for path in changed_paths if str(path or "").strip()}
        )
        if not normalized_paths:
            raise ValueError("Structural tag persistence requires at least one changed path.")
        normalized_changed_fields = frozenset(changed_field_names)
        targeted_inventory_edit = unchanged_group or (bool(normalized_changed_fields) and (
            normalized_changed_fields <= _TARGETED_INVENTORY_EDIT_FIELDS
        ))
        if (not normalized_changed_fields and not unchanged_group) or not normalized_changed_fields <= _TARGETED_TAG_EDIT_FIELDS:
            raise ValueError(
                "Targeted tag persistence requires a supported album/artist identity "
                "edit or a non-identity inventory edit."
            )

        previous_entries = {
            path: dict(previous_file_entries[path])
            for path in normalized_paths
            if isinstance(previous_file_entries.get(path), dict)
        }
        updated_entries = {
            path: dict(updated_file_entries[path])
            for path in normalized_paths
            if isinstance(updated_file_entries.get(path), dict)
        }
        if len(previous_entries) != len(normalized_paths) or len(updated_entries) != len(normalized_paths):
            raise RuntimeError("Structural tag persistence must resolve every changed path in memory.")
        delta_fields = delta_fields_by_path or _structural_changed_fields(previous_entries, updated_entries)
        identity_repairs = identity_repairs_by_path or {}

        detached_media_edit = normalized_changed_fields <= _TARGETED_MEDIA_EDIT_FIELDS and all(
            is_on_no_album(entry)
            for entry in (*previous_entries.values(), *updated_entries.values())
        )
        targeted_inventory_edit = targeted_inventory_edit or detached_media_edit
        if targeted_inventory_edit:
            input_rows = [
                {
                    "private_path": path,
                    "track_artist_key": _key(updated_entries[path].get("artist") or updated_entries[path].get("album_artist") or "Unknown Artist"),
                    "track_artist_name": str(updated_entries[path].get("artist") or updated_entries[path].get("album_artist") or "Unknown Artist"),
                    "file_entry": {**_structural_file_entry_delta(
                        previous_entries[path],
                        updated_entries[path],
                        required_fields=delta_fields[path],
                    ), **identity_repairs.get(path, {})},
                }
                for path in normalized_paths
            ]
            with self._connect_to_database() as connection:
                connection.execute(_inventory_publication_advisory_lock_sql(caller="tag_edit"))
                _ensure_bootstrap_context(connection)
                if rebuild_relation_projection:
                    connection.execute(relation_projection_advisory_lock_sql())
                    from music_app.services.gallery_projection_postgres import gallery_projection_context
                    gallery_context_before = gallery_projection_context(connection)
                with persistence_stage("inventory_sql"):
                    result = _row_mapping(_first_row(connection.execute(
                        _persist_targeted_inventory_tag_edit_sql(),
                        {
                            "changed_paths": normalized_paths,
                            "input_rows": _jsonb(input_rows),
                            "updates_track_artist": detached_media_edit and bool(normalized_changed_fields & {"artist", "album_artist"}),
                            "source": _SOURCE,
                        },
                    )))
                input_path_count = int(result.get("input_path_count") or 0)
                resolved_path_count = int(result.get("resolved_path_count") or 0)
                track_rows_updated = int(result.get("track_rows_updated") or 0)
                track_file_rows_updated = int(
                    result.get("track_file_rows_updated") or 0
                )
                inventory_mutation_revision = int(
                    result.get("inventory_mutation_revision") or 0
                )
                if (
                    input_path_count != len(normalized_paths)
                    or resolved_path_count != input_path_count
                    or track_rows_updated != int(result.get("resolved_track_count") or input_path_count)
                    or track_file_rows_updated != input_path_count
                    or inventory_mutation_revision < 1
                ):
                    raise RuntimeError(
                        "Targeted inventory tag persistence did not update every selected file."
                    )
                with persistence_stage("album_metadata_refresh"):
                    # A blank-Album track its siblings keep gets its artist split like any album track.
                    _refresh_edited_album_metadata(connection, self._build_albums,
                        [str(entry.get("path") or path) for path, entry in updated_entries.items()],
                        normalized_changed_fields, credit_tracks=detached_media_edit)
                committed_relation_state = _patch_structural_relation_projection(
                    connection, config=self._config, previous_entries=previous_entries,
                    updated_entries=updated_entries, source_album_vacated=False,
                    expected_gallery_generation=(gallery_context_before or {}).get('generation'),
                ) if rebuild_relation_projection else {}
                if before_commit is not None:
                    before_commit(connection)
                if commit_guard is not None:
                    with persistence_stage("commit"):
                        commit_guard(connection.commit)

            return {
                "album_rows_updated": 0,
                "track_rows_updated": track_rows_updated,
                "track_file_rows_updated": track_file_rows_updated,
                "inventory_mutation_revision": inventory_mutation_revision,
                **committed_relation_state,
            }

        previous_album_names = {
            joined_album_name(entry)
            for entry in previous_entries.values()
        }
        destination_album_names = {
            joined_album_name(entry)
            for entry in updated_entries.values()
        }
        exception_only_edit = bool(normalized_changed_fields & {"exception_type", "custom_collection_name"})
        updated_exception_states = {
            bool(normalize_exception_value(entry.get("exception_type")))
            for entry in updated_entries.values()
        }
        if exception_only_edit and len(updated_exception_states) != 1:
            raise RuntimeError(
                "Targeted exception persistence requires one membership state."
            )
        applies_non_album_exception = exception_only_edit and bool(
            next(iter(updated_exception_states), False)
        )
        clears_non_album_exception = exception_only_edit and not bool(
            next(iter(updated_exception_states), False)
        )
        keeps_exception_detached_album = (
            "album" in normalized_changed_fields
            and all(
                normalize_exception_value(entry.get("exception_type"))
                for entry in (updated_entries if "exception_type" in normalized_changed_fields else previous_entries).values()
            )
        )
        if (
            "album" in normalized_changed_fields
            and destination_album_names == {""}
        ) or keeps_exception_detached_album or applies_non_album_exception or (
            clears_non_album_exception and destination_album_names == {""}
        ):
            return self._persist_blank_album_tag_edit(
                normalized_paths=normalized_paths,
                previous_entries=previous_entries,
                updated_file_entries={**(pending_file_entries or {}), **updated_file_entries},
                commit_guard=commit_guard,
                before_commit=before_commit,
                rebuild_relation_projection=rebuild_relation_projection,
                blank_album_evidence=blank_album_evidence,
                delta_fields_by_path=delta_fields,
                identity_repairs_by_path=identity_repairs,
                vacated_album_moves=vacated_album_moves,
            )
        if (
            (
                "album" in normalized_changed_fields
                and previous_album_names == {""}
            )
            or clears_non_album_exception
        ) and len(destination_album_names) == 1 and bool(
            next(iter(destination_album_names), "")
        ):
            return self._persist_detached_album_restore(
                normalized_paths=normalized_paths,
                previous_entries=previous_entries,
                updated_entries=updated_entries,
                commit_guard=commit_guard,
                before_commit=before_commit,
                rebuild_relation_projection=rebuild_relation_projection,
                delta_fields_by_path=delta_fields,
                identity_repairs_by_path=identity_repairs,
            )
        if len(destination_album_names) != 1 or not next(iter(destination_album_names), ""):
            raise RuntimeError("Structural tag persistence requires one destination album.")

        updates_release_year = "year" in normalized_changed_fields
        input_rows = [
            {
                "private_path": path,
                "track_artist_key": _key(
                    updated_entries[path].get("artist")
                    or updated_entries[path].get("album_artist")
                    or "Unknown Artist"
                ),
                "track_artist_name": str(
                    updated_entries[path].get("artist")
                    or updated_entries[path].get("album_artist")
                    or "Unknown Artist"
                ).strip(),
                "file_entry": {**_structural_file_entry_delta(
                    previous_entries[path],
                    updated_entries[path],
                    required_fields=delta_fields[path],
                ), **identity_repairs.get(path, {})},
            }
            for path in normalized_paths
        ]
        with self._connect_to_database() as connection:
            with persistence_stage("inventory_lock_wait"):
                connection.execute(_inventory_publication_advisory_lock_sql(caller="tag_edit"))
                connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
            from music_app.services.gallery_projection_postgres import gallery_projection_context
            gallery_context_before = gallery_projection_context(connection)
            active_separate_release_keys, owner_separate_release_keys = _load_separate_release_key_sets(connection)
            destination_album = _structural_destination_album_projection(
                self._build_albums,
                updated_entries,
                normalized_changed_fields,
                active_separate_release_keys,
            )
            destination_album_key = str(
                getattr(destination_album, "key", "") or ""
            ).strip()
            if not destination_album_key:
                raise RuntimeError(
                    "Structural tag persistence could not derive the destination album key."
                )
            destination_release_year = safe_int(
                getattr(destination_album, "year", None)
            )
            destination_release_date = (
                str(
                    getattr(destination_album, "release_date", None) or ""
                ).strip()
                or (
                    str(destination_release_year)
                    if destination_release_year is not None
                    else ""
                )
            )
            destination_separate_release_key = (
                album_separate_release_key(
                    str(
                        getattr(destination_album, "album_artist", "") or ""
                    ),
                    str(getattr(destination_album, "name", "") or ""),
                    getattr(destination_album, "edition", None),
                )
                if updates_release_year
                else ""
            )
            destination_is_explicit_separate = (
                destination_separate_release_key
                in active_separate_release_keys
            )
            # A year edit keeps an owner-chosen separate release's albums apart; any other edit whose
            # result an album already holds joins it (owner, 2026-12-05).
            destination_is_owner_separate = (
                destination_separate_release_key
                in owner_separate_release_keys
            )
            destination_artists, destination_albums, destination_credits, _, _ = (
                _inventory_rows_from_albums(
                    updated_entries, [destination_album], include_track_inventory=False,
                )
            )
            destination_metadata = _jsonb_compatible(destination_albums[0]["metadata"])
            _assert_ordered_cover_structural_identity_preserved(
                connection, changed_paths=normalized_paths,
                destination_album=destination_album,
                updates_release_year=updates_release_year,
                destination_is_owner_separate=destination_is_owner_separate,
            )
            with persistence_stage("structural_sql"):
                result_row = _first_row(
                    connection.execute(
                        _persist_structural_album_tag_edit_sql(
                            updates_release_year=updates_release_year,
                            writes_disc=any("disc_number" in row["file_entry"] for row in input_rows),
                        ),
                        {
                            "changed_paths": normalized_paths,
                            "input_rows": _jsonb(input_rows),
                            "destination_album_key": destination_album_key,
                            "destination_artist_key": _key(destination_album.album_artist),
                            "destination_artist_name": destination_album.album_artist,
                            "destination_artist_metadata": _jsonb({
                                field: destination_metadata[field]
                                for field in ("album_artist", "artists", "is_compilation", "featured_artists", "edition")
                                if field != "edition" or "edition" in normalized_changed_fields
                            }),
                            "destination_album_title": str(
                                getattr(destination_album, "name", "") or "Unknown Album"
                            ),
                            "destination_release_year": destination_release_year,
                            "destination_release_date": destination_release_date,
                            "destination_edition": str(
                                getattr(destination_album, "edition", None) or ""
                            ).strip(),
                            "destination_separate_release_key": (
                                destination_separate_release_key
                            ),
                            "updates_release_year": updates_release_year,
                            "destination_is_explicit_separate": (
                                destination_is_explicit_separate
                            ),
                            "destination_is_owner_separate": destination_is_owner_separate,
                            "source": _SOURCE,
                        },
                    )
                )
            result = _row_mapping(result_row)
            input_path_count = int(result.get("input_path_count") or 0)
            resolved_path_count = int(result.get("resolved_path_count") or 0)
            source_album_count = int(result.get("source_album_count") or 0)
            source_album_track_file_count = int(
                result.get("source_album_track_file_count") or 0
            )
            destination_conflict_count = int(
                result.get("destination_conflict_count") or 0
            )
            destination_album_count = int(result.get("destination_album_count") or 0)
            album_rows_updated = int(result.get("album_rows_updated") or 0)
            track_rows_updated = int(result.get("track_rows_updated") or 0)
            track_file_rows_updated = int(result.get("track_file_rows_updated") or 0)
            inventory_mutation_revision = int(
                result.get("inventory_mutation_revision") or 0
            )
            source_album_id = int(result.get("source_album_id") or 0)
            source_album_key = str(result.get("source_album_key") or "").strip()
            destination_album_id = int(result.get("destination_album_id") or 0)
            persisted_separate_release_key = str(
                result.get("separate_release_key") or ""
            ).strip()

            if resolved_path_count != input_path_count:
                raise RuntimeError("Structural tag persistence must resolve every changed path.")
            if source_album_count != 1:
                raise RuntimeError("Structural tag persistence requires one source album.")
            if source_album_track_file_count < input_path_count:
                raise RuntimeError(
                    "Structural tag persistence selected more files than exist in the source album."
                )
            if input_path_count != len(normalized_paths):
                raise RuntimeError("Structural tag persistence must resolve every changed path.")
            if destination_conflict_count:
                raise StructuralTagEditDestinationConflict(
                    "Structural tag persistence rejected the edit because the destination album already exists."
                )
            if (
                destination_album_count != 1
                or album_rows_updated != 1
                or track_rows_updated != int(result.get("resolved_track_count") or input_path_count)
                or track_file_rows_updated != input_path_count
                or inventory_mutation_revision < 1
                or destination_album_id < 1
            ):
                raise RuntimeError(
                    "Targeted structural tag persistence did not update the complete album inventory."
                )
            if result.get("inserted_destination_album"):
                for row in destination_artists:
                    connection.execute(_upsert_local_artist_sql(preserve_existing_identity=True), row)
                for row in destination_credits:
                    connection.execute(_upsert_local_album_featured_artist_sql(), row)
            rebind = joined_rebind = None
            # Onto another album that was there before the save, the renamed album's row may be kept for its
            # songs, and its Cover Look Up notification stays with it, like its cover: the retirement below tells.
            joins_a_stored_album = (
                source_album_id != destination_album_id and not result.get("inserted_destination_album"))
            if (
                rebind_cover_lookup_tasks and source_album_id
                and source_album_track_file_count == input_path_count
            ):
                rebind = {
                    "source_album_id": source_album_id,
                    "source_album_key": source_album_key,
                    "destination_album_id": destination_album_id,
                    "destination_album_key": destination_album_key,
                    "destination_album_title": str(getattr(destination_album, "name", "") or "Unknown Album"),
                    "destination_artist_name": destination_album.album_artist,
                    "destination_release_year": destination_release_year,
                }
                # A multi-group save rebinds after its last group, once each destination holds its final tracks.
                if cover_lookup_rebinds is None:
                    if joins_a_stored_album:
                        joined_rebind = rebind
                    else:
                        connection.execute(_rebind_cover_lookup_tasks_after_structural_edit_sql(), rebind)
                else:
                    # A multi-group save knows only after its last group whether the album was there under its name.
                    rebind["joined_album_id"] = destination_album_id if joins_a_stored_album else None
                    cover_lookup_rebinds.append(rebind)
            with persistence_stage("semantic_album_reconciliation"):
                merged_albums = _execute_semantic_local_album_reconciliation(
                    connection, target_album_ids=(destination_album_id,),
                )
            if destination_album_id in merged_albums:
                # The album the save wrote holds an older album's identity: that album keeps the tracks.
                canonical = merged_albums[destination_album_id]
                destination_album_id = int(canonical["canonical_album_id"])
                destination_album_key = str(canonical["canonical_album_key"])
                if rebind is not None:  # a multi-group save rebinds after its last group
                    rebind.update(destination_album_id=destination_album_id, destination_album_key=destination_album_key)
            if merged_albums or not edit_tags_move_keeps_nothing(result, normalized_paths):
                with persistence_stage("album_keep_together"):
                    # Tracks the user put on another album: folders now on one album stay one album.
                    record_edit_tags_keep_together(
                        connection, source_album_id=source_album_id, destination_album_id=destination_album_id,
                        account_id=_edit_save_actor.get())
            with persistence_stage("album_credit_refresh"):
                # Moved tracks change who the albums they leave and join credit: an artist whose
                # last track left is no longer credited, and neither album inherits the other's.
                _publish_album_credits(
                    connection, self._build_albums, active_separate_release_keys,
                    _structural_edit_album_keys(connection, (source_album_id, destination_album_id), normalized_paths),
                    with_cover_and_year=False,
                )
            with persistence_stage("album_metadata_refresh"):
                _refresh_edited_album_metadata(connection, self._build_albums,
                    [str(entry.get("path") or path) for path, entry in updated_entries.items()], normalized_changed_fields,
                    credit_tracks=True)
            # Staying in the same album must preserve distinct disc/track covers.
            if destination_album_id and destination_album_id != source_album_id:
                with persistence_stage("cover_entry_sync"):
                    connection.execute(
                        _moved_cover_entries_sql(len(normalized_paths)),
                        {
                            "active_paths": sorted(normalized_paths),
                            "cover_inherited_from_structural_edit": (
                                input_path_count < source_album_track_file_count
                            ),
                        },
                    )
            committed_relation_state = (
                _patch_structural_relation_projection(
                    connection,
                    config=self._config,
                    expected_gallery_generation=(gallery_context_before or {}).get("generation"),
                    affected_album_ids=(int(result.get("source_album_id") or 0), destination_album_id),
                    previous_entries=previous_entries,
                    updated_entries=updated_entries,
                    source_album_vacated=(
                        source_album_track_file_count == input_path_count
                    ),
                )
                if rebuild_relation_projection
                else None
            )
            joined_another = bool(source_album_id) and source_album_id != destination_album_id
            # Where the songs came from is kept in the same read, for an album that keeps songs after they left
            # it. A multi-group save keeps it after its last group.
            retired_album_keys = _retired_album_keys(connection, {
                **{album_id: str(merged["redundant_album_key"]) for album_id, merged in merged_albums.items()},
                **({source_album_id: source_album_key} if source_album_id != destination_album_id else {}),
            }, song_origins=[(path, source_album_id, destination_album_id) for path in normalized_paths]
                if joined_another and vacated_album_moves is None else ())
            if joined_another:
                # Tracks joined another album: the row they emptied goes; its ratings and artist identity move with
                # the tracks first (the scan's rule, in this transaction). An album that keeps a track costs nothing.
                # A multi-group save retires after its last group, once the Cover Look Up cards moved on and
                # every destination is known (a split carries nothing).
                if vacated_album_moves is not None:
                    vacated_album_moves.append((source_album_id, destination_album_id))
                elif source_album_key in retired_album_keys:
                    with persistence_stage("vacated_albums"):
                        emptied = read_emptied_albums(
                            connection, [(source_album_id, destination_album_id)],
                            moved_paths=() if result.get("inserted_destination_album") else normalized_paths)
                        if joined_rebind is not None and source_album_id not in emptied.kept:
                            # Not kept for its songs (they went home, or the other album held none): the album
                            # ended, and its notifications go with its songs, as for a new name, before its row
                            # goes and would take them along.
                            connection.execute(
                                _rebind_cover_lookup_tasks_after_structural_edit_sql(), joined_rebind)
                        retire_emptied_albums(connection, emptied)
            elif source_album_id and source_album_key != destination_album_key:
                with persistence_stage("renamed_album_choices"):
                    follow_renamed_album(connection, source_album_id, source_album_key)
            if before_commit is not None:
                before_commit(connection)
            if commit_guard is not None:
                with persistence_stage("commit"):
                    commit_guard(connection.commit)

        persistence_result: dict[str, object] = {
            "album_rows_updated": album_rows_updated,
            "destination_album_id": destination_album_id,
            "inserted_destination_album": bool(result.get("inserted_destination_album")),
            "destination_album_key": destination_album_key,
            "destination_artist_name": destination_album.album_artist,
            "track_rows_updated": track_rows_updated,
            "track_file_rows_updated": track_file_rows_updated,
            "inventory_mutation_revision": inventory_mutation_revision,
            "cover_inherited_from_structural_edit": (
                input_path_count < source_album_track_file_count
            ),
        }
        if retired_album_keys:
            persistence_result["retired_album_keys"] = retired_album_keys
        if committed_relation_state is not None:
            persistence_result.update(committed_relation_state)
        if source_album_id:
            persistence_result["source_album_id"] = source_album_id
            persistence_result["source_album_key"] = source_album_key
        if persisted_separate_release_key:
            persistence_result["separate_release_key"] = (
                persisted_separate_release_key
            )
        return persistence_result

    def validate_structural_tag_edit(self, *, changed_paths, previous_file_entries,
            updated_file_entries, changed_field_names, allow_targeted_identity=True):
        """Raises when the save would refuse the edit. Returns each destination album it worked out, as
        (album key, title), or None when it did not work out one for every edited track as the whole edit asks."""
        destinations: list[tuple[str, str] | None] = []
        previous_file_entries = {path: dict(previous_file_entries[path]) for path in changed_paths
                                 if isinstance(previous_file_entries.get(path), dict)}
        updated_file_entries = {path: dict(updated_file_entries[path]) for path in changed_paths
                                if isinstance(updated_file_entries.get(path), dict)}
        # Owner (2026-11-22): any edit is saved despite background indexing. Validation checks the edit only:
        # whether the gallery baseline or the relation journal is current is the publication's concern, never
        # a reason to refuse, wait for, or prepare anything before a user's save (rows B1, R2).
        with self._connect_to_database() as connection:
            # Never waits (row B2): validation reads committed rows, and the save regroups the edit under
            # the lock it takes to write. Busy, it validates against the last committed publication.
            connection.execute(_try_inventory_publication_advisory_lock_sql())
            _partition_edited_physical_copies(connection, changed_paths, previous_file_entries,
                                             updated_file_entries, apply=False)
            groups, _, _, delta_fields, _ = _structural_tag_edit_groups(connection, changed_paths,
                previous_file_entries, updated_file_entries, changed_field_names)
            for paths in groups:
                group_fields = (set(changed_field_names) & set().union(*(delta_fields[path] for path in paths))
                                if len(groups) > 1 else changed_field_names)
                # Every group validates on this one connection, never a lease of its own.
                destination = self._validate_structural_tag_edit_group(connection, changed_paths=set(paths),
                    previous_file_entries={path: previous_file_entries[path] for path in paths if path in previous_file_entries},
                    updated_file_entries={path: updated_file_entries[path] for path in paths if path in updated_file_entries},
                    changed_field_names=group_fields, unchanged_group=len(groups) > 1 and not group_fields,
                    allow_targeted_identity=allow_targeted_identity)
                destinations.append(destination if set(group_fields) == set(changed_field_names) else None)
        return destinations if destinations and None not in destinations else None

    def _validate_structural_tag_edit_group(
        self,
        connection: Any,
        *,
        changed_paths: set[str],
        previous_file_entries: dict[str, dict[str, object]],
        updated_file_entries: dict[str, dict[str, object]],
        changed_field_names: set[str],
        allow_targeted_identity: bool = True,
        unchanged_group: bool = False,
    ) -> tuple[str, str] | None:
        normalized_paths = sorted(
            {str(path or "").strip() for path in changed_paths if str(path or "").strip()}
        )
        normalized_changed_fields = frozenset(changed_field_names)
        targeted_inventory_edit = unchanged_group or (bool(normalized_changed_fields) and (
            normalized_changed_fields <= _TARGETED_INVENTORY_EDIT_FIELDS
        ))
        if (
            not normalized_paths
            or (
                (not normalized_changed_fields and not unchanged_group) or not normalized_changed_fields <= _TARGETED_TAG_EDIT_FIELDS
            )
        ):
            raise ValueError(
                "Targeted tag prevalidation requires a supported album/artist identity "
                "edit or a non-identity inventory edit."
            )
        previous_entries = {
            path: dict(previous_file_entries[path])
            for path in normalized_paths
            if isinstance(previous_file_entries.get(path), dict)
        }
        updated_entries = {
            path: dict(updated_file_entries[path])
            for path in normalized_paths
            if isinstance(updated_file_entries.get(path), dict)
        }
        if (
            len(previous_entries) != len(normalized_paths)
            or len(updated_entries) != len(normalized_paths)
        ):
            raise RuntimeError(
                "Structural tag persistence must resolve every changed path in memory."
            )
        ordered_identity_fields = normalized_changed_fields & _ORDERED_COVER_IDENTITY_EDIT_FIELDS
        identity_updates = {
            path: {field: updated_entries[path].get(field) for field in ordered_identity_fields}
            for path in normalized_paths
        }
        if ordered_identity_fields and not allow_targeted_identity:
            # These edits use general inventory publication, not the targeted
            # single-owner writer. Do not infer its same-ID rekey guarantees.
            assert_ordered_cover_edit_updates_allowed(connection, identity_updates)
            return
        if targeted_inventory_edit or (
            normalized_changed_fields <= _TARGETED_MEDIA_EDIT_FIELDS and all(
                is_on_no_album(entry)
                for entry in (*previous_entries.values(), *updated_entries.values())
            )
        ):
            if ordered_identity_fields:
                # Detached tracks are re-homed by general publication: never into an ordered selection's album.
                assert_ordered_cover_edit_updates_allowed(connection, identity_updates)
            return
        destination_album_names = {
            joined_album_name(entry)
            for entry in updated_entries.values()
        }
        previous_album_names = {
            joined_album_name(entry)
            for entry in previous_entries.values()
        }
        exception_only_edit = bool(normalized_changed_fields & {"exception_type", "custom_collection_name"})
        updated_exception_states = {
            bool(normalize_exception_value(entry.get("exception_type")))
            for entry in updated_entries.values()
        }
        if exception_only_edit and True in updated_exception_states:
            # The scoped finalizer completes these overrides per path, including
            # mixed clear/set batches. Only all-clear batches use the targeted
            # restoration writer and its single-destination contract below.
            if ordered_identity_fields:
                _ensure_bootstrap_context(connection)
                assert_ordered_cover_edit_updates_allowed(connection, {
                    path: {"exception_type": updated_entries[path].get("exception_type", "")}
                    for path in normalized_paths
                })
            return
        clears_non_album_exception = exception_only_edit and not bool(
            next(iter(updated_exception_states), False)
        )
        keeps_exception_detached_album = (
            "album" in normalized_changed_fields
            and all(
                normalize_exception_value(entry.get("exception_type"))
                for entry in (updated_entries if "exception_type" in normalized_changed_fields else previous_entries).values()
            )
        )
        restores_blank_album = (
            "album" in normalized_changed_fields
            and previous_album_names == {""}
            and destination_album_names != {""}
        )
        uses_blank_album_persistence = (
            (
                "album" in normalized_changed_fields
                and destination_album_names == {""}
            )
            or restores_blank_album
            or keeps_exception_detached_album
            or (
                clears_non_album_exception
                and destination_album_names == {""}
            )
        )
        if uses_blank_album_persistence:
            _ensure_bootstrap_context(connection)
            if ordered_identity_fields:
                # A non-identity edit never consults an ordered selection.
                _assert_ordered_cover_structural_identity_preserved(
                    connection, changed_paths=normalized_paths,
                    destination_album=(
                        self._detached_album_restore_projection(updated_entries)
                        if restores_blank_album else None
                    ),
                    retain_album_membership=(
                        not restores_blank_album and _retains_blank_album_membership(
                            normalized_paths, previous_entries, updated_file_entries,
                        )
                    ),
                )
            result = _row_mapping(_first_row(connection.execute(
                _validate_blank_album_tag_edit_sql(),
                {"changed_paths": normalized_paths},
            )))
            input_path_count = int(result.get("input_path_count") or 0)
            resolved_path_count = int(result.get("resolved_path_count") or 0)
            source_album_count = int(result.get("source_album_count") or 0)
            source_album_track_file_count = int(result.get("source_album_track_file_count") or 0)
            if input_path_count != len(normalized_paths) or resolved_path_count != input_path_count:
                _raise_unresolved_changed_paths(connection, normalized_paths)
            if not restores_blank_album and (
                source_album_count > 1
                or (
                    source_album_count == 1
                    and source_album_track_file_count < input_path_count
                )
            ):
                raise RuntimeError("Structural tag persistence requires one source album.")
            return
        active_separate_release_keys, owner_separate_release_keys = _load_separate_release_key_sets(connection)
        destination_album = (
            self._detached_album_restore_projection(updated_entries)
            if clears_non_album_exception
            else _structural_destination_album_projection(
                self._build_albums, updated_entries, normalized_changed_fields,
                active_separate_release_keys,
            )
        )
        destination_album_key = str(getattr(destination_album, "key", "") or "").strip()
        if not destination_album_key:
            raise RuntimeError(
                "Structural tag persistence could not derive the destination album key."
            )
        updates_release_year = normalized_changed_fields == frozenset({"year"})
        destination_is_owner_separate = updates_release_year and (
            album_separate_release_key(
                str(getattr(destination_album, "album_artist", "") or ""),
                str(getattr(destination_album, "name", "") or ""),
                getattr(destination_album, "edition", None),
            ) in owner_separate_release_keys
        )

        _ensure_bootstrap_context(connection)
        if ordered_identity_fields:
            _assert_ordered_cover_structural_identity_preserved(
                connection, changed_paths=normalized_paths,
                destination_album=destination_album,
                updates_release_year=updates_release_year,
                destination_is_owner_separate=destination_is_owner_separate,
            )
        result = _row_mapping(
            _first_row(
                connection.execute(
                    _validate_structural_album_tag_edit_sql(),
                    {
                        "changed_paths": normalized_paths,
                        "destination_album_key": destination_album_key,
                    },
                )
            )
        )
        input_path_count = int(result.get("input_path_count") or 0)
        resolved_path_count = int(result.get("resolved_path_count") or 0)
        source_album_count = int(result.get("source_album_count") or 0)
        source_album_track_file_count = int(
            result.get("source_album_track_file_count") or 0
        )
        destination_conflict_count = int(
            result.get("destination_conflict_count") or 0
        )
        if input_path_count != len(normalized_paths) or resolved_path_count != input_path_count:
            _raise_unresolved_changed_paths(connection, normalized_paths)
        restores_detached_album = (
            (
                "album" in normalized_changed_fields
                and previous_album_names == {""}
            )
            or clears_non_album_exception
        )
        if source_album_count != 1 and not (
            restores_detached_album and source_album_count == 0
        ):
            raise RuntimeError(
                "Structural tag persistence requires one source album."
            )
        if (
            source_album_track_file_count < input_path_count
            and not (restores_detached_album and source_album_count == 0)
        ):
            raise RuntimeError(
                "Structural tag persistence selected more files than exist in the source album."
            )
        if destination_conflict_count:
            raise StructuralTagEditDestinationConflict(
                "Structural tag persistence rejected the edit because the destination album already exists."
            )
        # An album made anew from detached tracks is worked out by another rule than a join's destination.
        return None if restores_detached_album else (
            destination_album_key, str(getattr(destination_album, "name", "") or ""))

    def save_snapshot(
        self,
        file_cache: dict[str, dict[str, object]],
        root_identity: object,
        last_scan: float,
        *,
        relation_views: dict[str, object] | None = None,
        relations_last_built: float | None = None,
        separate_release_keys: set[str] | None = None,
        publication_commit_guard: Callable[[Callable[[], object]], object] | None = None,
        before_commit: Callable[[Any], object] | None = None,
        expected_cover_mutation_revision: int | None = None,
        expected_inventory_mutation_revision: int | None = None,
        rebuild_relation_projection: bool = False,
        observed_library_root_ids: set[str] | None = None,
        unreachable_scope: dict[str, object] | None = None,
        publish_paths: set[str] | None = None,
        cover_inventory_checked_at: dict[str, float] | None = None,
        completes_root_change: bool = False,
        after_missing_marks: Callable[[int, deferred_missing_marks.MissingMarks], object] | None = None,
        cancellation: Any = NO_CANCELLATION,
    ) -> dict[str, object] | None:
        """Publish the snapshot; with publish_paths, only the albums those files belong to.

        A cache update's snapshot is otherwise as old as its load: publishing all
        of it stamped old values over rows a running scan had just written.
        """
        publication_started_at = perf_counter()
        file_cache = _without_nul_file_entries(file_cache)
        committed_relation_state: dict[str, object] | None = None
        repaired_cover_entries: dict[str, dict[str, object]] = {}
        deferred_missing_job = None
        newer_cover_selections: dict[str, dict[str, object]] = {}
        moved_exceptions: dict[str, str | None] = {}
        # A cancelled scan's publication is never committed (the commit guard). `cancellation` makes that end the
        # work early: asked between the steps below, and its request ends the statement running on this connection.
        with (
            collect_persistence_stages() as stages,
            self._connect_to_database() as connection,
            cancellation.bound(connection),
            ExitStack() as publication_stack,
        ):
            cancellation.check()
            prepared_cover_mutation_revision = expected_cover_mutation_revision
            prepared_inventory_mutation_revision = expected_inventory_mutation_revision
            if (
                prepared_cover_mutation_revision is None
                or prepared_inventory_mutation_revision is None
            ):
                supports_autocommit = hasattr(connection, "autocommit")
                previous_autocommit = (
                    bool(connection.autocommit) if supports_autocommit else False
                )
                if supports_autocommit:
                    connection.autocommit = True
                try:
                    _ensure_bootstrap_context(connection)
                    if prepared_cover_mutation_revision is None:
                        prepared_cover_mutation_revision = _load_cover_mutation_revision(
                            connection
                        )
                    if prepared_inventory_mutation_revision is None:
                        prepared_inventory_mutation_revision = _load_inventory_mutation_revision(
                            connection
                        )
                finally:
                    if supports_autocommit:
                        connection.autocommit = previous_autocommit
            effective_separate_release_keys = (
                _load_separate_release_keys(connection)
                if separate_release_keys is None
                else {
                    str(key).strip()
                    for key in separate_release_keys
                    if str(key).strip()
                }
            )
            def inventory_rows(entries: dict[str, dict[str, object]]):
                from music_app.services.user_titled_albums import titles_set_by_user_for_build

                entries = with_folder_albums(connection, entries)
                with titles_set_by_user_for_build(connection, entries.values()):
                    return _inventory_rows_of_a_build(entries)

            def _inventory_rows_of_a_build(entries: dict[str, dict[str, object]]):
                built_albums = self._build_albums(
                    _file_cache_with_inferred_blank_album_memberships(entries),
                    effective_separate_release_keys,
                )
                if publish_paths is not None:
                    # Albums are built from the whole snapshot so folder inference
                    # holds; only those holding a changed file become rows.
                    changed_keys = {_published_path_key(path) for path in publish_paths}
                    built_albums = [
                        album for album in built_albums
                        if any(_published_path_key(getattr(track, "path", "")) in changed_keys
                               for track in getattr(album, "tracks", None) or [])
                    ]
                    album_keys = {
                        _published_path_key(getattr(track, "path", ""))
                        for album in built_albums for track in getattr(album, "tracks", None) or []
                    }
                    entries = {
                        path: entry for path, entry in entries.items()
                        if _published_path_key(path) in changed_keys | album_keys
                    }
                return built_albums, entries, _inventory_rows_from_albums(entries, built_albums)

            def unchanged_file_rows(rows: list[dict[str, object]]) -> set[str]:
                return _unchanged_row_fingerprints(connection, _unchanged_local_track_file_rows_sql(), rows)

            def identified_rows_to_write() -> list[dict[str, object]]:
                return [
                    row for row in track_file_rows
                    if row.get("file_object_id") is not None and _row_fingerprint(row) not in unchanged_track_file_rows
                ]

            from music_app.services import library_file_changes

            # A file step's handed-off paths (0468) are not this scan's: skipped, unless its proven step is
            # applied whole under the lock below (its files then stay in, as the rows the apply wrote).
            scanned_file_cache = file_cache
            handed = library_file_changes.handed_off(connection, scanned_file_cache, config=self._config)
            snapshot_file_cache = file_cache = {
                path: entry for path, entry in scanned_file_cache.items() if path not in handed.skip}
            albums, file_cache, (artist_rows, album_rows, featured_artist_rows, track_rows, track_file_rows) = (
                inventory_rows(snapshot_file_cache)
            )
            # Compare before the lock; under it, write only what changed.
            unchanged_track_file_rows = unchanged_file_rows(track_file_rows)
            written_rows = identified_rows_to_write()
            pictures: dict[str, PictureRead] = {}
            cover_proofs = _prove_covers_of_snapshot(
                connection, _track_paths_by_album(track_rows), cancellation, pictures)
            moved_pictures = pictures_of_moves(connection, written_rows, pictures)
            cancellation.check()
            with persistence_stage("publication.lock_wait"):
                connection.execute(_inventory_publication_advisory_lock_sql(caller="snapshot_save"))
                locked_at = perf_counter()
                connection.execute(relation_projection_advisory_lock_sql())
                publication_stack.enter_context(foreground_requests.holding_a_lock())
            cancellation.check()
            _ensure_bootstrap_context(connection)
            handed_now = library_file_changes.handed_off(connection, scanned_file_cache, config=self._config)
            if not handed_now.same(handed):
                # A step handed off, applied or released its files since the first read: build from what holds
                # under the lock, as for newer covers below.
                snapshot_file_cache = {
                    path: entry for path, entry in scanned_file_cache.items() if path not in handed_now.skip}
                albums, file_cache, (artist_rows, album_rows, featured_artist_rows, track_rows,
                                     track_file_rows) = inventory_rows(snapshot_file_cache)
                unchanged_track_file_rows = unchanged_file_rows(track_file_rows)
                written_rows = identified_rows_to_write()
            prepared_inventory_mutation_revision = library_file_changes.apply_ready(
                connection, handed_now, prepared_inventory_mutation_revision, config=self._config)
            if _load_cover_mutation_revision(connection) != prepared_cover_mutation_revision:
                # Covers were saved while this scan ran (the cover lookup runs during
                # scans). Keep the scan and take those newer covers instead of
                # discarding everything it read.
                newer_cover_entries = dict(
                    hydrated
                    for row in connection.execute(
                        _load_file_entries_sql(cover_changed_after=True),
                        {"source": _SOURCE, "cover_changed_after": prepared_cover_mutation_revision},
                    ).fetchall()
                    if (hydrated := _hydrated_file_entry(_row_mapping(row))) is not None
                )
                merged_file_cache = _with_newer_cover_selections(snapshot_file_cache, newer_cover_entries)
                if merged_file_cache is not snapshot_file_cache:
                    newer_cover_selections = {
                        path: {
                            field: merged_file_cache[path].get(field)
                            for field in (*_SCAN_ENTRY_COVER_SELECTION_FIELDS, *_SCAN_ENTRY_COVER_SIZE_FIELDS)
                        }
                        for path in newer_cover_entries
                        if path in merged_file_cache
                    }
                    snapshot_file_cache = merged_file_cache
                    albums, file_cache, (artist_rows, album_rows, featured_artist_rows, track_rows, track_file_rows) = (
                        inventory_rows(snapshot_file_cache)
                    )
                    unchanged_track_file_rows = unchanged_file_rows(track_file_rows)
                    written_rows = identified_rows_to_write()
            current_private_paths = [
                str(row["private_path"])
                for row in track_file_rows
                if str(row.get("private_path") or "")
            ]
            if (
                _load_inventory_mutation_revision(connection)
                != prepared_inventory_mutation_revision
            ):
                raise ScanCacheInventorySuperseded(
                    "Inventory changed through a structural tag edit while the scan snapshot was being prepared."
                )
            # A moved file's rows take its new path before the upserts, so its track and album carry over. A new path
            # is never an unchanged row, so only the rows this publication writes are looked up.
            written_paths = {str(row["private_path"]) for row in written_rows}
            adopted = adopt_moved_files(connection, (
                {**entry, "path": path} for path, entry in snapshot_file_cache.items() if path in written_paths
            ), moved_pictures=moved_pictures)
            moved_exceptions = {path: exception or None for path, exception in adopted.exceptions.items()}
            if moved_exceptions:
                snapshot_file_cache = {**snapshot_file_cache, **{
                    path: {**snapshot_file_cache[path], "exception_type": exception}
                    for path, exception in moved_exceptions.items()
                }}
                albums, file_cache, (artist_rows, album_rows, featured_artist_rows, track_rows, track_file_rows) = (
                    inventory_rows(snapshot_file_cache)
                )
                unchanged_track_file_rows = unchanged_file_rows(track_file_rows)
            from music_app.services.scoped_relation_projection import pending_scan_baseline, record_pending_scan_receipt
            pending_baseline = pending_scan_baseline(connection) if not rebuild_relation_projection else None
            # Relations belong to the library, not to one root's file snapshot: with a proven baseline, a fresh
            # library's first scan and a root change still publish from the relations that baseline proved.
            existing_snapshot = _load_existing_scan_snapshot(
                connection, None if pending_baseline is not None else root_identity,
            )
            existing_relation_views_payload = serialize_relation_views(
                existing_snapshot.get("relation_views")
            )
            relation_views_payload = existing_relation_views_payload
            resolved_relations_last_built = existing_snapshot.get(
                "relations_last_built"
            )
            snapshot_payload = {
                "source": _SOURCE,
                "library_root_identity": str(root_identity),
                "last_scan": float(last_scan or 0.0),
                "relations_last_built": _float_or_zero(resolved_relations_last_built),
                "written_at": datetime.now(timezone.utc).isoformat(),
            }
            # A bulk save alone (a first scan, a rescan of a library the planner does not know) analyzes its tables
            # here and at the steps below, at most seven times: after the artists, after 300 and after all albums and
            # credits, and after the first batch (_PIPELINE_BATCH_SIZE, 1,000 rows) of tracks and of files. ANALYZE
            # holds SHARE UPDATE EXCLUSIVE on them until this save commits: reads and row writes pass; see
            # BulkSaveStatistics for what would wait.
            statistics = BulkSaveStatistics(connection, len(track_rows), whole_snapshot=publish_paths is None)
            cancellation.check()
            for part in statistics.parts(artist_rows):
                _execute_pipeline_batches(connection, _upsert_local_artist_sql(), part)
            rename_reread_albums(connection, album_rows, track_rows, file_cache)
            _execute_semantic_local_album_key_adoptions(
                connection,
                album_rows,
                dependent_rows=(featured_artist_rows, track_rows),
            )
            _withhold_semantic_identity_conflicts(
                connection,
                album_rows=album_rows,
                featured_artist_rows=featured_artist_rows,
                track_rows=track_rows,
                track_file_rows=track_file_rows,
                separate_release_keys=set(separate_release_keys or set()),
            )
            prevented_aliases = _withhold_file_aliases(
                connection,
                album_rows=album_rows,
                featured_artist_rows=featured_artist_rows,
                track_rows=track_rows,
                track_file_rows=track_file_rows,
            )
            _assert_ordered_cover_album_membership_preserved(connection, track_rows, track_file_rows)
            cancellation.check()
            _name_moved_covers(album_rows, adopted.covers.places)
            for part in statistics.parts(album_rows, first=FIRST_REFRESH_ROWS):
                _execute_pipeline_batches(connection, _upsert_local_album_sql(), part)
            _settle_user_covers(connection, _track_paths_by_album(track_rows), cover_proofs)
            for part in statistics.parts(featured_artist_rows, first=FIRST_REFRESH_ROWS):
                _execute_pipeline_batches(connection, _upsert_local_album_featured_artist_sql(), part)
            featured_sync_params = {
                "current_featured_rows": _jsonb(
                    [
                        {
                            "album_key": row["album_key"],
                            "artist_key": row["artist_key"],
                            "featured_kind": row["featured_kind"],
                        }
                        for row in featured_artist_rows
                    ]
                ),
                "synchronized_sources": _SYNCHRONIZED_FEATURED_ARTIST_SOURCES,
            }
            if publish_paths is None:
                connection.execute(_synchronize_local_album_featured_artists_sql(), featured_sync_params)
            else:
                # The library-wide sync would drop every other album's credits.
                connection.execute(
                    _synchronize_targeted_local_album_featured_artists_sql(),
                    {**featured_sync_params, "affected_album_keys": sorted({row["album_key"] for row in album_rows})},
                )
            cancellation.check()
            _upsert_local_tracks_and_retire_vacated_albums(connection, track_rows, statistics.refresh)
            cancellation.check()
            _execute_set_based_batches(
                connection,
                _upsert_local_track_file_sql(),
                [row for row in track_file_rows if _row_fingerprint(row) not in unchanged_track_file_rows],
                statistics.refresh,
            )
            # A full publication found every alias again (a withheld path has no row, so it is read each time).
            _record_prevented_file_aliases(connection, prevented_aliases, clear_all=publish_paths is None)
            repaired_album_keys = sorted({
                str(getattr(album, "key", "")) for album in albums
                if getattr(album, "cover_selection_repair_previous", None)
            })
            if repaired_album_keys:
                repaired_cover_entries = {
                    str(payload["private_path"]): _row_mapping(payload.get("file_entry"))
                    for row in connection.execute(
                        _synchronize_album_cover_file_entries_sql(),
                        {"album_keys": repaired_album_keys},
                    ).fetchall()
                    if (payload := _row_mapping(row)).get("private_path")
                }
            ordered_album_keys = sorted({str(row.get("album_key") or "") for row in album_rows} - {""})
            if ordered_album_keys:
                repaired_cover_entries.update({
                    str(payload["private_path"]): _row_mapping(payload.get("file_entry"))
                    for row in connection.execute(
                        _synchronize_album_cover_file_entries_sql(ordered_only=True),
                        {"album_keys": ordered_album_keys},
                    ).fetchall()
                    if (payload := _row_mapping(row)).get("private_path")
                })
            cancellation.check()
            if publish_paths is None:  # a cache update never marks files stale
                unreachable_root_ids = list((unreachable_scope or {}).get("root_ids") or [])
                missing_candidates = connection.execute(
                    _scan_missing_candidates_sql(),
                    {
                        "current_paths": current_private_paths,
                        "source": _SOURCE,
                        "observed_root_ids": sorted(observed_library_root_ids or set()),
                        "unreachable_root_ids": unreachable_root_ids,
                    },
                ).fetchall()
                if deferred_missing_marks.defer(missing_candidates):
                    # Owner, 2026-12-01: the scan publishes and finishes; these files are marked after it.
                    deferred_missing_job = deferred_missing_marks.MissingMarkJob(
                        candidates=tuple(dict(_row_mapping(row)) for row in missing_candidates),
                        unreachable_root_ids=tuple(unreachable_root_ids),
                        unreachable_paths=tuple((unreachable_scope or {}).get("paths") or ()),
                        published_at=_first_row(connection.execute("select now() as published_at"))["published_at"],
                    )
                else:
                    _mark_missing_track_files(
                        connection,
                        missing_candidates,
                        unreachable_root_ids=unreachable_root_ids,
                        unreachable_paths=list((unreachable_scope or {}).get("paths") or []),
                    )
                    remove_untouched_deleted(
                        connection, (int(_row_mapping(row)["id"]) for row in missing_candidates),
                    )
                    deferred_missing_job = _moved_songs_job(connection, missing_candidates, unreachable_scope)
            # The albums this batch changed are separated before anything reads them (0464): the first
            # published state is the decided one.
            from music_app.services.album_separation_drain import decide_own_marks
            decide_own_marks(connection, self._config)
            cancellation.check()
            connection.execute(_retire_placeholder_albums_sql(), {"album_ids": None})
            relation_source_rows = list(
                connection.execute(load_relation_source_rows_sql()).fetchall()
            )
            source_fingerprint = relation_source_fingerprint(relation_source_rows)
            cancellation.check()
            if rebuild_relation_projection:
                relation_views = build_relation_views_from_postgres_rows(
                    self._config,
                    relation_source_rows,
                )
                cancellation.check()
                if not relation_projection_structure_complete(relation_views):
                    raise RuntimeError(
                        "Relation projection builder returned an incomplete projection."
                    )
                relations_last_built = datetime.now(timezone.utc).timestamp()
                relation_views_payload = serialize_relation_views(relation_views)
                resolved_relations_last_built = relations_last_built
            existing_projection_metadata = existing_snapshot.get(RELATION_PROJECTION_METADATA_KEY)
            projection_metadata = (
                dict(existing_projection_metadata)
                if isinstance(existing_projection_metadata, dict)
                else {}
            )
            if rebuild_relation_projection:
                projection_metadata = build_ready_relation_projection_metadata(
                    source_fingerprint,
                    reason="queued_cache_update",
                    duration_ms=(perf_counter() - publication_started_at) * 1000,
                    source_row_count=len(relation_source_rows),
                )
                with persistence_stage("publication.search_tables"):
                    replace_artist_family_projection_in_transaction(
                        connection,
                        relation_views_payload,
                        relations_last_built=_float_or_zero(
                            resolved_relations_last_built
                        ),
                    )
                    replace_artist_search_projection_in_transaction(
                        connection,
                        relation_views_payload,
                        metadata=projection_metadata,
                        relations_last_built=_float_or_zero(
                            resolved_relations_last_built
                        ),
                    )
                committed_relation_state = {
                    "relation_views": deserialize_relation_views(
                        relation_views_payload
                    ),
                    "relations_last_built": _float_or_zero(
                        resolved_relations_last_built
                    ),
                }
            elif (
                relation_projection_structure_complete(
                    existing_relation_views_payload
                )
                and str(projection_metadata.get("status") or "") == "ready"
                and str(projection_metadata.get("builder_version") or "")
                == RELATION_PROJECTION_BUILDER_VERSION
                and str(projection_metadata.get("built_from_fingerprint") or "")
                == source_fingerprint
            ):
                projection_metadata["source_fingerprint"] = source_fingerprint
            else:
                projection_metadata.update(
                    {
                        "status": "stale",
                        "source_fingerprint": source_fingerprint,
                        "rebuild_reason": "scan_inventory_changed",
                    }
                )
            snapshot_payload["relations_last_built"] = _float_or_zero(
                resolved_relations_last_built
            )
            snapshot_payload[RELATION_PROJECTION_METADATA_KEY] = projection_metadata
            cancellation.check()
            if projection_metadata.get('status') == 'ready':
                from music_app.services.scoped_relation_projection import replace_scoped_relation_projection
                replace_scoped_relation_projection(
                    connection, relation_source_rows, deserialize_relation_views(relation_views_payload),
                    metadata=projection_metadata, relations_last_built=resolved_relations_last_built,
                )
            snapshot_parameters = {"scan_cache": _jsonb(snapshot_payload)}
            if cover_inventory_checked_at:
                snapshot_parameters["cover_inventory_checked_at"] = _jsonb(cover_inventory_checked_at)
            connection.execute(
                _save_scan_snapshot_sql(record_cover_check=bool(cover_inventory_checked_at)), snapshot_parameters,
            )
            if completes_root_change:
                connection.execute(_clear_pending_root_change_sql(), {"root_identity": str(root_identity)})
            cancellation.check()
            if projection_metadata.get('status') == 'ready':
                from music_app.services.gallery_projection_postgres import finish_full_relation_publication
                with persistence_stage("publication.gallery"):
                    finish_full_relation_publication(
                        connection, self._config, deserialize_relation_views(relation_views_payload))
            def prepare_publication_commit():
                if before_commit is not None:
                    before_commit(connection)
                record_pending_scan_receipt(connection, pending_baseline, projection_metadata)
                if publish_paths is None:
                    from music_app.services.gallery_membership_catch_up import (
                        close_coverage_for_an_unlogged_publication,
                    )
                    close_coverage_for_an_unlogged_publication(connection)
                # A whole-library save prepared before this one must not
                # overwrite it: advancing the revision supersedes that save,
                # which then rebases onto this publication and retries.
                connection.execute(_increment_inventory_mutation_revision_sql())

            _seed_missing_tag_ratings(connection, self._config, albums)
            prepare_publication_commit()
            # From here a cancel request sends nothing: the commit guard alone decides, under the scan's own lock.
            cancellation.check()
            cancellation.unbind()
            if publication_commit_guard is not None:
                publication_commit_guard(connection.commit)
        _LOGGER.info(
            "Library publication files=%s albums=%s lock_wait_ms=%.0f lock_held_ms=%.0f facts_ms=%.0f entries_ms=%.0f "
            "search_tables_ms=%.0f gallery_ms=%.0f",
            len(track_file_rows), len(album_rows), stages["publication.lock_wait"],
            (perf_counter() - locked_at) * 1000,
            *(stages.get(f"publication.{part}", 0.0) for part in ("facts", "entries", "search_tables", "gallery")),
        )
        if deferred_missing_job is not None:
            deferred_missing_marks.queue(
                self._config, deferred_missing_job, connect=self._connect_to_database,
                after_batches=self._after_missing_marks_job(deferred_missing_job, after_missing_marks),
            )
        retry_waiting_catch_ups()
        if adopted.covers.undecided:
            repaired_cover_entries.update(self._follow_chosen_covers(adopted.covers.undecided))
        if repaired_cover_entries or newer_cover_selections or moved_exceptions:
            # The caller applies these to the in-memory library, so it shows the
            # covers saved during the scan as well as repaired ones, and moved songs' exceptions.
            committed_relation_state = dict(committed_relation_state or {})
            applied = {**newer_cover_selections, **repaired_cover_entries}
            for path, exception in moved_exceptions.items():
                applied[path] = {**applied.get(path, {}), "exception_type": exception}
            committed_relation_state["repaired_cover_entries"] = applied
        return committed_relation_state

    def _follow_chosen_covers(self, moved: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, object]]:
        """After a full scan, for the few albums whose move it learned of only under the lock: their chosen pictures
        are read now, and followed under a short lock of their own. Returns their files' entries; on an error the
        choice stays as recorded, and the scan is finished all the same."""
        moved = list(moved)
        try:
            with self._connect_to_database() as connection:
                pictures = pictures_of(connection, moved)
            if not pictures:
                return {}
            with self._connect_to_database() as connection:
                connection.execute(_inventory_publication_advisory_lock_sql(caller="moved_covers"))
                move_chosen_covers(connection, moved, pictures)
                rows = connection.execute(
                    _synchronize_album_cover_file_entries_sql(by_album_ids=True),
                    {"album_ids": sorted({int(row["album_id"]) for row in moved})}).fetchall()
            from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

            queue_journaled_relation_drain(self._config, connect=self._connect, **replay_connect_options(self._connect))
        except Exception:
            _LOGGER.exception("The chosen pictures of %s moved song(s) stay as they were recorded.", len(moved))
            return {}
        return {
            str(payload["private_path"]): _row_mapping(payload.get("file_entry"))
            for row in rows if (payload := _row_mapping(row)).get("private_path")
        }

    def finish_quick_scan(
        self,
        *,
        missing_paths: Iterable[str],
        root_identity: object,
        last_scan: float,
        observed_library_root_ids: set[str],
        unreachable_scope: Mapping[str, Iterable[str]],
        publication_commit_guard: Callable[[Callable[[], object]], object],
        cover_inventory_checked_at: dict[str, float] | None = None,
        progress: Callable[[dict[str, object]], None] | None = None,
        after_missing_marks: Callable[[int, deferred_missing_marks.MissingMarks], object] | None = None,
    ) -> dict[str, int]:
        """A quick scan's end (owner, 2026-12-01): its batches already published each album whose files changed.

        Here only the published files the walk no longer found are marked missing, read by path, and the scan's
        time is recorded. No album is republished, no relation is rebuilt or fingerprinted and no gallery scope is
        refreshed: the batches and the marks journal their albums, and the keyed drain publishes them before the
        scan reports its end, so the gallery it then refreshes shows them. More than a batch of marks runs after
        the scan, as a Full Rescan's do. Files already missing keep their reason until a Full Rescan.
        """
        unreachable_root_ids = sorted(str(value) for value in unreachable_scope.get("root_ids") or ())
        unreachable_paths = sorted(str(value) for value in unreachable_scope.get("paths") or ())
        deferred_missing_job = None
        with self._connect_to_database() as connection:
            connection.execute(_inventory_publication_advisory_lock_sql(caller="quick_scan"))
            _ensure_bootstrap_context(connection)
            missing_candidates = connection.execute(_quick_scan_missing_candidates_sql(), {
                "paths": sorted(set(missing_paths)), "source": _SOURCE,
                "root_ids": sorted(set(observed_library_root_ids) | set(unreachable_root_ids)),
            }).fetchall()
            if deferred_missing_marks.defer(missing_candidates):
                deferred_missing_job = deferred_missing_marks.MissingMarkJob(
                    candidates=tuple(dict(_row_mapping(row)) for row in missing_candidates),
                    unreachable_root_ids=tuple(unreachable_root_ids),
                    unreachable_paths=tuple(unreachable_paths),
                    published_at=_first_row(connection.execute("select now() as published_at"))["published_at"],
                )
            elif missing_candidates:
                _mark_missing_track_files(
                    connection, missing_candidates,
                    unreachable_root_ids=unreachable_root_ids, unreachable_paths=unreachable_paths,
                )
                remove_untouched_deleted(connection, (int(_row_mapping(row)["id"]) for row in missing_candidates))
                deferred_missing_job = _moved_songs_job(connection, missing_candidates, unreachable_scope)
            scan_cache = {
                "source": _SOURCE,
                "library_root_identity": str(root_identity),
                "last_scan": float(last_scan or 0.0),
                "written_at": datetime.now(timezone.utc).isoformat(),
            }
            parameters = {"scan_cache": _jsonb(scan_cache)}
            if cover_inventory_checked_at:
                parameters["cover_inventory_checked_at"] = _jsonb(cover_inventory_checked_at)
            connection.execute(
                _save_scan_snapshot_sql(record_cover_check=bool(cover_inventory_checked_at), merge=True), parameters,
            )
            connection.execute(_clear_pending_root_change_sql(), {"root_identity": str(root_identity)})
            # As every publication: a whole-library save prepared before this one rebases instead of overwriting it.
            connection.execute(_increment_inventory_mutation_revision_sql())
            publication_commit_guard(connection.commit)
        from music_app.services.gallery_projection_postgres import drain_journaled_relations

        # The scan's albums and these marks, by key, on the scan's thread.
        drain_journaled_relations(
            self._config, connect=self._connect, progress=progress, **replay_connect_options(self._connect))
        if deferred_missing_job is not None:
            deferred_missing_marks.queue(
                self._config, deferred_missing_job, connect=self._connect_to_database,
                after_batches=self._after_missing_marks_job(deferred_missing_job, after_missing_marks),
            )
        with self._connect_to_database() as connection:
            # The status's relations step reports the published artists, as a full publication's end does: one
            # count over the projection's primary key, no rebuild.
            return {"artist_count": int(_first_row(connection.execute(_published_artist_count_sql()))["artists"])}

    def _after_missing_marks_job(
        self, job: deferred_missing_marks.MissingMarkJob,
        announce: Callable[[int, deferred_missing_marks.MissingMarks], object] | None,
    ) -> Callable[[deferred_missing_marks.MissingMarks], object]:
        """Then the job's files that are present under another record are published as the watcher would report
        their deletion, which joins the two records (moved_track_files)."""
        publish_marks = self._after_deferred_missing_marks(announce)

        def after(marks: deferred_missing_marks.MissingMarks) -> object:
            published = publish_marks(marks)
            with self._connect_to_database() as connection:
                moved = set(files_now_elsewhere(
                    connection, (str(row["private_path"]) for row in job.candidates)).values())
            by_root: dict[str, list[str]] = {}
            for row in job.candidates:
                if str(row["private_path"]) in moved and row.get("root_id"):
                    by_root.setdefault(str(row["root_id"]), []).append(str(row["private_path"]))
            for root_id, paths in by_root.items():
                result = self.persist_targeted_inventory_mutation(
                    root_id=root_id, active_file_entries={}, deleted_paths=tuple(paths), caller="missing_marks")
                if announce is not None:
                    published = announce(int(result["inventory_mutation_revision"]), deferred_missing_marks.MissingMarks(
                        tuple(str(key) for key in result["affected_album_keys"]), tuple(paths)))
            return published

        return after

    def _after_deferred_missing_marks(
        self, announce: Callable[[int, deferred_missing_marks.MissingMarks], object] | None,
    ) -> Callable[[deferred_missing_marks.MissingMarks], object]:
        """The marks journal their albums. Marks that changed anything advance the inventory revision once, as the
        scan's publication would have (a save prepared before them rebases; a scan started during a long job is
        superseded at most once), and are announced as a watcher event is: the caller's live library takes the
        revision and queues the keyed drain, so open pages refresh to the missing albums. Otherwise only the drain
        publishes them by key."""
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

        def after(marks: deferred_missing_marks.MissingMarks) -> object:
            if marks.track_paths and announce is not None:
                with self._connect_to_database() as connection:
                    connection.execute(_inventory_publication_advisory_lock_sql(caller="missing_marks"))
                    revision = int(_row_mapping(_first_row(connection.execute(
                        _increment_inventory_mutation_revision_sql(),
                    ))).get("inventory_mutation_revision") or 0)
                return announce(revision, marks)
            return queue_journaled_relation_drain(self._config, connect=self._connect, **replay_connect_options(self._connect))

        return after

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for Postgres scan_cache persistence.")
        return self._connect(self._database_url)


class _SharedConnection:
    """The one connection a cover run's commits use, one transaction at a time.

    Each `with shared.transaction() as connection:` block is its own
    transaction: it commits on success and rolls back on error, as a fresh
    connection would, and the connection stays open for the next block. Worker
    threads of the run take turns. The connection opens with the run's first
    commit; one that breaks is closed, and the next commit opens a new one, so
    a lost connection fails only the commit that was using it."""

    def __init__(self, database_url: str, connect: Callable[[], Any]):
        self.database_url = database_url
        self._connect = connect
        self._lock = threading.Lock()
        self._connection: Any = None
        self._closed = False

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        with self._lock:
            if self._closed:
                # A lease opened now would never be returned to the pool.
                raise RuntimeError("The cover run's shared connection is closed.")
            if self._connection is None:
                self._connection = self._connect()
            connection = self._connection
            try:
                yield connection
            except BaseException:
                try:
                    connection.rollback()
                except Exception:
                    self._discard()
                raise
            else:
                try:
                    connection.commit()
                except Exception:
                    self._discard()
                    raise

    def _discard(self) -> None:
        connection, self._connection = self._connection, None
        try:
            connection.close()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._connection is not None:
                self._discard()


_SHARED_CONNECTION: ContextVar[_SharedConnection | None] = ContextVar("scan_cache_shared_connection", default=None)


@contextmanager
def shared_scan_cache_connection(config: dict[str, object]) -> Iterator[None]:
    """Provides the one connection a cover run's per-album commits share (in
    this context and contexts copied from it), and closes it on exit: a batch
    of albums costs one connection, not one per album."""
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip() if isinstance(config, dict) else ""
    if not database_url or _SHARED_CONNECTION.get() is not None:
        yield
        return
    shared = _SharedConnection(database_url, PostgresScanCacheAdapter(config)._connect_to_database)
    token = _SHARED_CONNECTION.set(shared)
    try:
        yield
    finally:
        _SHARED_CONNECTION.reset(token)
        shared.close()


def is_scan_cache_postgres_available(config: dict[str, object] | None) -> bool:
    if not isinstance(config, dict):
        return False
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    return bool(database_url) and psycopg is not None and callable(getattr(psycopg, "connect", None))


def _retire_removed_cue_sheets(connection: Any, root_id: str, removed_paths: list[str]) -> int:
    """The app took its own sheets at ``removed_paths`` away (Undo of a written sheet), so their songs are no songs of
    the album any more; those of a sheet that went missing stay listed as unavailable (_mark_missing_cue_sources).
    One statement in the caller's transaction: their programs are no longer active, their segments go, and so does
    each song that holds nothing the user gave it. A song kept is changed too, so the album is journaled either way.
    Returns how many songs left their album."""
    row = _first_row(connection.execute("""
        /* cue_retire_removed_sheets */
        with removed as (
          update library.cue_programs program
             set is_active = false, source_status = 'offline',
                 source_problems = '["CUE source is unavailable."]'::jsonb, updated_at = now()
            from library.library_roots root
           where root.id = program.library_root_id
             and coalesce(nullif(root.metadata ->> 'root_id', ''), root.id::text) = %(root_id)s
             and program.source_kind = 'external'
             and (program.is_active is true or program.is_valid is false)
             and library.local_path_key(root.root_path || '/' || program.source_identity) = any(array(
               select library.local_path_key(path) from unnest(%(removed_paths)s::text[]) path))
          returning program.id
        ), segments as (
          delete from library.cue_track_segments where program_id in (select id from removed) returning track_id
        ), songs as (
          update library.local_tracks track set metadata = track.metadata - 'cue_source_kind'
            from segments where track.id = segments.track_id
          returning track.id
        ), listed as (
          select count(*) as songs, array_agg(id) as ids from songs
        )
        -- A volatile function sees what its calling statement changed so far: here every segment gone.
        select listed.songs, (select count(*) from library.retire_unplayable_cue_tracks(listed.ids)) as retired
        from listed;
    """, {"root_id": root_id, "removed_paths": removed_paths}))
    return int(_row_mapping(row).get("songs") or 0) if row is not None else 0


def _mark_missing_cue_sources(connection: Any, root_id: str, missing_paths: list[str]) -> int:
    """The CUE programs of the sheets at ``missing_paths`` (or playing media under them) marked unavailable, in the
    caller's transaction; how many were."""
    marked = connection.execute(r"""
                    /* cue_mark_missing_sources */
                    update library.cue_programs program
                       set source_status = 'offline',
                           source_problems = '["CUE source is unavailable."]'::jsonb,
                           updated_at = now()
                      from library.library_roots root
                     where root.id = program.library_root_id
                       and coalesce(nullif(root.metadata ->> 'root_id', ''), root.id::text) = %(root_id)s
                       -- Also a sheet stored only with a problem (never active), so Problematic Files drops it.
                       and (program.is_active is true or program.is_valid is false)
                       and (
                         library.local_path_key(
                           root.root_path || '/' || split_part(program.source_identity, '#embedded-cue', 1)
                         ) = any(array(
                           select library.local_path_key(path)
                           from unnest(%(missing_paths)s::text[]) path
                         ))
                         or exists (
                           select 1
                           from unnest(%(missing_paths)s::text[]) path
                           where starts_with(
                             replace(library.local_path_key(
                               root.root_path || '/' || split_part(program.source_identity, '#embedded-cue', 1)
                             ), E'\\', '/'),
                             rtrim(replace(library.local_path_key(path), E'\\', '/'), '/') || '/'
                           )
                         )
                         or exists (
                           select 1
                           from library.cue_track_segments segment
                           join library.cue_media_sources media on media.id = segment.media_source_id
                           where segment.program_id = program.id
                             and (
                               library.local_path_key(media.private_path) = any(array(
                                 select library.local_path_key(path)
                                 from unnest(%(missing_paths)s::text[]) path
                               ))
                               or exists (
                                 select 1
                                 from unnest(%(missing_paths)s::text[]) path
                                 where starts_with(
                                   replace(library.local_path_key(media.private_path), E'\\', '/'),
                                   rtrim(replace(library.local_path_key(path), E'\\', '/'), '/') || '/'
                                 )
                               )
                             )
                         )
                       );
                """, {"root_id": root_id, "missing_paths": missing_paths})
    return max(0, int(getattr(marked, "rowcount", 0) or 0))


def select_scan_cache_adapter(config: dict[str, object]) -> ScanCacheAdapter:
    selection = select_runtime_persistence_adapter("scan_cache", config)
    if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        raise RuntimeError(
            f"scan_cache runtime persistence selected {selection.effective_backend}; "
            "Phase 6 runtime scan-cache persistence is Postgres-only."
        )
    return PostgresScanCacheAdapter(config)


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


# The journal's replay keeps one connection for all its batches (398 s for 15,000 albums on a hosted runner),
# so it leases from the maintenance pool: on a request connection it kept that pool's start-up warm-up waiting
# and one request connection lent for minutes. A replay that raises at a quick scan's end fails the scan, so
# its lease waits far longer than the pool's own 30 s: the pool holds every user it has at once, a replay
# set no limit on the relation lock it queued on before, and half an hour is four times the longest replay
# measured, yet ends a wait on a holder that never returns.
REPLAY_LEASE_WAIT_SECONDS = 1800.0


def replay_connect_options(connect: Any) -> dict[str, Any]:
    """The journal replay's connector, for a drain started on the adapter's own connector. A connector given to
    the adapter (a writer's own factory, a test's) stays the replay's as it is."""
    return {"replay_connect": _replay_connect} if connect is _connect else {}


def _replay_connect(database_url: str) -> Any:
    return _leased_connection(
        database_url, workload=MAINTENANCE_WORKLOAD, checkout_timeout_seconds=REPLAY_LEASE_WAIT_SECONDS,
    )


def _published_path_key(path: object) -> str:
    return os.path.normcase(os.path.normpath(str(path or "")))


def _without_nul_file_entries(file_cache: dict) -> dict:
    """Postgres text rejects NUL; one malformed tag must not block a whole root."""
    from music_app.services.metadata import without_nul_characters

    return {
        path: without_nul_characters(entry) if isinstance(entry, dict) else entry
        for path, entry in (file_cache or {}).items()
    }


def _jsonb(value: object) -> object:
    from music_app.services.metadata import without_nul_characters

    # Postgres jsonb rejects NUL; one malformed value must not abort a root.
    value = without_nul_characters(value)
    if Jsonb is None:
        return value
    return Jsonb(value)


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, dict):
        return row
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _first_row(cursor: object) -> object | None:
    fetchone = getattr(cursor, "fetchone", None)
    if callable(fetchone):
        return fetchone()
    fetchall = getattr(cursor, "fetchall", None)
    rows = list(fetchall()) if callable(fetchall) else []
    return rows[0] if rows else None


# A cover mutation holds its locks while it waits for the runtime lock, so every
# database lock wait in its transaction is bounded too (a timeout rolls back).
COVER_MUTATION_LOCK_WAIT_MS = 10000


def _bounded_cover_mutation_inventory_lock_sql() -> str:
    """The shared inventory lock, with lock waits bounded for the rest of the transaction."""
    lock = _inventory_publication_advisory_lock_sql(shared=True, caller="cover_write").strip().rstrip(";")
    return (
        f"{lock} from (select set_config('lock_timeout', "
        f"'{int(COVER_MUTATION_LOCK_WAIT_MS)}ms', true)) as bounded_lock_wait;"
    )


def _ensure_bootstrap_context(connection: Any) -> None:
    cursor = connection.execute(_bootstrap_context_ready_sql())
    if _first_row(cursor) is None:
        raise RuntimeError("Postgres scan_cache requires the bootstrap local owner/library context.")


def _execute_pipeline_batches(
    connection: Any,
    sql: str,
    rows: list[dict[str, object]],
) -> None:
    for batch_start in range(0, len(rows), _PIPELINE_BATCH_SIZE):
        batch_end = min(batch_start + _PIPELINE_BATCH_SIZE, len(rows))
        with connection.pipeline():
            for row_index in range(batch_start, batch_end):
                connection.execute(sql, rows[row_index])


def _input_rows_params(name: str, rows: list[dict[str, object]]) -> dict[str, object]:
    """`rows` as the JSON input `name`, with its size for a `limit %(input_row_count)s` hint. The planner sizes
    any jsonb_to_recordset at 100 rows, and for that many it hashes every artist or album of the library instead
    of looking each input row up by key (audit 2026-12-09, move-album)."""
    return {name: _jsonb(rows), "input_row_count": len(rows)}


def _execute_set_based_batches(
    connection: Any,
    sql: str,
    rows: list[dict[str, object]],
    after_first_batch: Callable[[], None] | None = None,
) -> list[Any]:
    """Run `sql` once per batch; return each batch's cursor."""
    cursors = []
    for batch_start in range(0, len(rows), _PIPELINE_BATCH_SIZE):
        batch_end = min(batch_start + _PIPELINE_BATCH_SIZE, len(rows))
        batch = [
            _jsonb_compatible(row)
            for row in rows[batch_start:batch_end]
        ]
        cursors.append(connection.execute(sql, _input_rows_params("rows", batch)))
        if batch_start == 0 and after_first_batch is not None:
            after_first_batch()
    return cursors


def _upsert_local_tracks_and_retire_vacated_albums(
    connection: Any,
    track_rows: list[dict[str, object]],
    after_first_batch: Callable[[], None] | None = None,
) -> None:
    """Upsert scanned tracks, then retire album rows the moves emptied. Where songs joined an album that held songs
    before the first of them arrived, they are named, so an album whose songs all went there is kept for them
    (empty_local_album_retirement). A rename to a new name names none and costs what it did."""
    joined: dict[tuple[int, int], set[int] | None] = {}
    moves = []
    for cursor in _execute_set_based_batches(connection, _upsert_local_track_sql(), track_rows, after_first_batch):
        for move in map(_row_mapping, cursor.fetchall()):
            moves.append((move["vacated_album_id"], move["successor_album_id"]))
            if move["successor_album_id"] is None:
                continue
            pair = (int(move["vacated_album_id"]), int(move["successor_album_id"]))
            # The first batch that moves a pair's songs tells: a later one finds the earlier songs there.
            songs = joined.setdefault(pair, set() if move.get("successor_held_songs") else None)
            if songs is not None:
                songs.update(int(track_id) for track_id in move.get("moved_track_ids") or ())
    retire_vacated_local_albums(
        connection, moves, moved_tracks={pair: songs for pair, songs in joined.items() if songs})


def _jsonb_compatible(value: object) -> object:
    if Jsonb is not None and isinstance(value, Jsonb):
        return _jsonb_compatible(value.obj)
    if isinstance(value, dict):
        return {
            str(key): _jsonb_compatible(nested_value)
            for key, nested_value in value.items()
        }
    if isinstance(value, list):
        return [_jsonb_compatible(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _ordered_cover_incoming_memberships(
    track_rows: list[dict[str, object]],
    track_file_rows: list[dict[str, object]],
) -> list[dict[str, object]] | None:
    """The publication's file memberships for the ordered-cover check; None when it publishes no files."""
    if not track_file_rows:
        if track_rows:
            raise ValueError("Scan cover preservation requires complete file membership.")
        return None
    albums_by_track = {}
    for row in track_rows:
        key = row.get("track_key")
        album_key = row.get("album_key")
        if (
            not isinstance(key, str) or not key
            or "album_key" not in row
            or (album_key is not None and (not isinstance(album_key, str) or not album_key.strip()))
            or key in albums_by_track
        ):
            raise ValueError("Scan cover preservation requires unambiguous track membership.")
        albums_by_track[key] = album_key
    incoming = []
    paths = set()
    checked_track_keys = set()
    for row in track_file_rows:
        path = row.get("private_path")
        key = row.get("track_key")
        if not isinstance(path, str) or not path or path in paths or key not in albums_by_track:
            raise ValueError("Scan cover preservation requires complete file membership.")
        paths.add(path)
        checked_track_keys.add(key)
        incoming.append({"track_key": key, "private_path": path, "album_key": albums_by_track[key]})
    if checked_track_keys != albums_by_track.keys():
        raise ValueError("Scan cover preservation requires complete file membership.")
    return incoming


def _ordered_cover_membership_result(result: Mapping[str, object], *, withheld_album_keys=frozenset()) -> bool | None:
    """Raise when the publication would move a selected album's members; else whether the checked albums
    hold an ordered selection (None when unknown). Members of a withheld album are not published."""
    blocked = result.get("blocked_album_keys")
    if isinstance(blocked, (list, tuple)):
        blocking = bool({str(key) for key in blocked} - {str(key) for key in withheld_album_keys})
    elif type(result.get("blocked_by_ordered_selection")) is bool:
        blocking = result["blocked_by_ordered_selection"]
    else:
        raise RuntimeError("Could not verify ordered cover album membership.")
    if blocking:
        raise OrderedCoverSelectionConflict("A scan cannot change the identity of an album with selected covers.")
    present = result.get("ordered_selection_present")
    return present if type(present) is bool else None


def _assert_ordered_cover_album_membership_preserved(
    connection: Any,
    track_rows: list[dict[str, object]],
    track_file_rows: list[dict[str, object]],
    *,
    album_keys: Iterable[str] = (),
) -> bool | None:
    """Reject scan-driven reassignment of a selected album's existing members.

    Returns whether any album of ``album_keys`` holds an ordered selection, read in the same statement
    (None when nothing was read), so a publication can skip its ordered-only cover sync.

    Called under the existing inventory publication lock, after same-ID key
    adoption. Source removal may mark a file stale, but cannot transfer a saved
    selection to another concrete album or silently detach its active members.
    """
    incoming = _ordered_cover_incoming_memberships(track_rows, track_file_rows)
    if incoming is None:
        return None
    return _ordered_cover_membership_result(_row_mapping(_first_row(connection.execute(
        _ordered_cover_album_membership_conflict_sql(),
        {"incoming_memberships": _jsonb(incoming), "album_keys": sorted(set(album_keys))},
    ))))


def _ordered_cover_album_membership_conflict_sql() -> str:
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        {_ordered_cover_membership_ctes_sql()}
        select {_ORDERED_MEMBERSHIP_COLUMNS} from ordered_membership
    """


_ORDERED_MEMBERSHIP_COLUMNS = (
    "ordered_membership.blocked_album_keys, ordered_membership.ordered_selection_present, "
    "cardinality(ordered_membership.blocked_album_keys) > 0 as blocked_by_ordered_selection"
)


def _ordered_cover_membership_ctes_sql() -> str:
    """CTEs after bootstrap_context ending in the one-row ordered_membership: the incoming album keys whose
    files or tracks a differently keyed album with an ordered selection holds, and whether any album of
    %(album_keys)s holds an ordered selection."""
    return f"""incoming_memberships as (
          select * from jsonb_to_recordset(%(incoming_memberships)s::jsonb)
            as item(private_path text, track_key text, album_key text)
        ),
        -- Each incoming file and track is looked up by key (offset 0 keeps the lookup per row): the planner
        -- guesses 100 rows for the JSON input and would otherwise scan every file and track.
        membership_targets as (
          select tracks.album_id, tracks.library_id, incoming.album_key
          from incoming_memberships incoming
          cross join bootstrap_context
          cross join lateral (select files.track_id from library.local_track_files files
            where files.private_path = incoming.private_path offset 0) as files
          cross join lateral (select tracks.album_id, tracks.library_id from library.local_tracks tracks
            where tracks.id = files.track_id and tracks.library_id = bootstrap_context.library_id offset 0) as tracks
          union all
          select tracks.album_id, tracks.library_id, incoming.album_key
          from incoming_memberships incoming
          cross join bootstrap_context
          cross join lateral (select tracks.album_id, tracks.library_id from library.local_tracks tracks
            where tracks.library_id = bootstrap_context.library_id and tracks.track_key = incoming.track_key
            offset 0) as tracks
        ),
        -- Materialized: its columns are read more than once. Each target's album is looked up by its id, as above.
        ordered_membership as materialized (
          select array(
            select distinct coalesce(membership_targets.album_key, '') from membership_targets
            cross join lateral (select album.album_key, album.metadata from library.local_albums album
              where album.id = membership_targets.album_id
                and album.library_id = membership_targets.library_id offset 0) as album
            where {_has_ordered_cover_selection_sql("album.metadata")}
              and album.album_key is distinct from membership_targets.album_key
          ) as blocked_album_keys,
          exists (
            select 1 from unnest(%(album_keys)s::text[]) as asked(album_key)
            cross join bootstrap_context
            cross join lateral (select album.metadata from library.local_albums album
              where album.library_id = bootstrap_context.library_id
                and album.album_key = asked.album_key offset 0) as album
            where {_has_ordered_cover_selection_sql("album.metadata")}
          ) as ordered_selection_present
        )"""


_SEMANTIC_IDENTITY_CONFLICTS_SQL = """
    with bootstrap_context as (
      select library.libraries.id as library_id
      from app.bootstrap_owners
      join library.libraries
        on library.libraries.owner_account_id = app.bootstrap_owners.account_id
       and library.libraries.name = 'Local Library'
       and library.libraries.library_kind = 'local'
      where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
      limit 1
    ), incoming as (
      select *
      from jsonb_to_recordset(%(incoming_albums)s::jsonb) as incoming(
        album_key text, artist_key text, title text, release_year integer, edition text
      )
      limit %(input_row_count)s -- the input size, for the planner (_input_rows_params)
    )
    select incoming.album_key, existing.album_key as existing_album_key
    from incoming
    join bootstrap_context on true
    -- Keyed per incoming album (offset 0): without statistics the planner read every album of the library. The
    -- albums are found by artist and title (0490) and their library is checked on the rows found: named in the
    -- lookup, it let that planner walk an index that starts with the library.
    cross join lateral (
      select artists.id from library.local_artists as artists
      where artists.library_id = bootstrap_context.library_id
        and artists.artist_key = incoming.artist_key offset 0
    ) as artists
    cross join lateral (
      select albums.album_key, albums.library_id from library.local_albums as albums
      where albums.artist_id = artists.id
        and nullif(btrim(albums.title), '') is not null
        and lower(btrim(albums.title)) = lower(btrim(incoming.title))
        and albums.release_year is not distinct from incoming.release_year
        and lower(btrim(coalesce(albums.metadata ->> 'edition', '')))
            = lower(btrim(coalesce(incoming.edition, '')))
        and albums.semantic_identity_discriminator = ''
        and albums.album_key <> incoming.album_key offset 0
    ) as existing
    where nullif(btrim(incoming.title), '') is not null
      and existing.library_id = bootstrap_context.library_id
"""


def _semantic_identity_conflicts_with_ordered_membership_sql() -> str:
    """The identity-conflict read and the ordered-cover membership check in one statement: one row per
    conflict, or one row with no conflict, each carrying the membership check's columns."""
    ctes, conflicts = _SEMANTIC_IDENTITY_CONFLICTS_SQL.split("\n    select incoming.album_key", 1)
    return f"""{ctes},
    {_ordered_cover_membership_ctes_sql()}
    select {_ORDERED_MEMBERSHIP_COLUMNS}, conflicts.album_key, conflicts.existing_album_key
    from ordered_membership
    left join (
      select incoming.album_key{conflicts}
    ) as conflicts on true
"""


# A new or changed file whose identity a row under another path already holds (design 2026-12-08, section 6).
_FILE_ALIAS_CONFLICTS_SQL = """
    with cleared as (
      -- A path read again is recorded again below if it is still an alias.
      delete from library.prevented_file_aliases prevented
      where prevented.alias_path in (
        select incoming.private_path from jsonb_to_recordset(%(incoming)s::jsonb) as incoming(private_path text)
      )
    )
    -- A value, not an exists(): that may be answered by reading every file's path.
    select incoming.private_path, existing.private_path as existing_path,
      coalesce((
        select true from library.local_track_files own where own.private_path = incoming.private_path limit 1
      ), false) as indexed
    from jsonb_to_recordset(%(incoming)s::jsonb)
      as incoming(private_path text, file_volume_id bigint, file_object_id numeric)
    left join lateral (
      select files.private_path
      from library.local_track_files files
      where files.file_volume_id = incoming.file_volume_id
        and files.file_object_id = incoming.file_object_id
        and library.local_path_key(files.private_path) <> library.local_path_key(incoming.private_path)
      order by files.id
      limit 1
    ) existing on true
"""

# After the upsert, so a kept file indexed in this same publication has its row. A record whose alias path is
# gone (deleted, or under a deleted folder), or that a full publication no longer found, is cleared.
_RECORD_PREVENTED_FILE_ALIASES_SQL = """
    with bootstrap_context as materialized (
      select library.libraries.id as library_id
      from app.bootstrap_owners
      join library.libraries
        on library.libraries.owner_account_id = app.bootstrap_owners.account_id
       and library.libraries.name = 'Local Library'
       and library.libraries.library_kind = 'local'
      where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
      limit 1
    ),
    cleared as (
      delete from library.prevented_file_aliases prevented
      using bootstrap_context
      where prevented.library_id = bootstrap_context.library_id
        and prevented.alias_path not in (
          select aliases.alias_path from jsonb_to_recordset(%(aliases)s::jsonb) as aliases(alias_path text)
        )
        and (
          %(clear_all)s
          or prevented.alias_path = any(%(cleared_paths)s::text[])
          or exists (
            select 1 from unnest(%(cleared_subtrees)s::text[]) as subtree(path)
            where starts_with(prevented.alias_path, rtrim(rtrim(subtree.path, '/'), chr(92)) || '/')
               or starts_with(prevented.alias_path, rtrim(rtrim(subtree.path, '/'), chr(92)) || chr(92))
          )
        )
    )
    insert into library.prevented_file_aliases
      (library_id, alias_path, track_file_id, file_volume_id, file_object_id, detected_at)
    select bootstrap_context.library_id, aliases.alias_path, files.id, files.file_volume_id, files.file_object_id,
           now()
    from bootstrap_context
    cross join jsonb_to_recordset(%(aliases)s::jsonb) as aliases(alias_path text, kept_path text)
    join library.local_track_files files on files.private_path = aliases.kept_path
    where files.file_object_id is not null
    on conflict (library_id, alias_path) do update
      set track_file_id = excluded.track_file_id,
          file_volume_id = excluded.file_volume_id,
          file_object_id = excluded.file_object_id,
          detected_at = excluded.detected_at
"""


def _withhold_file_aliases(
    connection: Any,
    *,
    album_rows: list[dict[str, object]],
    featured_artist_rows: list[dict[str, object]],
    track_rows: list[dict[str, object]],
    track_file_rows: list[dict[str, object]],
    stat: Callable[[str], os.stat_result] = os.stat,
) -> list[dict[str, str]]:
    """Never index one file twice (design 2026-12-08, section 6): a new or changed file whose identity a row under
    another path holds, or another file of this publication holds, gets no second row. The existing row stays as
    it is; the alias is returned for the record. An existing row whose path no longer holds that file (the file
    moved) is no alias: one stat per conflicting row tells them apart, and only conflicts are statted.

    Albums left without a track are withheld with their tracks. One indexed query, and only for rows that carry an
    identity (a metadata read of a new or changed file).
    """
    identified = sorted(
        (row for row in track_file_rows if row.get("file_object_id") is not None),
        key=lambda row: str(row.get("private_path") or ""),
    )
    if not identified:
        return []
    found_rows = [
        _row_mapping(raw)
        for raw in connection.execute(_FILE_ALIAS_CONFLICTS_SQL, {"incoming": _jsonb([
            {"private_path": str(row.get("private_path") or ""), "file_volume_id": row["file_volume_id"],
             "file_object_id": row["file_object_id"]}
            for row in identified
        ])}).fetchall()
    ]
    # A path that already has its row keeps it, alias or not: existing rows are reported, never withdrawn.
    indexed = {str(found["private_path"]) for found in found_rows if found.get("indexed")}
    aliases: dict[str, str] = {}
    first_path_by_identity: dict[tuple[int, str], str] = {}
    for row in identified:
        path = str(row.get("private_path") or "")
        kept = first_path_by_identity.setdefault((int(row["file_volume_id"]), str(row["file_object_id"])), path)
        if path not in indexed and local_path_key(kept) != local_path_key(path):
            aliases[path] = kept
    by_path = {str(row.get("private_path") or ""): row for row in identified}
    for found in found_rows:
        path, existing_path = str(found["private_path"]), str(found.get("existing_path") or "")
        if not existing_path or path in indexed or path in aliases:
            continue
        row = by_path[path]
        try:
            existing = stat(existing_path)
        except OSError:
            continue  # moved here unproven (adopt_moved_files took the proven moves): its old row is marked missing
        if existing.st_ino and (int(existing.st_dev), str(int(existing.st_ino))) == (
            int(row["file_volume_id"]), str(row["file_object_id"]),
        ):
            aliases[path] = existing_path
    if not aliases:
        return []
    withheld_track_keys = {
        str(row.get("track_key") or "") for row in track_file_rows if str(row.get("private_path") or "") in aliases
    }
    track_file_rows[:] = [row for row in track_file_rows if str(row.get("private_path") or "") not in aliases]
    remaining_track_keys = {str(row.get("track_key") or "") for row in track_file_rows}
    withheld_track_keys -= remaining_track_keys
    track_rows[:] = [row for row in track_rows if str(row.get("track_key") or "") not in withheld_track_keys]
    kept_album_keys = {str(row.get("album_key") or "") for row in track_rows}
    album_rows[:] = [row for row in album_rows if str(row.get("album_key") or "") in kept_album_keys]
    featured_artist_rows[:] = [
        row for row in featured_artist_rows if str(row.get("album_key") or "") in kept_album_keys
    ]
    _LOGGER.warning("Did not index %s file(s) already indexed under another path.", len(aliases))
    return [{"alias_path": path, "kept_path": kept} for path, kept in sorted(aliases.items())]


def _record_prevented_file_aliases(
    connection: Any,
    aliases: list[dict[str, str]],
    *,
    cleared_paths: Iterable[str] = (),
    cleared_subtrees: Iterable[str] = (),
    clear_all: bool = False,
) -> None:
    """One statement, and none when nothing was withheld and nothing that could clear a record changed."""
    cleared_paths, cleared_subtrees = sorted(cleared_paths), sorted(cleared_subtrees)
    if aliases or cleared_paths or cleared_subtrees or clear_all:
        connection.execute(_RECORD_PREVENTED_FILE_ALIASES_SQL, {
            "aliases": _jsonb(aliases), "cleared_paths": cleared_paths, "cleared_subtrees": cleared_subtrees,
            "clear_all": clear_all,
        })


def _withhold_semantic_identity_conflicts(
    connection: Any,
    *,
    album_rows: list[dict[str, object]],
    featured_artist_rows: list[dict[str, object]],
    track_rows: list[dict[str, object]],
    track_file_rows: list[dict[str, object]],
    separate_release_keys: set[str],
    ordered_probe: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    """Keep one album's identity collision from rolling back a whole publication.

    ``ordered_probe`` ({"incoming_memberships", "album_keys"}) asks the same statement for the ordered-cover
    membership check; its row is stored under "result" when the statement ran.

    Two different album keys may resolve to the same semantic identity (artist,
    title, year, edition). The unique index then rejects the upsert and aborts
    every other album in the same root. Albums that would collide are withheld
    from this publication: their existing rows stay exactly as they are, nothing
    is merged or re-owned, and the conflicts are returned for diagnostics.
    """
    def identity(row: dict[str, object]) -> tuple[object, ...]:
        metadata = _jsonb_compatible(row.get("metadata"))
        edition = metadata.get("edition") if isinstance(metadata, dict) else None
        return (
            row.get("artist_key"),
            " ".join(str(row.get("title") or "").casefold().split()),
            safe_int(row.get("release_year")),
            str(edition or "").strip().casefold(),
        )

    def is_separate_release(row: dict[str, object]) -> bool:
        metadata = _jsonb_compatible(row.get("metadata"))
        owner = (metadata.get("album_artist") if isinstance(metadata, dict) else None) or ""
        edition = metadata.get("edition") if isinstance(metadata, dict) else None
        return album_separate_release_key(str(owner), str(row.get("title") or ""), str(edition or "")) in separate_release_keys

    candidates = [
        row for row in album_rows
        if row.get("artist_key") and str(row.get("title") or "").strip() and not is_separate_release(row)
    ]
    conflicts: dict[str, dict[str, object]] = {}
    keys_by_identity: dict[tuple[object, ...], set[str]] = {}
    for row in candidates:
        keys_by_identity.setdefault(identity(row), set()).add(str(row.get("album_key") or ""))
    for row in candidates:
        if len(keys_by_identity[identity(row)]) > 1:
            conflicts[str(row["album_key"])] = {
                "album_key": str(row["album_key"]), "title": row.get("title"),
                "release_year": row.get("release_year"),
                "conflicting_album_keys": sorted(keys_by_identity[identity(row)] - {str(row["album_key"])}),
            }
    if candidates:
        incoming = []
        for row in candidates:
            metadata = _jsonb_compatible(row.get("metadata"))
            incoming.append({
                "album_key": row.get("album_key"), "artist_key": row.get("artist_key"),
                "title": row.get("title"), "release_year": safe_int(row.get("release_year")),
                "edition": metadata.get("edition") if isinstance(metadata, dict) else None,
            })
        rows = connection.execute(
            _semantic_identity_conflicts_with_ordered_membership_sql() if ordered_probe is not None
            else _SEMANTIC_IDENTITY_CONFLICTS_SQL,
            _input_rows_params("incoming_albums", incoming) if ordered_probe is None else {
                **_input_rows_params("incoming_albums", incoming),
                "incoming_memberships": _jsonb(ordered_probe["incoming_memberships"]),
                "album_keys": sorted(ordered_probe["album_keys"]),
            },
        ).fetchall()
        for raw in rows:
            found = _row_mapping(raw)
            if ordered_probe is not None:
                ordered_probe.setdefault("result", found)
                if found.get("album_key") is None:
                    continue
            album_key = str(found.get("album_key") or "")
            existing_key = str(found.get("existing_album_key") or "")
            row = next((item for item in candidates if str(item.get("album_key")) == album_key), {})
            entry = conflicts.setdefault(album_key, {
                "album_key": album_key, "title": row.get("title"),
                "release_year": row.get("release_year"), "conflicting_album_keys": [],
            })
            if existing_key and existing_key not in entry["conflicting_album_keys"]:
                entry["conflicting_album_keys"] = sorted({*entry["conflicting_album_keys"], existing_key})
    if not conflicts:
        return []
    withheld_keys = set(conflicts)
    withheld_track_keys = {
        str(row.get("track_key") or "") for row in track_rows if str(row.get("album_key") or "") in withheld_keys
    }
    withheld_paths = sorted(
        str(row.get("private_path") or "") for row in track_file_rows
        if str(row.get("track_key") or "") in withheld_track_keys
    )
    album_rows[:] = [row for row in album_rows if str(row.get("album_key") or "") not in withheld_keys]
    featured_artist_rows[:] = [
        row for row in featured_artist_rows if str(row.get("album_key") or "") not in withheld_keys
    ]
    track_rows[:] = [row for row in track_rows if str(row.get("album_key") or "") not in withheld_keys]
    track_file_rows[:] = [
        row for row in track_file_rows if str(row.get("track_key") or "") not in withheld_track_keys
    ]
    _LOGGER.warning(
        "Withheld %s album(s) whose semantic identity collides with another album key; "
        "their existing rows are unchanged: %s",
        len(conflicts),
        [
            {key: entry[key] for key in ("album_key", "title", "release_year", "conflicting_album_keys")}
            for entry in conflicts.values()
        ],
    )
    return [
        {**entry, "withheld_track_file_count": len(withheld_paths)} for entry in conflicts.values()
    ]


def _execute_semantic_local_album_key_adoptions(
    connection: Any,
    album_rows: list[dict[str, object]],
    *,
    dependent_rows: tuple[list[dict[str, object]], ...] = (),
) -> None:
    """Give each incoming album the persisted album that holds its identity.

    An unowned incoming key is adopted by the identity holder. With
    `dependent_rows`, an incoming key owned by another album is redirected to
    the holder instead, so its upsert cannot move that album onto a held
    identity.
    """
    def incoming_albums() -> list[dict[str, object]]:
        incoming = []
        for album_row in album_rows:
            metadata = _jsonb_compatible(album_row.get("metadata"))
            metadata = metadata if isinstance(metadata, dict) else {}
            incoming.append(
                {
                    "artist_key": album_row.get("artist_key"),
                    "album_key": album_row.get("album_key"),
                    "title": album_row.get("title"),
                    "release_year": album_row.get("release_year"),
                    "edition": metadata.get("edition"),
                    "album_artist": metadata.get("album_artist"),
                }
            )
        return incoming

    if not album_rows:
        return
    if dependent_rows:
        redirects = {
            str(row["incoming_album_key"]): str(row["holder_album_key"])
            for row in map(
                _row_mapping,
                connection.execute(
                    _semantic_identity_holder_redirect_sql(),
                    _input_rows_params("incoming_albums", incoming_albums()),
                ).fetchall(),
            )
        }
        if redirects:
            kept_keys = {str(row.get("album_key") or "") for row in album_rows} - set(redirects)
            redirected_rows = []
            for album_row in album_rows:
                holder_key = redirects.get(str(album_row.get("album_key") or ""))
                if holder_key is None:
                    redirected_rows.append(album_row)
                elif holder_key not in kept_keys:
                    kept_keys.add(holder_key)
                    redirected_rows.append({**album_row, "album_key": holder_key})
            album_rows[:] = redirected_rows
            for rows in dependent_rows:
                for row in rows:
                    holder_key = redirects.get(str(row.get("album_key") or ""))
                    if holder_key is not None:
                        row["album_key"] = holder_key

    select_adoptions, *rekey_statements = _semantic_local_album_key_adoption_sql()
    adoptions = [
        _row_mapping(row)
        for row in connection.execute(
            select_adoptions,
            _input_rows_params("incoming_albums", incoming_albums()),
        ).fetchall()
    ]
    if not adoptions:
        return
    # One adoption per album and per canonical key, as the former temporary table's keys enforced.
    if (
        len({row["album_id"] for row in adoptions}) != len(adoptions)
        or len({(row["library_id"], row["canonical_album_key"]) for row in adoptions}) != len(adoptions)
    ):
        raise RuntimeError("Semantic album key adoption matched an album or canonical key more than once.")
    parameters = {
        f"{column}s": [row[column] for row in adoptions]
        for column in ("album_id", "library_id", "previous_album_key", "canonical_album_key")
    }
    for statement in rekey_statements:
        connection.execute(statement, parameters)


def _semantic_identity_holder_redirect_sql() -> str:
    """Pair incoming keys owned by another album with their identity holder.

    The identity is the one `_upsert_local_album_sql` would give the owner
    (its year survives a stored release date) and the semantic discriminator
    trigger would leave empty (not a separate release), matching
    `local_albums_semantic_identity_key`. A holder that is itself an incoming
    row with another identity is moving away and is left alone.
    """
    return """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id =
               app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        incoming_albums as materialized (
          select
            incoming.artist_key,
            incoming.album_key,
            lower(btrim(incoming.title)) as normalized_title,
            incoming.release_year,
            lower(btrim(coalesce(incoming.edition, ''))) as normalized_edition,
            incoming.album_artist
          from jsonb_to_recordset(%(incoming_albums)s::jsonb) as incoming(
            artist_key text,
            album_key text,
            title text,
            release_year integer,
            edition text,
            album_artist text
          )
          where nullif(btrim(incoming.album_key), '') is not null
            and nullif(btrim(incoming.title), '') is not null
          limit %(input_row_count)s -- the input size, for the planner (_input_rows_params)
        )
        select distinct
          incoming_albums.album_key as incoming_album_key,
          holder.album_key as holder_album_key
        from bootstrap_context
        join library.local_artists as artists
          on artists.library_id = bootstrap_context.library_id
        join incoming_albums
          on incoming_albums.artist_key = artists.artist_key
        join library.local_albums as owner
          on owner.library_id = bootstrap_context.library_id
         and owner.album_key = incoming_albums.album_key
        join library.local_albums as holder
          on holder.library_id = bootstrap_context.library_id
         and holder.id <> owner.id
         and holder.artist_id = artists.id
         and lower(btrim(holder.title)) = incoming_albums.normalized_title
         and holder.release_year is not distinct from case
               when nullif(owner.metadata ->> 'release_date', '') is not null
               then owner.release_year
               else incoming_albums.release_year
             end
         and lower(btrim(coalesce(holder.metadata ->> 'edition', ''))) =
             incoming_albums.normalized_edition
         and holder.semantic_identity_discriminator = ''
        where not exists (
            select 1
            from library.separate_releases
            where separate_releases.library_id = bootstrap_context.library_id
              and separate_releases.release_key = concat_ws(
                    '::',
                    lower(btrim(coalesce(
                      nullif(btrim(incoming_albums.album_artist), ''),
                      artists.name,
                      ''
                    ))),
                    incoming_albums.normalized_title,
                    nullif(incoming_albums.normalized_edition, '')
                  )
          )
          and not exists (
            select 1
            from incoming_albums as moving_holder
            where moving_holder.album_key = holder.album_key
              and (
                moving_holder.artist_key,
                moving_holder.normalized_title,
                moving_holder.release_year,
                moving_holder.normalized_edition
              ) is distinct from (
                incoming_albums.artist_key,
                incoming_albums.normalized_title,
                incoming_albums.release_year,
                incoming_albums.normalized_edition
              )
          );
    """


def _with_cte(cte_sql: str, statement: str) -> str:
    """Prefix `statement` with `cte_sql`, merging into a `with` it already opens."""
    if statement[:5].lower() == "with ":
        return f"with {cte_sql},\n{statement[5:]}"
    return f"with {cte_sql}\n{statement}"


def _semantic_local_album_key_adoption_sql() -> tuple[str, ...]:
    """Select and lock the adoptions, then rekey their dependents.

    The rekey statements read the selected adoptions back as array parameters
    (`album_ids`, `library_ids`, `previous_album_keys`, `canonical_album_keys`),
    so a save issues no DDL.
    """
    adoptions_cte = """semantic_album_key_adoptions as (
          select *
          from unnest(
            %(album_ids)s::bigint[],
            %(library_ids)s::bigint[],
            %(previous_album_keys)s::text[],
            %(canonical_album_keys)s::text[]
          ) as adoptions(album_id, library_id, previous_album_key, canonical_album_key)
        )"""
    sql = """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id =
               app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        incoming_albums as materialized (
          select
            incoming.artist_key,
            incoming.album_key,
            incoming.title,
            incoming.release_year,
            incoming.edition
          from jsonb_to_recordset(%(incoming_albums)s::jsonb) as incoming(
            artist_key text,
            album_key text,
            title text,
            release_year integer,
            edition text
          )
          where nullif(btrim(incoming.album_key), '') is not null
            and nullif(btrim(incoming.title), '') is not null
          limit %(input_row_count)s -- the input size, for the planner (_input_rows_params)
        )
        select
          albums.id as album_id,
          albums.library_id,
          albums.album_key as previous_album_key,
          incoming_albums.album_key as canonical_album_key
        from bootstrap_context
        join library.local_artists as artists
          on artists.library_id = bootstrap_context.library_id
        join incoming_albums
          on incoming_albums.artist_key = artists.artist_key
        join library.local_albums as albums
          on albums.library_id = bootstrap_context.library_id
         and albums.artist_id = artists.id
         and lower(btrim(albums.title)) =
             lower(btrim(incoming_albums.title))
         and albums.release_year is not distinct from
             incoming_albums.release_year
         and lower(
               btrim(coalesce(albums.metadata ->> 'edition', ''))
             ) = lower(btrim(coalesce(incoming_albums.edition, '')))
         and albums.semantic_identity_discriminator = ''
         and albums.album_key <> incoming_albums.album_key
        where not exists (
          select 1
          from library.local_albums as canonical_key_owner
          where canonical_key_owner.library_id = albums.library_id
            and canonical_key_owner.album_key = incoming_albums.album_key
        )
        order by albums.id
        for update of albums;

        insert into library.ignored_versions (
          library_id,
          version_key,
          created_at,
          metadata
        )
        select
          ignored.library_id,
          adoptions.canonical_album_key,
          ignored.created_at,
          ignored.metadata
        from semantic_album_key_adoptions as adoptions
        join library.ignored_versions as ignored
          on ignored.library_id = adoptions.library_id
         and ignored.version_key = adoptions.previous_album_key
        on conflict (library_id, version_key) do update
        set
          created_at = least(
            library.ignored_versions.created_at,
            excluded.created_at
          ),
          metadata = excluded.metadata || library.ignored_versions.metadata;

        delete from library.ignored_versions
        using semantic_album_key_adoptions as adoptions
        where library.ignored_versions.library_id = adoptions.library_id
          and library.ignored_versions.version_key =
              adoptions.previous_album_key;

        insert into library.manual_versions (
          library_id,
          child_key,
          parent_key,
          created_at,
          updated_at,
          metadata
        )
        select distinct on (
          mapped_version.library_id,
          mapped_version.child_key
        )
          mapped_version.library_id,
          mapped_version.child_key,
          mapped_version.parent_key,
          mapped_version.created_at,
          mapped_version.updated_at,
          mapped_version.metadata
        from (
          select
            versions.library_id,
            coalesce(
              child_adoption.canonical_album_key,
              versions.child_key
            ) as child_key,
            coalesce(
              parent_adoption.canonical_album_key,
              versions.parent_key
            ) as parent_key,
            versions.child_key as original_child_key,
            versions.created_at,
            versions.updated_at,
            versions.metadata
          from library.manual_versions as versions
          left join semantic_album_key_adoptions as child_adoption
            on child_adoption.library_id = versions.library_id
           and child_adoption.previous_album_key = versions.child_key
          left join semantic_album_key_adoptions as parent_adoption
            on parent_adoption.library_id = versions.library_id
           and parent_adoption.previous_album_key = versions.parent_key
          where child_adoption.album_id is not null
             or parent_adoption.album_id is not null
        ) as mapped_version
        where mapped_version.child_key <> mapped_version.parent_key
        order by
          mapped_version.library_id,
          mapped_version.child_key,
          (
            mapped_version.original_child_key =
            mapped_version.child_key
          ) desc,
          mapped_version.updated_at desc
        on conflict (library_id, child_key) do update
        set
          parent_key = excluded.parent_key,
          created_at = least(
            library.manual_versions.created_at,
            excluded.created_at
          ),
          updated_at = greatest(
            library.manual_versions.updated_at,
            excluded.updated_at
          ),
          metadata = excluded.metadata || library.manual_versions.metadata;

        delete from library.manual_versions
        using semantic_album_key_adoptions as adoptions
        where library.manual_versions.library_id = adoptions.library_id
          and (
            library.manual_versions.child_key =
              adoptions.previous_album_key
            or library.manual_versions.parent_key =
              adoptions.previous_album_key
          );

        update library.local_mbid_assertions as assertions
        set target_key = adoptions.canonical_album_key
        from semantic_album_key_adoptions as adoptions
        where assertions.album_id = adoptions.album_id
          and assertions.target_kind = 'album';

        update ops.cover_lookup_tasks as tasks
        set album_key = adoptions.canonical_album_key,
            metadata = jsonb_set(
              coalesce(tasks.metadata, '{}'::jsonb),
              '{source_payload}',
              coalesce(tasks.metadata -> 'source_payload', '{}'::jsonb)
                || jsonb_build_object(
                     'album_payload',
                     coalesce(
                       tasks.metadata #> '{source_payload,album_payload}',
                       '{}'::jsonb
                     ) || jsonb_build_object(
                       'id', adoptions.album_id,
                       'album_id', adoptions.album_id,
                       'key', adoptions.canonical_album_key
                     )
                   ),
              true
            )
        from semantic_album_key_adoptions as adoptions
        where tasks.library_id = adoptions.library_id
          and tasks.album_key = adoptions.previous_album_key;

        with updated_album_ratings as (
          update app.album_ratings as ratings
          set
            album_key = adoptions.canonical_album_key,
            updated_at = now()
          from semantic_album_key_adoptions as adoptions
          where ratings.library_id = adoptions.library_id
            and ratings.album_key = adoptions.previous_album_key
          returning ratings.id
        )
        update library.local_albums as albums
        set album_key = adoptions.canonical_album_key
        from semantic_album_key_adoptions as adoptions
        where albums.id = adoptions.album_id;
    """
    select_adoptions, *rekey_statements = (
        statement.strip()
        for statement in sql.split(";")
        if statement.strip()
    )
    return (
        select_adoptions,
        *(_with_cte(adoptions_cte, statement) for statement in rekey_statements),
    )


def _retains_blank_album_membership(
    changed_paths: list[str],
    previous_entries: dict[str, dict[str, object]],
    updated_entries: dict[str, dict[str, object]],
    evidence: Mapping[str, dict[str, object]] | None = None,
) -> bool:
    source_name = str(next(iter(previous_entries.values())).get("album") or "").strip()
    siblings = (updated_entries if evidence is None else evidence).values()
    # Owner rule (2026-11-29): an exception track is loose; only a blank-Album track without one may keep
    # its inferred album.
    return bool(source_name) and all(
        str(infer_blank_album_membership(updated_entries[path], siblings) or "").casefold()
        == source_name.casefold()
        and not normalize_exception_value(updated_entries[path].get("exception_type"))
        for path in changed_paths
    )



def assert_ordered_cover_exception_overrides_allowed(
    connection: Any, updates: Mapping[str, object], *, replace: bool = False,
) -> None:
    """Guard active exception membership under the caller's inventory barrier.

    Dormant legacy keys have no active membership to change. Replacement also
    removes omitted overrides, revealing the scanned exception underneath. A
    non-path binding can reveal another track-level override; until that identity
    transition is supported, do not guess its ordered-cover ownership.
    """
    rows = connection.execute(
        _ordered_cover_exception_override_paths_sql(),
        {"override_keys": sorted(updates), "replace": replace},
    ).fetchall()
    affected: dict[str, object] = {}
    for raw_row in rows:
        row = _row_mapping(raw_row)
        path = row.get("private_path")
        if (
            not isinstance(path, str) or not path.strip() or path in affected
            or "scanned_exception_type" not in row
            or type(row.get("ambiguous_override_binding")) is not bool
            or type(row.get("has_ordered_selection")) is not bool
            or (row["ambiguous_override_binding"] and row["has_ordered_selection"])
        ):
            raise OrderedCoverSelectionConflict(
                "This edit cannot preserve saved ordered cover ownership. "
                "Reload the affected tracks before changing their album identity."
            )
        affected[path] = updates.get(path, {"exception_type": row.get("scanned_exception_type")})
    assert_ordered_cover_edit_updates_allowed(connection, affected)


def _ordered_cover_exception_override_paths_sql() -> str:
    return f"""
        with bootstrap_context as materialized (
          select lib.id as library_id from library.libraries lib
          join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
          where owner.owner_key = 'local-bootstrap-owner'
            and lib.name = 'Local Library' and lib.library_kind = 'local'
          limit 1
        )
        select files.private_path,
               files.metadata #>> '{{scan_cache,file_entry,exception_type}}' as scanned_exception_type,
               (
                 (tracks.track_key = any(%(override_keys)s::text[])
                   and tracks.track_key <> files.private_path)
                 or exists (
                   select 1 from library.exception_overrides fallback
                   where fallback.library_id = tracks.library_id
                     and fallback.track_id = tracks.id
                     and fallback.track_key is distinct from files.private_path
                 )
               ) as ambiguous_override_binding,
               exists (
                 select 1 from library.local_albums album
                 where album.library_id = tracks.library_id
                   and {_has_ordered_cover_selection_sql("album.metadata")}
               ) as has_ordered_selection
        from library.local_track_files files
        join library.local_tracks tracks on tracks.id = files.track_id
        join bootstrap_context scope on scope.library_id = tracks.library_id
        where files.scan_cache_stale is false
          and (
            files.private_path = any(%(override_keys)s::text[])
            or tracks.track_key = any(%(override_keys)s::text[])
            or exists (
              select 1 from library.exception_overrides overrides
              where overrides.library_id = tracks.library_id
                and (overrides.track_key = files.private_path or overrides.track_id = tracks.id)
                and (overrides.track_key = any(%(override_keys)s::text[]) or %(replace)s)
            )
          )
        order by files.private_path
    """


def assert_ordered_cover_edit_updates_allowed(
    connection: Any, updates: Mapping[str, object],
) -> None:
    """Conservative per-path guard under the caller's inventory barrier.

    Read current membership and overrides on this connection. Unlike the
    targeted writer, general publication/override completion cannot promise a
    same-ID rekey, so reject affected ordered owners rather than transfer lists.
    """
    if not updates:
        return
    result = _row_mapping(_first_row(connection.execute(
        _ordered_cover_edit_updates_conflict_sql(),
        {"changed_paths": sorted(str(path) for path in updates)},
    )))
    entries = result.get("resolved_entries")
    ordered_albums = result.get("ordered_albums")
    message = (
        "This edit cannot preserve saved ordered cover ownership. "
        "Reload the affected tracks before changing their album identity."
    )
    if (
        result.get("blocked_by_ordered_selection") is not False
        or not isinstance(entries, list) or not isinstance(ordered_albums, list)
        or len(entries) != len(updates)
        or any(not isinstance(entry, dict) for entry in entries)
        or {entry.get("private_path") for entry in entries} != set(updates)
        or any(not isinstance(album, dict) or not album.get("id") for album in ordered_albums)
    ):
        raise OrderedCoverSelectionConflict(message)
    ordered_ids = {album["id"] for album in ordered_albums}
    destination_names = {
        _album_bucket_metadata(album.get("title"), album.get("edition"))
        for album in ordered_albums
    }
    left_blank = []
    for entry in entries:
        previous = entry.get("previous_entry")
        if not isinstance(previous, dict):
            raise OrderedCoverSelectionConflict(message)
        requested = updates[entry["private_path"]]
        requested = dict(requested) if isinstance(requested, Mapping) else {"exception_type": requested}
        prospective = {**previous, **requested}
        changes_identity = any(
            field in requested and previous.get(field) != prospective.get(field)
            for field in _ORDERED_COVER_IDENTITY_EDIT_FIELDS - {"exception_type"}
        )
        previous_exception = bool(normalize_exception_value(previous.get("exception_type")))
        next_exception = bool(normalize_exception_value(prospective.get("exception_type")))
        if not changes_identity and previous_exception == next_exception:
            continue
        if entry.get("album_id") in ordered_ids:
            raise OrderedCoverSelectionConflict(message)
        if not next_exception and not keeps_loose_album(prospective):
            destination = _album_bucket_metadata(prospective.get("album"), prospective.get("edition"))
            # Owner/year depend on complete folder buckets, not one track. Use
            # native normalized title+edition as a conservative candidate set.
            if destination in destination_names:
                raise OrderedCoverSelectionConflict(message)
            if not destination[0]:
                left_blank.append(entry["private_path"])
    # A blank name joins only the album of the files beside it (infer_blank_album_membership).
    if left_blank and ordered_ids and _an_album_has_files_beside(connection, left_blank, ordered_ids):
        raise OrderedCoverSelectionConflict(message)


def _an_album_has_files_beside(connection: Any, paths: list[str], album_ids: set[object]) -> bool:
    """Whether one of the albums holds a file in the folders of ``paths``, their disc folders included."""
    beside = _load_selected_file_entries(connection, paths, include_siblings=True)
    held = _row_mapping(_first_row(connection.execute(
        """select exists (
             select 1 from library.local_track_files files
             join library.local_tracks tracks on tracks.id = files.track_id
             where files.private_path = any(%(beside)s::text[]) and files.scan_cache_stale is false
               and tracks.album_id = any(%(album_ids)s::bigint[])
           ) as holds_files_beside""",
        {"beside": sorted(set(beside) - set(paths)), "album_ids": sorted(album_ids)},
    )))
    return held.get("holds_files_beside") is not False


def _ordered_cover_edit_updates_conflict_sql() -> str:
    return f"""
        with bootstrap_context as materialized (
          select lib.id as library_id from library.libraries lib
          join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
          where owner.owner_key = 'local-bootstrap-owner'
            and lib.name = 'Local Library' and lib.library_kind = 'local'
          limit 1
        ), resolved as materialized (
          select files.private_path, tracks.album_id,
                 coalesce(files.metadata #> '{{scan_cache,file_entry}}', '{{}}'::jsonb)
                   || coalesce(overrides.override_payload, '{{}}'::jsonb) as previous_entry
          from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          join bootstrap_context scope on scope.library_id = tracks.library_id
          left join lateral (
            select candidate.override_payload
            from library.exception_overrides candidate
            where candidate.library_id = tracks.library_id
              and (candidate.track_key = files.private_path or candidate.track_id = tracks.id)
            order by case when candidate.track_key = files.private_path then 0 else 1 end,
                     candidate.updated_at desc, candidate.id desc
            limit 1
          ) overrides on true
          where files.private_path = any(%(changed_paths)s::text[])
            and files.scan_cache_stale is false
        ), locked_albums as materialized (
          select album.id, album.title, album.metadata ->> 'edition' as edition
          from library.local_albums album
          join bootstrap_context scope on scope.library_id = album.library_id
          where {_has_ordered_cover_selection_sql("album.metadata")}
          order by album.id for update of album
        )
        select (
          (select count(*) from resolved) <> cardinality(%(changed_paths)s::text[])
          or (select count(distinct private_path) from resolved)
              <> cardinality(%(changed_paths)s::text[])
        ) as blocked_by_ordered_selection,
        coalesce((select jsonb_agg(to_jsonb(resolved)) from resolved), '[]'::jsonb) as resolved_entries,
        coalesce((select jsonb_agg(to_jsonb(locked_albums)) from locked_albums), '[]'::jsonb) as ordered_albums
    """


def _assert_ordered_cover_structural_identity_preserved(
    connection: Any,
    *,
    changed_paths: list[str],
    destination_album: object | None = None,
    retain_album_membership: bool = False,
    updates_release_year: bool = False,
    destination_is_owner_separate: bool = False,
) -> None:
    """Reject ownership changes, never infer a successor for an ordered set.

    Callers hold the inventory publication barrier. Prevalidation releases that
    barrier before media work, so persistence must repeat this fresh check.
    This is not a filesystem/database concurrency boundary for a future Save.
    """
    result = _row_mapping(_first_row(connection.execute(
        _ordered_cover_structural_identity_conflict_sql(),
        {
            "changed_paths": changed_paths,
            "destination_album_key": str(getattr(destination_album, "key", "") or ""),
            "destination_artist_key": _key(getattr(destination_album, "album_artist", "")),
            "destination_album_title": str(getattr(destination_album, "name", "") or ""),
            "destination_edition": str(getattr(destination_album, "edition", "") or ""),
            "destination_release_year": safe_int(getattr(destination_album, "year", None)),
            "retain_album_membership": retain_album_membership,
            "destination_is_owner_separate": destination_is_owner_separate,
            "updates_release_year": updates_release_year,
        },
    )))
    if result.get("blocked_by_ordered_selection") is not False:
        raise OrderedCoverSelectionConflict(
            "This edit would change an album's saved ordered cover ownership. "
            "An explicit cover ownership policy is required before splitting, moving or detaching it."
        )


def _structural_destination_identity_sql(
    album: str, source_artist_id: str, source_release_year: str,
) -> str:
    """The structural writer's existing-key or semantic destination match."""
    return f"""(
        {album}.album_key = %(destination_album_key)s
        or (
            {album}.artist_id is not distinct from {source_artist_id}
            and lower(btrim({album}.title)) = lower(btrim(%(destination_album_title)s))
            and {album}.release_year is not distinct from case
                when %(updates_release_year)s::boolean then %(destination_release_year)s
                else {source_release_year} end
            and lower(btrim(coalesce({album}.metadata ->> 'edition', '')))
                = lower(btrim(%(destination_edition)s))
        )
    )"""


def _any_of_list_sql(parameter: str) -> str:
    """The values of a list parameter, for a statement that each tag save runs. The planner counts the elements of
    a bare parameter when it plans for the values and guesses ten when it plans for any: the plan for the values
    always looks cheaper, so the statement was planned anew for every save, which took longer than running it. The
    values of a sub-select are estimated alike both times, and the connection keeps the plan."""
    return f"any(array(select unnest(%({parameter})s::text[])))"


def _ordered_cover_structural_identity_conflict_sql() -> str:
    return f"""
        with bootstrap_context as materialized (
          select lib.id as library_id
          from library.libraries lib
          join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
          where owner.owner_key = 'local-bootstrap-owner'
            and lib.name = 'Local Library' and lib.library_kind = 'local'
          limit 1
        ), selected_files as materialized (
          -- Each path's file, then its track, read by key; the library is checked on the rows fetched. A
          -- tracks.library_id predicate let the planner, without statistics, walk the library_id-prefixed
          -- track index over the whole library.
          select files.id, tracks.album_id
          from library.local_track_files files
          cross join lateral (
            select keyed.album_id, keyed.library_id from library.local_tracks keyed
            where keyed.id = files.track_id offset 0
          ) tracks
          join bootstrap_context scope on tracks.library_id = scope.library_id
          where files.private_path = {_any_of_list_sql("changed_paths")}
            and files.scan_cache_stale is false
        ), source_albums as materialized (
          select album.*,
                 (select count(*) from selected_files where album_id = album.id) as selected_count,
                 -- The album's tracks read by album alone (offset 0 keeps the library check below on the rows
                 -- fetched, out of the index read), each one's files by key.
                 (select count(*) from (
                    select keyed.id, keyed.album_id, keyed.library_id from library.local_tracks keyed
                    where keyed.album_id = album.id offset 0
                  ) tracks
                    cross join lateral (
                      select 1 from library.local_track_files files
                      where files.track_id = tracks.id and files.scan_cache_stale is false offset 0
                    ) files
                    where tracks.album_id = album.id and tracks.library_id = album.library_id) as active_count
          -- Every album below is read by a keyed lookup (offset 0 keeps it one), never by a plan the
          -- missing statistics of a bulk-changed library could turn into a scan of every album.
          from (select distinct album_id from selected_files) selected
          cross join lateral (
            select * from library.local_albums album where album.id = selected.album_id offset 0
          ) album
          join bootstrap_context scope on scope.library_id = album.library_id
        ), destination_artist as materialized (
          select artist.id
          from bootstrap_context scope
          join library.local_artists artist
            on artist.library_id = scope.library_id and artist.artist_key = %(destination_artist_key)s
        ), destination_candidates as materialized (
          -- Keyed lookups (the destination key, the source's or the destination's artist with the saved
          -- title) bound the albums the match below reads: matched directly, it read every album.
          select album.id
          from bootstrap_context scope
          cross join lateral (
            select album.id from library.local_albums album
            where album.library_id = scope.library_id and album.album_key = %(destination_album_key)s
            offset 0
          ) album
          union
          select album.id
          from source_albums source
          cross join lateral (
            select album.id, album.library_id from library.local_albums album
            where album.artist_id = source.artist_id
              and lower(btrim(album.title)) = lower(btrim(%(destination_album_title)s))
            offset 0
          ) album
          where album.library_id = source.library_id
          union
          select album.id
          from source_albums source
          cross join lateral (
            select album.id, album.library_id from library.local_albums album
            where source.artist_id is null and album.artist_id is null
              and lower(btrim(album.title)) = lower(btrim(%(destination_album_title)s))
            offset 0
          ) album
          where album.library_id = source.library_id
          union
          select album.id
          from bootstrap_context scope
          join destination_artist on true
          cross join lateral (
            select album.id, album.library_id from library.local_albums album
            where album.artist_id = destination_artist.id
              and lower(btrim(album.title)) = lower(btrim(%(destination_album_title)s))
            offset 0
          ) album
          where album.library_id = scope.library_id
        ), destination_albums as materialized (
          select album.*
          from destination_candidates candidate
          cross join lateral (
            select * from library.local_albums album where album.id = candidate.id offset 0
          ) album
          join bootstrap_context scope on scope.library_id = album.library_id
          left join library.local_artists artist on artist.id = album.artist_id
          where %(destination_album_key)s <> '' and (
            exists (
              select 1 from source_albums source
              -- A whole album's year edit in a release the owner keeps separate joins no album.
              where not (%(destination_is_owner_separate)s::boolean and source.selected_count = source.active_count)
                and (
                  {_structural_destination_identity_sql("album", "source.artist_id", "source.release_year")}
                  or (
                    -- Reconciliation may resolve the projected owner after the
                    -- structural writer has kept the original source owner.
                    artist.artist_key = %(destination_artist_key)s
                    and {_structural_destination_identity_sql("album", "artist.id", "source.release_year")}
                  )
                )
            )
            or (
              not exists (select 1 from source_albums)
              and (
                album.album_key = %(destination_album_key)s
                or (artist.artist_key = %(destination_artist_key)s
                    and {_structural_destination_identity_sql("album", "artist.id", "%(destination_release_year)s::integer")})
              )
            )
          )
        ), locked_albums as materialized (
          select album.*
          from (select id from source_albums union select id from destination_albums order by id) locked
          cross join lateral (
            select * from library.local_albums album where album.id = locked.id offset 0
          ) album
          order by album.id for update of album
        )
        select exists (
          select 1 from locked_albums album
          left join source_albums source on source.id = album.id
          where {_has_ordered_cover_selection_sql("album.metadata")}
            and not %(retain_album_membership)s::boolean
            and (
              source.id is null
              or %(destination_album_key)s = ''
              or exists (select 1 from destination_albums destination where destination.id <> source.id)
              or (source.selected_count <> source.active_count
                  and (source.album_key <> %(destination_album_key)s or %(updates_release_year)s::boolean))
            )
        ) as blocked_by_ordered_selection
    """


def _structural_changed_fields(previous, updated):
    return {path: {field for field in _TARGETED_TAG_EDIT_FIELDS
                   if field in updated[path] and entry.get(field) != updated[path].get(field)}
            for path, entry in previous.items()}


def _structural_file_entry_delta(
    previous_entry: dict[str, object],
    updated_entry: dict[str, object],
    *, required_fields=(),
) -> dict[str, object]:
    """Return request-owned changes; cover state has its own owner."""
    delta: dict[str, object] = {}
    for key in set(previous_entry) | set(updated_entry):
        if (
            key in _AUTHORITATIVE_COVER_FIELDS
            or key in _ORDERED_COVER_METADATA_FIELDS
            or key in _ALBUM_COVER_METADATA_FIELDS
        ):
            continue
        if key not in required_fields and previous_entry.get(key, _MISSING_STRUCTURAL_VALUE) == updated_entry.get(
            key,
            _MISSING_STRUCTURAL_VALUE,
        ):
            continue
        if key in updated_entry:
            delta[str(key)] = _jsonb_compatible(updated_entry[key])
    if 'artist' in updated_entry and ({'artist', 'album_artist', 'artists'} & delta.keys()):
        members = updated_entry.get('artists')
        if isinstance(members, (list, tuple)) and (
            previous_entry.get('artist') == updated_entry.get('artist')
            or previous_entry.get('artists') != members
        ):
            delta['artists'] = _deduped_artist_names(list(members))
        else:
            delta['artists'] = track_artist_credit_members(updated_entry.get('artist'), updated_entry.get('album_artist'))
    return delta


def _file_cache_with_inferred_blank_album_memberships(
    file_cache: dict[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    """Project inferred membership while preserving raw blank file metadata.

    Only the album containers that hold a blank-Album track are weighed, each
    against its own entries: the evidence `infer_blank_album_membership` reads.
    A file that lacks only its artist is grouped by its folder's album's artist and year
    (`folder_album_identities`), and one with neither tag by its folder's matched release
    (`untagged_folder_albums`)."""
    from music_app.services.album_local_membership import folder_album_identities

    file_cache = in_their_folders_albums(file_cache)
    identities = folder_album_identities(file_cache.values())
    if identities:
        file_cache = {
            key: {**entry, **identity}
            if isinstance(entry, dict) and (identity := identities.get(str(entry.get("path") or ""))) else entry
            for key, entry in file_cache.items()}
    blank_containers = {
        _album_container(entry.get("path"))
        for entry in file_cache.values()
        if isinstance(entry, dict) and not str(entry.get("album") or "").strip()
    } - {None}
    if not blank_containers:
        return file_cache
    entries_by_container: dict[object, list[dict[str, object]]] = defaultdict(list)
    for entry in file_cache.values():
        if isinstance(entry, dict) and (container := _album_container(entry.get("path"))) in blank_containers:
            entries_by_container[container].append(entry)
    projected = dict(file_cache)
    for cache_key, entry in file_cache.items():
        if not isinstance(entry, dict) or str(entry.get("album") or "").strip():
            continue
        inferred_album = infer_blank_album_membership(
            entry, entries_by_container.get(_album_container(entry.get("path")), ()),
        )
        if inferred_album:
            projected[cache_key] = {**entry, "album": inferred_album}
    return projected


def _load_selected_file_entries(connection, paths, *, include_siblings=False):
    from music_app.services.non_album_view_payloads import _album_container, _DISC_FOLDER_RE

    selected = sorted({value for path in paths for value in (str(path), str(Path(path)))})
    if not selected:
        return {}
    containers = []
    if include_siblings:
        for path in selected:
            container = _album_container(path)
            if container is not None:
                containers.append({"path": path, "container": str(container)})
    # Match 0088's physical-parent index; unrelated descendants never supply metadata.
    parent_sql = """regexp_replace(case when library.local_path_style(files.private_path) = 'windows'
      then replace(library.local_path_key(files.private_path), chr(92), '/')
      else library.local_path_key(files.private_path) end, '/[^/]*$', '')"""
    # Each edited folder reads its own files and its disc subfolders' as two ranges of that index. As one
    # condition joined by "or" the planner read every file of the root instead.
    rows = connection.execute(f"""
        with selected_files as (
          select files.* from library.local_track_files files where files.private_path=any(%(paths)s::text[])
          union
          select siblings.* from (
            select distinct seed.library_root_id,
              rtrim(case when library.local_path_style(request.container)='windows'
                then replace(library.local_path_key(request.container),chr(92),'/')
                else library.local_path_key(request.container) end, '/') as parent
            from jsonb_to_recordset(%(containers)s::jsonb) as request(path text,container text)
            cross join lateral (
              select files.library_root_id from library.local_track_files files
              where files.private_path=request.path limit 1) seed
          ) bounds cross join lateral (
            select files.* from library.local_track_files files
            where files.library_root_id=bounds.library_root_id and files.scan_cache_stale is false
              and {parent_sql}=bounds.parent
            union all
            select files.* from library.local_track_files files
            where files.library_root_id=bounds.library_root_id and files.scan_cache_stale is false
              and {parent_sql}>=bounds.parent || '/' and {parent_sql}<bounds.parent || '0'
              and substring({parent_sql} from length(bounds.parent)+2) !~ '/'
              and substring({parent_sql} from length(bounds.parent)+2) ~* %(disc_pattern)s
          ) siblings
        )
        select files.private_path, files.metadata #> '{{scan_cache,file_entry}}' as file_entry
        from selected_files files
        join library.local_tracks tracks on tracks.id=files.track_id
        join library.libraries libraries on libraries.id=tracks.library_id
        join app.bootstrap_owners owners on owners.account_id=libraries.owner_account_id
        join library.library_roots roots on roots.id=files.library_root_id
          and roots.library_id=tracks.library_id and roots.is_active
        where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
          and libraries.library_kind='local' and files.scan_cache_stale is false
          and files.metadata #>> '{{scan_cache,source}}'=%(source)s
    """, {"paths": selected, "containers": _jsonb(containers), "disc_pattern": _DISC_FOLDER_RE.pattern,
          "source": _SOURCE}).fetchall()
    entries = {}
    for row in rows:
        payload = _row_mapping(row)
        entry = payload.get("file_entry")
        if isinstance(entry, dict):
            path = str(payload["private_path"])
            try:
                hydrated = deserialize_file_entry(entry)
            except Exception:
                hydrated = dict(entry)
            entries[path] = {**hydrated, "path": path}
    return entries


def _with_kept_loose_albums(
    file_cache: dict[str, dict[str, object]], stored: Mapping[str, Mapping[str, object]],
) -> dict[str, dict[str, object]]:
    """The incoming entries, each read again with the album the app wrote into it as a loose track
    (``keeps_loose_album``): no tag of the file says that, the stored entry of its path does."""
    kept = {path: album for path in file_cache if (album := (stored.get(path) or {}).get("kept_loose_album"))}
    return {path: {**entry, "kept_loose_album": kept[path]} if path in kept else entry
            for path, entry in file_cache.items()} if kept else file_cache


def _partition_edited_physical_copies(connection, paths, previous, updated, *, apply):
    """Split file ownership before editing only part of a shared logical track."""
    if any(path not in previous or path not in updated for path in paths):
        return  # The existing structural validation owns incomplete requests.
    selected = {str(Path(path)) for path in paths}
    changed = {str(Path(path)) for path, fields in _structural_changed_fields(previous, updated).items() if fields}
    if not changed:
        return
    # Keyed by construction (case 55's shape): the selected tracks first, then each track's files by its id,
    # so the plan stays index lookups at any library size and with any statistics.
    lock = ' for update' if apply else ''  # Each lookup locks its own rows when the split is applied.
    rows = connection.execute("""with selected_tracks as materialized (
          select distinct selected.track_id from library.local_track_files selected
          where selected.private_path=any(%s::text[]))
        select tracks.id as track_id,tracks.library_id,tracks.track_key,
        files.private_path from selected_tracks
        join lateral (select * from library.local_tracks where id=selected_tracks.track_id offset 0""" + lock + """) tracks on true
        join lateral (select * from library.local_track_files where track_id=tracks.id offset 0""" + lock + """) files on true
        join library.libraries libraries on libraries.id=tracks.library_id
        join app.bootstrap_owners owners on owners.account_id=libraries.owner_account_id
        where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
          and libraries.library_kind='local'
        order by tracks.id,files.id""",
        (sorted({variant for path in paths for variant in (path, str(Path(path)))}),)).fetchall()
    tracks = {}
    for row in rows:
        track = tracks.setdefault(row['track_id'], {**row, 'paths': []})
        track['paths'].append(row['private_path'])
    for track_id, track in tracks.items():
        edited = [path for path in track['paths'] if str(Path(path)) in selected]
        retained = [path for path in track['paths'] if str(Path(path)) not in selected]
        if not edited or not retained or not any(str(Path(path)) in changed for path in edited):
            continue
        # Keep the original identity with its canonical physical path. Historic
        # non-path identities stay with the untouched partition; both resulting
        # keys use the scanner's existing private-path identity contract.
        keep, clone = (edited, retained) if str(Path(track['track_key'])) in selected else (retained, edited)
        keep_key = next((path for path in keep if str(Path(path)) == str(Path(track['track_key']))), min(keep))
        clone_key = min(clone)
        collision = _first_row(connection.execute("""select id from library.local_tracks
            where library_id=%s and track_key=any(%s::text[]) and id<>%s limit 1""",
            (track['library_id'], [keep_key, clone_key], track_id)))
        if collision is not None:
            raise StructuralTagEditDestinationConflict(
                'A physical copy has a conflicting stored track identity. Reconcile that copy before editing its tags.')
        if not apply:
            continue
        connection.execute('update library.local_tracks set track_key=%s where id=%s', (keep_key, track_id))
        cloned = _first_row(connection.execute("""insert into library.local_tracks
            (library_id,album_id,artist_id,track_key,title,disc_number,track_number,duration_seconds,
             mbid,mbid_assertion_state,mbid_assertion_migration_run_id,mbid_assertion_scan_run_ref,
             evidence_source,evidence_confidence,first_seen_at,last_seen_at,metadata)
            select library_id,album_id,artist_id,%s,title,disc_number,track_number,duration_seconds,
             mbid,mbid_assertion_state,mbid_assertion_migration_run_id,mbid_assertion_scan_run_ref,
             evidence_source,evidence_confidence,first_seen_at,last_seen_at,metadata
            from library.local_tracks where id=%s returning id""", (clone_key, track_id)))
        if not cloned:
            raise RuntimeError('The shared track changed before its physical copies could be separated.')
        new_track_id = cloned['id']
        rebound = connection.execute("""update library.local_track_files set track_id=%s
            where track_id=%s and private_path=any(%s::text[])""", (new_track_id, track_id, clone))
        if rebound.rowcount != len(clone):
            raise RuntimeError('Physical copy ownership changed during tag reconciliation.')
        # These user-owned records are keyed by the physical path. Preserve
        # keys/payloads/provenance exactly; do not duplicate user actions.
        for table in ('library.exception_overrides', 'app.track_preferences',
                      'integration.listen_history', 'integration.pending_scrobbles',
                      'integration.lastfm_loved_tracks'):
            connection.execute(f"""update {table} set track_id=%s where library_id=%s
                and track_key=any(%s::text[]) and (track_id=%s or track_id is null)""",
                (new_track_id, track['library_id'], clone, track_id))
        connection.execute("""update library.local_mbid_assertions set track_id=%s
            where library_id=%s and target_kind='track' and target_key=any(%s::text[])
              and (track_id=%s or track_id is null)""",
            (new_track_id, track['library_id'], clone, track_id))
        # Match the saved-loop writer's order: membership revision, then loops.
        connection.execute("""select account_id from app.saved_loop_orders
            where library_id=%s and track_id=%s order by account_id for update""",
            (track['library_id'], track_id)).fetchall()
        moved_loops = connection.execute("""with recursive proven_loops as (
            select id,account_id,library_id,loop_private_path from app.saved_loops
            where library_id=%s and source_private_path=any(%s::text[])
              and (track_id=%s or track_id is null)
            union
            select child.id,child.account_id,child.library_id,child.loop_private_path
            from app.saved_loops child join proven_loops parent on child.parent_loop_id=parent.id
              and child.account_id is not distinct from parent.account_id
              and child.library_id=parent.library_id
            where (child.track_id=%s or child.track_id is null)
              and (nullif(child.source_private_path,'') is null
                   or child.source_private_path=parent.loop_private_path)
        ) update app.saved_loops saved set track_id=%s from proven_loops proven
          where saved.id=proven.id returning saved.account_id""",
            (track['library_id'], clone, track_id, track_id, new_track_id)).fetchall()
        # Ordering revisions describe membership, not user actions. Invalidate
        # stale reorder requests on both partitions without changing loop data.
        for account_id in sorted({row['account_id'] for row in moved_loops if row['account_id'] is not None}):
            connection.execute("""update app.saved_loop_orders set revision=revision+1
                where account_id=%s and library_id=%s and track_id=%s""",
                (account_id, track['library_id'], track_id))
            connection.execute("""insert into app.saved_loop_orders(account_id,library_id,track_id,revision)
                values(%s,%s,%s,1) on conflict(account_id,library_id,track_id)
                do update set revision=app.saved_loop_orders.revision+1""",
                (account_id, track['library_id'], new_track_id))


def _whole_source_album_groups(connection, groups):
    """The indexes of the groups whose paths are every active file of one source album, read by key before
    any group moves a file."""
    paths = sorted({value for group in groups for path in group for value in (path, str(Path(path)))})
    rows = connection.execute("""
        with sources as materialized (
          select distinct tracks.album_id from library.local_track_files files
          join library.local_tracks tracks on tracks.id=files.track_id
          where files.private_path=any(%s::text[]) and tracks.album_id is not null)
        select files.private_path, tracks.album_id from sources
        join library.local_tracks tracks on tracks.album_id=sources.album_id
        join library.local_track_files files on files.track_id=tracks.id and files.scan_cache_stale is false
    """, (paths,)).fetchall()
    album_by_path = {str(Path(row["private_path"])): row["album_id"] for row in rows}
    members = {}
    for path, album_id in album_by_path.items():
        members.setdefault(album_id, set()).add(path)
    whole = set()
    for index, group in enumerate(groups):
        group_paths = {str(Path(path)) for path in group}
        albums = {album_by_path.get(path) for path in group_paths}
        if len(albums) == 1 and None not in albums and members[next(iter(albums))] <= group_paths:
            whole.add(index)
    return whole


def joined_album_name(entry: Mapping[str, object]) -> str:
    """The album the entry's tag, or its folder's release, puts it on, "" for a loose track whose album the app filled
    in."""
    return "" if keeps_loose_album(entry) else str(in_its_folders_album(entry).get("album") or "").strip()


def is_on_no_album(entry: Mapping[str, object]) -> bool:
    return not joined_album_name(entry) or bool(normalize_exception_value(entry.get("exception_type")))


def _take_stored_kept_album(path, kept, previous, updated, *, folder_albums=None) -> None:
    """Both entries of one edited file with the ``kept_loose_album`` and its folder's album as its stored entry holds
    them (a loaded state may be older), and the edited one with the label that says why it is on no album."""
    for entries in (previous, updated):
        entries[path] = {key: value for key, value in entries[path].items()
                         if key not in ("kept_loose_album", BY_NAMES, BY_MATCH)}
        if kept:
            entries[path]["kept_loose_album"] = kept
    for by, album in (folder_albums or {}).items():
        if album:
            previous[path][by] = album
            if left := held_after_edit(by, album, previous[path], updated[path]):
                updated[path][by] = left
    if kept:
        updated[path]["local_album_membership_problem"] = (
            KEPT_LOOSE_LABEL if keeps_loose_album(updated[path]) else missing_album_identity_tags(updated[path]))


def _structural_tag_edit_groups(connection, paths, previous, updated, fields):
    if not fields or not set(fields) <= _TARGETED_TAG_EDIT_FIELDS:
        raise ValueError("Targeted tag persistence requires supported edit fields.")
    paths = sorted(paths)
    if not paths or any(path not in previous or path not in updated for path in paths):
        return [paths], set(), set(), {}, {}
    # Each file's path as the path type writes it, worked out once: the steps below ask for it many times.
    written = {path: str(Path(path)) for path in paths}
    rows = connection.execute("""
        with edited_files as materialized (
          select files.private_path, files.track_id,
            files.metadata #>> '{scan_cache,file_entry,kept_loose_album}' as kept_loose_album,
            files.metadata #> '{scan_cache,file_entry,album_from_names}' as album_from_names,
            files.metadata #> '{scan_cache,file_entry,album_from_folder}' as album_from_folder
          from library.local_track_files files
          where files.private_path=any(%s::text[]))
        -- Keyed by construction: each file's track, album and owner by id (offset 0 keeps each a lookup).
        select edited_files.private_path, edited_files.kept_loose_album, edited_files.album_from_names,
          edited_files.album_from_folder,
          tracks.id as track_id, tracks.album_id,
          tracks.metadata as track_metadata,
          albums.album_key, owner.name as album_owner
        from edited_files
        join lateral (select * from library.local_tracks where id=edited_files.track_id offset 0) tracks on true
        join library.libraries libraries on libraries.id=tracks.library_id
        join app.bootstrap_owners owners on owners.account_id=libraries.owner_account_id
        left join lateral (select * from library.local_albums where id=tracks.album_id offset 0) albums on true
        left join lateral (select * from library.local_artists where id=albums.artist_id offset 0) owner on true
        where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
          and libraries.library_kind='local'
    """, (sorted({*written, *written.values()}),)).fetchall()
    by_path = {written.get(row["private_path"], row["private_path"]): row for row in rows}
    for path in paths:
        if (row := by_path.get(written[path])) is not None:
            _take_stored_kept_album(path, row.get("kept_loose_album"), previous, updated,
                                    folder_albums={by: row.get(by) for by in (BY_NAMES, BY_MATCH)})
    delta_fields = _structural_changed_fields(previous, updated)
    track_fields = {}
    for path in paths:
        row = by_path.get(written[path])
        if row is not None:
            track_fields.setdefault(row['track_id'], set()).update(delta_fields[path])
    inventory_only = fields <= _TARGETED_INVENTORY_EDIT_FIELDS or (
        fields <= _TARGETED_MEDIA_EDIT_FIELDS and all(
            is_on_no_album(entry)
            for entry in (*previous.values(), *updated.values())
        )
    )
    def destination_identity(path):
        new = updated[path]
        persisted = by_path.get(written[path], {})
        if inventory_only:
            return (persisted.get("album_id"),)
        owner = new.get("album_artist") or persisted.get("album_owner") or new.get("artist")
        return (persisted.get("album_id"), _key(joined_album_name(new)), _key(owner),
                str(new.get("year") or "") if "year" in fields else None,
                _key(new.get("edition")), normalize_exception_value(new.get("exception_type")))
    destinations = {path: destination_identity(path) for path in paths}
    desired_by_track = {}
    identity_repairs = {}
    for path in paths:
        row = by_path.get(written[path])
        if row is None:
            continue
        track_id = row["track_id"]
        delta_fields[path] = track_fields[track_id]
        desired = (destinations[path],
                   tuple(str(updated[path].get(field) or "") for field in sorted(delta_fields[path])))
        identity_metadata = _structural_file_entry_delta(
            previous[path], updated[path], required_fields={'artist', 'artists', 'album_artist', 'album'})
        if delta_fields[path]:
            stored_metadata = row.get('track_metadata') or {}
            identity_repairs[path] = {
                key: identity_metadata[key] for key in ('artist', 'artists', 'album_artist', 'album')
                if key in identity_metadata and key in stored_metadata
                and stored_metadata[key] != identity_metadata[key]
            }
        desired += (tuple((field, repr(identity_metadata[field])) for field in
                          ('artist', 'artists', 'album_artist', 'album') if field in identity_metadata),)
        if delta_fields[path] & {"artist", "album_artist"}:
            desired += (_key(updated[path].get("artist") or updated[path].get("album_artist") or "Unknown Artist"),)
        if track_id in desired_by_track and desired_by_track[track_id] != desired:
            raise StructuralTagEditDestinationConflict("Selected physical copies share one track but request different tags. Give those copies matching tags before saving together.")
        desired_by_track[track_id] = desired
    source_ids = {int(row.get("album_id") or 0) for row in rows}
    source_keys = {str(row["album_key"]) for row in rows if row.get("album_key")}
    if inventory_only:
        return [paths], source_ids, source_keys, delta_fields, identity_repairs
    groups = {}
    for path in paths:
        groups.setdefault(destinations[path], []).append(path)
    return list(groups.values()), source_ids, source_keys, delta_fields, identity_repairs


def _persist_additional_track_tags(connection, build_albums, paths, previous, updated, delta_fields):
    changed = {field for path in paths for field in _TARGETED_MEDIA_EDIT_FIELDS - {"album"}
               if previous[path].get(field) != updated[path].get(field)}
    if not changed:
        return 0
    rows = [{"private_path": path,
             "track_artist_key": _key(updated[path].get("artist") or updated[path].get("album_artist") or "Unknown Artist"),
             "track_artist_name": str(updated[path].get("artist") or updated[path].get("album_artist") or "Unknown Artist"),
             "file_entry": _structural_file_entry_delta(previous[path], updated[path], required_fields=delta_fields[path])}
            for path in paths]
    result = _row_mapping(_first_row(connection.execute(_persist_targeted_inventory_tag_edit_sql(), {
        "changed_paths": paths, "input_rows": _jsonb(rows), "source": _SOURCE,
        "updates_track_artist": bool(changed & {"artist", "album_artist"}),
    })))
    if (any(int(result.get(field) or 0) != len(paths) for field in (
        "resolved_path_count", "track_file_rows_updated",
    )) or int(result.get("track_rows_updated") or 0) != int(result.get("resolved_track_count") or len(paths))):
        raise RuntimeError("Combined tag persistence did not update every selected track.")
    # The track keeps or regains an album here (a blank-Album edit its siblings keep, a restore): its artist
    # and the album's credits are split as the complete build splits them, not stored as the raw tag.
    _refresh_edited_album_metadata(connection, build_albums, paths, changed, credit_tracks=True)
    return int(result.get("inventory_mutation_revision") or 0)


def _refresh_edited_album_metadata(connection, build_albums, paths, changed_fields, *, credit_tracks=False):
    """Rewrite what the edited tracks' albums derive from them, from the complete build's own rows
    (``_inventory_rows_from_albums``) over each album's retained tracks: the changed metadata fields and, with
    ``credit_tracks`` when the artist changed, the edited tracks' artist and the album's track credits (one
    splitting rule for every writer)."""
    fields = set()
    if "album_type" in changed_fields:
        fields.add("release_type")
    if "album_rating" in changed_fields:
        fields.update(("tag_album_rating", "tag_album_rating_source"))
    credits = credit_tracks and bool(changed_fields & {"artist", "album_artist"})
    if not fields and not credits:
        return
    keys = [row["album_key"] for row in connection.execute("""
        select distinct albums.album_key
        from library.local_track_files files
        join library.local_tracks tracks on tracks.id = files.track_id
        join library.local_albums albums on albums.id = tracks.album_id
        where files.private_path = any(%s::text[])
    """, (sorted({value for path in paths for value in (path, str(Path(path)))}),)).fetchall()]
    if not keys:
        return
    grouped = {}
    for raw in _load_targeted_album_file_rows(connection, keys):
        row = _row_mapping(raw)
        entry = _targeted_surviving_file_entry(row)
        if entry is not None:
            grouped.setdefault(row["album_key"], {})[row["private_path"]] = entry
    # Only the metadata fields need every album: a credit refresh skips an album it cannot build, as
    # _publish_album_credits skips one without files, so an artist edit never fails here.
    if fields and set(keys) != set(grouped):
        raise RuntimeError("Edited album metadata requires active retained tracks.")
    for key, entries in grouped.items():
        # Credits follow the complete build, which keeps a blank-Album track in its siblings' album.
        albums = build_albums(_file_cache_with_inferred_blank_album_memberships(entries) if credits else entries,
                              set())
        if not albums and fields:
            raise RuntimeError("Edited album metadata could not be projected from its retained tracks.")
        if not albums:
            continue
        artists, rows, featured, tracks, _ = _inventory_rows_from_albums(
            entries, albums, include_track_inventory=credits)
        if fields:
            metadata = _jsonb_compatible(rows[0]["metadata"])
            connection.execute("""
                update library.local_albums set metadata = coalesce(metadata, '{}'::jsonb) || %s::jsonb
                where album_key = %s and library_id = (
                    select libraries.id from library.libraries libraries
                    join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
                    where owners.owner_key = 'local-bootstrap-owner'
                      and libraries.name = 'Local Library' and libraries.library_kind = 'local'
                )
            """, (_jsonb({field: metadata.get(field) for field in fields}), key))
        if credits:
            _store_edited_track_credits(connection, key, paths, albums, artists, featured, tracks)


def _store_edited_track_credits(connection, album_key, paths, albums, artists, featured, tracks):
    """The edited tracks' artists and their album's credits as the complete build derived them, written as a
    targeted publication writes them: upserted, then the album's scan credits the build no longer names removed
    (other sources stay). The stored album keeps its key. When the build splits its tracks into several albums (a
    kept blank-Album track given another album artist), the stored album holds all of them: their track credits
    are added and none is removed, since no one built album's credits are the stored album's."""
    edited = {value for path in paths for value in (path, str(Path(path)))}
    track_artists = {row["track_key"]: row["artist_key"] for row in tracks if row["track_key"] in edited}
    current = [{**row, "album_key": album_key} for row in featured
               if len(albums) == 1 or row["featured_kind"] == "featured_track_artist"]
    for row in artists:
        connection.execute(_upsert_local_artist_sql(preserve_existing_identity=True), row)
    for row in current:
        connection.execute(_upsert_local_album_featured_artist_sql(), row)
    if len(albums) == 1:
        connection.execute(_synchronize_targeted_local_album_featured_artists_sql(), {
            "current_featured_rows": _jsonb([
                {field: row[field] for field in ("album_key", "artist_key", "featured_kind")} for row in current]),
            "synchronized_sources": _SYNCHRONIZED_FEATURED_ARTIST_SOURCES,
            "affected_album_keys": [album_key],
        })
    # Ids first, then rows by primary key: each edited path finds its file and its artist through their own
    # unique indexes (a lateral read with a limit stays one lookup per path, whatever the statistics), and the
    # update names its tracks by id, so neither statement reads the library's artists or tracks.
    pairs = [_row_mapping(row) for row in connection.execute("""
        select file.track_id, artist.id as artist_id
        from jsonb_each_text(%s::jsonb) as edited(private_path, artist_key)
        cross join lateral (
          select files.track_id, tracks.library_id from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          where files.private_path = edited.private_path limit 1) file
        cross join lateral (
          select artists.id from library.local_artists artists
          where artists.library_id = file.library_id and artists.artist_key = edited.artist_key limit 1) artist
    """, (_jsonb(track_artists),)).fetchall()]
    if pairs:
        track_ids = [int(row["track_id"]) for row in pairs]
        connection.execute("""
            update library.local_tracks tracks set artist_id = edited.artist_id
            from unnest(%s::bigint[], %s::bigint[]) as edited(track_id, artist_id)
            where tracks.id = any(%s::bigint[]) and tracks.id = edited.track_id
        """, (track_ids, [int(row["artist_id"]) for row in pairs], track_ids))


def _structural_destination_album_projection(
    build_albums: Callable[
        [dict[str, dict[str, object]], set[str] | None],
        list[object],
    ],
    updated_entries: dict[str, dict[str, object]],
    changed_field_names: frozenset[str],
    separate_release_keys: set[str] | None = None,
) -> object:
    active_separate_release_keys = {
        str(key).strip()
        for key in (separate_release_keys or set())
        if str(key).strip()
    }
    projection_entries = {
        path: {
            key: value
            for key, value in entry.items()
            if key != "exception_type"
        }
        for path, entry in updated_entries.items()
    }
    identity_fields = changed_field_names & {"artist", "album_artist", "album", "year", "edition"}
    if identity_fields == {"artist"}:
        for entry in projection_entries.values():
            entry["artist"] = entry.get("album_artist") or entry.get("artist")
    destination_albums = build_albums(
        projection_entries,
        (
            set()
            if "year" in changed_field_names
            else active_separate_release_keys
        ),
    )
    if len(destination_albums) != 1:
        raise RuntimeError(
            "Structural tag persistence requires one destination album projection."
        )
    destination_album = destination_albums[0]
    if "year" in changed_field_names:
        base_destination_key = str(
            getattr(destination_album, "key", "") or ""
        ).strip()
        if not base_destination_key:
            raise RuntimeError(
                "Structural tag persistence could not derive the destination album key."
            )
        destination_albums = build_albums(
            projection_entries,
            active_separate_release_keys | {base_destination_key},
        )
        if len(destination_albums) != 1:
            raise RuntimeError(
                "Structural tag persistence requires one destination album projection."
            )
        destination_album = destination_albums[0]
    return destination_album


def _structural_entry_artist_names(
    entries: dict[str, dict[str, object]],
) -> set[str]:
    return {
        artist_name
        for entry in entries.values()
        for artist_name in (
            str(entry.get("album_artist") or "").strip(),
            str(entry.get("artist") or "").strip(),
        )
        if artist_name
    }


def _orphaned_structural_source_artists(
    connection: Any,
    artist_names: set[str],
) -> list[str]:
    normalized_names = sorted(
        {
            str(name or "").strip()
            for name in artist_names
            if str(name or "").strip()
        }
    )
    if not normalized_names:
        return []
    rows = connection.execute(
        """
        with source_artist_names as (
          select unnest(%(artist_names)s::text[]) as artist_name
        )
        select source.artist_name
        from source_artist_names source
        where not exists (
          select 1
          from library.local_artists artist
          where lower(btrim(artist.name)) = lower(btrim(source.artist_name))
            and (
              exists (
                select 1 from library.local_albums album
                where album.artist_id = artist.id
              )
              or exists (
                select 1 from library.local_tracks track
                where track.artist_id = artist.id
              )
              or exists (
                select 1 from library.local_album_featured_artists featured
                where featured.artist_id = artist.id
              )
            )
        )
        order by lower(source.artist_name), source.artist_name
        """,
        {"artist_names": normalized_names},
    ).fetchall()
    orphaned = []
    for row in rows:
        row_mapping = _row_mapping(row)
        artist_name = str(row_mapping.get("artist_name") or row[0]).strip()
        if artist_name:
            orphaned.append(artist_name)
    return orphaned


def _patch_structural_relation_projection(
    connection: Any,
    *,
    previous_entries: dict[str, dict[str, object]],
    updated_entries: dict[str, dict[str, object]],
    source_album_vacated: bool,
    reason: str = "structural_tag_edit",
    config: dict[str, object] | None = None,
    expected_gallery_generation: int | None = None,
    affected_album_ids=(),
) -> dict[str, object]:
    from music_app.services.scoped_relation_projection import publish_affected_relation_projection_or_defer

    del source_album_vacated
    album_ids = {
        int(entry["album_id"])
        for entry in (*previous_entries.values(), *updated_entries.values())
        if entry.get("album_id")
    }
    with persistence_stage("relation_publication"):
        from music_app.services.album_separation_drain import decide_own_marks
        # Separated in this transaction, so a deferred publication's albums are already decided too (0464).
        separated = decide_own_marks(connection, config)
        return publish_affected_relation_projection_or_defer(
            connection, album_ids=album_ids | {int(value) for value in affected_album_ids if value is not None},
            **({"album_keys": separated} if separated else {}),
            track_paths=set(previous_entries) | set(updated_entries), reason=reason, config=config,
            expected_gallery_generation=expected_gallery_generation,
        )


def _load_existing_scan_snapshot(connection: Any, root_identity: object | None) -> dict[str, object]:
    """The stored snapshot; with a root identity, only that root's."""
    snapshot_row = _first_row(connection.execute(_load_scan_snapshot_sql()))
    snapshot_payload = _row_mapping(snapshot_row).get("scan_cache") if snapshot_row is not None else None
    if not isinstance(snapshot_payload, dict):
        return {}
    if root_identity is not None and str(snapshot_payload.get("library_root_identity") or "") != str(root_identity):
        return {}
    return snapshot_payload


def record_album_cover_changes(
    connection: Any,
    album_ids: Iterable[int] = (),
    *,
    track_paths: Iterable[str] = (),
    accepted_order: int | Literal["now"] | None = None,
    names_every_change: bool = True,
) -> None:
    """In the transaction of a cover change, after its revision increment: the albums it changed (0322),
    by id or as the album of its track paths.

    The transaction's `covers` event names these albums, so an open page reads them alone. A caller whose change
    shows on other albums too says so (`names_every_change=False`): pages then load their whole view.

    `accepted_order` is the user's save ("now" takes it here); an automatic change or a write-back records only
    its revision.
    """
    album_ids, track_paths = sorted({int(album_id) for album_id in album_ids}), sorted(set(track_paths))
    if album_ids or track_paths:
        connection.execute(_record_album_cover_changes_sql(), {
            "album_ids": album_ids, "track_paths": track_paths, "accept_now": accepted_order == "now",
            "accepted_order": None if accepted_order == "now" else accepted_order,
            "names_every_change": names_every_change,
        })


def _record_album_cover_changes_sql() -> str:
    revision = _load_cover_mutation_revision_sql().strip().rstrip(";")
    return f"""
        insert into library.album_cover_save_orders as orders (album_id, accepted_order, changed_revision)
        select album_id,
               case when %(accept_now)s::boolean then nextval('library.cover_save_order')
                    else %(accepted_order)s::bigint end,
               ({revision})
        from (
          select unnest(%(album_ids)s::bigint[]) as album_id
          union
          select tracks.album_id
          from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          where files.private_path = any(%(track_paths)s::text[]) and tracks.album_id is not null
        ) as changed
        on conflict (album_id) do update
          set accepted_order = greatest(orders.accepted_order, excluded.accepted_order),
              changed_revision = excluded.changed_revision
        returning (
          select library.note_change(albums.library_id, null, 'covers', 'cover_album_keys', array[albums.album_key])
          from library.local_albums albums
          where albums.id = orders.album_id and %(names_every_change)s::boolean
        )
    """


def _newer_album_cover_save_sql() -> str:
    """Whether the album of these tracks already took a user's save accepted after this one."""
    return """
        select exists (
          select 1
          from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          join library.album_cover_save_orders orders on orders.album_id = tracks.album_id
          where files.private_path = any(%(track_paths)s::text[])
            and orders.accepted_order > %(accepted_order)s::bigint
        ) as newer
    """


def _load_cover_mutation_revision(connection: Any) -> int:
    row = _first_row(connection.execute(_load_cover_mutation_revision_sql()))
    value = _row_mapping(row).get("cover_mutation_revision") if row is not None else 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _load_inventory_mutation_revision(connection: Any) -> int:
    row = _first_row(connection.execute(_load_inventory_mutation_revision_sql()))
    value = (
        _row_mapping(row).get("inventory_mutation_revision")
        if row is not None
        else 0
    )
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _float_or_zero(value: object) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _text_or_none(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _key(value: object) -> str:
    return local_inventory_identity_key(value)


def _valid_tag_album_rating(value: object) -> int | None:
    return value if type(value) is int and 1 <= value <= 10 else None


def _seed_missing_tag_ratings(
    connection: Any,
    config: dict[str, object],
    albums: list[object],
) -> None:
    """Import file-tag ratings the owner has no app record for, in the
    publication's transaction. App records, cleared ones included, win."""
    ratings = PostgresAlbumRatingsService(config)
    ratings.seed_missing_album_ratings_in_transaction(
        connection, _tag_album_rating_candidates(albums), source="file_tag_scan",
    )
    ratings.seed_missing_album_disc_ratings_in_transaction(
        connection, tag_disc_rating_candidates(albums), source="file_tag_scan",
    )


def _tag_album_rating_candidates(albums: list[object]) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    for album in albums:
        album_key = str(getattr(album, "key", "") or "").strip()
        rating = _valid_tag_album_rating(getattr(album, "album_rating", None))
        if album_key and rating is not None:
            candidates.append(
                {"album_key": album_key, "tag_album_rating": rating}
            )
    return candidates


def _raw_tag_album_rating_from_file_entries(
    album: object,
    file_entries_by_path: dict[str, dict[str, object]],
) -> object:
    # The first rating read, a Main Music Library copy's first, for duplicate copies.
    matched_file_entry = False
    first_rating = None
    for track in getattr(album, "tracks", []) or []:
        track_path = str(getattr(track, "path", "") or "").strip()
        file_entry = file_entries_by_path.get(track_path)
        if not isinstance(file_entry, dict):
            continue
        matched_file_entry = True
        raw_rating = file_entry.get("album_rating")
        # 0 is how taggers write "not rated" (foobar2000 among them).
        if raw_rating in (None, 0, "0"):
            continue
        if file_entry.get("library_root_category") == "main_library":
            return raw_rating
        if first_rating is None:
            first_rating = raw_rating
    if matched_file_entry:
        return first_rating
    return _valid_tag_album_rating(getattr(album, "album_rating", None))


def _album_cover_authority_metadata(album: object) -> dict[str, object]:
    metadata = {
        field: value
        for field in _ALBUM_COVER_AUTHORITY_FIELDS
        if (value := getattr(album, field, None)) is not None
    }
    if previous := getattr(album, "cover_selection_repair_previous", None):
        metadata["cover_selection_repair_previous"] = previous
    return metadata


def _targeted_preferred_paths(
    *,
    incoming_entries: dict[str, dict[str, object]],
    context_entries: dict[str, dict[str, object]],
    existing_memberships: list[dict[str, object]],
) -> set[str]:
    def structural_identity(entry: dict[str, object]) -> tuple[str, int | None]:
        return (
            album_separate_release_key(
                entry.get("album_artist") or entry.get("artist"),
                entry.get("album"),
                entry.get("edition"),
            ),
            safe_int(entry.get("year")),
        )

    existing_paths = {
        str(row.get("private_path") or "")
        for row in existing_memberships
        if row.get("private_path")
    }
    identities_by_release: dict[str, set[tuple[str, int | None]]] = {}
    for path in existing_paths:
        context_entry = context_entries.get(path)
        if context_entry is not None:
            identity = structural_identity(context_entry)
            identities_by_release.setdefault(identity[0], set()).add(identity)

    preferred_paths: set[str] = set()
    for path, incoming_entry in incoming_entries.items():
        context_entry = context_entries.get(path)
        context_identity = (
            structural_identity(context_entry)
            if context_entry is not None
            else None
        )
        if (
            path in existing_paths
            and context_identity is not None
            and len(identities_by_release.get(context_identity[0], set())) == 1
            and structural_identity(incoming_entry) != context_identity
        ):
            preferred_paths.add(path)
    return preferred_paths


def _track_order_single_artists(album: object) -> list[str | None]:
    """The album's tracks' artists in disc and track order: the track's one credited artist, else None."""
    tracks = sorted(
        getattr(album, "tracks", []) or [],
        key=lambda track: (safe_int(getattr(track, "disc_number", None)) or 1,
                           safe_int(getattr(track, "track_number", None)) or 0,
                           str(getattr(track, "path", "") or "")),
    )
    artists: list[str | None] = []
    for track in tracks:
        members = track_artist_credit_members(getattr(track, "artist", None), None)
        artists.append(members[0] if len(members) == 1 else None)
    return artists


def _follow_existing_year_split_album_keys(
    connection: Any,
    *,
    album_rows: list[dict[str, object]],
    featured_artist_rows: list[dict[str, object]],
    track_rows: list[dict[str, object]],
) -> None:
    """Use the year-qualified key a full scan already created for this album.

    A full scan splits one artist/title across years into ``<key>::year::<Y>``.
    A watcher batch that only sees one year builds the bare ``<key>``; when the
    bare row belongs to another year, upserting it would rewrite that album's
    year onto the identity the year-qualified row already holds. An empty
    year row kept only for its separate-release key or a cover task holds no
    album: following it would move the bare-key album's tracks into it and
    change their album's id (owner, 2026-12-09).
    """
    candidates = {
        str(row.get("album_key") or ""): f"{row.get('album_key')}::year::{safe_int(row.get('release_year'))}"
        for row in album_rows
        if "::year::" not in str(row.get("album_key") or "")
        and safe_int(row.get("release_year")) is not None
    }
    if not candidates:
        return
    existing = {
        str(_row_mapping(row).get("album_key"))
        for row in connection.execute(
            f"""select album.album_key from library.local_albums as album
                where album.library_id = {_BOOTSTRAP_LIBRARY_ID_SQL} and album.album_key = any(%(keys)s::text[])
                  and {HOLDS_ALBUM_IDENTITY_SQL}""",
            {"keys": sorted(candidates.values())},
        ).fetchall()
    }
    remaps = {bare: qualified for bare, qualified in candidates.items() if qualified in existing}
    if not remaps:
        return
    for rows in (album_rows, featured_artist_rows, track_rows):
        for row in rows:
            key = str(row.get("album_key") or "")
            if key in remaps:
                row["album_key"] = remaps[key]


def _remap_targeted_album_identity_rows(
    *,
    album_rows: list[dict[str, object]],
    featured_artist_rows: list[dict[str, object]],
    track_rows: list[dict[str, object]],
    existing_memberships: list[dict[str, object]],
    separate_release_keys: set[str],
    preferred_paths: set[str] | None = None,
    excluded_paths: set[str] | None = None,
) -> None:
    """Keep established album keys when watcher context still names that album."""
    automatic_year_groups: dict[str, list[dict[str, object]]] = {}
    for album_row in album_rows:
        artist_key = str(album_row.get("artist_key") or "").strip()
        title = str(album_row.get("title") or "").strip()
        metadata = _jsonb_compatible(album_row.get("metadata") or {})
        edition = str(metadata.get("edition") or "").strip()
        release_key = album_separate_release_key(artist_key, title, edition)
        album_key = str(album_row.get("album_key") or "").strip()
        if album_key.startswith(f"{release_key}::year::"):
            automatic_year_groups.setdefault(release_key, []).append(album_row)

    existing_authorities: dict[
        str, set[tuple[str, str, int | None, str | None]]
    ] = {}
    for membership in existing_memberships:
        release_date = str(membership.get("release_date") or "").strip()
        album_key = str(membership.get("album_key") or "").strip()
        if not album_key:
            continue
        release_key = album_separate_release_key(
            str(membership.get("artist_key") or "").strip(),
            str(membership.get("album_title") or "").strip(),
            str(membership.get("edition") or "").strip(),
        )
        existing_authorities.setdefault(release_key, set()).add(
            (
                str(membership.get("private_path") or ""),
                album_key,
                safe_int(membership.get("release_year")),
                release_date or None,
            )
        )

    generated_key_by_path = {
        str(track_row.get("track_key") or ""): str(
            track_row.get("album_key") or ""
        ).strip()
        for track_row in track_rows
        if track_row.get("track_key")
    }
    existing_key_by_path = {
        str(membership.get("private_path") or ""): str(
            membership.get("album_key") or ""
        ).strip()
        for membership in existing_memberships
        if membership.get("private_path")
    }

    automatic_year_remaps: dict[str, str] = {}
    collapsed_album_row_ids: set[int] = set()
    automatic_year_split_keys: set[str] = set()
    existing_paths = {
        str(membership.get("private_path") or "")
        for membership in existing_memberships
        if membership.get("private_path")
    }
    for release_key, grouped_rows in automatic_year_groups.items():
        if release_key in separate_release_keys or len(grouped_rows) < 2:
            continue
        grouped_keys = {
            str(row.get("album_key") or "").strip() for row in grouped_rows
        }
        grouped_track_paths = {
            str(track_row.get("track_key") or "")
            for track_row in track_rows
            if str(track_row.get("album_key") or "").strip() in grouped_keys
        }
        if not grouped_track_paths or not grouped_track_paths.issubset(existing_paths):
            automatic_year_split_keys.update(grouped_keys)
            continue
        # Each year in its own folder is a separate edition (a 2002 release and a 2014
        # reissue downloaded elsewhere), not one album whose files disagree on the year.
        folders_by_key: dict[str, set[str]] = {}
        for track_row in track_rows:
            key = str(track_row.get("album_key") or "").strip()
            if key in grouped_keys:
                folders_by_key.setdefault(key, set()).add(
                    _track_album_container(track_row.get("track_key")).casefold()
                )
        if len(folders_by_key) > 1 and sum(map(len, folders_by_key.values())) == len(
            set().union(*folders_by_key.values())
        ):
            automatic_year_split_keys.update(grouped_keys)
            continue
        deliberately_changed_paths = {
            path
            for path in (preferred_paths or set())
            if path not in (excluded_paths or set())
            and generated_key_by_path.get(path) in grouped_keys
            and existing_key_by_path.get(path)
            and generated_key_by_path[path] != existing_key_by_path[path]
        }
        if deliberately_changed_paths:
            automatic_year_split_keys.update(grouped_keys)
            continue
        authorities = {
            (album_key, release_year, release_date)
            for path, album_key, release_year, release_date in existing_authorities.get(
                release_key, set()
            )
            if path in grouped_track_paths and release_date is not None
        }
        if len(authorities) > 1:
            continue
        if authorities:
            canonical_key, canonical_year, canonical_release_date = next(
                iter(authorities)
            )
            canonical_row = next(
                (
                    row
                    for row in grouped_rows
                    if str(row.get("album_key") or "").strip() == canonical_key
                ),
                grouped_rows[0],
            )
        else:
            established_rows = {
                (album_key, release_year)
                for path, album_key, release_year, _release_date in existing_authorities.get(
                    release_key, set()
                )
                if path in grouped_track_paths
            }
            established_paths = {
                path
                for path, _album_key, _release_year, _release_date in existing_authorities.get(
                    release_key, set()
                )
                if path in grouped_track_paths
            }
            established_identity = (
                next(iter(established_rows))
                if established_paths == grouped_track_paths
                and len(established_rows) == 1
                else None
            )
            if established_identity is not None:
                canonical_key, canonical_year = established_identity
                canonical_row = next(
                    (
                        row
                        for row in grouped_rows
                        if str(row.get("album_key") or "").strip() == canonical_key
                    ),
                    grouped_rows[0],
                )
            else:
                canonical_row = grouped_rows[0]
                canonical_key = str(canonical_row.get("album_key") or "").strip()
                canonical_year = safe_int(canonical_row.get("release_year"))
            canonical_release_date = None
        for album_row in grouped_rows:
            generated_key = str(album_row.get("album_key") or "").strip()
            if not generated_key or generated_key == canonical_key:
                if canonical_release_date is None:
                    continue
            else:
                automatic_year_remaps[generated_key] = canonical_key
            album_row["album_key"] = canonical_key
            album_row["release_year"] = canonical_year
            if canonical_release_date is not None:
                original_metadata = album_row.get("metadata")
                metadata = _jsonb_compatible(original_metadata or {})
                metadata["release_date"] = canonical_release_date
                album_row["metadata"] = (
                    metadata
                    if isinstance(original_metadata, dict)
                    else _jsonb(metadata)
                )
            if album_row is not canonical_row:
                collapsed_album_row_ids.add(id(album_row))

    if collapsed_album_row_ids:
        album_rows[:] = [
            row for row in album_rows if id(row) not in collapsed_album_row_ids
        ]

    for featured_row in featured_artist_rows:
        generated_key = str(featured_row.get("album_key") or "")
        if generated_key in automatic_year_remaps:
            featured_row["album_key"] = automatic_year_remaps[generated_key]
    for track_row in track_rows:
        generated_key = str(track_row.get("album_key") or "")
        if generated_key in automatic_year_remaps:
            track_row["album_key"] = automatic_year_remaps[generated_key]

    albums_by_key = {
        str(row.get("album_key") or ""): row
        for row in album_rows
        if str(row.get("album_key") or "")
    }
    existing_by_path = {
        str(row.get("private_path") or ""): row
        for row in existing_memberships
        if str(row.get("private_path") or "")
    }
    candidates_by_generated_key: dict[
        str, set[tuple[str, str, str, int | None, str | None]]
    ] = {}
    for track_row in track_rows:
        generated_key = str(track_row.get("album_key") or "")
        album_row = albums_by_key.get(generated_key)
        existing = existing_by_path.get(str(track_row.get("track_key") or ""))
        if album_row is None or existing is None:
            continue
        if generated_key in automatic_year_split_keys:
            continue
        generated_title = str(album_row.get("title") or "").strip()
        existing_title = str(existing.get("album_title") or "").strip()
        if not generated_title or generated_title.casefold() != existing_title.casefold():
            continue
        generated_artist_key = str(album_row.get("artist_key") or "").strip()
        existing_key = str(existing.get("album_key") or "").strip()
        existing_artist_key = str(existing.get("artist_key") or "").strip()
        generated_metadata = _jsonb_compatible(album_row.get("metadata") or {})
        generated_edition = str(generated_metadata.get("edition") or "").strip()
        existing_edition = str(existing.get("edition") or "").strip()
        if generated_edition.lower() != existing_edition.lower():
            continue
        generated_release_year = safe_int(album_row.get("release_year"))
        existing_release_year = safe_int(existing.get("release_year"))
        existing_release_date = str(existing.get("release_date") or "").strip() or None
        release_key = album_separate_release_key(
            generated_artist_key, generated_title, generated_edition,
        )
        generated_year_is_unresolved = generated_key.endswith("::year::unresolved")
        if (
            generated_key != release_key
            and not generated_year_is_unresolved
            and generated_release_year is not None
            and existing_release_year is not None
            and generated_release_year != existing_release_year
            and existing_release_date is None
        ):
            continue
        if (
            generated_key != release_key
            and not generated_year_is_unresolved
            and release_key in separate_release_keys
        ):
            continue
        if (
            generated_artist_key
            and existing_artist_key
            and generated_artist_key.casefold() == existing_artist_key.casefold()
            and existing_key
        ):
            candidates_by_generated_key.setdefault(generated_key, set()).add(
                (
                    existing_key,
                    existing_artist_key,
                    existing_title,
                    existing_release_year,
                    existing_release_date,
                )
            )

    remapped: dict[str, tuple[str, str, str]] = {
        generated_key: next(iter(candidates))
        for generated_key, candidates in candidates_by_generated_key.items()
        if len(candidates) == 1
    }
    for album_row in album_rows:
        generated_key = str(album_row.get("album_key") or "")
        target = remapped.get(generated_key)
        if target is None:
            continue
        album_row["album_key"], album_row["artist_key"], album_row["title"] = target[:3]
        if target[4] is not None:
            album_row["release_year"] = target[3]
            original_metadata = album_row.get("metadata")
            metadata = _jsonb_compatible(original_metadata or {})
            metadata["release_date"] = target[4]
            album_row["metadata"] = (
                metadata if isinstance(original_metadata, dict) else _jsonb(metadata)
            )
        elif generated_key.endswith("::year::unresolved") and target[3] is not None:
            album_row["release_year"] = target[3]
    for featured_row in featured_artist_rows:
        generated_key = str(featured_row.get("album_key") or "")
        target = remapped.get(generated_key)
        if target is None:
            continue
        featured_row["album_key"] = target[0]
        if str(featured_row.get("featured_kind") or "") == "owner":
            featured_row["artist_key"] = target[1]
    for track_row in track_rows:
        generated_key = str(track_row.get("album_key") or "")
        target = remapped.get(generated_key)
        if target is not None:
            track_row["album_key"] = target[0]


def _inventory_rows_from_albums(
    file_cache: dict[str, dict[str, object]],
    albums: list[object],
    *,
    include_track_inventory: bool = True,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    from music_app.services.album_local_membership import (
        artist_tag_missing, identity_tags_missing, missing_album_identity_tags, rejected_local_album_paths)

    # A blank-Album track its album holds by sibling inference
    # (_file_cache_with_inferred_blank_album_memberships) is that album's member, never "Missing album":
    # otherwise a rescan labels it and browse drops it from the album (FTC-NON-ALBUM-013).
    held_album_names = {
        str(track.path): track.album
        for album in albums for track in getattr(album, "tracks", None) or []
        if getattr(track, "album", None)
    }

    # The same for a track without an artist tag that its folder's album holds: its member by that album's artist,
    # while its tags as read and its own track artist name none.
    lacking = {
        str(Path(str(entry.get("path") or key))) for key, entry in file_cache.items()
        if isinstance(entry, dict) and (
            artist_tag_missing(entry.get("album_artist"))
            and (held_album(entry) or missing_album_identity_tags(entry) == "Missing artist")
            # A placeholder a ripping program wrote in another language, which its folder's album replaces.
            or held_album(entry) and in_its_folders_album(entry).get("album_artist") != entry.get("album_artist"))
    }
    without_artist = {
        path: album.album_artist
        for album in (albums if lacking else ()) for track in getattr(album, "tracks", None) or []
        if (path := str(track.path)) in lacking and getattr(album, "album_artist", None)
    }

    def membership_entry(key: str, entry: dict[str, object]) -> dict[str, object]:
        entry = in_its_folders_album(entry)
        if without_artist and (path := str(Path(str(entry.get("path") or key)))) in without_artist:
            return {**entry, "album_artist": without_artist[path]}
        held_album_name = (
            None if str(entry.get("album") or "").strip()
            else held_album_names.get(str(Path(str(entry.get("path") or key))))
        )
        return {**entry, "album": held_album_name} if held_album_name else entry

    rejected_paths = rejected_local_album_paths(
        membership_entry(key, entry) for key, entry in file_cache.items() if isinstance(entry, dict)
    )
    file_cache = {key: {**entry, "local_album_membership_problem": rejected_paths.get(str(entry.get("path") or key))}
                  for key, entry in file_cache.items() if isinstance(entry, dict)}
    file_entries_by_path = _file_entries_by_path(file_cache)
    represented_private_paths: set[str] = set()
    artists: dict[str, dict[str, object]] = {}
    album_rows: list[dict[str, object]] = []
    featured_artist_rows: list[dict[str, object]] = []
    track_rows: list[dict[str, object]] = []
    track_file_rows: list[dict[str, object]] = []
    seen_featured_rows: set[tuple[str, str, str, str]] = set()

    def ensure_artist(name: object) -> str | None:
        artist_name = _text_or_none(name)
        if artist_name is None:
            return None
        artist_key = _key(artist_name)
        artists.setdefault(
            artist_key,
            {
                "artist_key": artist_key,
                "name": artist_name,
                "sort_name": artist_name.casefold(),
                "metadata": _jsonb({"source": _SOURCE}),
            },
        )
        return artist_key

    def album_owner_name(album: object) -> str | None:
        classified_owner = _text_or_none(getattr(album, "album_artist", None))
        tagged_owner_names = _deduped_artist_names(
            _text_or_none(file_entries_by_path.get(str(track.path), {}).get("album_artist"))
            for track in getattr(album, "tracks", []) or []
            if str(track.path) not in without_artist
        )
        if len({_key(name) for name in tagged_owner_names}) == 1:
            tagged_owner = tagged_owner_names[0]
            if (
                _is_various_artist(tagged_owner)
                and classified_owner
                and not _is_various_artist(classified_owner)
            ):
                return classified_owner
            if _is_various_artist(tagged_owner):
                return None
            repeated_members = deduplicate_repeated_album_artist_members(tagged_owner)
            if len(repeated_members) == 1:
                # "X / X" credits one artist: the album is X's own.
                tagged_owner = repeated_members[0]
            tagged_members = split_album_artist_members(tagged_owner)
            if (
                classified_owner is not None
                and len(tagged_members) >= 2
                and any(
                    _key(classified_owner) == _key(member)
                    for member in tagged_members
                )
            ):
                return classified_owner
            return tagged_owner
        return classified_owner

    for album in albums:
        owner_name = album_owner_name(album)
        persisted_album_artist = owner_name or getattr(album, "album_artist", None)
        member_artist_names = _deduped_artist_names(getattr(album, "artists", []) or [])
        if not member_artist_names:
            if owner_name is not None:
                member_artist_names = [owner_name]
        member_artist_keys = {_key(name) for name in member_artist_names}
        # Owner, 2026-12-01: two consecutive blocks of about half the tracks, one artist each, make a split
        # release; its header and family credit both ("A / B"), with no artist of that name (ID-009). "Split
        # wins": the split holds even when the files name a single album artist.
        split_artists = split_release_artists(_track_order_single_artists(album))
        if split_artists is not None:
            owner_name = persisted_album_artist = " / ".join(split_artists)
            member_artist_names = list(split_artists)
            member_artist_keys = {_key(name) for name in member_artist_names}
        has_structured_shared_credit = bool(
            owner_name
            and len(member_artist_keys) >= 2
            and _key(owner_name) not in member_artist_keys
            and not _is_various_artist(owner_name)
        )
        album_artist_key = None if has_structured_shared_credit else ensure_artist(owner_name)
        album_key = str(getattr(album, "key", "") or "").strip()
        classified_owner = _text_or_none(getattr(album, "album_artist", None))
        if (
            owner_name
            and classified_owner
            and _key(owner_name) != _key(classified_owner)
        ):
            title = _text_or_none(getattr(album, "name", None)) or "Unknown Album"
            edition = _text_or_none(getattr(album, "edition", None)) or ""
            classified_release_key = album_separate_release_key(
                classified_owner,
                title,
                edition,
            )
            tagged_release_key = album_separate_release_key(
                owner_name,
                title,
                edition,
            )
            if album_key == classified_release_key:
                album_key = tagged_release_key
            elif album_key.startswith(f"{classified_release_key}::year::"):
                album_key = (
                    tagged_release_key + album_key[len(classified_release_key):]
                )
        if not album_key:
            continue
        tag_album_rating = _raw_tag_album_rating_from_file_entries(
            album,
            file_entries_by_path,
        )
        track_artist_names: list[str] = []
        split_track_member_keys: list[str] = []
        for track in getattr(album, "tracks", []) or []:
            track_member_keys = {
                _key(name)
                for name in track_artist_credit_members(
                    getattr(track, "artist", None),
                    None,
                )
                if _key(name) in member_artist_keys
            }
            if len(track_member_keys) != 1:
                split_track_member_keys = []
                break
            split_track_member_keys.extend(track_member_keys)
        tagged_split = str(getattr(album, "release_type", "") or "").strip().casefold() == "split"
        is_split_release = (
            tagged_split
            or has_structured_shared_credit
            and bool(split_track_member_keys)
            and set(split_track_member_keys) == member_artist_keys
            and len(member_artist_keys) >= 2
        )
        # The family heading's split (consecutive halves) is stricter than the per-track ownership above.
        is_block_split_release = tagged_split or (
            split_artists is not None and _key(owner_name) == _key(" / ".join(split_artists)))
        album_rows.append(
            {
                "artist_key": album_artist_key,
                "album_key": album_key,
                "title": _text_or_none(getattr(album, "name", None)) or "Unknown Album",
                "release_year": safe_int(getattr(album, "year", None)),
                "cover_path": _text_or_none(getattr(album, "cover_path", None)),
                "metadata": _jsonb(
                    {
                        "source": _SOURCE,
                        "album_artist": persisted_album_artist,
                        "artists": member_artist_names,
                        "is_compilation": bool(
                            getattr(album, "is_compilation", False)
                        ),
                        "featured_artists": [],
                        "edition": getattr(album, "edition", None),
                        "release_type": getattr(album, "release_type", None) or "ALBUM",
                        "is_split_album": is_split_release,
                        "split_release": is_block_split_release,
                        "cover_revision": getattr(album, "cover_revision", None),
                        **_album_cover_authority_metadata(album),
                        "root_provenance": getattr(album, "root_provenance", None),
                    }
                ),
            }
        )
        _append_featured_artist_row(
            featured_artist_rows,
            seen_featured_rows,
            album_key=album_key,
            artist_key=album_artist_key,
            featured_kind="owner",
            source=_SOURCE,
        )
        owner_key = _key(owner_name) if owner_name is not None else None
        for member_name in member_artist_names:
            if owner_name and same_artist_credit_spelling(owner_name, member_name):
                continue
            member_key = ensure_artist(member_name)
            featured_kind = (
                "owner"
                if is_split_release or has_structured_shared_credit or member_key == owner_key
                else "featured_member"
            )
            _append_featured_artist_row(
                featured_artist_rows,
                seen_featured_rows,
                album_key=album_key,
                artist_key=member_key,
                featured_kind=featured_kind,
                source=_SOURCE,
            )
        for track in getattr(album, "tracks", []) or []:
            track_key = str(getattr(track, "path", "") or "").strip()
            if not track_key:
                continue
            file_entry = file_entries_by_path.get(track_key) or {}
            private_path = str(file_entry.get("path") or track_key).strip()
            represented_private_paths.add(private_path)
            # A song without an artist tag is grouped by its album's artist, and stored under none of its own, or
            # under the one its folder's album gives it.
            shown_entry = in_its_folders_album(file_entry)
            named_by_folder = shown_entry.get("artist") != file_entry.get("artist")
            track_artist_name = _text_or_none(
                shown_entry.get("artist") or "Unknown Artist" if track_key in without_artist
                else getattr(track, "artist", None) or getattr(album, "album_artist", None))
            raw_track_artist_names = shown_entry.get("artists")
            attached_track_artist_names = (
                _deduped_artist_names(list(raw_track_artist_names))
                if isinstance(raw_track_artist_names, (list, tuple))
                else []
            ) or track_artist_credit_members(track_artist_name, owner_name)
            track_artist_key = ensure_artist(
                attached_track_artist_names[0]
                if attached_track_artist_names
                else track_artist_name
            )
            # A missing artist is nobody's guest part on the album.
            guest_names = [] if track_key in without_artist and not named_by_folder else attached_track_artist_names
            track_artist_names.extend(guest_names)
            for attached_artist_name in guest_names:
                if owner_name and same_artist_credit_spelling(owner_name, attached_artist_name):
                    continue
                attached_artist_key = ensure_artist(attached_artist_name)
                _append_featured_artist_row(
                    featured_artist_rows,
                    seen_featured_rows,
                    album_key=album_key,
                    artist_key=attached_artist_key,
                    featured_kind="featured_track_artist",
                    source=_SOURCE,
                )
            if not include_track_inventory:
                continue
            track_rows.append(
                {
                    "album_key": album_key,
                    "artist_key": track_artist_key,
                    "track_key": track_key,
                    "title": _text_or_none(getattr(track, "title", None)) or Path(track_key).stem,
                    "disc_number": safe_int(getattr(track, "disc_number", None)),
                    "track_number": safe_int(getattr(track, "track_number", None)),
                    "duration_seconds": safe_int(getattr(track, "duration_seconds", None)),
                    "metadata": _jsonb(
                        {
                            "source": _SOURCE,
                            "album": getattr(track, "album", None),
                            "album_artist": getattr(track, "album_artist", None),
                            "artist": track_artist_name,
                            "artists": attached_track_artist_names,
                            "root_provenance": getattr(track, "root_provenance", None),
                        }
                    ),
                }
            )
            track_file_rows.append(file_row_for_entry(private_path, file_entry, track_key=track_key))
        album_rows[-1]["metadata"] = _jsonb(
            {
                "source": _SOURCE,
                "album_artist": persisted_album_artist,
                "artists": member_artist_names,
                "is_compilation": bool(
                    getattr(album, "is_compilation", False)
                ),
                "featured_artists": [
                    artist_name
                    for artist_name in _deduped_artist_names([*member_artist_names, *track_artist_names])
                    if not (owner_name and same_artist_credit_spelling(owner_name, artist_name))
                ],
                "edition": getattr(album, "edition", None),
                "release_type": getattr(album, "release_type", None) or "ALBUM",
                "is_split_album": is_split_release,
                "split_release": is_block_split_release,
                "cover_revision": getattr(album, "cover_revision", None),
                **_album_cover_authority_metadata(album),
                "root_provenance": getattr(album, "root_provenance", None),
                "tag_album_rating": tag_album_rating,
                "tag_album_rating_source": (
                    "file_tag" if tag_album_rating is not None else None
                ),
            }
        )

    published_album_keys = {
        str(row.get("album_key") or "").strip()
        for row in album_rows
        if str(row.get("album_key") or "").strip()
    }
    for cache_key, file_entry in (file_cache.items() if include_track_inventory else ()):
        if not isinstance(file_entry, dict):
            continue
        private_path = str(file_entry.get("path") or cache_key or "").strip()
        if not private_path or private_path in represented_private_paths:
            continue
        album_owner = _text_or_none(
            file_entry.get("album_artist") or file_entry.get("artist")
        )
        album_title = _text_or_none(file_entry.get("album"))
        unrepresented_album_key = (
            album_separate_release_key(
                str(album_owner or ""),
                str(album_title or ""),
                str(file_entry.get("edition") or ""),
            )
            if (
                album_owner
                and album_title
                and not identity_tags_missing(file_entry)[1]  # a placeholder in its album tag names none
                and not normalize_exception_value(file_entry.get("exception_type"))
                and not keeps_loose_album(file_entry)
            )
            else None
        )
        track_artist_key = ensure_artist(
            file_entry.get("artist") or file_entry.get("album_artist") or "Unknown Artist"
        )
        if (
            unrepresented_album_key
            and album_owner
            and album_title
            and unrepresented_album_key not in published_album_keys
        ):
            album_artist_key = ensure_artist(album_owner)
            album_rows.append(
                {
                    "artist_key": album_artist_key,
                    "album_key": unrepresented_album_key,
                    "title": album_title,
                    "release_year": safe_int(file_entry.get("year")),
                    "cover_path": None,
                    "metadata": _jsonb(
                        {
                            "source": _SOURCE,
                            "album_artist": album_owner,
                            "artists": [album_owner],
                            "is_compilation": False,
                            "featured_artists": [],
                            "edition": file_entry.get("edition"),
                            "release_type": file_entry.get("album_type") or "ALBUM",
                            "root_provenance": build_root_provenance_payload(
                                file_entry.get("library_root_id"),
                                file_entry.get("library_root_category"),
                            ),
                        }
                    ),
                }
            )
            _append_featured_artist_row(
                featured_artist_rows,
                seen_featured_rows,
                album_key=unrepresented_album_key,
                artist_key=album_artist_key,
                featured_kind="owner",
                source=_SOURCE,
            )
            published_album_keys.add(unrepresented_album_key)
        track_key = private_path
        track_rows.append(
            {
                "album_key": unrepresented_album_key,
                "artist_key": track_artist_key,
                "track_key": track_key,
                "title": _text_or_none(file_entry.get("title")) or Path(track_key).stem,
                "disc_number": safe_int(file_entry.get("disc_number")),
                "track_number": safe_int(file_entry.get("track_number")),
                "duration_seconds": safe_int(file_entry.get("duration_seconds")),
                "metadata": _jsonb(
                    {
                        "source": _SOURCE,
                        "album": file_entry.get("album"),
                        "album_artist": file_entry.get("album_artist"),
                        "scan_cache_only": True,
                    }
                ),
            }
        )
        track_file_rows.append(file_row_for_entry(private_path, file_entry, track_key=track_key, cache_only=True))

    return (
        sorted(artists.values(), key=lambda row: str(row["artist_key"])),
        album_rows,
        featured_artist_rows,
        track_rows,
        track_file_rows,
    )


def _deduped_artist_names(values: list[object]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for value in values:
        name = _text_or_none(value)
        if name is None:
            continue
        name_key = _key(name)
        if name_key in seen:
            continue
        seen.add(name_key)
        names.append(name)
    return names


def _append_featured_artist_row(
    rows: list[dict[str, object]],
    seen_rows: set[tuple[str, str, str, str]],
    *,
    album_key: str,
    artist_key: str | None,
    featured_kind: str,
    source: str,
) -> None:
    if artist_key is None:
        return
    row_identity = (album_key, artist_key, featured_kind, source)
    if row_identity in seen_rows:
        return
    seen_rows.add(row_identity)
    rows.append(
        {
            "album_key": album_key,
            "artist_key": artist_key,
            "featured_kind": featured_kind,
            "metadata": _jsonb({"source": source}),
        }
    )


# Cover choice fields a cover save owns on a track's scan entry.
_SCAN_ENTRY_COVER_SELECTION_FIELDS = (
    "cover_path", "cover_revision", "cover_selection_origin", "cover_selection_provenance",
    "remote_cover_url", "remote_cover_thumbnail_url", "remote_cover_source",
    "remote_cover_source_label", "remote_cover_album_url", "remote_cover_width", "remote_cover_height",
)
_SCAN_ENTRY_COVER_SIZE_FIELDS = ("local_cover_width", "local_cover_height")


def _with_newer_cover_selections(
    file_cache: dict[str, dict[str, object]],
    newer_cover_entries: dict[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    """The scan's entries with cover choices saved after the scan prepared; the same dict when none apply.

    Only the cover choice is taken; everything else the scan read stays. The stored
    cover size is taken too, or dropped when the save did not measure the new cover.
    """
    changed = {path: newer for path, newer in newer_cover_entries.items() if path in file_cache}
    if not changed:
        return file_cache
    merged = dict(file_cache)
    for path, newer in changed.items():
        entry = {**file_cache[path], **{field: newer.get(field) for field in _SCAN_ENTRY_COVER_SELECTION_FIELDS}}
        for field in _SCAN_ENTRY_COVER_SIZE_FIELDS:
            if field in newer:
                entry[field] = newer[field]
            else:
                entry.pop(field, None)
        merged[path] = entry
    return merged


def _file_entries_by_path(file_cache: dict[str, dict[str, object]]) -> dict[str, dict[str, object]]:
    entries: dict[str, dict[str, object]] = {}
    for cache_key, entry in file_cache.items():
        if not isinstance(entry, dict):
            continue
        for path_value in (
            cache_key,
            entry.get("path"),
            str(Path(str(cache_key or ""))),
            str(cache_key or "").replace("\\", "/"),
            str(cache_key or "").replace("/", "\\"),
            str(entry.get("path") or "").replace("\\", "/"),
            str(entry.get("path") or "").replace("/", "\\"),
        ):
            path = str(path_value or "").strip()
            if path:
                entries[path] = entry
    return entries


def _hydrate_ordered_album_cover(file_entry: dict[str, object], row: dict[str, object]) -> bool:
    """Project only the primary; ordered references stay on the concrete album."""
    metadata = row.get("album_metadata")
    if not isinstance(metadata, Mapping) or "selected_covers" not in metadata:
        return False
    for field in _ORDERED_COVER_METADATA_FIELDS:
        file_entry.pop(field, None)
    file_entry["cover_path"] = row.get("cover_path")
    for field in ("cover_revision", *_ALBUM_COVER_AUTHORITY_FIELDS):
        file_entry[field] = metadata.get(field)
    return True


def _hydrated_file_entry(row_payload: dict[str, object]) -> tuple[str, dict[str, object]] | None:
    """One loaded track-file row as its runtime (path, scan-cache entry)."""
    file_entry = row_payload.get("file_entry")
    if not isinstance(file_entry, dict):
        file_entry = _fallback_file_entry(row_payload)
    if not isinstance(file_entry, dict):
        return None
    path = str(row_payload.get("private_path") or file_entry.get("path") or "").strip()
    if not path:
        return None
    try:
        hydrated_entry = deserialize_file_entry(file_entry)
    except Exception:
        hydrated_entry = dict(file_entry)
    hydrated_entry["path"] = path
    if type(row_payload.get("album_is_compilation")) is bool:
        hydrated_entry["is_compilation"] = row_payload["album_is_compilation"]
    cover_selection_origin = str(row_payload.get("cover_selection_origin") or "").strip().casefold()
    hydrated_entry["cover_selection_origin"] = (
        cover_selection_origin if cover_selection_origin in {"user", "automatic"} else None
    )
    hydrated_entry["cover_selection_provenance"] = (
        "explicit" if row_payload.get("cover_selection_provenance") == "explicit" else None
    )
    _hydrate_ordered_album_cover(hydrated_entry, row_payload)
    hydrated_entry["album_id"] = row_payload.get("album_id")
    # A track on a separated part's own album (0429) keeps that album when albums are built from the cache.
    if "::part::" in (album_key := str(row_payload.get("album_key") or "")):
        hydrated_entry["album_part_key"] = album_key
    # A song a bonus-only join put on its main album (album_bonus_joins) stays on it while its tags give the bonus
    # album (build_albums_from_file_cache).
    if row_payload.get("album_join_bonus_key"):
        hydrated_entry["album_join_bonus_key"] = str(row_payload["album_join_bonus_key"])
        hydrated_entry["album_join_main_key"] = album_key
    return path, hydrated_entry


def file_row_for_entry(private_path: str, file_entry: Mapping[str, object], *, track_key: str | None = None,
                       cache_only: bool = False) -> dict[str, object]:
    """The local_track_files row a publication writes for a file and its scan entry, onto the track keyed
    ``track_key`` (its path when not given)."""
    scan_cache = {"source": _SOURCE, "stale": False, "file_entry": serialize_file_entry(dict(file_entry))}
    if cache_only:
        scan_cache["cache_only"] = True
    return {
        "track_key": private_path if track_key is None else track_key,
        "private_path": private_path,
        "relative_path": None,
        "file_size_bytes": safe_int(file_entry.get("size")),
        "modified_at_epoch": _float_or_zero(file_entry.get("mtime")),
        **_file_identity_columns(dict(file_entry)),
        "metadata": _jsonb({
            "source": _SOURCE,
            "library_root_id": file_entry.get("library_root_id"),
            "library_root_category": file_entry.get("library_root_category"),
            "scan_cache": scan_cache,
        }),
    }


def _file_identity_columns(file_entry: dict[str, object]) -> dict[str, object]:
    """The stored identity of a file entry read from disk (migration 0358); null when it was not read.

    Only a metadata read of a new or changed file carries it; the upsert keeps a stored identity a row
    without one would otherwise clear.
    """
    volume_id, object_id = file_entry.get("file_volume_id"), file_entry.get("file_object_id")
    if volume_id is None or object_id is None:
        return {"file_volume_id": None, "file_object_id": None}
    return {"file_volume_id": int(volume_id), "file_object_id": str(int(object_id))}


def _fallback_file_entry(row: dict[str, object]) -> dict[str, object] | None:
    path = _text_or_none(row.get("private_path"))
    if path is None:
        return None
    return {
        "path": path,
        "mtime": _float_or_zero(row.get("modified_at_epoch")),
        "size": safe_int(row.get("file_size_bytes")) or 0,
        "album": row.get("album_title") or "Unknown Album",
        "album_artist": row.get("album_artist") or "Unknown Artist",
        "title": row.get("track_title") or Path(path).stem,
        "track_number": row.get("track_number"),
        "disc_number": row.get("disc_number"),
        "disc_number_raw": None,
        "artist": row.get("track_artist"),
        "duration_seconds": row.get("duration_seconds"),
        "cover_path": row.get("cover_path"),
        "year": row.get("release_year"),
        "edition": row.get("edition"),
        "album_rating": row.get("album_rating"),
        "library_root_id": row.get("library_root_id"),
        "library_root_category": row.get("library_root_category"),
        "exception_type": None,
    }


def _restore_structurally_inherited_covers(
    incoming_entries: dict[str, dict[str, object]],
    persisted_entries: dict[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    restored_entries = dict(incoming_entries)
    # A fresh read carries no inheritance marks, so the folder pass dropped the cover of both halves.
    kept_split_covers = split_folder_covers(persisted_entries)
    for path, incoming_entry in incoming_entries.items():
        persisted_entry = persisted_entries.get(path)
        if not isinstance(persisted_entry, dict):
            continue
        cover_path = str(persisted_entry.get("cover_path") or "").strip()
        if (
            incoming_entry.get("cover_path")
            or not cover_path
            or (physical_album_folder(path), cover_path.casefold()) not in kept_split_covers
            or not Path(cover_path).is_file()
            or not inferred_local_cover_belongs_to_track(cover_path, path)
        ):
            continue
        restored_entry = dict(incoming_entry)
        restored_entry["cover_path"] = cover_path
        if persisted_entry.get("cover_inherited_from_structural_edit") is True:
            restored_entry["cover_inherited_from_structural_edit"] = True
        restored_entries[path] = restored_entry
    return restored_entries


def _targeted_surviving_file_entry(
    row: dict[str, object],
) -> dict[str, object] | None:
    file_entry = _fallback_file_entry(row)
    if file_entry is None:
        return None
    persisted_entry = row.get("file_entry")
    if isinstance(persisted_entry, dict):
        # Do not attribute a removed member's cover to every survivor.
        file_entry.pop("cover_path", None)
        file_entry.update(persisted_entry)
    if type(row.get("album_is_compilation")) is bool:
        file_entry["is_compilation"] = row["album_is_compilation"]
    if _hydrate_ordered_album_cover(file_entry, row):
        return file_entry
    album_metadata = row.get("album_metadata")
    if not isinstance(album_metadata, dict):
        album_metadata = {}
    cover_selection_origin = str(
        file_entry.get("cover_selection_origin")
        or row.get("cover_selection_origin")
        or ""
    ).casefold()
    cover_selection_provenance = str(
        file_entry.get("cover_selection_provenance")
        or row.get("cover_selection_provenance")
        or ""
    ).casefold()
    if (
        file_entry.get("cover_path")
        and cover_selection_origin == "automatic"
        and cover_selection_provenance != "explicit"
        and not (
            file_entry.get("remote_cover_url")
            or album_metadata.get("remote_cover_url")
        )
        and not inferred_local_cover_belongs_to_track(
            file_entry.get("cover_path"), row.get("private_path")
        )
    ):
        for field in _AUTHORITATIVE_COVER_FIELDS:
            file_entry[field] = None
        file_entry["cover_selection_origin"] = None
        file_entry["cover_selection_provenance"] = None
    if (
        not file_entry.get("cover_path")
        and inferred_local_cover_belongs_to_track(
            row.get("cover_path"), row.get("private_path")
        )
    ):
        # Folder art remains authoritative while its physical album survives,
        # even when older serialized entries predate cover hydration.
        file_entry["cover_path"] = row.get("cover_path")
        for field in _ALBUM_COVER_METADATA_FIELDS:
            if (
                field != "cover_selection_repair_previous"
                and field in album_metadata
            ):
                file_entry[field] = album_metadata[field]
    if file_entry.get("cover_path") and not file_entry.get(
        "cover_selection_origin"
    ):
        # File serialization keeps cover path/revision; the owning album
        # retains the selection's origin.
        file_entry["cover_selection_origin"] = row.get("cover_selection_origin")
    return file_entry


def _load_cover_mutation_revision_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select coalesce(
          nullif(library.libraries.metadata ->> 'cover_mutation_revision', '')::bigint,
          0
        ) + coalesce(library.cover_mutation_revisions.cover_mutation_revision, 0)
          as cover_mutation_revision
        from library.libraries
        join bootstrap_context on bootstrap_context.library_id = library.libraries.id
        left join library.cover_mutation_revisions
          on library.cover_mutation_revisions.library_id = library.libraries.id
        limit 1;
    """


def _increment_cover_mutation_revision_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        insert into library.cover_mutation_revisions as revisions (library_id, cover_mutation_revision)
        select library_id, 1 from bootstrap_context
        on conflict (library_id) do update
          set cover_mutation_revision = revisions.cover_mutation_revision + 1;
    """


def _load_inventory_mutation_revision_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select coalesce(
          nullif(library.libraries.metadata ->> 'inventory_mutation_revision', '')::bigint,
          0
        ) as inventory_mutation_revision
        from library.libraries
        join bootstrap_context on bootstrap_context.library_id = library.libraries.id
        limit 1;
    """


def _retire_placeholder_albums_sql() -> str:
    """Delete "Unknown Artist"/"Unknown Album" rows once no track uses them.

    Owner-approved 2026-11-04: absent tags are loose tracks, so a placeholder
    album that an older scan published is retired after its tracks move to
    Loose Tracks. Real albums and placeholders still holding tracks are kept.
    """
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        delete from library.local_albums albums
        using bootstrap_context
        where albums.library_id = bootstrap_context.library_id
          and (%(album_ids)s::bigint[] is null or albums.id = any(%(album_ids)s::bigint[]))
          and (
            lower(btrim(coalesce(albums.title, ''))) in ('', 'unknown album')
            or exists (
              select 1 from library.local_artists artists
              where artists.id = albums.artist_id and artists.artist_key = 'unknown artist'
            )
          )
          and not exists (
            select 1 from library.local_tracks tracks where tracks.album_id = albums.id
          )
        returning albums.album_key
    """


# The library row's metadata with its inventory revision one higher: every statement that moves the revision.
NEXT_INVENTORY_REVISION_METADATA_SQL = """coalesce(library.libraries.metadata, '{}'::jsonb)
                   || jsonb_build_object(
                        'inventory_mutation_revision',
                        coalesce(
                          nullif(
                            library.libraries.metadata ->> 'inventory_mutation_revision',
                            ''
                          )::bigint,
                          0
                        ) + 1
                      )"""


def _increment_inventory_mutation_revision_sql(*, separation_marked: bool = False) -> str:
    """The library's inventory revision one higher, returned; with ``separation_marked``, also whether this
    transaction queued albums for separation (0464), read by key, so a write that queued none skips the decision."""
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        updated_library as (
          update library.libraries
             -- The same transaction publishes relations before it commits, so
             -- it never marks them stale: a loose-track-only change has no
             -- album journal rows to justify a stale status.
             set metadata = """ + NEXT_INVENTORY_REVISION_METADATA_SQL + """,
                 updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
          returning coalesce(
            nullif(
              library.libraries.metadata ->> 'inventory_mutation_revision',
              ''
            )::bigint,
            0
          ) as inventory_mutation_revision
        )
        select inventory_mutation_revision""" + (""",
          exists (select 1 from library.album_separation_due due
                  where due.marked_xid = pg_current_xact_id() and not due.waiting) as separation_marked"""
                                                 if separation_marked else "") + """
        from updated_library
        limit 1;
    """


_SEMANTIC_ALBUM_CANDIDATE_COLUMNS = (
    "redundant_album_id",
    "canonical_album_id",
    "library_id",
    "redundant_album_key",
    "canonical_album_key",
)
_SEMANTIC_ALBUM_CANDIDATES_CTE = """semantic_album_candidates as (
          select *
          from unnest(
            %(redundant_album_ids)s::bigint[],
            %(canonical_album_ids)s::bigint[],
            %(library_ids)s::bigint[],
            %(redundant_album_keys)s::text[],
            %(canonical_album_keys)s::text[]
          ) as candidates(
            redundant_album_id, canonical_album_id, library_id, redundant_album_key, canonical_album_key
          )
        )"""


def _reconcile_semantic_local_albums_sql(
    *,
    target_album_ids: tuple[int, ...] | None = None,
) -> tuple[str, ...]:
    """Lock the library, select the albums of one semantic identity (artist, title, year, edition), then merge
    them. A run targeted at the albums an Edit Tags save wrote merges a separate release's same-year albums too:
    the save gave them the same tags (owner, 2026-12-05), unless the owner chose to keep that release separate.
    It keeps the oldest album that holds tracks or a user decision. An unscoped run keeps the oldest album and
    leaves separate releases as they are.

    The merge statements read the selected candidates back as array parameters
    (`_SEMANTIC_ALBUM_CANDIDATE_COLUMNS`, pluralized), so a save issues no DDL.
    """
    scoped_target_ids = tuple(
        sorted(
            {
                int(album_id)
                for album_id in (target_album_ids or ())
                if int(album_id) > 0
            }
        )
    )
    target_identity_cte_sql = (
        """
        semantic_album_target_identities as materialized (
          select distinct
            library.local_albums.library_id,
            library.local_albums.artist_id,
            lower(btrim(library.local_albums.title)) as normalized_title,
            library.local_albums.release_year,
            lower(
              btrim(
                coalesce(
                  library.local_albums.metadata ->> 'edition',
                  ''
                )
              )
            ) as normalized_edition
          from library.local_albums
          join bootstrap_context
            on bootstrap_context.library_id = library.local_albums.library_id
          where library.local_albums.id =
                any(%(target_album_ids)s::bigint[])
        ),
        """
        if scoped_target_ids
        else ""
    )
    target_identity_join_sql = (
        """
            join semantic_album_target_identities as target_identity
              on target_identity.library_id = library.local_albums.library_id
             -- Plain equality, so the artist index bounds the candidates to the target's artist: the
             -- where clause below already drops albums with no artist.
             and target_identity.artist_id = library.local_albums.artist_id
             and target_identity.normalized_title =
                 lower(btrim(library.local_albums.title))
             and target_identity.release_year is not distinct from
                 library.local_albums.release_year
             and target_identity.normalized_edition =
                 lower(
                   btrim(
                     coalesce(
                       library.local_albums.metadata ->> 'edition',
                       ''
                     )
                   )
                 )
        """
        if scoped_target_ids
        else ""
    )
    # The album a save merges into is the oldest that holds tracks. An older row kept only
    # for its separate-release key or a cover task would otherwise take the tracks of the album the save
    # wrote, so that album's id changed on every save (owner, 2026-12-09: ДДТ "Ремиксы").
    holds_identity_join_sql = (
        f"""
            cross join lateral (
              select {HOLDS_ALBUM_IDENTITY_SQL} as holds_identity
              from (select library.local_albums.id, library.local_albums.library_id,
                           library.local_albums.album_key, library.local_albums.metadata,
                           library.local_albums.mbid, library.local_albums.evidence_source,
                           library.local_albums.mbid_assertion_state) as album
            ) as album_identity
        """
        if scoped_target_ids
        else ""
    )
    sql = (
        """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id =
               app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select pg_advisory_xact_lock(
          hashtextextended(
            'album_haven:semantic-local-album-reconciliation:'
              || bootstrap_context.library_id::text,
            0
          )
        )
        from bootstrap_context;

        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id =
               app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        """
        + target_identity_cte_sql
        + """
        semantic_album_candidates as materialized (
          select
            ranked.album_id as redundant_album_id,
            ranked.canonical_album_id,
            ranked.library_id,
            ranked.album_key as redundant_album_key,
            ranked.canonical_album_key
          from (
            select
            library.local_albums.id as album_id,
            library.local_albums.library_id,
            library.local_albums.album_key,
            first_value(library.local_albums.id) over canonical_order as canonical_album_id,
            first_value(library.local_albums.album_key) over canonical_order as canonical_album_key
            from library.local_albums
            join bootstrap_context
              on bootstrap_context.library_id =
                 library.local_albums.library_id
        """
        + target_identity_join_sql
        + holds_identity_join_sql
        + """
            left join library.local_artists
              on library.local_artists.id = library.local_albums.artist_id
             and library.local_artists.library_id =
                 library.local_albums.library_id
            where nullif(btrim(library.local_albums.title), '') is not null
              and library.local_albums.artist_id is not null
              and (
        """
        + """
                not exists (
                select 1
                from library.separate_releases
                where library.separate_releases.library_id =
                      library.local_albums.library_id
                  and library.separate_releases.release_key = concat_ws(
                      '::',
                      lower(
                        btrim(
                          coalesce(
                            nullif(
                              btrim(
                                library.local_albums.metadata
                                  ->> 'album_artist'
                              ),
                              ''
                            ),
                            library.local_artists.name,
                            ''
                          )
                        )
                      ),
                      lower(btrim(library.local_albums.title)),
                      nullif(
                        lower(
                          btrim(
                            coalesce(
                              library.local_albums.metadata ->> 'edition',
                              ''
                            )
                          )
                        ),
                        ''
                      )
                      )
        """
        # A run targeted at a save's albums merges a separate release's same-year albums too, except in a
        # release the owner chose to keep separate; an unscoped run leaves every separate release as it is.
        + (f"and {_OWNER_SEPARATE_RELEASE_SQL}" if scoped_target_ids else "")
        + """
                )
              )
            window canonical_order as (
              partition by
                library.local_albums.library_id,
                library.local_albums.artist_id,
                lower(btrim(library.local_albums.title)),
                library.local_albums.release_year,
                lower(
                  btrim(
                    coalesce(
                      library.local_albums.metadata ->> 'edition',
                      ''
                    )
                  )
                )
              order by """
        + ("album_identity.holds_identity desc, " if scoped_target_ids else "")
        + """library.local_albums.id
            )
          ) as ranked
          where ranked.album_id <> ranked.canonical_album_id
        )
        select
          semantic_album_candidates.redundant_album_id,
          semantic_album_candidates.canonical_album_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.redundant_album_key,
          semantic_album_candidates.canonical_album_key
        from semantic_album_candidates;

        select library.local_albums.id
        from library.local_albums
        where library.local_albums.id in (
          select semantic_album_candidates.canonical_album_id
          from semantic_album_candidates
          union
          select semantic_album_candidates.redundant_album_id
          from semantic_album_candidates
        )
        order by library.local_albums.id
        for update;

        """
        + f"""
        select exists (
          select 1 from semantic_album_candidates candidate
          join library.local_albums album on album.id = candidate.redundant_album_id
            and album.library_id = candidate.library_id
          where {_has_ordered_cover_selection_sql("album.metadata")}
        ) as blocked_by_ordered_selection;
        """
        + """
        with semantic_album_members as (
          select distinct
            semantic_album_candidates.canonical_album_id,
            semantic_album_candidates.canonical_album_id as album_id
          from semantic_album_candidates
          union
          select
            semantic_album_candidates.canonical_album_id,
            semantic_album_candidates.redundant_album_id
          from semantic_album_candidates
        ),
        metadata_candidates as (
          select
            semantic_album_members.canonical_album_id,
            semantic_album_members.album_id,
            metadata_entry.key,
            metadata_entry.value,
            case
              when metadata_entry.value = 'null'::jsonb then false
              when jsonb_typeof(metadata_entry.value) = 'string'
                then nullif(
                  btrim(metadata_entry.value #>> '{}'),
                  ''
                ) is not null
              when jsonb_typeof(metadata_entry.value) = 'array'
                then metadata_entry.value <> '[]'::jsonb
              when jsonb_typeof(metadata_entry.value) = 'object'
                then metadata_entry.value <> '{}'::jsonb
              else true
            end as metadata_value_is_meaningful
          from semantic_album_members
          join library.local_albums
            on library.local_albums.id = semantic_album_members.album_id
          cross join lateral jsonb_each(
            coalesce(library.local_albums.metadata, '{}'::jsonb)
          ) as metadata_entry
          where metadata_entry.key <> 'cover_automatic_write'
        ),
        metadata_values as (
          select
            metadata_candidates.canonical_album_id,
            metadata_candidates.key,
            metadata_candidates.value,
            row_number() over (
              partition by
                metadata_candidates.canonical_album_id,
                metadata_candidates.key
              order by
                (
                  metadata_candidates.album_id =
                  metadata_candidates.canonical_album_id
                  and metadata_value_is_meaningful
                ) desc,
                metadata_value_is_meaningful desc,
                (
                  metadata_candidates.album_id =
                  metadata_candidates.canonical_album_id
                ) desc,
                metadata_candidates.album_id
            ) as preference
          from metadata_candidates
        ),
        merged_metadata as (
          select
            metadata_values.canonical_album_id,
            jsonb_object_agg(
              metadata_values.key,
              metadata_values.value
            ) as metadata
          from metadata_values
          where metadata_values.preference = 1
          group by metadata_values.canonical_album_id
        ),
        merged_album_projection as (
          select
            semantic_album_members.canonical_album_id,
            (
              array_agg(
                nullif(btrim(library.local_albums.cover_path), '')
                order by
                  (
                    semantic_album_members.album_id =
                    semantic_album_members.canonical_album_id
                    and nullif(
                      btrim(library.local_albums.cover_path),
                      ''
                    ) is not null
                  ) desc,
                  (
                    nullif(
                      btrim(library.local_albums.cover_path),
                      ''
                    ) is not null
                  ) desc,
                  semantic_album_members.album_id
              )
            )[1] as cover_path,
            min(library.local_albums.first_seen_at) as first_seen_at,
            max(library.local_albums.last_seen_at) as last_seen_at,
            (
              array_agg(
                semantic_album_members.album_id
                order by
                  (library.local_albums.mbid is not null) desc,
                  (
                    library.local_albums.mbid_assertion_state <>
                    'unreviewed'
                  ) desc,
                  library.local_albums.evidence_confidence desc nulls last,
                  (
                    semantic_album_members.album_id =
                    semantic_album_members.canonical_album_id
                  ) desc,
                  (library.local_albums.evidence_source is not null) desc,
                  semantic_album_members.album_id
              )
            )[1] as best_evidence_album_id
          from semantic_album_members
          join library.local_albums
            on library.local_albums.id = semantic_album_members.album_id
          group by semantic_album_members.canonical_album_id
        )
        update library.local_albums
        set
          cover_path = """
        + f"""case when {_has_ordered_cover_selection_sql("library.local_albums.metadata")}
              then library.local_albums.cover_path
              else merged_album_projection.cover_path end"""
        + """,
          first_seen_at = merged_album_projection.first_seen_at,
          last_seen_at = merged_album_projection.last_seen_at,
          mbid = best_evidence_album.mbid,
          mbid_assertion_state =
            best_evidence_album.mbid_assertion_state,
          evidence_source = best_evidence_album.evidence_source,
          evidence_confidence = best_evidence_album.evidence_confidence,
          mbid_assertion_migration_run_id =
            best_evidence_album.mbid_assertion_migration_run_id,
          mbid_assertion_scan_run_ref =
            best_evidence_album.mbid_assertion_scan_run_ref,
          metadata = """
        + f"""case when {_has_ordered_cover_selection_sql("library.local_albums.metadata")}
              then (coalesce(merged_metadata.metadata, '{{}}'::jsonb)
                    - array[{", ".join(repr(field) for field in (*_ORDERED_COVER_METADATA_FIELDS, *_ALBUM_COVER_METADATA_FIELDS))}]::text[])
                   || (select coalesce(jsonb_object_agg(key, value), '{{}}'::jsonb)
                       from jsonb_each(library.local_albums.metadata)
                       where key = any(array[{", ".join(repr(field) for field in (*_ORDERED_COVER_METADATA_FIELDS, *_ALBUM_COVER_METADATA_FIELDS))}]::text[]))
              else coalesce(merged_metadata.metadata, library.local_albums.metadata) end"""
        + """
        from merged_album_projection
        left join merged_metadata
          on merged_metadata.canonical_album_id =
             merged_album_projection.canonical_album_id
        join library.local_albums as best_evidence_album
          on best_evidence_album.id =
             merged_album_projection.best_evidence_album_id
        where library.local_albums.id =
              merged_album_projection.canonical_album_id;

        insert into app.album_ratings (
          account_id,
          library_id,
          album_key,
          rating,
          provenance,
          created_at,
          updated_at,
          metadata
        )
        select distinct on (
          app.album_ratings.account_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.canonical_album_key
        )
          app.album_ratings.account_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.canonical_album_key,
          app.album_ratings.rating,
          app.album_ratings.provenance,
          app.album_ratings.created_at,
          app.album_ratings.updated_at,
          app.album_ratings.metadata
        from semantic_album_candidates
        join app.album_ratings
          on app.album_ratings.library_id =
             semantic_album_candidates.library_id
         and app.album_ratings.album_key =
             semantic_album_candidates.redundant_album_key
        order by
          app.album_ratings.account_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.canonical_album_key,
          (app.album_ratings.rating is not null) desc,
          app.album_ratings.updated_at desc,
          semantic_album_candidates.redundant_album_id
        on conflict (account_id, library_id, album_key) do update
        set
          rating = coalesce(app.album_ratings.rating, excluded.rating),
          provenance = case
            when app.album_ratings.rating is null
             and excluded.rating is not null
              then excluded.provenance
            else app.album_ratings.provenance
          end,
          created_at = least(app.album_ratings.created_at, excluded.created_at),
          updated_at = greatest(app.album_ratings.updated_at, excluded.updated_at),
          metadata = excluded.metadata || app.album_ratings.metadata;

        delete from app.album_ratings
        using semantic_album_candidates
        where app.album_ratings.library_id =
              semantic_album_candidates.library_id
          and app.album_ratings.album_key =
              semantic_album_candidates.redundant_album_key;

        insert into app.album_disc_ratings (
          account_id,
          library_id,
          album_key,
          disc_key,
          rating,
          provenance,
          created_at,
          updated_at,
          metadata
        )
        select distinct on (
          app.album_disc_ratings.account_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.canonical_album_key,
          app.album_disc_ratings.disc_key
        )
          app.album_disc_ratings.account_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.canonical_album_key,
          app.album_disc_ratings.disc_key,
          app.album_disc_ratings.rating,
          app.album_disc_ratings.provenance,
          app.album_disc_ratings.created_at,
          app.album_disc_ratings.updated_at,
          app.album_disc_ratings.metadata
        from semantic_album_candidates
        join app.album_disc_ratings
          on app.album_disc_ratings.library_id =
             semantic_album_candidates.library_id
         and app.album_disc_ratings.album_key =
             semantic_album_candidates.redundant_album_key
        order by
          app.album_disc_ratings.account_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.canonical_album_key,
          app.album_disc_ratings.disc_key,
          (app.album_disc_ratings.rating is not null) desc,
          app.album_disc_ratings.updated_at desc,
          semantic_album_candidates.redundant_album_id
        on conflict (account_id, library_id, album_key, disc_key) do nothing;

        insert into library.local_album_featured_artists (
          library_id,
          album_id,
          artist_id,
          featured_kind,
          first_seen_at,
          last_seen_at,
          metadata
        )
        select distinct on (
          library.local_album_featured_artists.library_id,
          semantic_album_candidates.canonical_album_id,
          library.local_album_featured_artists.artist_id,
          library.local_album_featured_artists.featured_kind
        )
          library.local_album_featured_artists.library_id,
          semantic_album_candidates.canonical_album_id,
          library.local_album_featured_artists.artist_id,
          library.local_album_featured_artists.featured_kind,
          library.local_album_featured_artists.first_seen_at,
          library.local_album_featured_artists.last_seen_at,
          library.local_album_featured_artists.metadata
        from semantic_album_candidates
        join library.local_album_featured_artists
          on library.local_album_featured_artists.album_id =
             semantic_album_candidates.redundant_album_id
         -- A saved choice files its own album only.
         and not library.local_album_featured_artists.metadata ? 'filed_by_choice'
        order by
          library.local_album_featured_artists.library_id,
          semantic_album_candidates.canonical_album_id,
          library.local_album_featured_artists.artist_id,
          library.local_album_featured_artists.featured_kind,
          library.local_album_featured_artists.last_seen_at desc,
          semantic_album_candidates.redundant_album_id
        on conflict (library_id, album_id, artist_id, featured_kind) do update
        set
          first_seen_at = least(
            library.local_album_featured_artists.first_seen_at,
            excluded.first_seen_at
          ),
          last_seen_at = greatest(
            library.local_album_featured_artists.last_seen_at,
            excluded.last_seen_at
          ),
          metadata = excluded.metadata
            || library.local_album_featured_artists.metadata;

        delete from library.local_album_featured_artists
        using semantic_album_candidates
        where library.local_album_featured_artists.album_id =
              semantic_album_candidates.redundant_album_id;

        update library.local_mbid_assertions
        set
          album_id = semantic_album_candidates.canonical_album_id,
          target_key = case
            when library.local_mbid_assertions.target_kind = 'album'
              then semantic_album_candidates.canonical_album_key
            else library.local_mbid_assertions.target_key
          end
        from semantic_album_candidates
        where library.local_mbid_assertions.album_id =
              semantic_album_candidates.redundant_album_id;

        insert into library.ignored_versions (
          library_id,
          version_key,
          created_at,
          metadata
        )
        select distinct on (
          library.ignored_versions.library_id,
          semantic_album_candidates.canonical_album_key
        )
          library.ignored_versions.library_id,
          semantic_album_candidates.canonical_album_key,
          library.ignored_versions.created_at,
          library.ignored_versions.metadata
        from semantic_album_candidates
        join library.ignored_versions
          on library.ignored_versions.library_id =
             semantic_album_candidates.library_id
         and library.ignored_versions.version_key =
             semantic_album_candidates.redundant_album_key
        order by
          library.ignored_versions.library_id,
          semantic_album_candidates.canonical_album_key,
          library.ignored_versions.created_at
        on conflict (library_id, version_key) do update
        set
          created_at = least(
            library.ignored_versions.created_at,
            excluded.created_at
          ),
          metadata = excluded.metadata || library.ignored_versions.metadata;

        delete from library.ignored_versions
        using semantic_album_candidates
        where library.ignored_versions.library_id =
              semantic_album_candidates.library_id
          and library.ignored_versions.version_key =
              semantic_album_candidates.redundant_album_key;

        insert into library.manual_versions (
          library_id,
          child_key,
          parent_key,
          created_at,
          updated_at,
          metadata
        )
        select distinct on (
          mapped_version.library_id,
          mapped_version.child_key
        )
          mapped_version.library_id,
          mapped_version.child_key,
          mapped_version.parent_key,
          mapped_version.created_at,
          mapped_version.updated_at,
          mapped_version.metadata
        from (
          select
            library.manual_versions.library_id,
            coalesce(
              child_candidate.canonical_album_key,
              library.manual_versions.child_key
            ) as child_key,
            coalesce(
              parent_candidate.canonical_album_key,
              library.manual_versions.parent_key
            ) as parent_key,
            library.manual_versions.child_key as original_child_key,
            library.manual_versions.created_at,
            library.manual_versions.updated_at,
            library.manual_versions.metadata
          from library.manual_versions
          left join semantic_album_candidates as child_candidate
            on child_candidate.library_id =
               library.manual_versions.library_id
           and child_candidate.redundant_album_key =
               library.manual_versions.child_key
          left join semantic_album_candidates as parent_candidate
            on parent_candidate.library_id =
               library.manual_versions.library_id
           and parent_candidate.redundant_album_key =
               library.manual_versions.parent_key
          where child_candidate.redundant_album_id is not null
             or parent_candidate.redundant_album_id is not null
        ) as mapped_version
        where mapped_version.child_key <> mapped_version.parent_key
        order by
          mapped_version.library_id,
          mapped_version.child_key,
          (
            mapped_version.original_child_key =
            mapped_version.child_key
          ) desc,
          mapped_version.updated_at desc
        on conflict (library_id, child_key) do update
        set
          parent_key = excluded.parent_key,
          created_at = least(
            library.manual_versions.created_at,
            excluded.created_at
          ),
          updated_at = greatest(
            library.manual_versions.updated_at,
            excluded.updated_at
          ),
          metadata = excluded.metadata || library.manual_versions.metadata;

        delete from library.manual_versions
        using semantic_album_candidates
        where library.manual_versions.library_id =
              semantic_album_candidates.library_id
          and (
            library.manual_versions.child_key =
              semantic_album_candidates.redundant_album_key
            or library.manual_versions.parent_key =
              semantic_album_candidates.redundant_album_key
          );

        update ops.cover_lookup_tasks
        set album_key = semantic_album_candidates.canonical_album_key,
            metadata = jsonb_set(
              coalesce(ops.cover_lookup_tasks.metadata, '{}'::jsonb),
              '{source_payload}',
              coalesce(
                ops.cover_lookup_tasks.metadata -> 'source_payload',
                '{}'::jsonb
              ) || jsonb_build_object(
                'album_payload',
                coalesce(
                  ops.cover_lookup_tasks.metadata
                    #> '{source_payload,album_payload}',
                  '{}'::jsonb
                ) || jsonb_build_object(
                  'id', semantic_album_candidates.canonical_album_id,
                  'album_id', semantic_album_candidates.canonical_album_id,
                  'key', semantic_album_candidates.canonical_album_key
                )
              ),
              true
            )
        from semantic_album_candidates
        where ops.cover_lookup_tasks.library_id =
              semantic_album_candidates.library_id
          and ops.cover_lookup_tasks.album_key =
              semantic_album_candidates.redundant_album_key;

        update library.local_tracks
        set album_id = semantic_album_candidates.canonical_album_id
        from semantic_album_candidates
        where library.local_tracks.album_id =
              semantic_album_candidates.redundant_album_id;

        delete from library.local_albums
        using semantic_album_candidates
        where library.local_albums.id =
              semantic_album_candidates.redundant_album_id;
    """
    )
    lock_library, select_candidates, *merge_statements = (
        statement.strip()
        for statement in sql.split(";")
        if statement.strip()
    )
    # The first merge statement locks every candidate album in stable ID order before dependents move.
    return (
        lock_library,
        select_candidates,
        *(_with_cte(_SEMANTIC_ALBUM_CANDIDATES_CTE, statement) for statement in merge_statements),
    )


def _execute_semantic_local_album_reconciliation(
    connection: Any,
    *,
    target_album_ids: tuple[int, ...] | None = None,
) -> dict[int, dict[str, object]]:
    """Returns each merged-away album by id: its key and the canonical album's id and key."""
    scoped_target_ids = tuple(
        sorted(
            {
                int(album_id)
                for album_id in (target_album_ids or ())
                if int(album_id) > 0
            }
        )
    )
    statements = (
        _reconcile_semantic_local_albums_sql(target_album_ids=scoped_target_ids)
        if scoped_target_ids
        else _reconcile_semantic_local_albums_sql()
    )
    candidate_parameters: dict[str, list[object]] = {}
    merged: dict[int, dict[str, object]] = {}
    for statement in statements:
        if "%(redundant_album_ids)s" in statement:
            result = connection.execute(statement, candidate_parameters)
            if "as blocked_by_ordered_selection" in statement and (
                _row_mapping(_first_row(result)).get("blocked_by_ordered_selection") is not False
            ):
                raise OrderedCoverSelectionConflict(
                    "This merge would delete an album that owns a saved ordered cover selection. "
                    "An explicit cover ownership policy is required before merging it."
                )
            continue
        if "%(target_album_ids)s" in statement:
            result = connection.execute(statement, {"target_album_ids": list(scoped_target_ids)})
        else:
            result = connection.execute(statement)
        if "semantic_album_candidates as materialized" in statement:
            candidates = [_row_mapping(row) for row in result.fetchall()]
            if not candidates:
                return merged  # No duplicate identity (every ordinary save): nothing to merge.
            candidate_parameters = {
                f"{column}s": [row[column] for row in candidates]
                for column in _SEMANTIC_ALBUM_CANDIDATE_COLUMNS
            }
            merged = {int(row["redundant_album_id"]): row for row in candidates}
    return merged


def _rebind_cover_lookup_tasks_after_structural_edit_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        -- Owner (BUGFIX-05, 2026-11-18): a card carried into a merged album takes the merged album's whole
        -- track set, so a later split of that album covers it with two releases and opens the chooser.
        destination_track_paths as (
          select coalesce(jsonb_agg(library.local_track_files.private_path
                   order by library.local_track_files.private_path), '[]'::jsonb) as paths
          from bootstrap_context
          join library.local_tracks
            on library.local_tracks.library_id = bootstrap_context.library_id
           and library.local_tracks.album_id = %(destination_album_id)s::bigint
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and library.local_track_files.scan_cache_stale is false
        )
        update ops.cover_lookup_tasks as tasks
        set album_key = %(destination_album_key)s,
            metadata = jsonb_set(
              coalesce(tasks.metadata, '{}'::jsonb),
              '{source_payload}',
              coalesce(tasks.metadata -> 'source_payload', '{}'::jsonb)
                || jsonb_build_object(
                     'artist', %(destination_artist_name)s::text,
                     'album', %(destination_album_title)s::text,
                     'year', %(destination_release_year)s::integer,
                     'track_paths', destination_track_paths.paths,
                     'album_payload',
                     coalesce(
                       tasks.metadata #> '{source_payload,album_payload}',
                       '{}'::jsonb
                     ) || jsonb_build_object(
                       'id', %(destination_album_id)s::bigint,
                       'album_id', %(destination_album_id)s::bigint,
                       'key', %(destination_album_key)s::text,
                       'name', %(destination_album_title)s::text,
                       'album', %(destination_album_title)s::text,
                       'album_artist', %(destination_artist_name)s::text,
                       'artist', %(destination_artist_name)s::text,
                       'year', %(destination_release_year)s::integer,
                       'track_paths', destination_track_paths.paths,
                       'track_count', jsonb_array_length(destination_track_paths.paths)
                     )
                   ),
              true
            ) || jsonb_build_object('track_paths', destination_track_paths.paths)
        from bootstrap_context, destination_track_paths
        where tasks.library_id = bootstrap_context.library_id
          and (
                coalesce(
                  tasks.metadata #>> '{source_payload,album_payload,id}',
                  tasks.metadata #>> '{source_payload,album_payload,album_id}',
                  ''
                ) = %(source_album_id)s::text
                or (
                     coalesce(
                       tasks.metadata #>> '{source_payload,album_payload,id}',
                       tasks.metadata #>> '{source_payload,album_payload,album_id}',
                       ''
                     ) = ''
                     and tasks.album_key = %(source_album_key)s
                   )
              );
    """


def _persist_blank_album_tag_edit_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_rows as materialized (
          select *
          from jsonb_to_recordset(%(input_rows)s::jsonb) as input_row (
            private_path text,
            file_entry jsonb
          )
        ),
        selected_track_files as materialized (
          select
            local_tracks.id as track_id,
            local_tracks.album_id as source_album_id,
            local_track_files.id as track_file_id,
            input_rows.file_entry
          from bootstrap_context
          join input_rows on true
          -- One indexed lookup per edited path: as plain joins the planner read every track of the library.
          cross join lateral (
            select files.id, files.track_id from library.local_track_files files
            where files.private_path = input_rows.private_path and files.scan_cache_stale is false
            limit 1) local_track_files
          cross join lateral (
            select tracks.id, tracks.album_id from library.local_tracks tracks
            where tracks.id = local_track_files.track_id and tracks.library_id = bootstrap_context.library_id
            limit 1) local_tracks
        ),
        selection_scope as materialized (
          select
            (select count(*) from unnest(%(changed_paths)s::text[])) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.track_id) as resolved_track_count,
            count(distinct selected_track_files.source_album_id) as source_album_count,
            min(selected_track_files.source_album_id) as source_album_id
          from selected_track_files
        ),
        -- The album's tracks come by album id alone: materialized, so the library check below is applied to
        -- these rows and never chooses the index that reads every track of the library.
        source_album_tracks as materialized (
          select library.local_tracks.id, library.local_tracks.library_id
          from library.local_tracks
          where library.local_tracks.album_id = (select source_album_id from selection_scope)
        ),
        source_album_track_files as materialized (
          select library.local_track_files.id
          from bootstrap_context
          join source_album_tracks
            on source_album_tracks.library_id = bootstrap_context.library_id
          join library.local_track_files
            on library.local_track_files.track_id = source_album_tracks.id
           and library.local_track_files.scan_cache_stale is false
        ),
        updated_tracks as (
          update library.local_tracks
          set album_id = case
                when %(retain_album_membership)s::boolean
                then selected_track_files.source_album_id
                else null
              end,
              metadata = coalesce(library.local_tracks.metadata, '{}'::jsonb)
                || jsonb_build_object('album', selected_track_files.file_entry -> 'album')
                || (select coalesce(jsonb_object_agg(key, value), '{}'::jsonb)
                    from jsonb_each(selected_track_files.file_entry)
                    where key = any(array['artist', 'artists', 'album_artist'])),
              last_seen_at = now()
          from selected_track_files
          -- Its rows are named by id first: joined to the selection alone, the planner read every track.
          where library.local_tracks.id = any((select array_agg(track_id) from selected_track_files)::bigint[])
            and library.local_tracks.id = selected_track_files.track_id
            and (select source_album_count from selection_scope) <= 1
            and (select resolved_path_count from selection_scope) =
                (select input_path_count from selection_scope)
          returning library.local_tracks.id
        ),
        updated_track_files as (
          update library.local_track_files
          set metadata = jsonb_set(
                coalesce(library.local_track_files.metadata, '{}'::jsonb),
                '{scan_cache}',
                coalesce(library.local_track_files.metadata -> 'scan_cache', '{}'::jsonb)
                  || jsonb_build_object(
                       'source', %(source)s::text,
                       'stale', false,
                       'file_entry',
                       coalesce(
                         library.local_track_files.metadata #> '{scan_cache,file_entry}',
                         '{}'::jsonb
                       ) || selected_track_files.file_entry
                     ),
                true
              ),
              last_seen_at = now()
          from selected_track_files
          where library.local_track_files.id = any(
              (select array_agg(track_file_id) from selected_track_files)::bigint[])
            and library.local_track_files.id = selected_track_files.track_file_id
            and (select count(*) from updated_tracks) =
                (select resolved_track_count from selection_scope)
          returning library.local_track_files.id
        ),
        updated_library as (
          update library.libraries
            -- Track/file triggers journal the bounded mutation. Preserve the proven
            -- relation baseline until the same transaction publishes its replacement.
            set metadata = coalesce(library.libraries.metadata, '{}'::jsonb)
                || jsonb_build_object(
                    'inventory_mutation_revision',
                    coalesce(
                        nullif(library.libraries.metadata ->> 'inventory_mutation_revision', '')::bigint,
                        0
                    ) + 1
                ),
              updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
            and (select count(*) from updated_tracks) =
                (select resolved_track_count from selection_scope)
            and (select count(*) from updated_track_files) =
                (select input_path_count from selection_scope)
          returning coalesce(
            nullif(library.libraries.metadata ->> 'inventory_mutation_revision', '')::bigint,
            0
          ) as inventory_mutation_revision
        )
        select
          (select input_path_count from selection_scope) as input_path_count,
          (select resolved_path_count from selection_scope) as resolved_path_count,
          (select resolved_track_count from selection_scope) as resolved_track_count,
          (select source_album_count from selection_scope) as source_album_count,
          (select count(*) from source_album_track_files) as source_album_track_file_count,
          (select source_album_id from selection_scope) as source_album_id,
          (select source_album_id from selection_scope) as destination_album_id,
          (select count(*) from updated_tracks) as track_rows_updated,
          (select count(*) from updated_track_files) as track_file_rows_updated,
          coalesce((select inventory_mutation_revision from updated_library), 0)
            as inventory_mutation_revision;
    """


def _finalize_detached_album_restore_sql() -> str:
    return """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_track_paths as materialized (
          select distinct input_path as private_path
          from unnest(%(changed_paths)s::text[]) as input_path
        ),
        input_rows as materialized (
          select incoming.private_path, incoming.file_entry
          from jsonb_to_recordset(%(input_rows)s::jsonb)
            as incoming(private_path text, file_entry jsonb)
        ),
        destination_album as materialized (
          select library.local_albums.id
          from bootstrap_context
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.album_key = %(destination_album_key)s
          order by library.local_albums.id
          limit 1
          for update of local_albums
        ),
        selected_track_files as materialized (
          select
            library.local_tracks.id as track_id,
            library.local_track_files.id as track_file_id,
            library.local_track_files.private_path,
            input_rows.file_entry
          from bootstrap_context
          join library.local_track_files on true
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
          join input_track_paths
            on input_track_paths.private_path = library.local_track_files.private_path
          join input_rows
            on input_rows.private_path = library.local_track_files.private_path
          where library.local_track_files.scan_cache_stale is false
          order by library.local_tracks.id, library.local_track_files.id
          for update of local_tracks, local_track_files
        ),
        selection_scope as materialized (
          select
            (select count(*) from input_track_paths) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.track_id) as resolved_track_count,
            count(distinct selected_track_files.track_file_id)
              as resolved_track_file_count
          from selected_track_files
        ),
        updated_tracks as (
          update library.local_tracks
          set album_id = (select destination_album.id from destination_album),
              title = case when selected_track_files.file_entry ? 'title'
                then selected_track_files.file_entry ->> 'title' else library.local_tracks.title end,
              track_number = case when selected_track_files.file_entry ? 'track_number'
                then nullif(selected_track_files.file_entry ->> 'track_number', '')::integer
                else library.local_tracks.track_number end,
              disc_number = case when selected_track_files.file_entry ? 'disc_number'
                then nullif(selected_track_files.file_entry ->> 'disc_number', '')::integer
                else library.local_tracks.disc_number end,
              metadata = coalesce(library.local_tracks.metadata, '{}'::jsonb)
                || case when selected_track_files.file_entry ? 'album'
                     then jsonb_build_object('album', selected_track_files.file_entry -> 'album')
                     else '{}'::jsonb end
                || (select coalesce(jsonb_object_agg(key, value), '{}'::jsonb)
                    from jsonb_each(selected_track_files.file_entry)
                 where key = any(array['artist', 'artists', 'album_artist', 'title', 'genre', 'year',
                      'edition', 'track_number', 'disc_number', 'total_discs', 'disc_subtitle',
                      'album_type', 'album_rating'])),
              last_seen_at = now()
          from selected_track_files
          cross join selection_scope
          where library.local_tracks.id = selected_track_files.track_id
            and selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.input_path_count =
                selection_scope.resolved_track_file_count
            and (select count(*) from destination_album) = 1
          returning library.local_tracks.id, library.local_tracks.library_id, library.local_tracks.disc_number
        ),
        """ + _cue_tracks_follow_image_disc_cte("updated_tracks") + """,
        updated_track_files as (
          update library.local_track_files
          set metadata = jsonb_set(
                coalesce(library.local_track_files.metadata, '{}'::jsonb),
                '{scan_cache}',
                coalesce(
                  library.local_track_files.metadata -> 'scan_cache',
                  '{}'::jsonb
                ) || jsonb_build_object(
                  'source', %(source)s::text,
                  'stale', false,
                  'file_entry',
                  coalesce(
                    library.local_track_files.metadata
                      #> '{scan_cache,file_entry}',
                    '{}'::jsonb
                  ) || selected_track_files.file_entry
                ),
                true
              ),
              last_seen_at = now()
          from selected_track_files
          cross join selection_scope
          where library.local_track_files.id = selected_track_files.track_file_id
           and library.local_track_files.scan_cache_stale is false
            and selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.input_path_count =
                selection_scope.resolved_track_file_count
            and (select count(*) from destination_album) = 1
          returning library.local_track_files.id
        ),
        updated_library as (
          update library.libraries
          -- Row triggers journal every changed album. Marking the relation
          -- index stale here would journal an unknown library-wide change.
          set metadata = coalesce(library.libraries.metadata, '{}'::jsonb)
                  || jsonb_build_object(
                       'inventory_mutation_revision',
                       coalesce(
                         nullif(
                           library.libraries.metadata ->> 'inventory_mutation_revision',
                           ''
                         )::bigint,
                         0
                       ) + 1
                     ),
              updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
            and (select count(*) from updated_tracks) =
                (select resolved_track_count from selection_scope)
            and (select count(*) from updated_track_files) =
                (select input_path_count from selection_scope)
          returning coalesce(
            nullif(
              library.libraries.metadata ->> 'inventory_mutation_revision',
              ''
            )::bigint,
            0
          ) as inventory_mutation_revision
        )
        select
          (select input_path_count from selection_scope) as input_path_count,
          (select resolved_path_count from selection_scope) as resolved_path_count,
          (select resolved_track_count from selection_scope) as resolved_track_count,
          0::bigint as source_album_count,
          0::bigint as source_album_track_file_count,
          (select count(*) from destination_album) as destination_album_count,
          (select count(*) from destination_album) as album_rows_updated,
          (select count(*) from updated_tracks) as track_rows_updated,
          (select count(*) from updated_track_files) as track_file_rows_updated,
          coalesce(
            (select inventory_mutation_revision from updated_library),
            0
          ) as inventory_mutation_revision,
          (select id from destination_album) as destination_album_id
        ;
    """


def _persist_targeted_inventory_tag_edit_sql() -> str:
    return """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_track_paths as materialized (
          select distinct input_path as private_path
          from unnest(%(changed_paths)s::text[]) as input_path
        ),
        input_rows as materialized (
          select incoming.private_path, incoming.file_entry, incoming.track_artist_key, incoming.track_artist_name
          from jsonb_to_recordset(%(input_rows)s::jsonb)
            as incoming(private_path text, file_entry jsonb, track_artist_key text, track_artist_name text)
        ),
        selected_track_files as materialized (
          select
            library.local_tracks.id as track_id,
            library.local_track_files.id as track_file_id,
            library.local_tracks.album_id,
            library.local_track_files.private_path,
            input_rows.file_entry, input_rows.track_artist_key, input_rows.track_artist_name
          from bootstrap_context
          join library.local_track_files on true
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
          join input_track_paths
            on input_track_paths.private_path = library.local_track_files.private_path
          join input_rows
            on input_rows.private_path = library.local_track_files.private_path
          where library.local_track_files.scan_cache_stale is false
          order by library.local_tracks.id, library.local_track_files.id
          for update of local_tracks, local_track_files
        ),
        selection_scope as materialized (
          select
            (select count(*) from input_track_paths) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.track_id) as resolved_track_count,
            count(distinct selected_track_files.track_file_id)
              as resolved_track_file_count,
            count(*) as source_album_track_file_count
          from selected_track_files
        ),
        inserted_tag_artists as (
          insert into library.local_artists(library_id,artist_key,name,sort_name,metadata)
          select bootstrap_context.library_id, selected_track_files.track_artist_key,
            min(selected_track_files.track_artist_name), lower(min(selected_track_files.track_artist_name)),
            jsonb_build_object('source', %(source)s::text)
          from selected_track_files cross join bootstrap_context cross join selection_scope
          where %(updates_track_artist)s::boolean
            and (selected_track_files.file_entry ? 'artist' or selected_track_files.file_entry ? 'album_artist')
            and selection_scope.input_path_count = selection_scope.resolved_path_count
          group by bootstrap_context.library_id, selected_track_files.track_artist_key
          on conflict(library_id,artist_key) do update set last_seen_at=now()
          returning id,artist_key
        ),
        updated_tracks as (
          update library.local_tracks
          set artist_id = case when %(updates_track_artist)s::boolean
                and (selected_track_files.file_entry ? 'artist' or selected_track_files.file_entry ? 'album_artist')
              then (select id from inserted_tag_artists
                    where artist_key=selected_track_files.track_artist_key)
              else library.local_tracks.artist_id end,
              title = case
                when selected_track_files.file_entry ? 'title'
                then selected_track_files.file_entry ->> 'title'
                else library.local_tracks.title
              end,
              track_number = case
                when selected_track_files.file_entry ? 'track_number'
                then nullif(selected_track_files.file_entry ->> 'track_number', '')::integer
                else library.local_tracks.track_number
              end,
              disc_number = case
                when selected_track_files.file_entry ? 'disc_number'
                then nullif(selected_track_files.file_entry ->> 'disc_number', '')::integer
                else library.local_tracks.disc_number
              end,
              metadata = coalesce(library.local_tracks.metadata, '{}'::jsonb)
                || case when selected_track_files.file_entry ? 'album'
                     then jsonb_build_object('album', selected_track_files.file_entry -> 'album')
                     else '{}'::jsonb end
                || (select coalesce(jsonb_object_agg(key, value), '{}'::jsonb)
                    from jsonb_each(selected_track_files.file_entry)
                 where key = any(array['artist', 'artists', 'album_artist', 'title', 'genre', 'year',
                      'edition', 'track_number', 'disc_number', 'total_discs', 'disc_subtitle',
                      'album_type', 'album_rating'])),
              last_seen_at = now()
          from selected_track_files
          cross join selection_scope
          where library.local_tracks.id = selected_track_files.track_id
            and selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.input_path_count =
                selection_scope.resolved_track_file_count
          returning library.local_tracks.id, library.local_tracks.library_id, library.local_tracks.disc_number
        ),
        """ + _cue_tracks_follow_image_disc_cte("updated_tracks") + """,
        updated_track_files as (
          update library.local_track_files
          set metadata = jsonb_set(
                coalesce(library.local_track_files.metadata, '{}'::jsonb),
                '{scan_cache}',
                coalesce(
                  library.local_track_files.metadata -> 'scan_cache',
                  '{}'::jsonb
                ) || jsonb_build_object(
                  'source', %(source)s::text,
                  'stale', false,
                  'file_entry',
                  coalesce(
                    library.local_track_files.metadata #> '{scan_cache,file_entry}',
                    '{}'::jsonb
                  ) || selected_track_files.file_entry
                ),
                true
              ),
              last_seen_at = now()
          from selected_track_files
          cross join selection_scope
          where library.local_track_files.id = selected_track_files.track_file_id
            and library.local_track_files.scan_cache_stale is false
            and selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.input_path_count =
                selection_scope.resolved_track_file_count
          returning library.local_track_files.id
        ),
        updated_library as (
          update library.libraries
          set metadata = coalesce(library.libraries.metadata, '{}'::jsonb)
                || jsonb_build_object(
                     'inventory_mutation_revision',
                     coalesce(
                       nullif(
                         library.libraries.metadata ->> 'inventory_mutation_revision',
                         ''
                       )::bigint,
                       0
                     ) + 1
                   ),
              updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
            and (select count(*) from updated_tracks) =
                (select resolved_track_count from selection_scope)
            and (select count(*) from updated_track_files) =
                (select input_path_count from selection_scope)
          returning coalesce(
            nullif(
              library.libraries.metadata ->> 'inventory_mutation_revision',
              ''
            )::bigint,
            0
          ) as inventory_mutation_revision
        )
        select
          (select input_path_count from selection_scope) as input_path_count,
          (select resolved_path_count from selection_scope) as resolved_path_count,
          (select resolved_track_count from selection_scope) as resolved_track_count,
          (select source_album_track_file_count from selection_scope)
            as source_album_track_file_count,
          (select count(*) from updated_tracks) as track_rows_updated,
          (select count(*) from updated_track_files) as track_file_rows_updated,
          coalesce(
            (select inventory_mutation_revision from updated_library),
            0
          ) as inventory_mutation_revision;
    """


def _same_release_sql(album: str, destination_artist_id: str, source_year: str) -> str:
    """The save's destination besides an exact album key: the album already holding the saved artist,
    title, year and edition, whichever of them the save changed. stray_fold_decision resolves with it too.

    The destination title is never blank (a structural save refuses one), so naming a non-blank title changes no
    match: it states the partial condition of local_albums_semantic_identity_key, which then serves the lookup
    by key. Without it, an unanalysed planner walked a library_id-prefixed index over every album."""
    return f"""(
                      {album}.artist_id = {destination_artist_id}
                      and nullif(btrim({album}.title), '') is not null
                      and lower(btrim({album}.title)) =
                        lower(btrim(%(destination_album_title)s))
                      and {album}.release_year is not distinct from
                        case
                          when %(updates_release_year)s::boolean
                          then %(destination_release_year)s
                          else {source_year}
                        end
                      and lower(btrim(coalesce({album}.metadata ->> 'edition', '')))
                        = lower(btrim(%(destination_edition)s))
                    )"""


def _persist_structural_album_tag_edit_sql(
    *,
    updates_release_year: bool = False,
    writes_disc: bool = True,
) -> str:
    # Only a new disc of an image is passed on; a save that writes no disc leaves the whole step out.
    follow_image_disc = f"{_cue_tracks_follow_image_disc_cte('updated_tracks')}," if writes_disc else ""
    renamed_album_metadata_sql = """
              , metadata = case
                  when validated_source_album.has_display_year_override
                  then jsonb_set(
                         coalesce(library.local_albums.metadata, '{}'::jsonb),
                         '{release_date}',
                         to_jsonb(coalesce(
                           nullif(btrim(library.local_albums.metadata ->> 'release_date'), ''),
                           validated_source_album.release_year::text
                         )),
                         true
                       )
                  else library.local_albums.metadata
                end || %(destination_artist_metadata)s::jsonb
    """
    inserted_album_metadata_sql = """
            case
              when validated_source_album.has_display_year_override
              then jsonb_set(
                     coalesce(validated_source_album.metadata, '{}'::jsonb),
                     '{release_date}',
                     to_jsonb(coalesce(
                       nullif(btrim(validated_source_album.metadata ->> 'release_date'), ''),
                       validated_source_album.release_year::text
                     )),
                     true
                   )
              else validated_source_album.metadata
            end
    """
    if updates_release_year:
        renamed_album_metadata_sql = """
              , metadata = coalesce(library.local_albums.metadata, '{}'::jsonb)
                  || %(destination_artist_metadata)s::jsonb
                || jsonb_build_object(
                     'release_date',
                     %(destination_release_date)s::text
                   )
        """
        inserted_album_metadata_sql = """
            coalesce(validated_source_album.metadata, '{}'::jsonb)
              || jsonb_build_object(
                   'release_date',
                   %(destination_release_date)s::text
                 )
        """
    return (
        """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_track_paths as materialized (
          select distinct input_path as private_path
          from unnest(%(changed_paths)s::text[]) as input_path
        ),
        input_rows as materialized (
          select incoming.private_path,
                 incoming.track_artist_key,
                 incoming.track_artist_name,
                 incoming.file_entry
          from jsonb_to_recordset(%(input_rows)s::jsonb)
            as incoming(
              private_path text,
              track_artist_key text,
              track_artist_name text,
              file_entry jsonb
            )
        ),
        selected_track_files as materialized (
          select
            library.local_track_files.id as track_file_id,
            library.local_tracks.id as track_id,
            library.local_tracks.album_id as source_album_id,
            input_rows.track_artist_key,
            input_rows.file_entry
          from bootstrap_context
          join library.local_track_files on true
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
          join input_track_paths
            on input_track_paths.private_path = library.local_track_files.private_path
          join input_rows
            on input_rows.private_path = library.local_track_files.private_path
          where coalesce(
            (
              library.local_track_files.metadata
                #>> '{scan_cache,stale}'
            )::boolean,
            false
          ) is false
          order by library.local_tracks.id, library.local_track_files.id
          for update of local_tracks, local_track_files
        ),
        selection_scope as materialized (
          select
            (select count(*) from input_track_paths) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.track_id) as resolved_track_count,
            count(distinct selected_track_files.source_album_id) as source_album_count,
            min(selected_track_files.source_album_id) as source_album_id
          from selected_track_files
        ),
        source_album_track_files as materialized (
          select library.local_track_files.id as track_file_id, library.local_tracks.id as track_id
          from bootstrap_context
          join selection_scope
            on selection_scope.input_path_count = selection_scope.resolved_path_count
           and selection_scope.source_album_count = 1
          join library.local_tracks
            on library.local_tracks.library_id = bootstrap_context.library_id
           and library.local_tracks.album_id = selection_scope.source_album_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and coalesce(
                 (
                   library.local_track_files.metadata
                     #>> '{scan_cache,stale}'
                 )::boolean,
                 false
               ) is false
        ),
        source_album_identity as materialized (
          select
            source_album.id,
            source_album.artist_id,
            source_album.release_year
          from bootstrap_context
          join selection_scope
            on selection_scope.input_path_count = selection_scope.resolved_path_count
           and selection_scope.source_album_count = 1
          -- Lateral lookups by key (offset 0 keeps each an index lookup), so no statistics are needed.
          join lateral (
            select album.id, album.artist_id, album.release_year from library.local_albums as album
            where album.id = selection_scope.source_album_id and album.library_id = bootstrap_context.library_id
            offset 0
          ) as source_album on true
        ),
        -- The artist the destination album is owned by (renamed_source_album, inserted_destination_artist).
        destination_artist as materialized (
          select artist.id
          from bootstrap_context
          join library.local_artists as artist
            on artist.library_id = bootstrap_context.library_id
           and artist.artist_key = %(destination_artist_key)s
        ),
        -- One keyed lookup per kind of match (the album, the destination key, the same release by its
        -- artist): an OR across them read every album, with or without statistics.
        locked_album_ids as materialized (
          select selection_scope.source_album_id as id
          from selection_scope
          union
          select keyed.id
          from bootstrap_context
          join library.local_albums as keyed
            on keyed.library_id = bootstrap_context.library_id
           and keyed.album_key = %(destination_album_key)s
          union
          select keyed.id
          from bootstrap_context
          join source_album_identity on true
          join destination_artist on true
          join lateral (
            select keyed.id from library.local_albums as keyed
            where keyed.library_id = bootstrap_context.library_id
              and """ + _same_release_sql("keyed", 'destination_artist.id', 'source_album_identity.release_year') + """
            offset 0
          ) as keyed on true
        ),
        locked_album_scope as materialized (
          select
            library.local_albums.id,
            library.local_albums.library_id,
            library.local_albums.album_key,
            library.local_albums.artist_id,
            library.local_albums.title,
            library.local_albums.release_year,
            library.local_albums.cover_path,
            library.local_albums.metadata
          from bootstrap_context
          join selection_scope
            on selection_scope.input_path_count = selection_scope.resolved_path_count
           and selection_scope.source_album_count = 1
          join source_album_identity on true
          join locked_album_ids on true
          join library.local_albums
            on library.local_albums.id = locked_album_ids.id
           and library.local_albums.library_id = bootstrap_context.library_id
          order by library.local_albums.id
          for update of local_albums
        ),
        existing_destination_album as materialized (
          select
            locked_album_scope.id,
            locked_album_scope.album_key
          from locked_album_scope
          join selection_scope on true
          where locked_album_scope.id <> selection_scope.source_album_id
            -- Any edit whose artist, title, year and edition an album already holds joins that album, in a
            -- separate release too: one release has one album per year (EDIT-TAGS-REMIX-01), except a
            -- whole album's year edit in a release the owner chose to keep separate.
            and not (
                  %(destination_is_owner_separate)s::boolean
                  and (select input_path_count from selection_scope) = (
                        select count(*) from source_album_track_files
                      )
                )
            and (
                  locked_album_scope.album_key = %(destination_album_key)s
                  or """ + _same_release_sql("locked_album_scope", '(select id from destination_artist)', '(select release_year from source_album_identity)') + """
                )
          order by
            case
              when locked_album_scope.album_key = %(destination_album_key)s
              then 0
              else 1
            end,
            locked_album_scope.id
          limit 1
        ),
        validated_source_album as materialized (
          select
            locked_album_scope.id,
            locked_album_scope.library_id,
            locked_album_scope.album_key,
            locked_album_scope.artist_id,
            locked_album_scope.release_year,
            locked_album_scope.cover_path,
            locked_album_scope.metadata,
            exists (
              select 1
              from source_album_track_files
              join library.local_track_files
                on library.local_track_files.id =
                   source_album_track_files.track_file_id
              where locked_album_scope.release_year is not null
                and library.local_track_files.metadata
                      #>> '{scan_cache,file_entry,year}' ~ '^[+-]?[0-9]+$'
                and (
                      library.local_track_files.metadata
                        #>> '{scan_cache,file_entry,year}'
                    )::bigint <> locked_album_scope.release_year
            ) as has_display_year_override
          from selection_scope
          join locked_album_scope
            on locked_album_scope.id = selection_scope.source_album_id
          where selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.source_album_count = 1
            and selection_scope.input_path_count <= (
                  select count(*) from source_album_track_files
                )
        ),
        retained_source_album as materialized (
          select id, album_key
          from validated_source_album
          where album_key = %(destination_album_key)s
            and not %(updates_release_year)s::boolean
            and (select input_path_count from selection_scope) < (
                  select count(*) from source_album_track_files
                )
            and not exists (select 1 from existing_destination_album)
        ),
        marked_partial_source_album as (
          update library.local_albums
          set metadata = jsonb_set(
                coalesce(library.local_albums.metadata, '{}'::jsonb),
                '{release_date}',
                to_jsonb(coalesce(
                  nullif(btrim(library.local_albums.metadata ->> 'release_date'), ''),
                  validated_source_album.release_year::text
                )),
                true
              )
          from validated_source_album
          where library.local_albums.id = validated_source_album.id
            and validated_source_album.has_display_year_override
            and (select input_path_count from selection_scope) < (
                  select count(*) from source_album_track_files
                )
          returning library.local_albums.id
        ),
        normalized_existing_destination_album as (
          update library.local_albums
          set release_year = case
                when not %(updates_release_year)s::boolean
                 and validated_source_album.has_display_year_override
                 and nullif(btrim(library.local_albums.metadata ->> 'release_date'), '') is null
                then validated_source_album.release_year
                else library.local_albums.release_year
              end,
              metadata = case
                when not %(updates_release_year)s::boolean
                 and validated_source_album.has_display_year_override
                then jsonb_set(
                       coalesce(library.local_albums.metadata, '{}'::jsonb),
                       '{release_date}',
                       to_jsonb(coalesce(
                         nullif(btrim(library.local_albums.metadata ->> 'release_date'), ''),
                         nullif(btrim(validated_source_album.metadata ->> 'release_date'), ''),
                         validated_source_album.release_year::text
                       )),
                       true
                     )
                else library.local_albums.metadata
              end,
              last_seen_at = now()
          from validated_source_album
          join existing_destination_album on true
          where library.local_albums.id = existing_destination_album.id
          returning library.local_albums.id, library.local_albums.album_key
        ),
        updated_album_ratings as (
          update app.album_ratings
          set album_key = case
                when %(destination_is_explicit_separate)s::boolean
                 and (select input_path_count from selection_scope) = (
                       select count(*) from source_album_track_files
                     )
                then validated_source_album.album_key
                else %(destination_album_key)s
              end,
              updated_at = now()
          from validated_source_album
          where app.album_ratings.library_id = validated_source_album.library_id
            and app.album_ratings.album_key = validated_source_album.album_key
            and (select input_path_count from selection_scope) = (
                  select count(*) from source_album_track_files
                )
            and not exists (select 1 from existing_destination_album)
          returning app.album_ratings.id
        ),
        inserted_destination_artist as (
          insert into library.local_artists (
            library_id, artist_key, name, sort_name, metadata
          )
          select validated_source_album.library_id,
                 %(destination_artist_key)s, %(destination_artist_name)s,
                 lower(%(destination_artist_name)s),
                 jsonb_build_object('source', %(source)s::text)
          from validated_source_album
          on conflict (library_id, artist_key) do update
            set last_seen_at = now()
          returning library.local_artists.id, library.local_artists.artist_key
        ),
        inserted_track_artists as (
          insert into library.local_artists (
            library_id, artist_key, name, sort_name, metadata
          )
          select distinct
                 validated_source_album.library_id,
                 input_rows.track_artist_key,
                 input_rows.track_artist_name,
                 lower(input_rows.track_artist_name),
                 jsonb_build_object('source', %(source)s::text)
          from validated_source_album
          cross join input_rows
          where input_rows.track_artist_key <> %(destination_artist_key)s
          on conflict (library_id, artist_key) do update
            set last_seen_at = now()
          returning library.local_artists.id, library.local_artists.artist_key
        ),
        resolved_track_artists as materialized (
          select id, artist_key from inserted_destination_artist
          union all
          select id, artist_key from inserted_track_artists
        ),
        renamed_source_album as (
          update library.local_albums
          set artist_id = (select id from inserted_destination_artist),
              album_key = case
                when %(destination_is_explicit_separate)s::boolean
                then validated_source_album.album_key
                else %(destination_album_key)s
              end,
              title = %(destination_album_title)s,
              release_year = case
                when %(updates_release_year)s::boolean
                then %(destination_release_year)s
                else library.local_albums.release_year
              end
        """
        + renamed_album_metadata_sql
        + """,
              last_seen_at = now()
          from validated_source_album
          where library.local_albums.id = validated_source_album.id
            and (select input_path_count from selection_scope) = (
                  select count(*) from source_album_track_files
                )
            and not exists (select 1 from existing_destination_album)
          returning library.local_albums.id, library.local_albums.album_key
        ),
        updated_renamed_album_owner as (
          update library.local_album_featured_artists
          set artist_id = (select id from inserted_destination_artist),
              metadata = library.local_album_featured_artists.metadata - 'filed_by_choice',
              last_seen_at = now()
          from renamed_source_album
          join validated_source_album
            on validated_source_album.id = renamed_source_album.id
          where library.local_album_featured_artists.album_id =
                renamed_source_album.id
            and library.local_album_featured_artists.featured_kind = 'owner'
            -- An edit of the album's artist wins over the artist a saved release filed it under.
            and case when library.local_album_featured_artists.metadata ? 'filed_by_choice'
                  then validated_source_album.artist_id is distinct from (select id from inserted_destination_artist)
                  else library.local_album_featured_artists.artist_id = validated_source_album.artist_id end
            and exists (select 1 from inserted_destination_artist)
          returning library.local_album_featured_artists.id
        ),
        inserted_destination_album as (
          insert into library.local_albums (
            library_id,
            artist_id,
            album_key,
            title,
            release_year,
            cover_path,
            metadata
          )
          select
            validated_source_album.library_id,
            (select id from inserted_destination_artist),
            %(destination_album_key)s,
            %(destination_album_title)s,
            case
              when %(updates_release_year)s::boolean
              then %(destination_release_year)s
              else validated_source_album.release_year
            end,
            validated_source_album.cover_path,
        """
        # The new album wrote no file, so it inherits no proof of an automatic write.
        + "((" + inserted_album_metadata_sql + ") - 'cover_automatic_write') || %(destination_artist_metadata)s::jsonb"
        + """
          from validated_source_album
          where (select input_path_count from selection_scope) < (
                  select count(*) from source_album_track_files
                )
            and not exists (select 1 from existing_destination_album)
            and not exists (select 1 from retained_source_album)
          returning library.local_albums.id, library.local_albums.album_key
        ),
        destination_album as materialized (
          select
            normalized_existing_destination_album.id,
            normalized_existing_destination_album.album_key
          from normalized_existing_destination_album
          where exists (select 1 from validated_source_album)
          union all
          select
            renamed_source_album.id,
            renamed_source_album.album_key
          from renamed_source_album
          union all
          select
            inserted_destination_album.id,
            inserted_destination_album.album_key
          from inserted_destination_album
          union all
          select retained_source_album.id, retained_source_album.album_key
          from retained_source_album
        ),
        inserted_separate_release as (
          insert into library.separate_releases (
            library_id,
            release_key,
            metadata
          )
          select
            bootstrap_context.library_id,
            %(destination_separate_release_key)s::text,
            jsonb_build_object('source', %(source)s::text)
          from bootstrap_context
          where %(updates_release_year)s::boolean
            and exists (select 1 from destination_album)
          on conflict (library_id, release_key) do nothing
          returning library.separate_releases.release_key
        ),
        copied_album_ratings as (
          insert into app.album_ratings (
            account_id,
            library_id,
            album_key,
            rating,
            provenance,
            metadata
          )
          select
            app.album_ratings.account_id,
            app.album_ratings.library_id,
            destination_album.album_key,
            app.album_ratings.rating,
            app.album_ratings.provenance,
            app.album_ratings.metadata
          from app.album_ratings
          join validated_source_album
            on validated_source_album.library_id = app.album_ratings.library_id
           and validated_source_album.album_key = app.album_ratings.album_key
          cross join destination_album
          where exists (select 1 from inserted_destination_album)
             or (
                  exists (select 1 from existing_destination_album)
                  and (select input_path_count from selection_scope) = (
                        select count(*) from source_album_track_files
                      )
                  -- An album that holds songs of its own keeps its own ratings: the songs bring it none.
                  and not exists (
                        select 1 from library.local_tracks as own
                        join existing_destination_album on existing_destination_album.id = own.album_id
                      )
                )
          on conflict (account_id, library_id, album_key) do nothing
          returning app.album_ratings.id
        ),
        copied_featured_artists as (
          insert into library.local_album_featured_artists (
            library_id,
            album_id,
            artist_id,
            featured_kind,
            metadata
          )
          select
            library.local_album_featured_artists.library_id,
            destination_album.id,
            library.local_album_featured_artists.artist_id,
            library.local_album_featured_artists.featured_kind,
            library.local_album_featured_artists.metadata
          from library.local_album_featured_artists
          join validated_source_album
            on validated_source_album.id =
               library.local_album_featured_artists.album_id
          cross join destination_album
          where (not exists (select 1 from inserted_destination_album)
                 or library.local_album_featured_artists.metadata ->> 'source'
                      is distinct from %(source)s)
            -- A saved choice files its own album only.
            and not library.local_album_featured_artists.metadata ? 'filed_by_choice'
          on conflict (library_id, album_id, artist_id, featured_kind) do nothing
          returning library.local_album_featured_artists.id
        ),
        updated_album_mbid_assertions as (
          update library.local_mbid_assertions
          set album_id = destination_album.id
          from validated_source_album
          cross join destination_album
          where library.local_mbid_assertions.album_id = validated_source_album.id
            and exists (select 1 from existing_destination_album)
            and (select input_path_count from selection_scope) = (
                  select count(*) from source_album_track_files
                )
          returning library.local_mbid_assertions.id
        ),
        updated_tracks as (
          update library.local_tracks
          set album_id = (select destination_album.id from destination_album),
              artist_id = case when selected_track_files.file_entry ? 'artist' or selected_track_files.file_entry ? 'album_artist' then (
                select resolved_track_artists.id
                from resolved_track_artists
                where resolved_track_artists.artist_key =
                      selected_track_files.track_artist_key
              ) else library.local_tracks.artist_id end,
              title = case when selected_track_files.file_entry ? 'title'
                then selected_track_files.file_entry ->> 'title' else library.local_tracks.title end,
              track_number = case when selected_track_files.file_entry ? 'track_number'
                then nullif(selected_track_files.file_entry ->> 'track_number', '')::integer
                else library.local_tracks.track_number end,
              disc_number = case when selected_track_files.file_entry ? 'disc_number'
                then nullif(selected_track_files.file_entry ->> 'disc_number', '')::integer
                else library.local_tracks.disc_number end,
              metadata = coalesce(library.local_tracks.metadata, '{}'::jsonb)
                || case when selected_track_files.file_entry ? 'album'
                     then jsonb_build_object('album', selected_track_files.file_entry -> 'album')
                     else '{}'::jsonb end
                || (select coalesce(jsonb_object_agg(key, value), '{}'::jsonb)
                    from jsonb_each(selected_track_files.file_entry)
                 where key = any(array['artist', 'artists', 'album_artist', 'title', 'genre', 'year',
                      'edition', 'track_number', 'disc_number', 'total_discs', 'disc_subtitle',
                      'album_type', 'album_rating'])),
              last_seen_at = now()
          from selected_track_files
          where library.local_tracks.id = selected_track_files.track_id
            and exists (select 1 from validated_source_album)
            and exists (select 1 from destination_album)
          returning library.local_tracks.id, library.local_tracks.library_id, library.local_tracks.disc_number
        ),
        """ + follow_image_disc + """
        updated_track_files as (
          update library.local_track_files
          set private_path = coalesce(
                nullif(selected_track_files.file_entry ->> 'path', ''),
                library.local_track_files.private_path
              ),
              metadata = jsonb_set(
                coalesce(library.local_track_files.metadata, '{}'::jsonb),
                '{scan_cache}',
                coalesce(library.local_track_files.metadata -> 'scan_cache', '{}'::jsonb)
                  || jsonb_build_object(
                       'source', %(source)s::text,
                       'stale', false,
                       'file_entry',
                       coalesce(
                         library.local_track_files.metadata #> '{scan_cache,file_entry}',
                         '{}'::jsonb
                       ) || selected_track_files.file_entry
                     ),
                true
              ),
              last_seen_at = now()
          from selected_track_files
          where library.local_track_files.id = selected_track_files.track_file_id
            and exists (select 1 from validated_source_album)
            and exists (select 1 from destination_album)
          returning library.local_track_files.id
        ),
        vacated_source_album as materialized (
          select validated_source_album.id
          from validated_source_album
          where exists (select 1 from existing_destination_album)
            and (select input_path_count from selection_scope) = (
                  select count(*) from source_album_track_files
                )
            and (select count(*) from updated_tracks) =
                (select resolved_track_count from selection_scope)
            and (select count(*) from updated_track_files) =
                (select input_path_count from selection_scope)
        ),
        updated_library as (
          update library.libraries
          -- Row triggers journal every changed album. Marking the relation
          -- index stale here would journal an unknown library-wide change.
          set metadata = coalesce(library.libraries.metadata, '{}'::jsonb)
                  || jsonb_build_object(
                       'inventory_mutation_revision',
                       coalesce(
                         nullif(
                           library.libraries.metadata ->> 'inventory_mutation_revision',
                           ''
                         )::bigint,
                         0
                       ) + 1
                     ),
              updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
            and (select count(*) from updated_track_files) =
                (select input_path_count from selection_scope)
            and (select count(*) from updated_tracks) =
                (select resolved_track_count from selection_scope)
            and (select count(*) from destination_album) = 1
            and (
                  not exists (select 1 from existing_destination_album)
                  or (select input_path_count from selection_scope) < (
                       select count(*) from source_album_track_files
                     )
                  or (select count(*) from vacated_source_album) = 1
                )
          returning coalesce(
            nullif(library.libraries.metadata ->> 'inventory_mutation_revision', '')::bigint,
            0
          ) as inventory_mutation_revision
        )
        select
          (select input_path_count from selection_scope) as input_path_count,
          (select resolved_path_count from selection_scope) as resolved_path_count,
          (select resolved_track_count from selection_scope) as resolved_track_count,
          (select source_album_count from selection_scope) as source_album_count,
          (select count(*) from source_album_track_files) as source_album_track_file_count,
          0 as destination_conflict_count,
          (select count(*) from destination_album) as destination_album_count,
          (select id from validated_source_album) as source_album_id,
          (select album_key from validated_source_album) as source_album_key,
          (select id from destination_album) as destination_album_id,
          exists (select 1 from inserted_destination_album) as inserted_destination_album,
          -- What tells whether a move can touch a keep-together record (edit_tags_move_keeps_nothing).
          (select count(*) from source_album_track_files
           where track_id in (select track_id from selected_track_files)) as moved_track_file_count,
          exists (select 1 from library.album_keep_together kept
                  where (kept.library_id, kept.album_key) = (
                    select library_id, split_part(album_key, '::part::', 1) from validated_source_album)
                 ) as source_kept_together,
          (select count(*) from destination_album) as album_rows_updated,
          (select count(*) from updated_tracks) as track_rows_updated,
          (select count(*) from updated_track_files) as track_file_rows_updated,
          coalesce(
            (select inventory_mutation_revision from updated_library),
            0
          ) as inventory_mutation_revision,
          case
            when %(updates_release_year)s::boolean
             and exists (select 1 from destination_album)
            then %(destination_separate_release_key)s::text
            else null
          end as separate_release_key;
        """
    )


def _validate_blank_album_tag_edit_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_track_paths as materialized (
          select distinct input_path as private_path
          from unnest(%(changed_paths)s::text[]) as input_path
        ),
        selected_track_files as materialized (
          select library.local_tracks.album_id
          from bootstrap_context
          join input_track_paths on true
          join library.local_track_files
            on library.local_track_files.private_path = input_track_paths.private_path
           and library.local_track_files.scan_cache_stale is false
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
        ),
        selection_scope as materialized (
          select
            (select count(*) from input_track_paths) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.album_id) as source_album_count,
            min(selected_track_files.album_id) as source_album_id
          from selected_track_files
        ),
        source_album_track_files as materialized (
          select library.local_track_files.id
          from bootstrap_context
          -- The album's tracks by the album index alone. ``library_id + 0`` keeps the planner from
          -- intersecting it with an index of the whole library, which it does without statistics.
          join library.local_tracks
            on library.local_tracks.library_id + 0 = bootstrap_context.library_id
           and library.local_tracks.album_id = (select source_album_id from selection_scope)
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and library.local_track_files.scan_cache_stale is false
        )
        select
          (select input_path_count from selection_scope) as input_path_count,
          (select resolved_path_count from selection_scope) as resolved_path_count,
          (select source_album_count from selection_scope) as source_album_count,
          (select count(*) from source_album_track_files) as source_album_track_file_count;
    """


def _validate_structural_album_tag_edit_sql() -> str:
    return """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_track_paths as materialized (
          select distinct input_path as private_path
          from unnest(%(changed_paths)s::text[]) as input_path
        ),
        selected_track_files as materialized (
          select
            library.local_track_files.id as track_file_id,
            library.local_tracks.album_id as source_album_id
          from bootstrap_context
          join library.local_track_files on true
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
          join input_track_paths
            on input_track_paths.private_path = library.local_track_files.private_path
          where coalesce(
            (library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean,
            false
          ) is false
          order by library.local_tracks.id, library.local_track_files.id
          for update of local_tracks, local_track_files
        ),
        selection_scope as materialized (
          select
            (select count(*) from input_track_paths) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct source_album_id) as source_album_count,
            min(source_album_id) as source_album_id
          from selected_track_files
        ),
        source_album_track_files as materialized (
          select library.local_track_files.id
          from bootstrap_context
          join selection_scope
            on selection_scope.input_path_count = selection_scope.resolved_path_count
           and selection_scope.source_album_count = 1
          join library.local_tracks
            on library.local_tracks.library_id = bootstrap_context.library_id
           and library.local_tracks.album_id = selection_scope.source_album_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and coalesce(
                 (library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean,
                 false
               ) is false
        ),
        locked_album_scope as materialized (
          select library.local_albums.id, library.local_albums.album_key
          from bootstrap_context
          join selection_scope
            on selection_scope.input_path_count = selection_scope.resolved_path_count
           and selection_scope.source_album_count = 1
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and (
                 library.local_albums.id = selection_scope.source_album_id
                 or library.local_albums.album_key = %(destination_album_key)s
               )
          order by library.local_albums.id
          for update of local_albums
        ),
        existing_destination_album as materialized (
          select locked_album_scope.id
          from locked_album_scope
          join selection_scope on true
          where locked_album_scope.album_key = %(destination_album_key)s
            and locked_album_scope.id <> selection_scope.source_album_id
        )
        select
          (select input_path_count from selection_scope) as input_path_count,
          (select resolved_path_count from selection_scope) as resolved_path_count,
          (select source_album_count from selection_scope) as source_album_count,
          (select count(*) from source_album_track_files)
            as source_album_track_file_count,
          0 as destination_conflict_count;
    """


def _load_scan_snapshot_sql(*, metadata_only: bool = False) -> str:
    projection = (
        "library.libraries.metadata -> 'scan_cache' ->> 'last_scan' as last_scan, "
        "library.libraries.metadata -> 'scan_cache' ->> 'library_root_identity' as library_root_identity"
        if metadata_only else "(library.libraries.metadata -> 'scan_cache') || jsonb_build_object('relation_views', library.local_relation_views(library.libraries.id)) as scan_cache"
    )
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select {projection}
        from library.libraries
        join bootstrap_context on bootstrap_context.library_id = library.libraries.id
        limit 1;
    """


def _validate_cover_mutation_options(options: Mapping[str, object]) -> None:
    origin = str(options.get("cover_selection_origin") or "").strip().casefold()
    if origin not in {"", "user", "automatic"}:
        raise ValueError("Invalid cover selection origin.")
    if options.get("explicit_selection") and origin != "user":
        raise ValueError("Explicit cover selection requires user ownership.")
    if options.get("reject_if_user_controlled") and origin != "automatic":
        raise ValueError("Only automatic cover persistence may reject user-controlled albums.")
    expected = options.get("expected_cover_state")
    old_origin = options.get("expected_cover_selection_origin")
    old_revision = options.get("expected_cover_revision")
    if expected is not None:
        if old_origin is not None or old_revision is not None:
            raise ValueError("Expected cover state cannot be combined with legacy expected fields.")
        if not isinstance(expected, tuple) or len(expected) != 2 or any(value is not None and not isinstance(value, str) for value in expected):
            raise ValueError("Expected cover state requires two nullable strings.")
        old_origin, old_revision = expected
    elif (old_origin is None) != (old_revision is None):
        raise ValueError("Expected cover state requires origin and revision.")
    if str(old_origin or "").strip().casefold() not in {"", "user", "automatic"}:
        raise ValueError("Invalid expected cover origin.")
    if options.get("reject_if_explicit_selection") and expected is None and old_origin is None:
        raise ValueError("Rejecting explicit selection requires an expected state.")


def _cover_mutation_blocked(metadata: Mapping[str, object], options: Mapping[str, object]) -> str | None:
    if options.get("reject_if_user_controlled") and metadata.get("cover_selection_origin") == "user":
        return "blocked_by_user_selection"
    expected = options.get("expected_cover_state")
    if expected is None and options.get("expected_cover_selection_origin") is not None:
        expected = (options.get("expected_cover_selection_origin"), options.get("expected_cover_revision"))
    if expected is not None:
        origin, revision = expected
        if (
            str(metadata.get("cover_selection_origin") or "") != str(origin or "").strip().casefold()
            or str(metadata.get("cover_revision") or "") != str(revision or "").strip()
            or (options.get("reject_if_explicit_selection") and metadata.get("cover_selection_provenance") == "explicit")
        ):
            return "blocked_by_expected_cover_state"
    return None


def _load_legacy_cover_mutation_scope_sql(*, lock: bool = False) -> str:
    sql = """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_track_paths as materialized (
          select distinct input_path as private_path
          from unnest(%(track_paths)s::text[]) as input_path
        ),
        selected_track_files as materialized (
          select
            library.local_track_files.id as track_file_id,
            library.local_tracks.album_id
          from bootstrap_context
          join library.local_track_files
            on true
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
          join input_track_paths
            on input_track_paths.private_path = library.local_track_files.private_path
        ),
        selection_scope as materialized (
          select
            (select count(*) from input_track_paths) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.album_id) as selected_album_count,
            min(selected_track_files.album_id) as album_id
          from selected_track_files
        ),
        target_album as materialized (
          select selection_scope.album_id
          from selection_scope
          where selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.selected_album_count = 1
        )
        select albums.id as album_id, albums.library_id, albums.cover_path, albums.metadata
        from target_album
        join library.local_albums as albums on albums.id = target_album.album_id
        join bootstrap_context on albums.library_id = bootstrap_context.library_id
    """
    # Cover fields are not referenced keys. NO KEY UPDATE serializes cover
    # writers without blocking candidate rows' FK KEY SHARE checks.
    return sql + (" for no key update of albums" if lock else "")


def _demote_single_ordered_cover_selection_sql() -> str:
    """Drop a one-cover (or empty) ordered list; the album's published single-cover fields stay as they are."""
    return """
        update library.local_albums
        set metadata = metadata - 'selected_covers' - 'selected_covers_revision' - 'selected_covers_last_request'
        where id = %(album_id)s
          and jsonb_typeof(metadata -> 'selected_covers') = 'array'
          and jsonb_array_length(metadata -> 'selected_covers') <= 1
          and coalesce((metadata ->> 'selected_covers_revision')::bigint, 0) = %(expected_revision)s
        returning id;
    """


def _mixed_album_folder_sql() -> str:
    """Whether a folder of the given files holds more than one album; one lookup per folder in 0088's index.

    The given files need no album of their own: a track without one is refused in such a folder too.
    """
    return f"""
        select exists (
          select 1
          from (
            select distinct seed.library_root_id, tracks.library_id,
              {physical_album_folder_sql("seed.private_path")} as folder
            from library.local_track_files seed
            join library.local_tracks tracks on tracks.id = seed.track_id
            where seed.private_path = any(%(track_paths)s::text[]) and seed.scan_cache_stale is false
          ) own
          join lateral (
            select count(distinct tracks.album_id) as albums
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = own.library_id
            where files.library_root_id = own.library_root_id
              and files.scan_cache_stale is false
              and {physical_album_folder_sql("files.private_path")} = own.folder
          ) held on held.albums > 1
        ) as mixed
    """


def _user_cover_choices_sql() -> str:
    """Who chose the files an automatic write would replace; 0290's indexes, no album scan.

    Files of several albums, or of none, have no album of their own: every choice is then another album's.
    """
    return """
        with bootstrap_context as materialized (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        target as materialized (
          select array_agg(distinct library.local_path_key(path)) as keys
          from unnest(%(cover_paths)s::text[]) as path
        ),
        own as materialized (
          select case when count(distinct tracks.album_id) = 1 then min(tracks.album_id) end as album_id
          from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          where files.private_path = any(%(track_paths)s::text[])
        ),
        choices as (
          select albums.id as album_id, false as second_artbox
          from library.local_albums albums
          where albums.library_id = (select library_id from bootstrap_context)
            and albums.metadata ->> 'cover_selection_origin' = 'user'
            and library.local_path_key(albums.cover_path) = any((select keys from target)::text[])
          union all
          select albums.id, false
          from library.local_albums albums
          where albums.library_id = (select library_id from bootstrap_context)
            and albums.metadata ->> 'cover_selection_origin' = 'user'
            and library.local_path_key(albums.metadata ->> 'selected_local_cover_source_path')
              = any((select keys from target)::text[])
          union all
          select albums.id, true
          from library.local_album_additional_artworks artworks
          join library.local_albums albums on albums.id = artworks.album_id
          where artworks.source_kind = 'local'
            and library.local_path_key(artworks.cover_path) = any((select keys from target)::text[])
            and albums.library_id = (select library_id from bootstrap_context)
        )
        select
          coalesce(bool_or(choices.album_id is distinct from own.album_id), false) as another_albums_choice,
          coalesce(bool_or(choices.second_artbox and choices.album_id = own.album_id), false) as own_second_artbox
        from choices cross join own
    """


def _persist_local_cover_selection_sql(
    *,
    include_origin: bool = False,
    include_linked_remote: bool = False,
    include_expected_cover_state: bool = False,
    include_clear_selection: bool = False,
    include_explicit_selection: bool = False,
    include_reject_explicit_selection: bool = False,
    include_local_dimensions: bool = False,
    include_selected_local_source: bool = False,
    include_automatic_write: bool = False,
) -> str:
    album_origin_json = (
        ", 'cover_selection_origin', %(cover_selection_origin)s::text"
        if include_origin
        else ""
    )
    if include_explicit_selection:
        album_origin_json += ", 'cover_selection_provenance', 'explicit'"
    if include_automatic_write:
        # Proof of a file write by the automatic writer, bound to its album so that a copy proves nothing.
        album_origin_json += """, 'cover_automatic_write', jsonb_build_object(
                  'album_id', library.local_albums.id, 'revision', %(cover_revision)s::text, 'id', gen_random_uuid())"""
    local_dimensions_json = (
        ", 'local_cover_width', %(local_cover_width)s::integer, 'local_cover_height', %(local_cover_height)s::integer"
        if include_local_dimensions else ""
    )
    selected_local_source_json = (
        ", 'selected_local_cover_source_path', %(selected_local_cover_source_path)s::text"
        if include_selected_local_source
        else ""
    )
    user_origin_guard = (
        """
            and (
              not %(reject_if_user_controlled)s::boolean
              or coalesce(
                library.local_albums.metadata ->> 'cover_selection_origin',
                ''
              ) <> 'user'
            )
        """
        if include_origin
        else ""
    )
    blocked_selection = (
        """
          (
            %(reject_if_user_controlled)s::boolean
            and exists (select 1 from target_album)
            and not exists (select 1 from updated_albums)
          )
        """
        if include_origin
        else "false"
    )
    expected_cover_state_guard = (
        """
            and coalesce(
              library.local_albums.metadata ->> 'cover_selection_origin',
              ''
            ) = %(expected_cover_selection_origin)s::text
            and coalesce(
              library.local_albums.metadata ->> 'cover_revision',
              ''
            ) = %(expected_cover_revision)s::text
        """
        if include_expected_cover_state
        else ""
    )
    if include_reject_explicit_selection:
        expected_cover_state_guard += " and coalesce(library.local_albums.metadata ->> 'cover_selection_provenance', '') <> 'explicit' "
    blocked_expected_cover_state = (
        """
          (
            exists (select 1 from target_album)
            and not exists (select 1 from updated_albums)
          )
        """
        if include_expected_cover_state
        else "false"
    )
    linked_remote_json = (
        """,
                'remote_cover_url', %(remote_cover_url)s::text,
                'remote_cover_thumbnail_url', %(remote_cover_thumbnail_url)s::text,
                'remote_cover_source', %(remote_cover_source)s::text,
                'remote_cover_source_label', %(remote_cover_source_label)s::text,
                'remote_cover_album_url', %(remote_cover_album_url)s::text,
                'remote_cover_width', %(remote_cover_width)s::integer,
                'remote_cover_height', %(remote_cover_height)s::integer
        """
        if include_linked_remote
        else ""
    )
    album_metadata = (
        """
              coalesce(library.local_albums.metadata, '{}'::jsonb)
              - array[
                'cover_path',
                'cover_revision',
                'selected_local_cover_source_path',
                'cover_selection_origin',
                'cover_selection_provenance',
                'cover_selection_repair_previous',
                'cover_automatic_write',
                'absent_cover',
                'followed_cover',
                'remote_cover_url',
                'remote_cover_thumbnail_url',
                'remote_cover_source',
                'remote_cover_source_label',
                'remote_cover_album_url',
                'remote_cover_width',
                'remote_cover_height'
              ]::text[]
        """
        if include_clear_selection
        else """
              (
                coalesce(library.local_albums.metadata, '{}'::jsonb)
                - array[
                    'selected_local_cover_source_path',
                  'cover_automatic_write',
                  'absent_cover',
                  'followed_cover',
                  'remote_cover_url',
                  'remote_cover_thumbnail_url',
                  'remote_cover_source',
                  'remote_cover_source_label',
                  'remote_cover_album_url',
                  'remote_cover_width',
                  'remote_cover_height'
                ]::text[]
              )
                || jsonb_build_object(
                  'cover_path', %(selected_cover_path)s::text,
                  'cover_revision', %(cover_revision)s::text
                __SELECTED_LOCAL_SOURCE_JSON__
                  __ALBUM_ORIGIN_JSON__
                  __LINKED_REMOTE_JSON__
                )
        """
    )
    # A new cover without a measured size also drops the track's old size, so the
    # cover planner measures the new image instead of trusting a stale size.
    file_entry_metadata = (
        """
                  coalesce(
                    library.local_track_files.metadata #> '{scan_cache,file_entry}',
                    '{}'::jsonb
                  )
                  - array[
                    'cover_path',
                    'cover_revision',
                'selected_local_cover_source_path',
                    'remote_cover_url',
                    'remote_cover_thumbnail_url',
                    'remote_cover_source',
                    'remote_cover_source_label',
                    'remote_cover_album_url',
                    'remote_cover_width',
                    'remote_cover_height'
                  ]::text[]
        """
        if include_clear_selection
        else """
                  (
                    coalesce(
                      library.local_track_files.metadata #> '{scan_cache,file_entry}',
                      '{}'::jsonb
                    )
                    - array[
                    'selected_local_cover_source_path',
                      'local_cover_width',
                      'local_cover_height',
                      'remote_cover_url',
                      'remote_cover_thumbnail_url',
                      'remote_cover_source',
                      'remote_cover_source_label',
                      'remote_cover_album_url',
                      'remote_cover_width',
                      'remote_cover_height'
                    ]::text[]
                  ) || jsonb_build_object(
                    'cover_path', %(selected_cover_path)s::text,
                    'cover_revision', %(cover_revision)s::text
                __SELECTED_LOCAL_SOURCE_JSON__
                    __LINKED_REMOTE_JSON__
                  )
        """
    )
    sql = """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_track_paths as materialized (
          select distinct input_path as private_path
          from unnest(%(track_paths)s::text[]) as input_path
        ),
        selected_track_files as materialized (
          select
            library.local_track_files.id as track_file_id,
            library.local_tracks.album_id
          from bootstrap_context
          join library.local_track_files
            on true
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
          join input_track_paths
            on input_track_paths.private_path = library.local_track_files.private_path
        ),
        selection_scope as materialized (
          select
            (select count(*) from input_track_paths) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.album_id) as selected_album_count,
            min(selected_track_files.album_id) as album_id
          from selected_track_files
        ),
        target_album as materialized (
          select selection_scope.album_id
          from selection_scope
          where selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.selected_album_count = 1
        ),
        album_track_files as materialized (
          select library.local_track_files.id as track_file_id
          from bootstrap_context
          join target_album on true
          join library.local_tracks
            on library.local_tracks.library_id = bootstrap_context.library_id
           and library.local_tracks.album_id = target_album.album_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
        ),
        updated_albums as (
          update library.local_albums
          set
            cover_path = %(selected_cover_path)s,
            metadata = __ALBUM_METADATA__
          from bootstrap_context
          where library.local_albums.library_id = bootstrap_context.library_id
            and library.local_albums.id = (select album_id from target_album)
            and not coalesce(
              jsonb_typeof(library.local_albums.metadata) = 'object'
              and library.local_albums.metadata ? 'selected_covers',
              false
            )
            __USER_ORIGIN_GUARD__
            __EXPECTED_COVER_STATE_GUARD__
          returning library.local_albums.id
        ),
        updated_track_files as (
          update library.local_track_files
          set metadata = jsonb_set(
            coalesce(library.local_track_files.metadata, '{}'::jsonb),
            '{scan_cache}',
            coalesce(library.local_track_files.metadata -> 'scan_cache', '{}'::jsonb)
              || jsonb_build_object(
                'file_entry',
                __FILE_ENTRY_METADATA__
              ),
            true
          ) || jsonb_build_object(
            'cover_mutation_revision',
            -- The revision _load_cover_mutation_revision_sql reads: the library row's base plus its counter (0119).
            coalesce((
              select nullif(library.libraries.metadata ->> 'cover_mutation_revision', '')::bigint
              from library.libraries
              where library.libraries.id = bootstrap_context.library_id
            ), 0) + coalesce((
              select library.cover_mutation_revisions.cover_mutation_revision
              from library.cover_mutation_revisions
              where library.cover_mutation_revisions.library_id = bootstrap_context.library_id
            ), 0) + %(cover_revision_after_write_offset)s::bigint
          )
          from album_track_files, bootstrap_context
          where library.local_track_files.id = album_track_files.track_file_id
            and exists (select 1 from updated_albums)
          returning library.local_track_files.id
        )
        select
          (select input_path_count from selection_scope) as input_path_count,
          (select resolved_path_count from selection_scope) as resolved_path_count,
          (select selected_album_count from selection_scope) as selected_album_count,
          (select count(*) from album_track_files) as album_track_file_count,
          (select count(*) from updated_albums) as album_rows_updated,
          (select count(*) from updated_track_files) as track_file_rows_updated,
          exists (
            select 1
            from library.local_albums
            join bootstrap_context
              on library.local_albums.library_id = bootstrap_context.library_id
            join target_album
              on library.local_albums.id = target_album.album_id
            where jsonb_typeof(library.local_albums.metadata) = 'object'
              and library.local_albums.metadata ? 'selected_covers'
          ) as blocked_by_ordered_selection,
          __BLOCKED_SELECTION__ as blocked_by_user_selection,
          __BLOCKED_EXPECTED_COVER_STATE__ as blocked_by_expected_cover_state;
    """
    return (
        sql.replace("__ALBUM_METADATA__", album_metadata)
        .replace("__FILE_ENTRY_METADATA__", file_entry_metadata)
            .replace("__SELECTED_LOCAL_SOURCE_JSON__", selected_local_source_json)
        .replace("__ALBUM_ORIGIN_JSON__", album_origin_json)
        .replace("__LINKED_REMOTE_JSON__", local_dimensions_json + linked_remote_json)
        .replace("__USER_ORIGIN_GUARD__", user_origin_guard)
        .replace("__EXPECTED_COVER_STATE_GUARD__", expected_cover_state_guard)
        .replace("__BLOCKED_SELECTION__", blocked_selection)
        .replace("__BLOCKED_EXPECTED_COVER_STATE__", blocked_expected_cover_state)
    )


def _bootstrap_context_ready_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select 1 as bootstrap_context_ready
        from bootstrap_context;
    """


def _load_separate_release_keys(connection: Any) -> set[str]:
    return _load_separate_release_key_sets(connection)[0]


def _load_separate_release_key_sets(connection: Any) -> tuple[set[str], set[str]]:
    """Every separate release key, and those the owner chose. A year edit that split a release writes its
    marker with this writer's source (or, in older rows, none); any other source is the owner's choice, and
    an edit never joins the albums of such a release (owner-explicit separate-release memberships)."""
    release_keys: set[str] = set()
    owner_keys: set[str] = set()
    for row in connection.execute(_load_separate_release_keys_sql()).fetchall():
        mapping = _row_mapping(row)
        release_key = str(mapping.get("release_key") or "").strip()
        if release_key:
            release_keys.add(release_key)
            if str(mapping.get("source") or "") not in _EDIT_SPLIT_SEPARATE_RELEASE_SOURCES:
                owner_keys.add(release_key)
    return release_keys, owner_keys


_EDIT_SPLIT_SEPARATE_RELEASE_SOURCES = frozenset({"", _SOURCE})
_OWNER_SEPARATE_RELEASE_SQL = (
    "coalesce(library.separate_releases.metadata ->> 'source', '') not in ('', '" + _SOURCE + "')"
)


def _load_separate_release_keys_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select library.separate_releases.release_key,
               library.separate_releases.metadata ->> 'source' as source
        from library.separate_releases
        join bootstrap_context
          on bootstrap_context.library_id = library.separate_releases.library_id
        order by library.separate_releases.release_key;
    """


def _load_targeted_album_memberships_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select
            library.local_track_files.private_path,
            library.local_tracks.album_id,
            library.local_albums.album_key,
          library.local_albums.title as album_title,
          library.local_albums.release_year,
        library.local_albums.metadata ->> 'release_date' as release_date,
          library.local_albums.metadata ->> 'edition' as edition,
            library.local_track_files.scan_file_album_artist as album_artist,
            library.local_track_files.file_volume_id,
            library.local_track_files.file_object_id,
          library.local_artists.artist_key
        from bootstrap_context
        join library.local_track_files
          on library.local_track_files.private_path = any(%(active_paths)s::text[])
         and library.local_track_files.scan_cache_stale is false
        join library.local_tracks
          on library.local_tracks.id = library.local_track_files.track_id
         and library.local_tracks.library_id = bootstrap_context.library_id
        left join library.local_albums
          on library.local_albums.id = library.local_tracks.album_id
         and library.local_albums.library_id = bootstrap_context.library_id
        left join library.local_artists
          on library.local_artists.id = library.local_albums.artist_id
         and library.local_artists.library_id = bootstrap_context.library_id;
    """


# Up to this many files a kept plan is as good as one made for their number; past it the made one reads less.
_KEPT_COVER_PLAN_FILES = 100


def _moved_cover_entries_sql(files: int) -> str:
    """The cover statement for the ``files`` files a tag save moves."""
    return _synchronize_album_cover_file_entries_sql(moved_paths=True, plan_for_values=files > _KEPT_COVER_PLAN_FILES)


def _synchronize_album_cover_file_entries_sql(
    *, by_album_ids: bool = False, moved_paths: bool = False, ordered_only: bool = False,
    plan_for_values: bool = False,
) -> str:
    moved = "any(%(active_paths)s::text[])" if plan_for_values else _any_of_list_sql("active_paths")
    selection_fields = ", ".join(
        f"'{field}', album.metadata -> '{field}'"
        for field in ("cover_revision", *_ALBUM_COVER_AUTHORITY_FIELDS)
    )
    structural_cover_field = (
        ", 'cover_inherited_from_structural_edit', "
        "%(cover_inherited_from_structural_edit)s::boolean"
        if moved_paths
        else ""
    )
    album_filter = (
        f"""album.id in (
          select selected_tracks.album_id
          from library.local_track_files as selected_files
          join library.local_tracks as selected_tracks
            on selected_tracks.id = selected_files.track_id
          where selected_files.private_path = {moved}
            and selected_files.scan_cache_stale is false
        )"""
        if moved_paths
        else "album.id = any(%(album_ids)s::bigint[])"
        if by_album_ids
        else "album.album_key = any(%(album_keys)s::text[])"
    )
    # A save writes only the files it moves, after reconciliation settles their album: untouched
    # tracks keep their folder cache, and a destination without a cover erases no folder image.
    moved_only = f"and files.private_path = {moved}" if moved_paths else ""
    cover_fields = f"""jsonb_build_object(
            'album_id', album.id, 'cover_path', album.cover_path,
            {selection_fields}
          )"""
    inherited = ""
    if moved_paths:
        cover_fields = f"""case when nullif(btrim(album.cover_path), '') is null
            then jsonb_build_object('album_id', album.id) else {cover_fields} end"""
        inherited = f" || jsonb_build_object({structural_cover_field.lstrip(', ')})"
    # Materialized album and file sets keep the update on the album/track
    # indexes; the planner otherwise scans every track file's metadata.
    return f"""
        with repaired_albums as materialized (
          select album.id, album.library_id, album.cover_path, album.metadata
          from library.local_albums album
          join library.libraries lib on lib.id = album.library_id
          join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
          where owner.owner_key = 'local-bootstrap-owner' and lib.library_kind = 'local'
            and lib.name = 'Local Library'
            and {album_filter}
            {"and " + _has_ordered_cover_selection_sql("album.metadata") if ordered_only else ""}
        ), repaired_files as materialized (
          select files.id as file_id, album.id, album.cover_path, album.metadata
          from repaired_albums album
          join library.local_tracks tracks
            on tracks.album_id = album.id and album.library_id = tracks.library_id
          join library.local_track_files files on files.track_id = tracks.id
          join library.library_roots roots
            on roots.id = files.library_root_id and roots.library_id = tracks.library_id
           and roots.is_active is true
          where files.scan_cache_stale is false and files.scan_file_entry_is_object is true
            {moved_only}
        )
        update library.local_track_files files
        set metadata = jsonb_set(files.metadata, '{{scan_cache,file_entry}}',
          (files.metadata #> '{{scan_cache,file_entry}}') || {cover_fields}{inherited}, true)
        from repaired_files album
        where files.id = album.file_id
          and coalesce(files.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}', '') = ''
          and coalesce(files.metadata #>> '{{scan_cache,file_entry,exception_type}}', '') = ''
        returning files.private_path, files.metadata #> '{{scan_cache,file_entry}}' as file_entry
    """


def _load_cover_changes_since_sql() -> str:
    return """
        select files.private_path, albums.cover_path, albums.metadata as album_metadata
        from library.album_cover_save_orders orders
        join library.local_albums albums on albums.id = orders.album_id
        join library.local_tracks tracks on tracks.album_id = albums.id
        join library.local_track_files files on files.track_id = tracks.id
        where orders.changed_revision > %(revision)s::bigint
          and files.scan_cache_stale is false
    """


def _load_cover_selections_sql() -> str:
    return """
        select album.id as album_id, album.cover_path,
               album.metadata as selected_cover_metadata,
               album.metadata ->> 'cover_selection_origin' as cover_selection_origin,
               album.metadata ->> 'cover_selection_provenance' as cover_selection_provenance,
               album.metadata ->> 'cover_revision' as cover_revision,
               album.metadata ->> 'selected_local_cover_source_path' as selected_local_cover_source_path,
               album.metadata ->> 'remote_cover_url' as remote_cover_url,
               (album.metadata ->> 'remote_cover_width')::integer as remote_cover_width,
               (album.metadata ->> 'remote_cover_height')::integer as remote_cover_height
        from library.local_albums album
        join library.libraries lib on lib.id = album.library_id
        join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
        where owner.owner_key = 'local-bootstrap-owner'
          and lib.name = 'Local Library' and lib.library_kind = 'local'
          and album.id = any(%(album_ids)s::bigint[])
          and exists (
            select 1 from library.local_tracks track
            join library.local_track_files file on file.track_id = track.id
            join library.library_roots root on root.id = file.library_root_id
              and root.library_id = album.library_id and root.is_active is true
            where track.album_id = album.id and track.library_id = album.library_id
              and file.scan_cache_stale is false
              and file.metadata #>> '{scan_cache,source}' = %(source)s
          );
    """


def _targeted_membership_context_candidates_sql() -> str:
    """Index-driven superset of a watcher pass's membership context.

    The exact identity/physical-root filter that follows evaluates regular
    expressions on every file; alone it read the whole library (44 s on a real
    one) while the pass held the album's save reservation. The identity index
    folds case, spacing and accents, so it never drops an exact match; the
    physical root has its own expression index (migration 0187).

    The ids reach the outer query as an array, so it fetches them by key. As
    ``id in (...)`` the planner misjudged the candidates (16,830 estimated, 231
    found on a 160k-file library) and hash-joined them against a parallel
    sequential scan of every track file: 8-12 s per scan batch.
    """
    from music_app.services.album_local_membership import physical_album_root_sql

    return f"""and library.local_track_files.id = any(array(
          select candidate.id from library.local_track_files candidate
          where candidate.scan_cache_stale is false and candidate.scan_file_entry_is_object is true
            and library.duplicate_identity_text(candidate.scan_file_album_artist) = any(
                  select library.duplicate_identity_text(value) from unnest(%(identity_artists)s::text[]) value)
            and library.duplicate_identity_text(candidate.scan_file_album) = any(
                  select library.duplicate_identity_text(value) from unnest(%(identity_albums)s::text[]) value)
          union
          select candidate.id from library.local_track_files candidate
          where candidate.scan_cache_stale is false
            and {physical_album_root_sql('candidate.private_path')} = any(%(physical_roots)s::text[])
        )) """


def _targeted_membership_context_sql() -> str:
    """The file entries a targeted publication's albums share an identity or physical root with."""
    from music_app.services.album_local_membership import physical_album_root_sql

    return _load_file_entries_sql().replace(
        "order by library.local_track_files.private_path;",
        _targeted_membership_context_candidates_sql()
        + "and (concat_ws(E'\\x1f', "
        "regexp_replace(lower(btrim(coalesce(library.local_track_files.scan_file_album_artist, ''))), '[[:space:]]+', ' ', 'g'), "
        "regexp_replace(lower(btrim(coalesce(library.local_track_files.scan_file_album, ''))), '[[:space:]]+', ' ', 'g')) "
        "= any(%(album_identities)s::text[]) "
        f"or {physical_album_root_sql('library.local_track_files.private_path')} = any(%(physical_roots)s::text[])) "
        "order by library.local_track_files.private_path;",
    )


def _load_file_entry_page_sql() -> str:
    """One keyed page of the full scan cache: %(limit)s files after %(after)s in private-path order.

    The page's limit stands on the walk along the path's index, not on the joined rows: a file the read leaves
    out is one row without its columns, so its page reads no further for it. Each file, and then its track, is
    read in a subquery that cannot be flattened (offset 0) and knows only its id. Left to the planner, a page
    read all files of the roots, whatever the statistics."""
    sql = _load_file_entries_sql()
    select_start = sql.index("        select\n")
    order_start = sql.index("        order by library.local_track_files.private_path;")
    joined = """from library.local_track_files
        join library.local_tracks on library.local_tracks.id = library.local_track_files.track_id
"""
    stored = sql[select_start:order_start]
    assert joined in stored
    stored = stored.replace(joined, """from (
          select * from library.local_track_files where id = walked.id offset 0
        ) local_track_files cross join lateral (
          select * from library.local_tracks where id = local_track_files.track_id offset 0
        ) local_tracks
""").replace("library.local_track_files.", "local_track_files.").replace("library.local_tracks.", "local_tracks.")
    return (
        sql[:select_start].replace("with bootstrap_context as (", "with bootstrap_context as materialized (")
        + """        select walked.private_path as walked_path, stored.* from (
          select id, private_path from library.local_track_files
          where private_path > %(after)s order by private_path limit %(limit)s
        ) walked left join lateral (
"""
        + stored
        + """        offset 0) stored on true
        order by walked.private_path;
"""
    )


def _load_file_entries_sql(
    *, targeted_albums: bool = False, targeted_paths: bool = False, cover_changed_after: bool = False,
    lost_text_candidates: bool = False,
) -> str:
    album_filter = "and library.local_track_files.id = targeted_files.id" if targeted_albums else ""
    if targeted_paths:
        album_filter += " and library.local_track_files.private_path = any(%(paths)s::text[])"
    if lost_text_candidates:
        # 0350's partial index predicate.
        album_filter += (
            " and library.local_track_files.scan_cache_stale is false"
            " and library.local_track_files.scan_file_text_mojibake_candidate is true"
        )
    if cover_changed_after:
        album_filter += (
            " and (library.local_track_files.metadata ->> 'cover_mutation_revision')::bigint"
            " > %(cover_changed_after)s::bigint"
        )
    # A song a bonus-only join put on its main album (album_bonus_joins): the record of the track's album, by
    # album_bonus_joins_main_album_idx, that lists the track (a track is in one record). A read of named albums
    # looks it up per song: planning one more join there costs a tag save about a millisecond, reading it nothing.
    bonus_record = """bonus_joins.library_id = library.local_tracks.library_id
             and bonus_joins.main_album_key = library.local_albums.album_key
             and bonus_joins.state = 'joined'
             and library.local_tracks.id = any(bonus_joins.bonus_track_ids)"""
    if targeted_albums:
        bonus_album_key = f"""(
            select bonus_joins.bonus_album_key from library.album_bonus_joins bonus_joins
            where {bonus_record}
            limit 1)"""
        bonus_join = ""
    else:
        bonus_album_key = "bonus_joins.bonus_album_key"
        bonus_join = f"""        left join library.album_bonus_joins bonus_joins
          on {bonus_record}
"""
    # Every read hydrates an ordered cover selection's primary (_hydrate_ordered_album_cover);
    # only a targeted read carries every album's metadata.
    album_metadata_selection = (
        "library.local_albums.metadata as album_metadata,"
        if targeted_albums
        else "case when jsonb_typeof(library.local_albums.metadata) = 'object'"
        " and library.local_albums.metadata ? 'selected_covers'"
        " then library.local_albums.metadata end as album_metadata,"
    )
    sql = """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select
          library.local_track_files.private_path,
          library.local_albums.id as album_id,
          library.local_albums.album_key,
          album_owner.artist_key as album_owner_key,
          library.local_track_files.file_size_bytes,
          extract(epoch from library.local_track_files.modified_at) as modified_at_epoch,
          library.local_track_files.metadata #> '{scan_cache,file_entry}' as file_entry,
          coalesce(
            nullif(library.library_roots.metadata ->> 'root_id', ''),
            library.local_track_files.metadata ->> 'library_root_id'
          ) as library_root_id,
          coalesce(
            nullif(library.library_roots.metadata ->> 'category', ''),
            nullif(library.library_roots.root_kind, ''),
            library.local_track_files.metadata ->> 'library_root_category'
          ) as library_root_category,
          library.local_tracks.title as track_title,
          library.local_tracks.track_number,
          library.local_tracks.disc_number,
          library.local_tracks.duration_seconds,
          library.local_albums.title as album_title,
          library.local_albums.release_year,
          library.local_albums.cover_path,
          __TARGETED_ALBUM_METADATA_SELECTION__
          library.local_albums.metadata ->> 'album_artist' as album_artist,
          case
            when library.local_albums.metadata ? 'is_compilation'
            then lower(btrim(
              library.local_albums.metadata ->> 'is_compilation'
            )) in ('true', 't', 'yes', 'y', 'on', '1')
            else null
          end as album_is_compilation,
          library.local_albums.metadata ->> 'edition' as edition,
          library.local_albums.metadata ->> 'cover_selection_origin' as cover_selection_origin,
          library.local_albums.metadata ->> 'cover_selection_provenance' as cover_selection_provenance,
          track_artists.name as track_artist,
          __BONUS_ALBUM_KEY__ as album_join_bonus_key
        from library.local_track_files
        join library.local_tracks on library.local_tracks.id = library.local_track_files.track_id
        join bootstrap_context on bootstrap_context.library_id = library.local_tracks.library_id
        join library.library_roots
          on library.library_roots.id = library.local_track_files.library_root_id
         and library.library_roots.library_id = library.local_tracks.library_id
         and library.library_roots.is_active is true
        left join library.local_albums on library.local_albums.id = library.local_tracks.album_id
        left join library.local_artists album_owner on album_owner.id = library.local_albums.artist_id
        left join library.local_artists track_artists on track_artists.id = library.local_tracks.artist_id
        __BONUS_JOIN__
        where library.local_track_files.metadata #>> '{scan_cache,source}' = %(source)s
          and coalesce((library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean, false) is false
          __TARGETED_ALBUM_FILTER__
        order by library.local_track_files.private_path;
    """.replace(
        "__TARGETED_ALBUM_FILTER__", album_filter
    ).replace(
        "__TARGETED_ALBUM_METADATA_SELECTION__", album_metadata_selection
    ).replace(
        "__BONUS_ALBUM_KEY__", bonus_album_key
    ).replace(
        "        __BONUS_JOIN__\n", bonus_join
    )
    if not targeted_albums:
        return sql
    # A targeted read starts from the named albums' files, found by key: each album, then each of its tracks,
    # then each track's files, and then reads each file's row by its id. Every step is a lateral subquery that
    # cannot be flattened (offset 0), so it runs once per outer row through its key, and no plan can trade it
    # for a scan, whatever the tables' statistics. Left to the planner, a library without statistics was
    # read from its root: every file of that root. The library and the album are checked on those files alone:
    # named again per file, the library let the planner read all of its tracks for each file.
    select_start = sql.index("        select\n")
    order_start = sql.index("        order by library.local_track_files.private_path;")
    per_file = sql[select_start:order_start]
    for part, instead in (
        ("        join bootstrap_context on bootstrap_context.library_id = library.local_tracks.library_id\n", ""),
        ("library.library_roots.library_id = library.local_tracks.library_id",
         "library.library_roots.library_id = targeted_files.library_id"),
    ):
        assert per_file.count(part) == 1, part
        per_file = per_file.replace(part, instead)
    return """
        with targeted_files as materialized (
          select files.id, albums.library_id
          from library.local_albums albums
          cross join lateral (
            select tracks.id, tracks.library_id from library.local_tracks tracks
            where tracks.album_id = albums.id offset 0
          ) tracks
          cross join lateral (
            select files.id from library.local_track_files files where files.track_id = tracks.id offset 0
          ) files
          where albums.library_id = """ + _BOOTSTRAP_LIBRARY_ID_SQL + """
            and albums.album_key = """ + _any_of_list_sql("album_keys") + """
            and tracks.library_id = albums.library_id
        )
        select targeted.* from targeted_files cross join lateral (
""" + per_file + """        offset 0) as targeted
        order by targeted.private_path;
"""


def _load_folder_entries_sql() -> str:
    """The stored entries at %(paths)s, each with ``touches_user_covers``; one row without a path when none is stored.
    In no order: sorted or stored first, a whole root's rows are written to disk."""
    entries, _order, _end = _load_file_entries_sql(targeted_paths=True).partition(
        "order by library.local_track_files.private_path;")
    return f"""
        with chosen as materialized (
          select exists({_load_kept_user_covers_sql(by_files=True)}) as touches_user_covers
        )
        select chosen.touches_user_covers, stored.* from chosen left join ({entries}) stored on true;
    """


def _load_targeted_album_file_rows(connection, album_keys) -> list[object]:
    """Every retained file row of the named albums, read by key whatever the tables' statistics."""
    return connection.execute(
        _load_file_entries_sql(targeted_albums=True), {"source": _SOURCE, "album_keys": sorted(album_keys)},
    ).fetchall()


_BOOTSTRAP_LIBRARY_ID_SQL = """(
          select bootstrap_library.id
          from app.bootstrap_owners
          join library.libraries as bootstrap_library
            on bootstrap_library.owner_account_id = app.bootstrap_owners.account_id
           and bootstrap_library.name = 'Local Library'
           and bootstrap_library.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1)"""


def _mark_root_change_pending_sql() -> str:
    return f"""
        update library.libraries
           set metadata = library.libraries.metadata
                 || jsonb_build_object('pending_root_change', %(root_identity)s::text),
               updated_at = now()
         where library.libraries.id = {_BOOTSTRAP_LIBRARY_ID_SQL};
    """


def _load_pending_root_change_sql() -> str:
    return f"""
        select library.libraries.metadata ->> 'pending_root_change' as root_identity
          from library.libraries
         where library.libraries.id = {_BOOTSTRAP_LIBRARY_ID_SQL};
    """


def _clear_pending_root_change_sql() -> str:
    # Only the change this publication covers; a later one still waits.
    return f"""
        update library.libraries
           set metadata = library.libraries.metadata - 'pending_root_change',
               updated_at = now()
         where library.libraries.id = {_BOOTSTRAP_LIBRARY_ID_SQL}
           and library.libraries.metadata ->> 'pending_root_change' = %(root_identity)s;
    """


def _load_cover_inventory_checked_at_sql() -> str:
    return """
        select library.libraries.metadata -> 'cover_inventory_checked_at' as checked_at
        from app.bootstrap_owners
        join library.libraries
          on library.libraries.owner_account_id = app.bootstrap_owners.account_id
         and library.libraries.name = 'Local Library'
         and library.libraries.library_kind = 'local'
        where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
        limit 1;
    """


def _save_scan_snapshot_sql(*, record_cover_check: bool = False, merge: bool = False) -> str:
    # Merged per root and beside scan_cache: a root change, or a scan that could not read a root, keeps its time.
    cover_check = """
               || jsonb_build_object('cover_inventory_checked_at',
                    coalesce(library.libraries.metadata -> 'cover_inventory_checked_at', '{}'::jsonb)
                    || %(cover_inventory_checked_at)s::jsonb)""" if record_cover_check else ""
    # A quick scan records only its own fields; the stored relation metadata stays as the publications left it.
    scan_cache = (
        "coalesce(library.libraries.metadata -> 'scan_cache', '{}'::jsonb) || %(scan_cache)s::jsonb"
        if merge else "%(scan_cache)s::jsonb"
    )
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        update library.libraries
           -- 0312: the relation views live only in their indexed rows; no writer keeps a copy here.
           set metadata = library.libraries.metadata
                 || jsonb_build_object('scan_cache', ({scan_cache}) - 'relation_views'){cover_check},
               updated_at = now()
        from bootstrap_context
        where library.libraries.id = bootstrap_context.library_id;
    """


def _upsert_local_artist_sql(*, preserve_existing_identity: bool = False) -> str:
    # A track edit ensures artist references exist; it does not rename or
    # normalize the shared artist record for every other album using it.
    identity_update = "" if preserve_existing_identity else "name = excluded.name, sort_name = excluded.sort_name,"
    # Unchanged artists are not rewritten: every rewrite fires the gallery and
    # relation triggers and adds index entries, and a full scan sends them all.
    identity_columns = "" if preserve_existing_identity else "library.local_artists.name, library.local_artists.sort_name,"
    incoming_identity = "" if preserve_existing_identity else "excluded.name, excluded.sort_name,"
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)
        select bootstrap_context.library_id, %(artist_key)s, %(name)s, %(sort_name)s, %(metadata)s::jsonb
        from bootstrap_context
        on conflict (library_id, artist_key) do update
          set {identity_update}
              last_seen_at = now(),
              metadata = library.local_artists.metadata || excluded.metadata
          where ({identity_columns} library.local_artists.metadata)
            is distinct from ({incoming_identity} library.local_artists.metadata || excluded.metadata);
    """


def _has_ordered_cover_selection_sql(metadata: str) -> str:
    return f"coalesce((jsonb_typeof({metadata}) = 'object' and {metadata} ? 'selected_covers'), false)"


def _scan_owned_metadata_sql(metadata: str) -> str:
    """Scan input cannot manufacture or overwrite an ordered selection receipt."""
    fields = ', '.join(repr(field) for field in _ORDERED_COVER_METADATA_FIELDS)
    return f"case when jsonb_typeof({metadata}) = 'object' then {metadata} - array[{fields}]::text[] else {metadata} end"


def _inherited_cover_repair_guard_sql(existing_album: str, incoming_metadata: str) -> str:
    return f"""coalesce((
        {incoming_metadata} -> 'cover_selection_repair_previous' is not null
        and not {_has_ordered_cover_selection_sql(existing_album + ".metadata")}
        and coalesce({existing_album}.metadata ->> 'cover_selection_provenance', '') <> 'explicit'
        and {existing_album}.cover_path = {incoming_metadata} #>> '{{cover_selection_repair_previous,cover_path}}'
        and coalesce({existing_album}.metadata ->> 'cover_revision', '') = coalesce({incoming_metadata} #>> '{{cover_selection_repair_previous,cover_revision}}', '')
        and coalesce({existing_album}.metadata ->> 'cover_selection_origin', '') = coalesce({incoming_metadata} #>> '{{cover_selection_repair_previous,cover_selection_origin}}', '')
    ), false)"""


def _user_cover_follows_its_file_sql(existing_album: str, incoming_cover_path: str, incoming_metadata: str) -> str:
    """True when a kept user choice must follow the very file it recorded (KNOWN-STALE-COVER-PATH).

    Proof: the incoming cover, found in the album's own folders, holds exactly the bytes the
    album recorded as its choice (cover_revision). It is followed only when the stored path was
    lost or lies in a folder that does not hold the incoming file, as after the album's tracks
    and chosen file moved; a choice beside the disc folders, or another copy next to it, stays.
    Nothing else is inferred: without this proof the stored choice is kept as it is.
    """
    def folder_key(path: str) -> str:
        return f"lower(replace({path}, E'\\\\', '/'))"

    stored_folder = f"regexp_replace({folder_key(existing_album + '.cover_path')}, '/[^/]*$', '')"
    return f"""coalesce((
                nullif({existing_album}.metadata ->> 'remote_cover_url', '') is null
                and nullif({existing_album}.metadata ->> 'cover_revision', '') = {incoming_metadata} ->> 'cover_revision'
                and nullif({incoming_cover_path}, '') is not null
                and ({existing_album}.cover_path is null
                     or not starts_with({folder_key(incoming_cover_path)}, {stored_folder} || '/'))
              ), false)"""


def _kept_user_cover_path_sql(existing_album: str, incoming_cover_path: str, incoming_metadata: str) -> str:
    """A kept user choice keeps its path unless it must follow its recorded file."""
    follows = _user_cover_follows_its_file_sql(existing_album, incoming_cover_path, incoming_metadata)
    return f"case when {follows} then {incoming_cover_path} else {existing_album}.cover_path end"


def _ordered_primary_follows_its_file_sql(existing_album: str, incoming_cover_path: str, incoming_metadata: str) -> str:
    """An ordered selection's local primary follows its recorded file under the same proof.

    Only a primary that is the album's cover_path moves, and never onto a path the
    selection already lists (each saved source stays unique). A primary withheld as absent
    (no cover_path) comes back the same way, at its own path or a new one.
    """
    covers = f"{existing_album}.metadata -> 'selected_covers'"
    listed = f"{covers} @> jsonb_build_array(jsonb_build_object('path', {incoming_cover_path}::text))"
    return f"""coalesce((
                {covers} -> 0 ->> 'kind' = 'local'
                and case when {existing_album}.cover_path is null
                  then {covers} -> 0 ->> 'path' = {incoming_cover_path} or not {listed}
                  else {covers} -> 0 ->> 'path' = {existing_album}.cover_path and not {listed} end
                and {_user_cover_follows_its_file_sql(existing_album, incoming_cover_path, incoming_metadata)}
              ), false)"""


def _ordered_cover_path_sql(existing_album: str, incoming_cover_path: str, incoming_metadata: str) -> str:
    follows = _ordered_primary_follows_its_file_sql(existing_album, incoming_cover_path, incoming_metadata)
    return f"case when {follows} then {incoming_cover_path} else {existing_album}.cover_path end"


def _followed_cover_metadata_sql(existing_album: str, incoming_cover_path: str, incoming_metadata: str) -> str:
    """The album's metadata with the saved source of a followed cover moved along with its path:
    an ordered primary, or the local source a legacy selection recorded for that same file."""
    ordered = _ordered_primary_follows_its_file_sql(existing_album, incoming_cover_path, incoming_metadata)
    follows = _user_cover_follows_its_file_sql(existing_album, incoming_cover_path, incoming_metadata)
    path = f"to_jsonb({incoming_cover_path}::text)"
    return f"""case
                when {ordered}
                then jsonb_set({existing_album}.metadata, '{{selected_covers,0,path}}', {path})
                when not {_has_ordered_cover_selection_sql(existing_album + ".metadata")} and {follows}
                 and {existing_album}.metadata ->> 'selected_local_cover_source_path' = {existing_album}.cover_path
                then jsonb_set({existing_album}.metadata, '{{selected_local_cover_source_path}}', {path})
                else {existing_album}.metadata end"""


_USER_COVER_BATCH = 100


def _load_kept_user_covers_sql(*, by_files: bool = False, batched: bool = False) -> str:
    """These albums' kept local user choices (ordered, or a legacy user selection) that name a file, shown or absent.
    ``by_files``: of the albums that hold a file at one of these paths or in one of these folders, with the paths of
    the album's live files. ``batched``: the next %(batch)s of them after album %(after)s."""
    touched, chosen, live_paths = "", "album.album_key = any(%(album_keys)s::text[])", ""
    if by_files:
        touched = f"""
        with touched as materialized (
          select track.album_id
          from library.local_track_files file join library.local_tracks track on track.id = file.track_id
          where file.private_path = any(%(touched_paths)s::text[])
          union
          select track.album_id
          from unnest(%(lower_bounds)s::text[], %(upper_bounds)s::text[]) as subtree(lower_bound, upper_bound)
          {_FILES_IN_RANGE.format(ranges="subtree")}
          join library.local_tracks track on track.id = file.track_id
        )"""
        chosen = "album.id = any(array(select touched.album_id from touched))"
        live_paths = """,
               array(select files.private_path from library.local_tracks tracks
                     join library.local_track_files files on files.track_id = tracks.id
                     where tracks.album_id = album.id and files.scan_cache_stale is false) as live_paths"""
    batch_filter, next_batch = (
        ("and album.id > %(after)s", "order by album.id limit %(batch)s") if batched else ("", "order by album.id"))
    return f"""{touched}
        select album.id, album.album_key, album.cover_path, album.metadata ->> 'cover_revision' as cover_revision,
               album.metadata -> 'selected_covers' as selected_covers,
               album.metadata -> 'absent_cover' as absent_cover,
               album.metadata -> 'followed_cover' as followed_cover{live_paths}
        from library.local_albums album
        join library.libraries lib on lib.id = album.library_id
        join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
        where owner.owner_key = 'local-bootstrap-owner'
          and lib.name = 'Local Library' and lib.library_kind = 'local'
          and {chosen}
          and nullif(album.metadata ->> 'remote_cover_url', '') is null
          and case when {_has_ordered_cover_selection_sql("album.metadata")}
            then album.metadata -> 'selected_covers' -> 0 ->> 'kind' = 'local'
            else album.metadata ->> 'cover_selection_origin' = 'user'
              and (nullif(album.cover_path, '') is not null or album.metadata ? 'absent_cover') end
          {batch_filter}
        {next_batch}
    """


def _keeps_local_user_cover_choice(metadata: object) -> bool:
    """The stored album metadata records a kept local user choice (as _load_kept_user_covers_sql selects)."""
    if not isinstance(metadata, Mapping) or metadata.get("remote_cover_url"):
        return False
    covers = metadata.get("selected_covers")
    if "selected_covers" in metadata:
        return isinstance(covers, list) and bool(covers) and isinstance(covers[0], Mapping) and covers[0].get("kind") == "local"
    return metadata.get("cover_selection_origin") == "user"


def _settle_user_covers_sql() -> str:
    """Point these albums at their chosen file, or show no picture. The choice (origin, revision, selection) stays
    the user's either way. An absent cover leaves its path and stored size in ``absent_cover``, where the next
    publication finds it again; a cover that is shown takes the size of those same bytes back. One that followed its
    file keeps that file's date and size in ``followed_cover`` for the next publication's proof."""
    size = "array['local_cover_width', 'local_cover_height']::text[]"
    path = "to_jsonb(settled.cover_path)"
    return f"""
        update library.local_albums album
        set cover_path = settled.cover_path,
            metadata = case when settled.cover_path is null
              then (album.metadata - {size} - 'followed_cover')
                || jsonb_build_object('absent_cover', jsonb_strip_nulls(jsonb_build_object(
                     'path', settled.recorded_path, 'cover_revision', settled.cover_revision,
                     'local_cover_width', album.metadata -> 'local_cover_width',
                     'local_cover_height', album.metadata -> 'local_cover_height')))
              else (case
                      when {_has_ordered_cover_selection_sql("album.metadata")}
                      then case when album.metadata #>> '{{selected_covers,0,path}}' = settled.recorded_path
                        then jsonb_set(album.metadata, '{{selected_covers,0,path}}', {path}) else album.metadata end
                      when album.metadata ->> 'selected_local_cover_source_path' = settled.recorded_path
                      then jsonb_set(album.metadata, '{{selected_local_cover_source_path}}', {path})
                      else album.metadata end - array['absent_cover', 'followed_cover']::text[])
                || case when settled.file_date is null then '{{}}'::jsonb
                     else jsonb_build_object('followed_cover', jsonb_build_object(
                       'path', settled.cover_path, 'cover_revision', settled.cover_revision,
                       'date', settled.file_date, 'size', settled.file_size)) end
                || case when album.metadata #>> '{{absent_cover,cover_revision}}' = settled.cover_revision
                        and nullif(album.metadata ->> 'local_cover_width', '') is null
                     then (album.metadata -> 'absent_cover') - array['path', 'cover_revision']::text[]
                     else '{{}}'::jsonb end
                || jsonb_strip_nulls(jsonb_build_object('local_cover_width', settled.local_cover_width,
                                                        'local_cover_height', settled.local_cover_height))
              end
        from jsonb_to_recordset(%(albums)s::jsonb) as settled(
          album_id bigint, shown_path text, recorded_path text, cover_path text, cover_revision text,
          local_cover_width integer, local_cover_height integer, file_date bigint, file_size bigint)
        where album.id = any(%(album_ids)s::bigint[])  -- the planner can count these, not the rows in the JSON
          and album.id = settled.album_id and album.cover_path is not distinct from settled.shown_path
          and coalesce(album.metadata ->> 'cover_revision', '') = settled.cover_revision
        returning album.id
    """


def _write_settled_covers(connection, settled: list[Mapping[str, object]]) -> list[int]:
    """The albums changed; the scan entries of their tracks show the album's cover too."""
    album_ids = [int(_row_mapping(row)["id"]) for row in connection.execute(
        _settle_user_covers_sql(),
        {"albums": _jsonb([dict(change) for change in settled]), "album_ids": [change["album_id"] for change in settled]},
    ).fetchall()]
    if album_ids:
        connection.execute(_synchronize_album_cover_file_entries_sql(by_album_ids=True), {"album_ids": album_ids})
    return album_ids


def return_user_cover(connection, settled: Mapping[str, object], proven: tuple[int, int]) -> bool:
    """Outside a publication: show one emptied choice at the file that holds its bytes, as a cover write does.
    False when the album's cover or choice, or the file since it was ``proven`` (its date and size), changed. The
    caller commits."""
    connection.execute(_inventory_publication_advisory_lock_sql(caller="cover_write"))
    try:
        if file_stamp(str(settled["cover_path"])) != proven:
            return False
    except OSError:
        return False
    album_ids = _write_settled_covers(connection, [settled])
    if album_ids:
        connection.execute(_increment_cover_mutation_revision_sql())
        record_album_cover_changes(connection, album_ids)
    return bool(album_ids)


def _load_library_root_paths(connection) -> list[str]:
    return [str(_row_mapping(row)["root_path"]) for row in connection.execute("""
        select root.root_path
        from library.library_roots root
        join library.libraries lib on lib.id = root.library_id
        join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
        where owner.owner_key = 'local-bootstrap-owner'
          and lib.name = 'Local Library' and lib.library_kind = 'local'
    """).fetchall()]


def _settled_user_cover(
    row: Mapping[str, object], track_paths: Iterable[str], disk: ChosenCoverDisk,
) -> dict[str, object] | None:
    """What must change on a kept local choice after looking at the disk, or None."""
    revision, shown = str(row.get("cover_revision") or ""), str(row.get("cover_path") or "")
    ordered = row["selected_covers"] if isinstance(row.get("selected_covers"), list) else []
    recorded = shown or (str(ordered[0].get("path") or "") if ordered else absent_cover_path(row))
    if not recorded:
        return None
    settled = {"album_id": int(row["id"]), "shown_path": row.get("cover_path"), "recorded_path": recorded,
               "cover_revision": revision}
    if shown:
        own_folders = {folder(path) for path in track_paths for folder in (physical_album_folder, physical_album_root)}
        followed = followed_cover_stamp(row)
        # The songs' own folder vouches for the picture, unless it was replaced as the choice followed it there.
        vouched = physical_album_folder(shown) in own_folders and (followed is None or disk.holds(shown, followed))
        if not disk.is_gone(Path(shown), "" if vouched else revision):
            found_again = followed is not None and disk.stamps.get(str(Path(shown))) is not None
            return {**settled, "cover_path": shown} if row.get("absent_cover") or found_again else None
    elsewhere = {shown, *(str(cover.get("path") or "") for cover in ordered[1:])}
    places = dict.fromkeys([recorded, *map(str, own_cover_places(Path(recorded).name, track_paths))])
    found = disk.find([place for place in places if place not in elsewhere], revision)
    if found is None and not shown:
        return None  # still absent
    return {**settled, "cover_path": found}


def _track_paths_by_album(track_rows: Iterable[Mapping[str, object]]) -> dict[str, list[str]]:
    paths: dict[str, list[str]] = {}
    for row in track_rows:
        if row.get("album_key"):
            paths.setdefault(str(row["album_key"]), []).append(str(row["track_key"]))
    return paths


def _user_cover_batch(
    connection, after: int, *, params: Mapping[str, object], by_files: bool = False,
) -> list[dict[str, object]]:
    return [_row_mapping(row) for row in connection.execute(
        _load_kept_user_covers_sql(by_files=by_files, batched=True),
        {**params, "after": after, "batch": _USER_COVER_BATCH},
    ).fetchall()]


def _prove_user_covers(
    read_batch: Callable[[int], list[dict[str, object]]],
    track_paths_of: Callable[[Mapping[str, object]], Iterable[str]],
    load_library_roots: Callable[[], Iterable[str]],
    stop: Callable[[], bool] = runtime_shutdown_requested,
    pictures: dict[str, PictureRead] | None = None,
) -> dict[int, CoverProof]:
    """Before the publication's lock: where each of the user's choices is now, one album and one picture at a time.
    ``read_batch`` gives the next choices after an album id, and leaves no transaction open.

    A user's chosen picture that is no longer at its stored path follows its file into the album's own folder, or is
    proven gone; an absent one returns once its file is back. Only a file that holds exactly the recorded bytes is
    followed or shown again. One stat per choice while it is there. A file outside the album's own folders (or those
    beside its disc folders) must also still hold the recorded bytes (one read), or another album's picture would
    show. One that is gone is looked for at its old path and, by its name, in the album's own folders: one stat each,
    and one read of a file found there. ChosenCoverDisk bounds what a missing folder or a silent root costs.
    An album none of whose songs is known to be anywhere has no folder to look in and gets no proof.

    At the end each file a change rests on is compared once more, date and size: one changed meanwhile changes
    nothing. The lock is taken next, and under it the disk is not asked again."""
    disk, proofs, rests_on, after = ChosenCoverDisk(load_library_roots, pictures), {}, {}, 0
    while rows := read_batch(after):
        for row in rows:
            if stop():
                return {}
            if track_paths := track_paths_of(row):
                album_id, change = int(row["id"]), _settled_user_cover(row, track_paths, disk)
                proofs[album_id] = CoverProof(choice_state(row), change)
                if change:
                    path = str(Path(str(change["cover_path"] or change["shown_path"])))
                    rests_on[album_id] = path, disk.stamps.get(path)
        if len(rows) < _USER_COVER_BATCH:
            break
        after = int(rows[-1]["id"])
    disk.ask_again()
    for album_id, (path, stamp) in rests_on.items():
        if stop():
            return {}
        proof = proofs[album_id]
        if not disk.holds(path, stamp):
            proofs[album_id] = CoverProof(proof.state, None)
        elif stamp and proof.change["cover_path"] != proof.change["shown_path"]:
            proof.change.update(file_date=stamp[0], file_size=stamp[1])
    return proofs


def _prove_covers_of_snapshot(
    connection, track_paths_by_album: Mapping[str, Iterable[str]], cancellation: Any,
    pictures: dict[str, PictureRead] | None = None,
) -> dict[int, CoverProof]:
    """The proofs a snapshot's publication needs, on its own connection before its lock. Each transaction ends before
    the disk is asked, so none stays open while a drive answers."""
    album_keys = sorted(track_paths_by_album)

    def read_batch(after: int) -> list[dict[str, object]]:
        rows = _user_cover_batch(connection, after, params={"album_keys": album_keys}) if album_keys else []
        if rows:
            connection.commit()
        return rows

    def library_roots() -> list[str]:
        roots = _load_library_root_paths(connection)
        connection.commit()
        return roots

    def stop() -> bool:
        cancellation.check()
        return runtime_shutdown_requested()

    return _prove_user_covers(
        read_batch, lambda row: track_paths_by_album[str(row["album_key"])], library_roots, stop, pictures)


def _provable_change(proof: CoverProof, track_paths: Iterable[str]) -> dict[str, object] | None:
    """The proof's change when it still counts: the album's folders, as the publication knows them, hold the file
    it follows."""
    change = proof.change
    if change is None:
        return None
    found = change["cover_path"]
    if found and found not in (change["recorded_path"], *map(str, own_cover_places(Path(str(found)).name, track_paths))):
        return None
    return change


# A user's save waits while a publication holds the lock, so it asks the disk about this many files at most.
_COVER_CHECKS_UNDER_LOCK = 20


def _settle_user_covers(
    connection, track_paths_by_album: Mapping[str, Iterable[str]], proofs: Mapping[int, CoverProof] | None,
    *, folders_answered: bool = False,
) -> None:
    """Under the publication's lock: point the user's choices of these albums at their file, or show them as absent:
    no picture, the user's ownership kept, and Problematic Files lists the album as Missing cover art through the
    album row's journal mark.

    A user's save waits for this lock, so no folder is listed and no picture read here, and a proof is compared with
    the album's stored choice alone. The disk is asked, one stat each and _COVER_CHECKS_UNDER_LOCK at most, only
    about a choice the user changed since its proof, or for a caller that proves nothing (``proofs`` None: a save or
    a removal, about the albums it wrote). Such a choice is shown as absent when its file is plainly missing
    (``folders_answered``: the caller knows that its folder was reachable). Every other choice stays as it is until
    a later pass proves it."""
    if not track_paths_by_album:
        return
    settled, checks_left = [], _COVER_CHECKS_UNDER_LOCK
    for raw_row in connection.execute(
        _load_kept_user_covers_sql(), {"album_keys": sorted(track_paths_by_album)},
    ).fetchall():
        row = _row_mapping(raw_row)
        proof, shown = proofs.get(int(row["id"])) if proofs is not None else None, row.get("cover_path")
        if proof is not None and proof.state == choice_state(row):
            if change := _provable_change(proof, track_paths_by_album[str(row["album_key"])]):
                settled.append(change)
        elif shown and checks_left and (proof is not None or proofs is None):
            checks_left -= 1
            if is_plainly_missing(str(shown), folder_answered=folders_answered):
                settled.append({"album_id": int(row["id"]), "shown_path": shown, "recorded_path": shown,
                                "cover_path": None, "cover_revision": str(row.get("cover_revision") or "")})
    if settled:
        _write_settled_covers(connection, settled)


def _upsert_local_album_sql(
    *, preserve_existing_cover_authority: bool = True
) -> str:
    inherited_repair_guard = _inherited_cover_repair_guard_sql("library.local_albums", "excluded.metadata")
    kept_user_cover_path = _kept_user_cover_path_sql("library.local_albums", "excluded.cover_path", "excluded.metadata")
    ordered_cover_path = _ordered_cover_path_sql("library.local_albums", "excluded.cover_path", "excluded.metadata")
    followed_metadata = _followed_cover_metadata_sql("library.local_albums", "excluded.cover_path", "excluded.metadata")
    ordered_guard = _has_ordered_cover_selection_sql("library.local_albums.metadata")
    legacy_guard = (
        "library.local_albums.metadata ->> 'cover_selection_origin' = 'user' "
        f"and not {inherited_repair_guard}"
        if preserve_existing_cover_authority else "false"
    )
    cover_path_update = f"""case
                when {ordered_guard}
                then {ordered_cover_path}
                when {legacy_guard}
                then {kept_user_cover_path}
                else excluded.cover_path
              end"""
    protected_fields = ', '.join(repr(field) for field in ("cover_path", *_ALBUM_COVER_METADATA_FIELDS))
    legacy_metadata_guard = (
        f"when {legacy_guard} then excluded.metadata - array["
        + ', '.join(repr(field) for field in _ALBUM_COVER_METADATA_FIELDS)
        + "]::text[]"
        if preserve_existing_cover_authority else ""
    )
    metadata_update = f"""{followed_metadata} || case
                when {ordered_guard} then case
                  when jsonb_typeof(excluded.metadata) = 'object'
                  then excluded.metadata - array[{protected_fields}]::text[]
                  else '{{}}'::jsonb end
                {legacy_metadata_guard}
                else excluded.metadata
              end"""
    release_year_update = """case
                when nullif(library.local_albums.metadata ->> 'release_date', '') is not null
                then library.local_albums.release_year
                else excluded.release_year
              end"""
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        artist_match as (
          select library.local_artists.id
          from library.local_artists
          join bootstrap_context on bootstrap_context.library_id = library.local_artists.library_id
          where library.local_artists.artist_key = %(artist_key)s
          limit 1
        )
        insert into library.local_albums (
          library_id, artist_id, album_key, title, release_year, cover_path, metadata
        )
        select
          bootstrap_context.library_id,
          (select id from artist_match),
          %(album_key)s,
          %(title)s,
          %(release_year)s,
          %(cover_path)s,
          {_scan_owned_metadata_sql("%(metadata)s::jsonb")}
        from bootstrap_context
        on conflict (library_id, album_key) do update
          set artist_id = excluded.artist_id,
              title = excluded.title,
              release_year = {release_year_update},
              cover_path = {cover_path_update},
              last_seen_at = now(),
              metadata = {metadata_update}
          -- An unchanged album is not rewritten, so it fires no row triggers.
          where (
            library.local_albums.artist_id, library.local_albums.title,
            library.local_albums.release_year, library.local_albums.cover_path,
            library.local_albums.metadata
          ) is distinct from (
            excluded.artist_id, excluded.title, {release_year_update},
            {cover_path_update}, {metadata_update}
          );
    """


def _name_moved_covers(album_rows: Iterable[dict[str, object]], places: Mapping[tuple[str, str], str]) -> None:
    """``places`` as in MovedCovers: an album built from entries that name its cover's old place gets the new one."""
    for row in album_rows if places else ():
        old_place = str(row.get("cover_path") or "")
        row["cover_path"] = places.get((str(row["album_key"]), old_place), row.get("cover_path"))


def _publish_album_credits(
    connection, build_albums, separate_release_keys, album_keys, *, with_cover_and_year,
    cover_proofs: Mapping[int, CoverProof] | None = None, folders_answered: bool = False,
    moved_covers: Mapping[tuple[str, str], str] = {},
):
    """Replace each album's scan-owned credits (its member and featured artists) from all of its
    retained active members, not just the paths a watcher event or a save named: a logical album
    can span containers and roots. An entirely missing album keeps its historical credits.

    ``with_cover_and_year`` also republishes the album's cover and year from those members.
    Returns the published albums."""
    files_by_album: dict[str, dict[str, dict[str, object]]] = {}
    owner_keys: dict[str, str] = {}
    user_choice_keys: set[str] = set()
    if album_keys:
        for raw_row in _load_targeted_album_file_rows(connection, album_keys):
            row = _row_mapping(raw_row)
            file_entry = _targeted_surviving_file_entry(row)
            if file_entry is None:
                continue
            files_by_album.setdefault(str(row["album_key"]), {})[str(row["private_path"])] = file_entry
            owner_keys[str(row["album_key"])] = str(row.get("album_owner_key") or "")
            if _keeps_local_user_cover_choice(row.get("album_metadata")):
                user_choice_keys.add(str(row["album_key"]))
    if not files_by_album:
        return []
    featured_artist_rows = []
    aggregate_rows = []
    published_albums = []
    for album_key, complete_cache in files_by_album.items():
        complete_albums = build_albums(
            _file_cache_with_inferred_blank_album_memberships(complete_cache), separate_release_keys,
        )
        published_albums.extend(complete_albums)
        complete_artists, complete_album_rows, complete_featured, _, _ = _inventory_rows_from_albums(complete_cache, complete_albums)
        _execute_pipeline_batches(
            connection, _upsert_local_artist_sql(preserve_existing_identity=True), complete_artists,
        )
        artist_names = {row["artist_key"]: row["name"] for row in complete_artists}
        credit_metadata = {
            "artists": _deduped_artist_names([
                name for album in complete_albums
                for name in (getattr(album, "artists", []) or [])
            ]),
            "featured_artists": _deduped_artist_names([
                artist_names[row["artist_key"]]
                for row in complete_featured
                if row["artist_key"] != owner_keys[album_key]
                and row["artist_key"] in artist_names
            ]),
            "is_compilation": any(bool(getattr(album, "is_compilation", False)) for album in complete_albums),
            "root_provenance": summarize_root_provenance_payloads([
                build_root_provenance_payload(entry.get("library_root_id"), entry.get("library_root_category"))
                for entry in complete_cache.values()
            ]),
        }
        aggregate_row = {"album_key": album_key, "metadata": _jsonb(credit_metadata)}
        if with_cover_and_year:
            cover_row = next(
                (row for row in complete_album_rows if row["cover_path"]),
                complete_album_rows[0] if complete_album_rows else {},
            )
            cover_metadata = _jsonb_compatible(cover_row.get("metadata") or {})
            aggregate_row.update({
                "release_year": next((row["release_year"] for row in complete_album_rows if row.get("release_year") is not None), None),
                "cover_path": cover_row.get("cover_path"),
                "cover_metadata": _jsonb({
                    field: cover_metadata.get(field)
                    for field in _ALBUM_COVER_METADATA_FIELDS
                    if field != "cover_selection_repair_previous" or field in cover_metadata
                }),
            })
        aggregate_rows.append(aggregate_row)
        for featured_row in complete_featured:
            featured_row["album_key"] = album_key
            if featured_row["featured_kind"] == "owner" and owner_keys[album_key]:
                featured_row["artist_key"] = owner_keys[album_key]
        featured_artist_rows.extend(complete_featured)
    _name_moved_covers(aggregate_rows if with_cover_and_year else (), moved_covers)
    _execute_pipeline_batches(
        connection,
        _update_targeted_album_aggregate_sql() if with_cover_and_year else _update_album_credit_metadata_sql(),
        aggregate_rows,
    )
    if with_cover_and_year:
        _settle_user_covers(connection, {key: list(files_by_album[key]) for key in user_choice_keys}, cover_proofs,
                            folders_answered=folders_answered)
    _execute_pipeline_batches(connection, _upsert_local_album_featured_artist_sql(), featured_artist_rows)
    connection.execute(
        _synchronize_targeted_local_album_featured_artists_sql(),
        {
            "affected_album_keys": sorted(files_by_album),
            "current_featured_rows": _jsonb([
                {"album_key": row["album_key"], "artist_key": row["artist_key"], "featured_kind": row["featured_kind"]}
                for row in featured_artist_rows
            ]),
            "synchronized_sources": _SYNCHRONIZED_FEATURED_ARTIST_SOURCES,
        },
    )
    return published_albums


def _retired_album_keys(connection, album_keys_by_id: Mapping[int, str], song_origins=()) -> list[str]:
    """The keys of these albums that hold no track after the save: it moved every track out, or an
    album merge deleted the row. Open pages drop their cards (EDIT-TAGS-REMIX-01).

    ``song_origins`` (remember_song_origins' moves): the same statement keeps where those songs came from, for
    the albums among them that still hold a track."""
    album_ids = sorted(album_id for album_id, key in album_keys_by_id.items() if album_id and key)
    if not album_ids:
        remember_song_origins(connection, song_origins)
        return []
    origins = song_origin_parameters(song_origins)
    rows = connection.execute(
        (f"with {SONG_ORIGIN_CTES}" if origins else "") + """
        select candidate.album_id
        from unnest(%(album_ids)s::bigint[]) as candidate(album_id)
        where not exists (
          select 1 from library.local_tracks tracks where tracks.album_id = candidate.album_id
        )
        """,
        {"album_ids": album_ids, **origins},
    ).fetchall()
    return sorted(album_keys_by_id[int(_row_mapping(row)["album_id"])] for row in rows)


def _structural_edit_album_keys(connection, album_ids, paths) -> set[str]:
    """The current keys of a structural edit's source and destination albums and of the
    albums its tracks now belong to (an album merge can move them again)."""
    return {
        str(_row_mapping(row)["album_key"])
        for row in connection.execute(
            """
            select albums.album_key
            from library.local_albums albums
            where albums.id = any(%(album_ids)s::bigint[])
            union
            select albums.album_key
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_albums albums on albums.id = tracks.album_id
            where files.private_path = any(%(paths)s::text[])
            """,
            {"album_ids": [album_id for album_id in album_ids if album_id], "paths": sorted(paths)},
        ).fetchall()
    }


def _update_album_credit_metadata_sql() -> str:
    return """
        update library.local_albums as album
        set metadata = album.metadata || %(metadata)s
        from library.libraries as owned_library, app.bootstrap_owners as owner
        where album.library_id = owned_library.id
          and owned_library.owner_account_id = owner.account_id
          and owned_library.name = 'Local Library'
          and owned_library.library_kind = 'local'
          and owner.owner_key = 'local-bootstrap-owner'
          and album.album_key = %(album_key)s;
    """


def _update_targeted_album_aggregate_sql() -> str:
    inherited_repair_guard = _inherited_cover_repair_guard_sql("album", "(%(cover_metadata)s::jsonb)")
    kept_user_cover_path = _kept_user_cover_path_sql("album", "%(cover_path)s", "(%(cover_metadata)s::jsonb)")
    ordered_cover_path = _ordered_cover_path_sql("album", "%(cover_path)s", "(%(cover_metadata)s::jsonb)")
    followed_metadata = _followed_cover_metadata_sql("album", "%(cover_path)s", "(%(cover_metadata)s::jsonb)")
    ordered_guard = _has_ordered_cover_selection_sql("album.metadata")
    protected_fields = ', '.join(repr(field) for field in (
        "cover_path", *_ALBUM_COVER_METADATA_FIELDS, *_ORDERED_COVER_METADATA_FIELDS,
    ))
    return f"""
        update library.local_albums as album
        set release_year = case
              when nullif(album.metadata ->> 'release_date', '') is not null
              then album.release_year else %(release_year)s end,
            cover_path = case
              when {ordered_guard} then {ordered_cover_path}
              when album.metadata ->> 'cover_selection_origin' = 'user' and not {inherited_repair_guard}
              then {kept_user_cover_path} else %(cover_path)s end,
            metadata = {followed_metadata} || case
              when {ordered_guard} then case
                when jsonb_typeof(%(metadata)s::jsonb) = 'object'
                then %(metadata)s::jsonb - array[{protected_fields}]::text[]
                else '{{}}'::jsonb end
              else {_scan_owned_metadata_sql("%(metadata)s::jsonb")} end || case
              when {ordered_guard} or (album.metadata ->> 'cover_selection_origin' = 'user' and not {inherited_repair_guard})
              then '{{}}'::jsonb else {_scan_owned_metadata_sql('%(cover_metadata)s::jsonb')} end
        from library.libraries as owned_library, app.bootstrap_owners as owner
        where album.library_id = owned_library.id
          and owned_library.owner_account_id = owner.account_id
          and owned_library.name = 'Local Library'
          and owned_library.library_kind = 'local'
          and owner.owner_key = 'local-bootstrap-owner'
          and album.album_key = %(album_key)s;
    """


def _folder_ranges(subtrees: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Each (root id, folder) as the byte ranges of its raw paths in each separator spelling: '/' + 1 is '0' and
    '\\' + 1 is ']'. The 0372 pattern-ops index answers `~>=~` / `~<~` bounds whatever the collation, and as base
    rows of an `unnest` each drives its own scan of that index (see `_FILES_IN_RANGE`); the exact normalized
    test filters each. Two spellings cover every stored path: each writer stores the `str` of a `Path` (the scan,
    the targeted reconcile, the watcher, a move), which spells every separator the platform's way, so no
    private_path mixes them."""
    ranges: dict[str, list[str]] = {"root_ids": [], "folders": [], "lower_bounds": [], "upper_bounds": []}
    for root_id, path in subtrees:
        folder = str(path).replace("\\", "/").rstrip("/")
        for spelled, separator, after in ((folder, "/", "0"), (folder.replace("/", "\\"), "\\", "]")):
            ranges["root_ids"].append(str(root_id))
            ranges["folders"].append(folder)
            ranges["lower_bounds"].append(spelled + separator)
            ranges["upper_bounds"].append(spelled + after)
    return ranges


# The files of one path range, read through the 0372 index. Joined directly, the planner scans every file once for
# all the ranges, since it cannot size a range it learns only at run time; offset 0 keeps a keyed scan per range.
_FILES_IN_RANGE = """cross join lateral (
          select * from library.local_track_files as ranged
          where ranged.private_path ~>=~ {ranges}.lower_bound and ranged.private_path ~<~ {ranges}.upper_bound
          offset 0
        ) as file"""


def _subtree_track_paths_params(subtrees: Iterable[tuple[str, str]]) -> dict[str, object]:
    """Parameters of `_load_targeted_subtree_track_paths_sql` for (root id, folder) pairs."""
    return {**_folder_ranges(subtrees), "source": _SOURCE}


def _load_targeted_subtree_track_paths_sql(*, absent: bool = False) -> str:
    """The stored files of the folders; ``absent``: only those not in %(present_paths)s, with how they are marked."""
    marks = """, file.scan_cache_stale, file.metadata #>> '{scan_cache,missing_reason}' as missing_reason,
          subtree.root_id, root.root_path, root.root_kind, file.id as file_id, track.id as track_id,
          (select album.album_key from library.local_albums as album where album.id = track.album_id) as album_key""" \
        if absent else ""
    return """
        select distinct file.private_path""" + marks + """
        from unnest(%(root_ids)s::text[], %(folders)s::text[], %(lower_bounds)s::text[], %(upper_bounds)s::text[])
          as subtree(root_id, folder, lower_bound, upper_bound)
        """ + _FILES_IN_RANGE.format(ranges="subtree") + """
        join library.local_tracks as track on track.id = file.track_id
        join library.library_roots as root
          on root.id = file.library_root_id and root.library_id = track.library_id
        join library.libraries as owned_library on owned_library.id = track.library_id
        join app.bootstrap_owners as owner on owner.account_id = owned_library.owner_account_id
        where owner.owner_key = 'local-bootstrap-owner'
          and owned_library.name = 'Local Library'
          and owned_library.library_kind = 'local'
          and file.metadata #>> '{scan_cache,source}' = %(source)s
          and subtree.root_id = coalesce(nullif(root.metadata ->> 'root_id', ''), file.metadata ->> 'library_root_id')
          and starts_with(replace(file.private_path, E'\\\\', '/'), subtree.folder || '/')
    """ + ("and file.private_path <> all(%(present_paths)s::text[])" if absent else "") + """
        order by file.private_path;
    """


def _upsert_local_album_featured_artist_sql() -> str:
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        album_match as (
          select library.local_albums.id
          from library.local_albums
          join bootstrap_context on bootstrap_context.library_id = library.local_albums.library_id
          where library.local_albums.album_key = %(album_key)s
          limit 1
        ),
        artist_match as (
          select library.local_artists.id
          from library.local_artists
          join bootstrap_context on bootstrap_context.library_id = library.local_artists.library_id
          where library.local_artists.artist_key = %(artist_key)s
          limit 1
        )
        insert into library.local_album_featured_artists (
          library_id, album_id, artist_id, featured_kind, metadata
        )
        select
          bootstrap_context.library_id,
          (select id from album_match),
          (select id from artist_match),
          %(featured_kind)s,
          %(metadata)s::jsonb
        from bootstrap_context
        where exists (select 1 from album_match)
          and exists (select 1 from artist_match)
          -- An album a saved release files under its band keeps that owner.
          and (%(featured_kind)s <> 'owner' or {not_filed_sql("(select id from album_match)")})
        on conflict (library_id, album_id, artist_id, featured_kind) do update
          set last_seen_at = now(),
              metadata = library.local_album_featured_artists.metadata
                         || (excluded.metadata - 'source')
          where library.local_album_featured_artists.metadata is distinct from (
            library.local_album_featured_artists.metadata || (excluded.metadata - 'source')
          );
    """


# The credits a snapshot names, and the condition for a stored credit it does not name. A library's first full scan
# synchronizes its credits in the transaction that wrote them, so the planner has no statistics and takes every
# table for a few rows; plain joins then became nested loops that parsed the snapshot again for each stored credit
# (238 s at 8,000 credits). This shape keeps every step linear whatever the planner believes: `limit 1` looks each
# album and artist up by its unique key, and `not in` hashes the snapshot's credits once. A null kind names no
# credit, and one in the `not in` list would keep every credit, so it is left out.
_CURRENT_FEATURED_ROWS_CTE = """
        current_featured_rows as (
          select
            albums.id as album_id,
            artists.id as artist_id,
            incoming.featured_kind
          from jsonb_to_recordset(%(current_featured_rows)s::jsonb)
            as incoming(album_key text, artist_key text, featured_kind text)
          join bootstrap_context on true
          join lateral (
            select id from library.local_albums
            where library_id = bootstrap_context.library_id and album_key = incoming.album_key
            limit 1
          ) as albums on true
          join lateral (
            select id from library.local_artists
            where library_id = bootstrap_context.library_id and artist_key = incoming.artist_key
            limit 1
          ) as artists on true
          where incoming.featured_kind is not null
        )
"""
_FEATURED_ROW_NOT_CURRENT = f"""
          and not library.local_album_featured_artists.metadata ? '{FILED}'
          and (
            library.local_album_featured_artists.album_id,
            library.local_album_featured_artists.artist_id,
            library.local_album_featured_artists.featured_kind
          ) not in (select album_id, artist_id, featured_kind from current_featured_rows)
"""


def _synchronize_local_album_featured_artists_sql() -> str:
    """Delete every synchronized credit the snapshot does not name, over the whole library. The snapshot does not name
    an album whose songs are joined to another (album_bonus_joins): it keeps its credits, or it would be on no artist
    once the join is taken apart."""
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        {_CURRENT_FEATURED_ROWS_CTE},
        joined_albums as (
          select albums.id
          from bootstrap_context
          join library.album_bonus_joins joins on joins.library_id = bootstrap_context.library_id
          join lateral (
            select id from library.local_albums
            where library_id = joins.library_id and album_key = joins.bonus_album_key
            limit 1
          ) as albums on true
          where joins.state = 'joined' and joins.applied_at is not null
        )
        delete from library.local_album_featured_artists
        using bootstrap_context
        where library.local_album_featured_artists.library_id = bootstrap_context.library_id
          and library.local_album_featured_artists.metadata ->> 'source'
              = any(%(synchronized_sources)s::text[])
          and library.local_album_featured_artists.album_id not in (select id from joined_albums)
          {_FEATURED_ROW_NOT_CURRENT};
    """


def _cue_tracks_follow_image_disc_cte(source: str) -> str:
    """The step of a track write that gives the tracks of a CUE sheet their image's disc when it changes: the
    sheet itself did not change, so nothing else rewrites them. ``source`` returns the written tracks' id,
    library_id and disc_number; each is followed by key (its files, their CUE media, that media's segments)."""
    return f"""cue_tracks_follow_image_disc as (
          update library.local_tracks cue_track
          set disc_number = image.disc_number, last_seen_at = now()
          from (
            select segment.track_id, written.disc_number
            from {source} written
            join library.local_track_files file on file.track_id = written.id
            join library.cue_media_sources media
              on media.library_id = written.library_id and media.private_path = file.private_path
            join library.cue_track_segments segment on segment.media_source_id = media.id
          ) image
          where cue_track.id = image.track_id and cue_track.disc_number is distinct from image.disc_number
        )"""


def _upsert_local_track_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_rows as (
          select *
          from jsonb_to_recordset(%(rows)s::jsonb) as input_row (
            album_key text,
            artist_key text,
            track_key text,
            title text,
            disc_number integer,
            track_number integer,
            duration_seconds integer,
            metadata jsonb
          )
          limit %(input_row_count)s -- the input size, for the planner (_input_rows_params)
        ),
        upserted_tracks as (
        insert into library.local_tracks (
          library_id, album_id, artist_id, track_key, title, disc_number, track_number, duration_seconds, metadata
        )
        select
          bootstrap_context.library_id,
          library.local_albums.id,
          library.local_artists.id,
          input_rows.track_key,
          input_rows.title,
          input_rows.disc_number,
          input_rows.track_number,
          input_rows.duration_seconds,
          input_rows.metadata
        from bootstrap_context
        cross join input_rows
        left join library.local_albums
          on library.local_albums.library_id = bootstrap_context.library_id
         and library.local_albums.album_key = input_rows.album_key
        left join library.local_artists
          on library.local_artists.library_id = bootstrap_context.library_id
         and library.local_artists.artist_key = input_rows.artist_key
        on conflict (library_id, track_key) do update
          set album_id = excluded.album_id,
              artist_id = excluded.artist_id,
              title = excluded.title,
              disc_number = excluded.disc_number,
              track_number = excluded.track_number,
              duration_seconds = excluded.duration_seconds,
              last_seen_at = now(),
              metadata = library.local_tracks.metadata || excluded.metadata
          where (
            library.local_tracks.album_id,
            library.local_tracks.artist_id,
            library.local_tracks.title,
            library.local_tracks.disc_number,
            library.local_tracks.track_number,
            library.local_tracks.duration_seconds,
            library.local_tracks.metadata
          ) is distinct from (
            excluded.album_id,
            excluded.artist_id,
            excluded.title,
            excluded.disc_number,
            excluded.track_number,
            excluded.duration_seconds,
            library.local_tracks.metadata || excluded.metadata
          )
        returning library.local_tracks.id, library.local_tracks.album_id,
          library.local_tracks.library_id, library.local_tracks.disc_number
        ),
        """ + _cue_tracks_follow_image_disc_cte("upserted_tracks") + """
        -- The outer read shares the statement snapshot, so it sees each
        -- updated track's album before this upsert moved it.
        select
          previous_track.album_id as vacated_album_id,
          upserted_tracks.album_id as successor_album_id,
          array_agg(distinct upserted_tracks.id) as moved_track_ids,
          -- In the same snapshot: the songs the successor held before any of these arrived.
          exists (select 1 from library.local_tracks as held
                  where held.album_id = upserted_tracks.album_id) as successor_held_songs
        from upserted_tracks
        join library.local_tracks as previous_track
          on previous_track.id = upserted_tracks.id
        where previous_track.album_id is not null
          and previous_track.album_id is distinct from upserted_tracks.album_id
        group by previous_track.album_id, upserted_tracks.album_id;
    """


_BOOTSTRAP_CONTEXT_SQL = """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )"""


def _unchanged_local_track_file_rows_sql() -> str:
    """Read-only twin of _upsert_local_track_file_sql's change guard: rows it would skip.

    An unresolved root never counts as unchanged, so the upsert still reports it.
    """
    return _BOOTSTRAP_CONTEXT_SQL + """
        select input_row.row_index
        from bootstrap_context
        cross join jsonb_to_recordset(%(rows)s::jsonb) as input_row (
          row_index integer, track_key text, private_path text, relative_path text,
          file_size_bytes bigint, modified_at_epoch double precision,
          file_volume_id bigint, file_object_id numeric, metadata jsonb
        )
        cross join lateral library.local_track_file_root_resolution(
          bootstrap_context.library_id, input_row.private_path, input_row.metadata
        ) as root_resolution
        join library.local_tracks
          on library.local_tracks.library_id = bootstrap_context.library_id
         and library.local_tracks.track_key = input_row.track_key
        join library.local_track_files
          on library.local_track_files.private_path = input_row.private_path
        where root_resolution.resolution_status = 'resolved'
          and (
             library.local_track_files.track_id, library.local_track_files.library_root_id,
             library.local_track_files.relative_path, library.local_track_files.file_size_bytes,
             library.local_track_files.modified_at, library.local_track_files.metadata
           ) is not distinct from (
             library.local_tracks.id, root_resolution.library_root_id,
             input_row.relative_path, input_row.file_size_bytes,
             to_timestamp(input_row.modified_at_epoch),
             (library.local_track_files.metadata || input_row.metadata) #- '{scan_cache,stale_marked_at}'
           )
          and (
            input_row.file_object_id is null
            or (library.local_track_files.file_volume_id, library.local_track_files.file_object_id)
              is not distinct from (input_row.file_volume_id, input_row.file_object_id)
          );
    """


def _row_fingerprint(row: dict[str, object]) -> str:
    return json.dumps(_jsonb_compatible(row), sort_keys=True, separators=(",", ":"), default=str)


def _unchanged_row_fingerprints(connection: Any, sql: str, rows: list[dict[str, object]]) -> set[str]:
    """Fingerprints of rows whose upsert would write nothing, read before the lock.

    The publication lock is then held only for rows that change. A row edited
    between this read and the lock is caught by the revision check under it.
    A row the query does not report is sent, so the guard stays the authority.
    """
    unchanged: set[str] = set()
    for batch_start in range(0, len(rows), _PIPELINE_BATCH_SIZE):
        batch = [
            {**_jsonb_compatible(row), "row_index": index}
            for index, row in enumerate(rows[batch_start:batch_start + _PIPELINE_BATCH_SIZE])
        ]
        unchanged_indexes = {
            int(_row_mapping(result).get("row_index", -1))
            for result in connection.execute(sql, {"rows": _jsonb(batch)}).fetchall() or ()
        }
        unchanged.update(
            _row_fingerprint(row)
            for index, row in enumerate(rows[batch_start:batch_start + _PIPELINE_BATCH_SIZE])
            if index in unchanged_indexes
        )
    return unchanged


def _upsert_local_track_file_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        input_rows as (
          select *
          from jsonb_to_recordset(%(rows)s::jsonb) as input_row (
            track_key text,
            private_path text,
            relative_path text,
            file_size_bytes bigint,
            modified_at_epoch double precision,
            file_volume_id bigint,
            file_object_id numeric,
            metadata jsonb
          )
          limit %(input_row_count)s -- the input size, for the planner (_input_rows_params)
        )
        insert into library.local_track_files (
          track_id, library_root_id, private_path, relative_path, file_size_bytes, modified_at, metadata,
          file_volume_id, file_object_id, file_identity_checked_at
        )
        select
          library.local_tracks.id,
          library.require_local_track_file_root_id(
            bootstrap_context.library_id,
            input_rows.private_path,
            input_rows.metadata
          ),
          input_rows.private_path,
          input_rows.relative_path,
          input_rows.file_size_bytes,
          to_timestamp(input_rows.modified_at_epoch),
          input_rows.metadata,
          input_rows.file_volume_id,
          input_rows.file_object_id,
          case when input_rows.file_object_id is not null then now() end
        from bootstrap_context
        cross join input_rows
        join library.local_tracks
          on library.local_tracks.library_id = bootstrap_context.library_id
         and library.local_tracks.track_key = input_rows.track_key
        on conflict (private_path) do update
          set track_id = excluded.track_id,
              library_root_id = excluded.library_root_id,
              relative_path = excluded.relative_path,
              file_size_bytes = excluded.file_size_bytes,
              modified_at = excluded.modified_at,
              last_seen_at = now(),
              metadata = (
                library.local_track_files.metadata || excluded.metadata
              ) #- '{scan_cache,stale_marked_at}',
              -- A row read from disk brings its identity (0358); one hydrated from the index keeps the stored one.
              file_volume_id = coalesce(excluded.file_volume_id, library.local_track_files.file_volume_id),
              file_object_id = coalesce(excluded.file_object_id, library.local_track_files.file_object_id),
              file_identity_checked_at = coalesce(
                excluded.file_identity_checked_at, library.local_track_files.file_identity_checked_at
              )
          where (
            library.local_track_files.track_id,
            library.local_track_files.library_root_id,
            library.local_track_files.relative_path,
            library.local_track_files.file_size_bytes,
            library.local_track_files.modified_at,
            library.local_track_files.metadata
          ) is distinct from (
            excluded.track_id,
            excluded.library_root_id,
            excluded.relative_path,
            excluded.file_size_bytes,
            excluded.modified_at,
            (library.local_track_files.metadata || excluded.metadata)
              #- '{scan_cache,stale_marked_at}'
          )
          or (
            excluded.file_object_id is not null
            and (library.local_track_files.file_volume_id, library.local_track_files.file_object_id)
              is distinct from (excluded.file_volume_id, excluded.file_object_id)
          );
    """


def _scan_missing_candidates_sql() -> str:
    """Published files in the scanned roots that the walk did not report, including ones
    already missing, so a full scan rechecks every missing file's reason."""
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
          select library.local_track_files.id, library.local_track_files.private_path,
            coalesce(
              nullif(library.library_roots.metadata ->> 'root_id', ''),
              library.local_track_files.metadata ->> 'library_root_id'
            ) as root_id,
            library.library_roots.root_path
          from library.local_track_files
          join library.local_tracks on library.local_tracks.id = library.local_track_files.track_id
          join bootstrap_context on bootstrap_context.library_id = library.local_tracks.library_id
          join library.library_roots
            on library.library_roots.id = library.local_track_files.library_root_id
           and library.library_roots.library_id = bootstrap_context.library_id
          where coalesce(
              nullif(btrim(library.local_track_files.metadata #>> '{scan_cache,source}'), ''),
              %(source)s
            ) = %(source)s
            and coalesce(
              nullif(library.library_roots.metadata ->> 'root_id', ''),
              library.local_track_files.metadata ->> 'library_root_id'
            ) = any(%(observed_root_ids)s::text[] || %(unreachable_root_ids)s::text[])
            -- A hashed anti-join: comparing each file against the whole path array
            -- was quadratic for a full library. Keep it a bare NOT EXISTS: an OR beside it
            -- stops Postgres from hashing and rescans the array per file (owner scan, 11-16).
            and not exists (
              select 1 from unnest(%(current_paths)s::text[]) as current_file(private_path)
              where current_file.private_path = library.local_track_files.private_path
            )
    """


def _published_artist_count_sql() -> str:
    """The published relation projection's canonical artists (its 'artists' section), counted on its key."""
    return f"""
        select count(*) as artists from library.local_relation_projection_entries
        where library_id = {_BOOTSTRAP_LIBRARY_ID_SQL} and section = 'artists'
    """


def _quick_scan_missing_candidates_sql() -> str:
    """Published, not yet missing files of the scanned roots that a quick scan's walk did not find, read by path."""
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
          select files.id, files.private_path,
            coalesce(nullif(roots.metadata ->> 'root_id', ''), files.metadata ->> 'library_root_id') as root_id,
            roots.root_path
          from unnest(%(paths)s::text[]) as missing(private_path)
          join library.local_track_files files on files.private_path = missing.private_path
          join library.local_tracks tracks on tracks.id = files.track_id
          join bootstrap_context on bootstrap_context.library_id = tracks.library_id
          join library.library_roots roots
            on roots.id = files.library_root_id and roots.library_id = bootstrap_context.library_id
          where files.scan_cache_stale is false
            and coalesce(nullif(btrim(files.metadata #>> '{scan_cache,source}'), ''), %(source)s) = %(source)s
            and coalesce(nullif(roots.metadata ->> 'root_id', ''), files.metadata ->> 'library_root_id')
              = any(%(root_ids)s::text[])
    """


def _synchronize_targeted_local_album_featured_artists_sql() -> str:
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        affected_albums as (
          select library.local_albums.id as album_id
          from unnest(%(affected_album_keys)s::text[]) as affected(album_key)
          join bootstrap_context on true
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.album_key = affected.album_key
        ),
        {_CURRENT_FEATURED_ROWS_CTE}
        delete from library.local_album_featured_artists
        using bootstrap_context, affected_albums
        where library.local_album_featured_artists.library_id = bootstrap_context.library_id
          and library.local_album_featured_artists.album_id = affected_albums.album_id
          and library.local_album_featured_artists.metadata ->> 'source'
              = any(%(synchronized_sources)s::text[])
          {_FEATURED_ROW_NOT_CURRENT};
    """


def _targeted_missing_candidates_sql() -> str:
    """Published files a watcher batch reports deleted, including ones already missing."""
    return r"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ), targeted as (
          -- The reported files by key, and each deleted folder's files by its path ranges (0372, _folder_ranges).
          select file.id from library.local_track_files file where file.private_path = any(%(deleted_paths)s::text[])
          union
          select file.id
          from unnest(%(folders)s::text[], %(lower_bounds)s::text[], %(upper_bounds)s::text[])
            as deleted_subtree(folder, lower_bound, upper_bound)
          """ + _FILES_IN_RANGE.format(ranges="deleted_subtree") + r"""
          where starts_with(replace(file.private_path, E'\\', '/'), deleted_subtree.folder || '/')
        )
          select library.local_track_files.id, library.local_track_files.private_path,
                 %(root_id)s::text as root_id, library.library_roots.root_path
          from targeted
          join library.local_track_files on library.local_track_files.id = targeted.id
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id
          join library.library_roots
            on library.library_roots.id = library.local_track_files.library_root_id
           and library.library_roots.library_id = bootstrap_context.library_id
          where coalesce(
                  nullif(library.library_roots.metadata ->> 'root_id', ''),
                  library.local_track_files.metadata ->> 'library_root_id'
                ) = %(root_id)s
            -- A row written before the scan cache recorded its source is the scan's own, as the full scan's
            -- candidates take it; otherwise a folder deleted outside the app never reaches "Files missing".
            and coalesce(nullif(btrim(library.local_track_files.metadata #>> '{scan_cache,source}'), ''), %(source)s)
              = %(source)s
            and library.local_track_files.private_path
              <> all(%(active_paths)s::text[])
    """


def _mark_missing_track_files_sql() -> str:
    """Mark files missing with their reason; an already-missing file changes only its reason.

    Rows are never removed here. stale_marked_at is written only on the first
    active-to-missing transition. Returns one row per touched album (a null key for
    loose tracks), since removing those is still an inventory change.
    """
    return """
        with reasons as (
          select id, missing_reason
          from unnest(%(ids)s::bigint[], %(reasons)s::text[]) as reason(id, missing_reason)
        ),
        updated_files as (
          update library.local_track_files
             set metadata = jsonb_set(
                   coalesce(library.local_track_files.metadata, '{}'::jsonb),
                   '{scan_cache}',
                   coalesce(library.local_track_files.metadata -> 'scan_cache', '{}'::jsonb)
                     || jsonb_build_object(
                     'source', %(source)s::text,
                     'stale', true,
                     'stale_marked_at', coalesce(
                       library.local_track_files.metadata
                         #>> '{scan_cache,stale_marked_at}',
                       now()::text
                     ),
                     'missing_reason', reasons.missing_reason,
                     'missing_checked_at', now()::text
                   ),
                   true
                 ),
                 last_seen_at = case when library.local_track_files.scan_cache_stale
                   then library.local_track_files.last_seen_at else now() end
          from reasons
          where library.local_track_files.id = reasons.id
            and (
              library.local_track_files.scan_cache_stale is false
              or library.local_track_files.metadata #>> '{scan_cache,missing_reason}'
                 is distinct from reasons.missing_reason
            )
            -- A deferred mark (deferred_missing_marks) skips a file whose row a later publication wrote.
            and (%(published_at)s::timestamptz is null
              or library.local_track_files.last_seen_at < %(published_at)s::timestamptz)
          returning library.local_track_files.track_id
        )
        select distinct library.local_albums.album_key as affected_album_key
        from updated_files
        join library.local_tracks
          on library.local_tracks.id = updated_files.track_id
        left join library.local_albums
          on library.local_albums.id = library.local_tracks.album_id;
    """


def _load_ordered_cover_candidates_sql() -> str:
    return """
        select search_generation, candidates
        from library.local_album_cover_candidate_snapshots
        where album_id = %(album_id)s
    """


def _persist_ordered_cover_selection_sql() -> str:
    return """
        update library.local_albums album
        set cover_path = %(cover_path)s,
            metadata = (case when jsonb_typeof(album.metadata) = 'object'
                        then album.metadata else '{}'::jsonb end) || %(metadata)s::jsonb
        from library.libraries lib
        join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
        where album.id = %(album_id)s and album.library_id = lib.id
          and owner.owner_key = 'local-bootstrap-owner'
          and lib.name = 'Local Library' and lib.library_kind = 'local'
          and coalesce((album.metadata ->> 'selected_covers_revision')::bigint, 0) = %(expected_revision)s
        returning album.id as album_id
    """


def _mark_missing_track_files(
    connection: Any,
    candidates: list[object],
    *,
    unreachable_root_ids: Iterable[str] = (),
    unreachable_paths: Iterable[str] = (),
    published_at: datetime | None = None,
) -> list[object]:
    """Decide each candidate's reason on disk (once per folder), then mark them in one update."""
    rows = [_row_mapping(row) for row in candidates]
    if not rows:
        return []
    reasons = missing_reasons(
        ((str(row["private_path"]), str(row.get("root_id") or ""), str(row.get("root_path") or ""))
         for row in rows),
        unreachable_root_ids=unreachable_root_ids,
        unreachable_paths=unreachable_paths,
    )
    return connection.execute(
        _mark_missing_track_files_sql(),
        {"ids": [int(row["id"]) for row in rows], "reasons": reasons, "source": _SOURCE,
         "published_at": published_at},
    ).fetchall()


def _moved_songs_job(
    connection: Any, candidates: Iterable[object], unreachable_scope: Mapping[str, object] | None,
) -> deferred_missing_marks.MissingMarkJob | None:
    """The files just marked missing that are present under another record: joined after the scan, on the thread that
    writes the deferred marks (they are marked already, so the job's own marks change nothing)."""
    rows = [_row_mapping(row) for row in candidates]
    moved = set(files_now_elsewhere(connection, (str(row["private_path"]) for row in rows)).values())
    if not moved:
        return None
    return deferred_missing_marks.MissingMarkJob(
        candidates=tuple(dict(row) for row in rows if str(row["private_path"]) in moved),
        unreachable_root_ids=tuple((unreachable_scope or {}).get("root_ids") or ()),
        unreachable_paths=tuple((unreachable_scope or {}).get("paths") or ()),
        published_at=_first_row(connection.execute("select now() as published_at"))["published_at"],
    )


def mark_deferred_missing_batch(
    connection: Any, batch: Iterable[Mapping[str, object]], job: Any,
) -> tuple[str, ...] | None:
    """One batch of a scan's deferred missing marks (deferred_missing_marks), as the scan's publication marked
    them: under the inventory publication lock, then the auto-removal of files deleted and never touched. Returns
    the albums it marked or removed (empty for loose tracks only), or None when it changed nothing."""
    rows = list(batch)
    connection.execute(_inventory_publication_advisory_lock_sql(caller="missing_marks"))
    marked = _mark_missing_track_files(
        connection, rows,
        unreachable_root_ids=job.unreachable_root_ids, unreachable_paths=job.unreachable_paths,
        published_at=job.published_at,
    )
    removed = remove_untouched_deleted(connection, (int(_row_mapping(row)["id"]) for row in rows))
    if not (marked or removed.album_keys or removed.loose_track_ids):
        return None
    album_keys = {str(key) for row in marked if (key := _row_mapping(row).get("affected_album_key"))}
    return tuple(sorted(album_keys | set(removed.album_keys)))


def _try_inventory_publication_advisory_lock_sql() -> str:
    """The inventory publication lock (relation_projection_postgres) taken only if it is free."""
    return "select pg_try_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'));"
