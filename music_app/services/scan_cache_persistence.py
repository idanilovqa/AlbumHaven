from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import logging
from pathlib import Path
from time import perf_counter
import threading
from typing import Any, Protocol

from config import PERSISTENCE_BACKEND_POSTGRES
from music_app.services.album_local_cover_integrity import (
    inferred_local_cover_belongs_to_track,
    split_folder_covers,
)
from music_app.services.album_local_membership import physical_album_folder
from music_app.services.album_ratings_postgres import (
    PostgresAlbumRatingsService,
    tag_disc_rating_candidates,
)
from music_app.services.artist_credits import track_artist_credit_members
from music_app.services.artist_family_postgres import (
    patch_artist_family_links_in_transaction,
    replace_artist_family_projection_in_transaction,
)
from music_app.services.cache import (
    _AUTHORITATIVE_COVER_FIELDS,
    deserialize_file_entry,
    deserialize_relation_views,
    serialize_file_entry,
    serialize_relation_views,
)
from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
from music_app.services.library import (
    _is_various_artist,
    album_separate_release_key,
    build_albums_from_file_cache,
    safe_int,
    split_album_artist_members,
)
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.library_roots import build_root_provenance_payload, summarize_root_provenance_payloads
from music_app.services.metadata import normalize_exception_value
from music_app.services.music_identity_matching import same_artist_credit_spelling
from music_app.services.non_album_view_payloads import infer_blank_album_membership
from music_app.services.persistence_selection import select_runtime_persistence_adapter
from music_app.services.relation_projection_postgres import (
    RELATION_PROJECTION_BUILDER_VERSION,
    RELATION_PROJECTION_METADATA_KEY,
    TargetedRelationPatchUnsupported,
    _load_relation_projection_sql,
    _relation_projection_scan_cache_from_row,
    artist_search_projection_stale_reason,
    build_ready_relation_projection_metadata,
    build_relation_views_from_postgres_rows,
    fold_structural_alias_relation_views,
    folder_related_changed_artists,
    inventory_publication_advisory_lock_sql as _inventory_publication_advisory_lock_sql,
    load_relation_artist_album_counts,
    load_relation_source_rows_sql,
    patch_artist_search_projection_in_transaction,
    patch_structural_relation_views,
    relation_families_involve,
    structural_alias_folds,
    relation_projection_advisory_lock_sql,
    relation_projection_structure_complete,
    relation_projection_stale_reason,
    relation_source_fingerprint,
    replace_artist_search_projection_in_transaction,
)
from music_app.services.postgres_connections import leased_connection as _leased_connection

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
_ALBUM_COVER_METADATA_FIELDS = (
    "cover_revision", "cover_selection_repair_previous", *_ALBUM_COVER_AUTHORITY_FIELDS,
)
_TARGETED_STRUCTURAL_EDIT_FIELD_SETS = {
    frozenset({"album"}),
    frozenset({"artist"}),
    frozenset({"album_artist"}),
    frozenset({"artist", "album_artist"}),
    frozenset({"album", "artist"}),
    frozenset({"album", "album_artist"}),
    frozenset({"album", "artist", "album_artist"}),
    frozenset({"exception_type"}),
    frozenset({"custom_collection_name"}),
    frozenset({"exception_type", "custom_collection_name"}),
    frozenset({"year"}),
}
_TARGETED_INVENTORY_EDIT_FIELDS = frozenset(
    {"title", "genre", "track_number", "disc_number", "total_discs", "disc_subtitle"}
)

class CoverSelectionWithoutAlbum(RuntimeError):
    """The tracks a cover was chosen for belong to no album (loose tracks); nothing was saved."""


class ScanCachePublicationSuperseded(RuntimeError):
    """Raised when a newer inventory mutation makes a prepared scan stale."""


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
    ) -> dict[str, object] | None:
        ...

    def load_cover_mutation_revision(self) -> int:
        ...

    def load_inventory_mutation_revision(self) -> int:
        ...

    def load_file_entries(self, paths: set[str]) -> dict[str, dict[str, object]]:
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
        expected_cover_mutation_revision: int | None = None,
        expected_inventory_mutation_revision: int | None = None,
        before_commit: Callable[[Any], object] | None = None,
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
        clear_selection: bool = False,
        expected_cover_selection_origin: str | None = None,
        expected_cover_revision: str | None = None,
        expected_cover_state: tuple[str | None, str | None] | None = None,
        expected_inventory_mutation_revision: int | None = None,
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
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
    ) -> None:
        ...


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

    def load_last_scan(self, root_identity: object) -> float:
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(_load_scan_snapshot_sql(metadata_only=True)))
        payload = _row_mapping(row) if row is not None else {}
        if str(payload.get("library_root_identity") or "") != str(root_identity):
            return 0.0
        return _float_or_zero(payload.get("last_scan"))

    def load_snapshot(self, root_identity: object) -> ScanCacheSnapshot:
        try:
            return self.load_snapshot_strict(root_identity)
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
                "selected_cover_path": str(payload.get("cover_path") or "").strip() or None,
                "cover_selection_origin": str(payload.get("cover_selection_origin") or "").strip() or None,
                **({"cover_selection_provenance": "explicit"} if payload.get("cover_selection_provenance") == "explicit" else {}),
                **({"cover_revision": payload["cover_revision"]} if payload.get("cover_revision") else {}),
                **({key: payload[key] for key in ("remote_cover_url", "remote_cover_width", "remote_cover_height") if payload.get(key) is not None} if payload.get("remote_cover_url") else {}),
            }
            for row in rows
            if (payload := _row_mapping(row))
        }

    def load_inventory_mutation_revision(self) -> int:
        with self._connect_to_database() as connection:
            _ensure_bootstrap_context(connection)
            return _load_inventory_mutation_revision(connection)

    def load_file_entries(self, paths: set[str]) -> dict[str, dict[str, object]]:
        """Load the active scan-cache entries of exactly these track paths."""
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

    def load_targeted_subtree_track_paths(
        self, subtrees_by_root: dict[str, set[str]],
    ) -> tuple[str, ...]:
        """Resolve source reservation keys, including retained stale members."""
        subtrees = [
            {"root_id": root_id, "path": path}
            for root_id, paths in subtrees_by_root.items()
            for path in sorted(paths)
        ]
        if not subtrees:
            return ()
        with self._connect_to_database() as connection:
            rows = connection.execute(
                _load_targeted_subtree_track_paths_sql(),
                {"subtrees": _jsonb(subtrees), "source": _SOURCE},
            ).fetchall()
        return tuple(str(_row_mapping(row)["private_path"]) for row in rows)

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
        )

    def persist_targeted_inventory_mutation(
        self,
        *,
        root_id: str,
        active_file_entries: dict[str, dict[str, object]],
        deleted_paths: tuple[str, ...] = (),
        deleted_subtrees: tuple[str, ...] = (),
        moves: tuple[dict[str, object], ...] = (),
        publication_guard: Callable | None = None,
        expected_cover_mutation_revision: int | None = None,
        expected_inventory_mutation_revision: int | None = None,
        before_commit: Callable[[Any], object] | None = None,
    ) -> dict[str, object]:
        """Publish one targeted inventory mutation without rebuilding relations.

        The revision increment marks the relation projection stale; the caller
        queues the gallery refresh, which rebuilds it in the background.
        Expected revisions reject a mutation prepared before a newer cover or
        inventory commit; `before_commit` runs inside its transaction.
        """
        normalized_root_id = str(root_id or "").strip()
        if not normalized_root_id:
            raise ValueError("Targeted inventory mutation requires a root id.")
        file_cache = {
            str(path): dict(entry)
            for path, entry in active_file_entries.items()
            if str(path).strip() and isinstance(entry, dict)
        }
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

        with self._connect_to_database() as connection, ExitStack() as publication_stack:
            connection.execute(_inventory_publication_advisory_lock_sql())
            connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
            if (
                expected_cover_mutation_revision is not None
                and _load_cover_mutation_revision(connection) != expected_cover_mutation_revision
            ) or (
                expected_inventory_mutation_revision is not None
                and _load_inventory_mutation_revision(connection) != expected_inventory_mutation_revision
            ):
                raise ScanCachePublicationSuperseded(
                    "Cover or inventory changed while the targeted mutation was being prepared."
                )
            if any(target["paths"] or target["subtrees"] for target in stale_by_root.values()):
                from music_app.services.library_watch_health import guard_destructive_library_publication

                affected_roots = set(stale_by_root) | set(active_paths_by_root)
                affected_roots.update(
                    str(move.get("destination_root_id") or normalized_root_id)
                    for move in moves
                )
                publication_stack.enter_context(
                    (publication_guard or guard_destructive_library_publication)(connection, sorted(affected_roots))
                )
            separate_release_keys = _load_separate_release_keys(connection)
            context_seed_paths = set(file_cache)
            stale_context_paths: set[str] = set()
            for stale_targets in stale_by_root.values():
                context_seed_paths.update(stale_targets["paths"])
                stale_context_paths.update(stale_targets["paths"])
            stale_subtrees = [
                {"root_id": stale_root_id, "subtree": subtree}
                for stale_root_id, stale_targets in stale_by_root.items()
                for subtree in sorted(stale_targets["subtrees"])
            ]
            if stale_subtrees:
                stale_subtree_paths = {
                    str(_row_mapping(row).get("private_path") or "")
                    for row in connection.execute(
                        _load_targeted_subtree_track_paths_sql(),
                        {"subtrees": _jsonb(stale_subtrees), "source": _SOURCE},
                    ).fetchall()
                }
                stale_subtree_paths.discard("")
                context_seed_paths.update(stale_subtree_paths)
                stale_context_paths.update(stale_subtree_paths)
                context_seed_paths.discard("")
            existing_memberships = [
                _row_mapping(row)
                for row in connection.execute(
                    _load_targeted_album_memberships_sql(),
                    {"active_paths": sorted(context_seed_paths)},
                ).fetchall()
            ]
            existing_track_paths = {
                str(row.get("private_path") or "").strip()
                for row in existing_memberships
                if str(row.get("private_path") or "").strip()
            }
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
            from music_app.services.album_local_membership import physical_album_root, physical_album_root_sql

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
                            for entry in file_cache.values()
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
            incoming_containers = sorted(
                {
                    physical_album_root(path)
                    for path in (
                        *(entry.get("path") for entry in file_cache.values()),
                        *(row.get("private_path") for row in existing_memberships),
                    )
                    if path
                }
            )
            context_sql = _load_file_entries_sql().replace(
                "order by library.local_track_files.private_path;",
                "and (concat_ws(E'\\x1f', "
                "regexp_replace(lower(btrim(coalesce(library.local_track_files.scan_file_album_artist, ''))), '[[:space:]]+', ' ', 'g'), "
                "regexp_replace(lower(btrim(coalesce(library.local_track_files.scan_file_album, ''))), '[[:space:]]+', ' ', 'g')) "
                "= any(%(album_identities)s::text[]) "
                f"or {physical_album_root_sql('library.local_track_files.private_path')} = any(%(physical_roots)s::text[])) "
                "order by library.local_track_files.private_path;",
            )
            membership_context = {}
            for raw_row in connection.execute(context_sql, {
                "source": _SOURCE, "album_identities": incoming_album_identities,
                "physical_roots": [value.replace('\\', '/') for value in incoming_containers],
            }).fetchall():
                context_row = _row_mapping(raw_row)
                context_entry = context_row.get("file_entry") or _fallback_file_entry(context_row)
                if isinstance(context_entry, dict) and context_entry.get("path"):
                    membership_context[str(context_entry["path"])] = dict(context_entry)
            file_cache = _restore_structurally_inherited_covers(
                file_cache,
                membership_context,
            )
            incoming_entries = dict(file_cache)
            file_cache = {**membership_context, **file_cache}
            existing_memberships = [
                _row_mapping(row)
                for row in connection.execute(
                    _load_targeted_album_memberships_sql(),
                    {"active_paths": sorted(file_cache)},
                ).fetchall()
            ]
            file_cache = {
                path: entry
                for path, entry in file_cache.items()
                if path not in stale_context_paths or path in incoming_track_paths
            }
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
                preserve_tagged_compilation_owner=True,
            )
            _remap_targeted_album_identity_rows(
                album_rows=album_rows,
                featured_artist_rows=featured_artist_rows,
                track_rows=track_rows,
                existing_memberships=existing_memberships,
                separate_release_keys=separate_release_keys,
                preferred_paths=_targeted_preferred_paths(
                    incoming_entries=incoming_entries,
                    context_entries=membership_context,
                    existing_memberships=existing_memberships,
                ),
                excluded_paths=stale_context_paths,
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
            _execute_pipeline_batches(connection, _upsert_local_artist_sql(), artist_rows)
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
            inventory_changed = bool(file_cache)
            for stale_root_id, stale_targets in sorted(stale_by_root.items()):
                paths = sorted(stale_targets["paths"])
                subtrees = sorted(stale_targets["subtrees"])
                if not paths and not subtrees:
                    continue
                stale_rows = connection.execute(
                    _mark_targeted_track_files_stale_sql(),
                    {
                        "root_id": stale_root_id,
                        "deleted_paths": paths,
                        "deleted_subtrees": subtrees,
                        "active_paths": sorted(
                            active_paths_by_root.get(stale_root_id, ())
                        ),
                        "source": _SOURCE,
                    },
                ).fetchall()
                inventory_changed = inventory_changed or bool(stale_rows)
                affected_album_keys.update(
                    str(_row_mapping(row).get("affected_album_key") or "").strip()
                    for row in stale_rows
                    if str(
                        _row_mapping(row).get("affected_album_key") or ""
                    ).strip()
                )
            if not inventory_changed:
                if before_commit is not None:
                    before_commit(connection)
                return {
                    "inventory_mutation_revision": 0,
                    "affected_album_keys": [],
                    "new_track_paths": new_track_paths,
                }
            # A logical album can span different containers and configured
            # roots. Replace scan-owned credits using all its retained active
            # members, not just the paths selected by this watcher event.
            synchronized_featured_album_keys = []
            if affected_album_keys:
                complete_rows = connection.execute(
                    _load_file_entries_sql(targeted_albums=True),
                    {"source": _SOURCE, "album_keys": sorted(affected_album_keys)},
                ).fetchall()
                files_by_album: dict[str, dict[str, dict[str, object]]] = {}
                owner_keys: dict[str, str] = {}
                for raw_row in complete_rows:
                    row = _row_mapping(raw_row)
                    file_entry = _targeted_surviving_file_entry(row)
                    if file_entry is None:
                        continue
                    files_by_album.setdefault(str(row["album_key"]), {})[str(row["private_path"])] = file_entry
                    owner_keys[str(row["album_key"])] = str(row.get("album_owner_key") or "")
                # Entirely missing albums retain their historical credits.
                # A deletion that leaves active members reconciles those members.
                synchronized_featured_album_keys = sorted(files_by_album)
                featured_artist_rows = []
                aggregate_rows = []
                published_albums = []
                for album_key, complete_cache in files_by_album.items():
                    complete_albums = self._build_albums(
                        _file_cache_with_inferred_blank_album_memberships(complete_cache), separate_release_keys,
                    )
                    published_albums.extend(complete_albums)
                    complete_artists, complete_album_rows, complete_featured, _, _ = _inventory_rows_from_albums(complete_cache, complete_albums)
                    _execute_pipeline_batches(connection, _upsert_local_artist_sql(), complete_artists)
                    member_names = _deduped_artist_names([
                        name for album in complete_albums
                        for name in (getattr(album, "artists", []) or [])
                    ])
                    artist_names = {row["artist_key"]: row["name"] for row in complete_artists}
                    featured_names = _deduped_artist_names([
                        artist_names[row["artist_key"]]
                        for row in complete_featured
                        if row["artist_key"] != owner_keys[album_key]
                        and row["artist_key"] in artist_names
                    ])
                    cover_row = next(
                        (row for row in complete_album_rows if row["cover_path"]),
                        complete_album_rows[0] if complete_album_rows else {},
                    )
                    cover_metadata = _jsonb_compatible(cover_row.get("metadata") or {})
                    aggregate_rows.append({
                        "album_key": album_key,
                        "release_year": next((row["release_year"] for row in complete_album_rows if row.get("release_year") is not None), None),
                        "cover_path": cover_row.get("cover_path"),
                        "cover_metadata": _jsonb({
                            field: cover_metadata.get(field)
                            for field in _ALBUM_COVER_METADATA_FIELDS
                            if field != "cover_selection_repair_previous" or field in cover_metadata
                        }),
                        "metadata": _jsonb({
                            "artists": member_names,
                            "featured_artists": featured_names,
                            "is_compilation": any(bool(getattr(album, "is_compilation", False)) for album in complete_albums),
                            "root_provenance": summarize_root_provenance_payloads([
                                build_root_provenance_payload(entry.get("library_root_id"), entry.get("library_root_category"))
                                for entry in complete_cache.values()
                            ]),
                        }),
                    })
                    for featured_row in complete_featured:
                        featured_row["album_key"] = album_key
                        if featured_row["featured_kind"] == "owner" and owner_keys[album_key]:
                            featured_row["artist_key"] = owner_keys[album_key]
                    featured_artist_rows.extend(complete_featured)
                _execute_pipeline_batches(connection, _update_targeted_album_aggregate_sql(), aggregate_rows)
                _execute_pipeline_batches(connection, _upsert_local_album_featured_artist_sql(), featured_artist_rows)
                _seed_missing_tag_ratings(connection, self._config, published_albums)
            connection.execute(
                _synchronize_targeted_local_album_featured_artists_sql(),
                {
                    "affected_album_keys": synchronized_featured_album_keys,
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
                },
            )
            revision_row = _first_row(
                connection.execute(_increment_inventory_mutation_revision_sql())
            )
            revision = int(
                _row_mapping(revision_row).get("inventory_mutation_revision") or 0
            )
            if before_commit is not None:
                before_commit(connection)
            connection.commit()
            return {
                "inventory_mutation_revision": revision,
                "affected_album_keys": sorted(affected_album_keys),
                "new_track_paths": new_track_paths,
            }

    def load_snapshot_strict(self, root_identity: object) -> ScanCacheSnapshot:
        with self._connect_to_database() as connection:
            _ensure_bootstrap_context(connection)
            snapshot_row = _first_row(connection.execute(_load_scan_snapshot_sql()))
            snapshot_payload = _row_mapping(snapshot_row).get("scan_cache") if snapshot_row is not None else None
            if not isinstance(snapshot_payload, dict):
                return {}, 0.0, {}, 0.0, None
            if str(snapshot_payload.get("library_root_identity") or "") != str(root_identity):
                return {}, 0.0, {}, 0.0, None
            file_rows = list(connection.execute(_load_file_entries_sql(), {"source": _SOURCE}).fetchall())

        file_cache = dict(
            hydrated
            for row in file_rows
            if (hydrated := _hydrated_file_entry(_row_mapping(row))) is not None
        )

        relation_views = deserialize_relation_views(snapshot_payload.get("relation_views"))
        return (
            file_cache,
            _float_or_zero(snapshot_payload.get("last_scan")),
            relation_views,
            _float_or_zero(snapshot_payload.get("relations_last_built")),
            None,
        )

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
        clear_selection: bool = False,
        expected_cover_selection_origin: str | None = None,
        expected_cover_revision: str | None = None,
        expected_cover_state: tuple[str | None, str | None] | None = None,
        expected_inventory_mutation_revision: int | None = None,
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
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
        normalized_remote_url = str(remote_cover_url or "").strip() or None
        if clear_selection and (resolved_cover_path is not None or normalized_remote_url is not None):
            raise ValueError("Clearing a cover selection cannot include a replacement cover.")
        if resolved_cover_path is None and normalized_remote_url is None and not clear_selection:
            raise ValueError("Cover selection requires a local path or linked remote URL.")
        if resolved_cover_path is not None and normalized_remote_url is not None:
            raise ValueError("Cover selection cannot persist local and linked remote covers together.")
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
            connection.execute(_inventory_publication_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
            if (
                expected_inventory_mutation_revision is not None
                and _load_inventory_mutation_revision(connection)
                != int(expected_inventory_mutation_revision)
            ):
                raise ScanCachePublicationSuperseded(
                    "Inventory changed while cover selection was prepared."
                )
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
                    ),
                    {
                        "track_paths": normalized_track_paths,
                        # The changed rows carry the cover revision this write produces
                        # (current, plus the increment that follows a guarded update), so
                        # a scan saving meanwhile keeps this newer cover (save_snapshot).
                        # The advisory lock above orders cover writes.
                        "cover_revision_after_write_offset": int(increments_after_update),
                        "selected_cover_path": str(resolved_cover_path) if resolved_cover_path else None,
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
                connection.commit()
                return {
                    "album_rows_updated": 0,
                    "track_file_rows_updated": 0,
                    "blocked_by_user_selection": True,
                }
            if blocked_by_expected_cover_state:
                connection.commit()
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
            if commit_guard is not None:
                commit_guard(connection.commit)
        return {
            "album_rows_updated": album_rows_updated,
            "track_file_rows_updated": track_file_rows_updated,
        }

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
    ) -> dict[str, object]:
        source_album_name = str(next(iter(previous_entries.values())).get("album") or "").strip()
        # Membership is kept only on sibling evidence: every entry sharing an
        # edited track's album container, the edited tracks' own entries updated.
        evidence = (
            {**blank_album_evidence(set(normalized_paths)), **updated_file_entries}
            if blank_album_evidence is not None
            else updated_file_entries
        )
        retained_memberships = {
            path: infer_blank_album_membership(
                updated_file_entries[path],
                evidence.values(),
            )
            for path in normalized_paths
        }
        retain_album_membership = bool(source_album_name) and all(
            str(inferred or "").casefold() == source_album_name.casefold()
            for inferred in retained_memberships.values()
        )
        input_rows = [
            {
                "private_path": path,
                "file_entry": {
                    **_structural_file_entry_delta(
                        previous_entries[path],
                        updated_file_entries[path],
                    ),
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
            connection.execute(_inventory_publication_advisory_lock_sql())
            connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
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
                track_rows_updated != input_path_count
                or track_file_rows_updated != input_path_count
                or inventory_mutation_revision < 1
            ):
                raise RuntimeError("Targeted blank Album persistence did not update the selected inventory.")
            committed_relation_state = (
                _patch_structural_relation_projection(
                    connection,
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
            if before_commit is not None:
                before_commit(connection)
            if commit_guard is not None:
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

    def _persist_detached_album_restore(
        self,
        *,
        normalized_paths: list[str],
        previous_entries: dict[str, dict[str, object]],
        updated_entries: dict[str, dict[str, object]],
        commit_guard: Callable[[Callable[[], object]], object] | None,
        before_commit: Callable[[Any], object] | None,
        rebuild_relation_projection: bool,
    ) -> dict[str, object]:
        destination_album = _structural_destination_album_projection(
            self._build_albums,
            updated_entries,
            frozenset({"album"}),
        )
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
        input_rows = [
            {
                "private_path": path,
                "file_entry": _structural_file_entry_delta(
                    previous_entries[path],
                    updated_entries[path],
                ),
            }
            for path in normalized_paths
        ]
        if len(album_rows) != 1 or len(input_rows) != len(normalized_paths):
            raise RuntimeError(
                "Detached Album restoration did not project the complete selected inventory."
            )

        committed_relation_state: dict[str, object] | None = None
        with self._connect_to_database() as connection:
            connection.execute(_inventory_publication_advisory_lock_sql())
            connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
            for row in artist_rows:
                connection.execute(_upsert_local_artist_sql(), row)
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
                or track_rows_updated != input_path_count
                or track_file_rows_updated != input_path_count
                or inventory_mutation_revision < 1
                or destination_album_id < 1
            ):
                raise RuntimeError(
                    "Detached Album restoration did not update the complete album inventory."
                )
            _execute_semantic_local_album_reconciliation(
                connection,
                target_album_ids=(destination_album_id,),
            )
            committed_relation_state = (
                _patch_structural_relation_projection(
                    connection,
                    previous_entries=previous_entries,
                    updated_entries=updated_entries,
                    source_album_vacated=(
                        source_album_count == 1
                        and source_album_track_file_count == input_path_count
                    ),
                )
                if rebuild_relation_projection
                else None
            )
            if before_commit is not None:
                before_commit(connection)
            if commit_guard is not None:
                commit_guard(connection.commit)

        persistence_result: dict[str, object] = {
            "album_rows_updated": 1,
            "destination_album_id": destination_album_id,
            "track_rows_updated": track_rows_updated,
            "track_file_rows_updated": track_file_rows_updated,
            "inventory_mutation_revision": inventory_mutation_revision,
            "retained_album_membership": False,
        }
        if committed_relation_state is not None:
            persistence_result.update(committed_relation_state)
        return persistence_result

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
        normalized_paths = sorted(
            {str(path or "").strip() for path in changed_paths if str(path or "").strip()}
        )
        if not normalized_paths:
            raise ValueError("Structural tag persistence requires at least one changed path.")
        normalized_changed_fields = frozenset(changed_field_names)
        targeted_inventory_edit = bool(normalized_changed_fields) and (
            normalized_changed_fields <= _TARGETED_INVENTORY_EDIT_FIELDS
        )
        if (
            normalized_changed_fields not in _TARGETED_STRUCTURAL_EDIT_FIELD_SETS
            and not targeted_inventory_edit
        ):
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

        if targeted_inventory_edit:
            input_rows = [
                {
                    "private_path": path,
                    "file_entry": _structural_file_entry_delta(
                        previous_entries[path],
                        updated_entries[path],
                    ),
                }
                for path in normalized_paths
            ]
            with self._connect_to_database() as connection:
                connection.execute(_inventory_publication_advisory_lock_sql())
                _ensure_bootstrap_context(connection)
                result = _row_mapping(
                    _first_row(
                        connection.execute(
                            _persist_targeted_inventory_tag_edit_sql(),
                            {
                                "changed_paths": normalized_paths,
                                "input_rows": _jsonb(input_rows),
                                "source": _SOURCE,
                            },
                        )
                    )
                )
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
                    or track_rows_updated != input_path_count
                    or track_file_rows_updated != input_path_count
                    or inventory_mutation_revision < 1
                ):
                    raise RuntimeError(
                        "Targeted inventory tag persistence did not update every selected file."
                    )
                if before_commit is not None:
                    before_commit(connection)
                if commit_guard is not None:
                    commit_guard(connection.commit)

            return {
                "album_rows_updated": 0,
                "track_rows_updated": track_rows_updated,
                "track_file_rows_updated": track_file_rows_updated,
                "inventory_mutation_revision": inventory_mutation_revision,
            }

        previous_album_names = {
            str(entry.get("album") or "").strip()
            for entry in previous_entries.values()
        }
        destination_album_names = {
            str(entry.get("album") or "").strip()
            for entry in updated_entries.values()
        }
        exception_only_edit = bool(normalized_changed_fields) and (
            normalized_changed_fields
            <= frozenset({"exception_type", "custom_collection_name"})
        )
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
            normalized_changed_fields == frozenset({"album"})
            and all(
                normalize_exception_value(entry.get("exception_type"))
                for entry in previous_entries.values()
            )
        )
        if len(previous_album_names) != 1:
            raise RuntimeError("Structural tag persistence requires one source album.")
        if (
            normalized_changed_fields == frozenset({"album"})
            and destination_album_names == {""}
        ) or keeps_exception_detached_album or applies_non_album_exception or (
            clears_non_album_exception and destination_album_names == {""}
        ):
            return self._persist_blank_album_tag_edit(
                normalized_paths=normalized_paths,
                previous_entries=previous_entries,
                updated_file_entries=updated_file_entries,
                commit_guard=commit_guard,
                before_commit=before_commit,
                rebuild_relation_projection=rebuild_relation_projection,
                blank_album_evidence=blank_album_evidence,
            )
        if (
            (
                normalized_changed_fields == frozenset({"album"})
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
            )
        if len(destination_album_names) != 1 or not next(iter(destination_album_names), ""):
            raise RuntimeError("Structural tag persistence requires one destination album.")

        updates_release_year = normalized_changed_fields == frozenset({"year"})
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
                "file_entry": _structural_file_entry_delta(
                    previous_entries[path],
                    updated_entries[path],
                ),
            }
            for path in normalized_paths
        ]
        with self._connect_to_database() as connection:
            connection.execute(_inventory_publication_advisory_lock_sql())
            connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
            active_separate_release_keys = _load_separate_release_keys(connection)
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
            destination_artists, destination_albums, destination_credits, _, _ = (
                _inventory_rows_from_albums(
                    updated_entries, [destination_album], include_track_inventory=False,
                )
            )
            destination_metadata = _jsonb_compatible(destination_albums[0]["metadata"])
            result_row = _first_row(
                connection.execute(
                    _persist_structural_album_tag_edit_sql(
                        updates_release_year=updates_release_year,
                    ),
                    {
                        "changed_paths": normalized_paths,
                        "input_rows": _jsonb(input_rows),
                        "destination_album_key": destination_album_key,
                        "destination_artist_key": _key(destination_album.album_artist),
                        "destination_artist_name": destination_album.album_artist,
                        "destination_artist_metadata": _jsonb({
                            field: destination_metadata[field]
                            for field in ("album_artist", "artists", "is_compilation", "featured_artists")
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
                or track_rows_updated != input_path_count
                or track_file_rows_updated != input_path_count
                or inventory_mutation_revision < 1
                or destination_album_id < 1
            ):
                raise RuntimeError(
                    "Targeted structural tag persistence did not update the complete album inventory."
                )
            if result.get("inserted_destination_album"):
                for row in destination_artists:
                    connection.execute(_upsert_local_artist_sql(), row)
                for row in destination_credits:
                    connection.execute(_upsert_local_album_featured_artist_sql(), row)
            if (
                source_album_id
                and source_album_track_file_count == input_path_count
            ):
                connection.execute(
                    _rebind_cover_lookup_tasks_after_structural_edit_sql(),
                    {
                        "source_album_id": source_album_id,
                        "source_album_key": source_album_key,
                        "destination_album_id": destination_album_id,
                        "destination_album_key": destination_album_key,
                        "destination_album_title": str(
                            getattr(destination_album, "name", "")
                            or "Unknown Album"
                        ),
                        "destination_artist_name": destination_album.album_artist,
                        "destination_release_year": destination_release_year,
                    },
                )
            _execute_semantic_local_album_reconciliation(
                connection,
                target_album_ids=(destination_album_id,),
                allow_same_year_separate_release_merge=(
                    normalized_changed_fields == frozenset({"album"})
                ),
            )
            cover_album_ids = sorted(
                {source_album_id, destination_album_id} - {0}
            )
            if cover_album_ids:
                connection.execute(
                    _synchronize_album_cover_file_entries_sql(by_album_ids=True),
                    {
                        "album_ids": cover_album_ids,
                        "active_paths": sorted(normalized_paths),
                        "cover_inherited_from_structural_edit": (
                            input_path_count < source_album_track_file_count
                        ),
                    },
                )
            committed_relation_state = (
                _patch_structural_relation_projection(
                    connection,
                    previous_entries=previous_entries,
                    updated_entries=updated_entries,
                    source_album_vacated=(
                        source_album_track_file_count == input_path_count
                    ),
                )
                if rebuild_relation_projection
                else None
            )
            if before_commit is not None:
                before_commit(connection)
            if commit_guard is not None:
                commit_guard(connection.commit)

        persistence_result: dict[str, object] = {
            "album_rows_updated": album_rows_updated,
            "destination_album_id": destination_album_id,
            "destination_album_key": destination_album_key,
            "destination_artist_name": destination_album.album_artist,
            "track_rows_updated": track_rows_updated,
            "track_file_rows_updated": track_file_rows_updated,
            "inventory_mutation_revision": inventory_mutation_revision,
            "cover_inherited_from_structural_edit": (
                input_path_count < source_album_track_file_count
            ),
        }
        if committed_relation_state is not None:
            persistence_result.update(committed_relation_state)
        if source_album_id:
            persistence_result["source_album_id"] = source_album_id
        if persisted_separate_release_key:
            persistence_result["separate_release_key"] = (
                persisted_separate_release_key
            )
        if source_album_id and destination_album_id:
            from music_app.services import gallery_projection_postgres as gallery

            try:
                gallery.schedule_gallery_projection_refresh(
                    self._config,
                    connect=self._connect,
                )
            except Exception:
                _LOGGER.exception(
                    "Committed structural tag edit could not schedule gallery refresh."
                )
        return persistence_result

    def validate_structural_tag_edit(
        self,
        *,
        changed_paths: set[str],
        previous_file_entries: dict[str, dict[str, object]],
        updated_file_entries: dict[str, dict[str, object]],
        changed_field_names: set[str],
    ) -> None:
        normalized_paths = sorted(
            {str(path or "").strip() for path in changed_paths if str(path or "").strip()}
        )
        normalized_changed_fields = frozenset(changed_field_names)
        targeted_inventory_edit = bool(normalized_changed_fields) and (
            normalized_changed_fields <= _TARGETED_INVENTORY_EDIT_FIELDS
        )
        if (
            not normalized_paths
            or (
                normalized_changed_fields not in _TARGETED_STRUCTURAL_EDIT_FIELD_SETS
                and not targeted_inventory_edit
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
        if targeted_inventory_edit:
            return
        destination_album_names = {
            str(entry.get("album") or "").strip()
            for entry in updated_entries.values()
        }
        previous_album_names = {
            str(entry.get("album") or "").strip()
            for entry in previous_entries.values()
        }
        exception_only_edit = bool(normalized_changed_fields) and (
            normalized_changed_fields
            <= frozenset({"exception_type", "custom_collection_name"})
        )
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
            normalized_changed_fields == frozenset({"album"})
            and all(
                normalize_exception_value(entry.get("exception_type"))
                for entry in previous_entries.values()
            )
        )
        restores_blank_album = (
            normalized_changed_fields == frozenset({"album"})
            and previous_album_names == {""}
            and destination_album_names != {""}
        )
        uses_blank_album_persistence = (
            (
                normalized_changed_fields == frozenset({"album"})
                and destination_album_names == {""}
            )
            or restores_blank_album
            or keeps_exception_detached_album
            or applies_non_album_exception
            or (
                clears_non_album_exception
                and destination_album_names == {""}
            )
        )
        if uses_blank_album_persistence:
            with self._connect_to_database() as connection:
                connection.execute(_inventory_publication_advisory_lock_sql())
                _ensure_bootstrap_context(connection)
                result = _row_mapping(_first_row(connection.execute(
                    _validate_blank_album_tag_edit_sql(),
                    {"changed_paths": normalized_paths},
                )))
            input_path_count = int(result.get("input_path_count") or 0)
            resolved_path_count = int(result.get("resolved_path_count") or 0)
            source_album_count = int(result.get("source_album_count") or 0)
            source_album_track_file_count = int(result.get("source_album_track_file_count") or 0)
            if input_path_count != len(normalized_paths) or resolved_path_count != input_path_count:
                raise RuntimeError("Structural tag persistence must resolve every changed path.")
            if not restores_blank_album and (
                source_album_count > 1
                or (
                    source_album_count == 1
                    and source_album_track_file_count < input_path_count
                )
            ):
                raise RuntimeError("Structural tag persistence requires one source album.")
            return
        destination_album = _structural_destination_album_projection(
            self._build_albums,
            updated_entries,
            normalized_changed_fields,
        )
        destination_album_key = str(
            getattr(destination_album, "key", "") or ""
        ).strip()
        if not destination_album_key:
            raise RuntimeError(
                "Structural tag persistence could not derive the destination album key."
            )

        with self._connect_to_database() as connection:
            connection.execute(_inventory_publication_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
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
            raise RuntimeError(
                "Structural tag persistence must resolve every changed path."
            )
        restores_detached_album = (
            (
                normalized_changed_fields == frozenset({"album"})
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
    ) -> dict[str, object] | None:
        publication_started_at = perf_counter()
        committed_relation_state: dict[str, object] | None = None
        repaired_cover_entries: dict[str, dict[str, object]] = {}
        newer_cover_selections: dict[str, dict[str, object]] = {}
        with self._connect_to_database() as connection:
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
                built_albums = self._build_albums(
                    _file_cache_with_inferred_blank_album_memberships(entries),
                    effective_separate_release_keys,
                )
                return built_albums, _inventory_rows_from_albums(entries, built_albums)

            albums, (artist_rows, album_rows, featured_artist_rows, track_rows, track_file_rows) = (
                inventory_rows(file_cache)
            )
            connection.execute(_inventory_publication_advisory_lock_sql())
            connection.execute(relation_projection_advisory_lock_sql())
            _ensure_bootstrap_context(connection)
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
                merged_file_cache = _with_newer_cover_selections(file_cache, newer_cover_entries)
                if merged_file_cache is not file_cache:
                    newer_cover_selections = {
                        path: {
                            field: merged_file_cache[path].get(field)
                            for field in (*_SCAN_ENTRY_COVER_SELECTION_FIELDS, *_SCAN_ENTRY_COVER_SIZE_FIELDS)
                        }
                        for path in newer_cover_entries
                        if path in merged_file_cache
                    }
                    file_cache = merged_file_cache
                    albums, (artist_rows, album_rows, featured_artist_rows, track_rows, track_file_rows) = (
                        inventory_rows(file_cache)
                    )
            current_private_paths = [
                str(row["private_path"])
                for row in track_file_rows
                if str(row.get("private_path") or "")
            ]
            if (
                _load_inventory_mutation_revision(connection)
                != prepared_inventory_mutation_revision
            ):
                raise ScanCachePublicationSuperseded(
                    "Inventory changed through a structural tag edit while the scan snapshot was being prepared."
                )
            existing_snapshot = _load_existing_scan_snapshot(connection, root_identity)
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
                "relation_views": relation_views_payload,
                "written_at": datetime.now(timezone.utc).isoformat(),
            }
            _execute_pipeline_batches(
                connection,
                _upsert_local_artist_sql(),
                artist_rows,
            )
            _execute_semantic_local_album_key_adoptions(
                connection,
                album_rows,
                dependent_rows=(featured_artist_rows, track_rows),
            )
            _execute_pipeline_batches(
                connection,
                _upsert_local_album_sql(),
                album_rows,
            )
            _execute_pipeline_batches(
                connection,
                _upsert_local_album_featured_artist_sql(),
                featured_artist_rows,
            )
            connection.execute(
                _synchronize_local_album_featured_artists_sql(),
                {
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
                },
            )
            _upsert_local_tracks_and_retire_vacated_albums(connection, track_rows)
            _execute_set_based_batches(
                connection,
                _upsert_local_track_file_sql(),
                track_file_rows,
            )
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
            connection.execute(
                _mark_stale_track_files_sql(),
                {
                    "current_paths": current_private_paths,
                    "current_path_count": len(current_private_paths),
                    "source": _SOURCE,
                    "observed_root_ids": sorted(observed_library_root_ids or set()),
                    "stale_metadata": _jsonb(
                        {
                            "scan_cache": {
                                "source": _SOURCE,
                                "stale": True,
                                "stale_marked_at": datetime.now(timezone.utc).isoformat(),
                            }
                        }
                    ),
                },
            )
            relation_source_rows = list(
                connection.execute(load_relation_source_rows_sql()).fetchall()
            )
            source_fingerprint = relation_source_fingerprint(relation_source_rows)
            if rebuild_relation_projection:
                relation_views = build_relation_views_from_postgres_rows(
                    self._config,
                    relation_source_rows,
                )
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
            snapshot_payload["relation_views"] = relation_views_payload
            snapshot_payload["relations_last_built"] = _float_or_zero(
                resolved_relations_last_built
            )
            snapshot_payload[RELATION_PROJECTION_METADATA_KEY] = projection_metadata
            connection.execute(_save_scan_snapshot_sql(), {"scan_cache": _jsonb(snapshot_payload)})
            _seed_missing_tag_ratings(connection, self._config, albums)
            if before_commit is not None:
                before_commit(connection)
            if publication_commit_guard is not None:
                publication_commit_guard(connection.commit)
        if repaired_cover_entries or newer_cover_selections:
            # The caller applies these to the in-memory library, so it shows the
            # covers saved during the scan as well as repaired ones.
            committed_relation_state = dict(committed_relation_state or {})
            committed_relation_state["repaired_cover_entries"] = {
                **newer_cover_selections, **repaired_cover_entries,
            }
        return committed_relation_state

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


def _jsonb(value: object) -> object:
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


def _execute_set_based_batches(
    connection: Any,
    sql: str,
    rows: list[dict[str, object]],
) -> list[Any]:
    """Run `sql` once per batch; return each batch's cursor."""
    cursors = []
    for batch_start in range(0, len(rows), _PIPELINE_BATCH_SIZE):
        batch_end = min(batch_start + _PIPELINE_BATCH_SIZE, len(rows))
        batch = [
            _jsonb_compatible(row)
            for row in rows[batch_start:batch_end]
        ]
        cursors.append(connection.execute(sql, {"rows": _jsonb(batch)}))
    return cursors


def _upsert_local_tracks_and_retire_vacated_albums(
    connection: Any,
    track_rows: list[dict[str, object]],
) -> None:
    """Upsert scanned tracks, then retire album rows the moves emptied."""
    retire_vacated_local_albums(connection, [
        (move["vacated_album_id"], move["successor_album_id"])
        for cursor in _execute_set_based_batches(
            connection, _upsert_local_track_sql(), track_rows
        )
        for move in map(_row_mapping, cursor.fetchall())
    ])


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
                    {"incoming_albums": _jsonb(incoming_albums())},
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

    for statement in _semantic_local_album_key_adoption_sql():
        if "%(incoming_albums)s" in statement:
            adopted = connection.execute(
                statement,
                {"incoming_albums": _jsonb(incoming_albums())},
            )
            if adopted.rowcount < 1:
                connection.execute(
                    "drop table if exists pg_temp.semantic_album_key_adoptions"
                )
                return
        else:
            connection.execute(statement)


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


def _semantic_local_album_key_adoption_sql() -> tuple[str, ...]:
    sql = """
        drop table if exists pg_temp.semantic_album_key_adoptions;

        create temporary table semantic_album_key_adoptions (
          album_id bigint primary key,
          library_id bigint not null,
          previous_album_key text not null,
          canonical_album_key text not null,
          unique (library_id, canonical_album_key)
        ) on commit drop;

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
        )
        insert into pg_temp.semantic_album_key_adoptions (
          album_id,
          library_id,
          previous_album_key,
          canonical_album_key
        )
        select
          albums.id,
          albums.library_id,
          albums.album_key,
          incoming_albums.album_key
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
        from pg_temp.semantic_album_key_adoptions as adoptions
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
        using pg_temp.semantic_album_key_adoptions as adoptions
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
          left join pg_temp.semantic_album_key_adoptions as child_adoption
            on child_adoption.library_id = versions.library_id
           and child_adoption.previous_album_key = versions.child_key
          left join pg_temp.semantic_album_key_adoptions as parent_adoption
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
        using pg_temp.semantic_album_key_adoptions as adoptions
        where library.manual_versions.library_id = adoptions.library_id
          and (
            library.manual_versions.child_key =
              adoptions.previous_album_key
            or library.manual_versions.parent_key =
              adoptions.previous_album_key
          );

        update library.local_mbid_assertions as assertions
        set target_key = adoptions.canonical_album_key
        from pg_temp.semantic_album_key_adoptions as adoptions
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
        from pg_temp.semantic_album_key_adoptions as adoptions
        where tasks.library_id = adoptions.library_id
          and tasks.album_key = adoptions.previous_album_key;

        with updated_album_ratings as (
          update app.album_ratings as ratings
          set
            album_key = adoptions.canonical_album_key,
            updated_at = now()
          from pg_temp.semantic_album_key_adoptions as adoptions
          where ratings.library_id = adoptions.library_id
            and ratings.album_key = adoptions.previous_album_key
          returning ratings.id
        )
        update library.local_albums as albums
        set album_key = adoptions.canonical_album_key
        from pg_temp.semantic_album_key_adoptions as adoptions
        where albums.id = adoptions.album_id;

        drop table if exists pg_temp.semantic_album_key_adoptions;
    """
    return tuple(
        statement.strip()
        for statement in sql.split(";")
        if statement.strip()
    )


def _structural_file_entry_delta(
    previous_entry: dict[str, object],
    updated_entry: dict[str, object],
) -> dict[str, object]:
    """Return only request-owned changes; cover state is persisted separately."""
    delta: dict[str, object] = {}
    for key in set(previous_entry) | set(updated_entry):
        if key in _AUTHORITATIVE_COVER_FIELDS:
            continue
        if previous_entry.get(key, _MISSING_STRUCTURAL_VALUE) == updated_entry.get(
            key,
            _MISSING_STRUCTURAL_VALUE,
        ):
            continue
        if key in updated_entry:
            delta[str(key)] = _jsonb_compatible(updated_entry[key])
    return delta


def _file_cache_with_inferred_blank_album_memberships(
    file_cache: dict[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    """Project inferred membership while preserving raw blank file metadata."""
    entries = [entry for entry in file_cache.values() if isinstance(entry, dict)]
    projected = dict(file_cache)
    for cache_key, entry in file_cache.items():
        if not isinstance(entry, dict) or str(entry.get("album") or "").strip():
            continue
        inferred_album = infer_blank_album_membership(entry, entries)
        if inferred_album:
            projected[cache_key] = {**entry, "album": inferred_album}
    return projected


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
    if changed_field_names == frozenset({"artist"}):
        for entry in projection_entries.values():
            entry["artist"] = entry.get("album_artist") or entry.get("artist")
    destination_albums = build_albums(
        projection_entries,
        (
            set()
            if changed_field_names == frozenset({"year"})
            else active_separate_release_keys
        ),
    )
    if len(destination_albums) != 1:
        raise RuntimeError(
            "Structural tag persistence requires one destination album projection."
        )
    destination_album = destination_albums[0]
    if changed_field_names == frozenset({"year"}):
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


def _structural_artist_renames(
    previous_entries: dict[str, dict[str, object]],
    updated_entries: dict[str, dict[str, object]],
) -> dict[str, str] | None:
    """Each artist name the edit replaced, mapped to the one name that replaced it, field by field
    and track by track; None when a name became two different names."""
    renames: dict[str, set[str]] = {}
    for path, previous in previous_entries.items():
        updated = updated_entries.get(path) or {}
        for field in ("album_artist", "artist"):
            old = str(previous.get(field) or "").strip()
            new = str(updated.get(field) or "").strip()
            if old and new and old.casefold() != new.casefold():
                renames.setdefault(old, set()).add(new)
    if not renames or any(len(targets) != 1 for targets in renames.values()):
        return None
    return {old: next(iter(targets)) for old, targets in renames.items()}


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
) -> dict[str, object]:
    source_artist_names = _structural_entry_artist_names(previous_entries)
    snapshot_row = _first_row(connection.execute(_load_scan_snapshot_sql()))
    loaded_snapshot = (
        _row_mapping(snapshot_row).get("scan_cache")
        if snapshot_row is not None
        else None
    )
    next_scan_cache = dict(loaded_snapshot) if isinstance(loaded_snapshot, dict) else {}
    relation_views_payload = next_scan_cache.get("relation_views")
    projection_metadata = next_scan_cache.get(RELATION_PROJECTION_METADATA_KEY)
    relations_last_built = next_scan_cache.get("relations_last_built")
    if (
        not isinstance(relation_views_payload, dict)
        or not isinstance(projection_metadata, dict)
        or not isinstance(relations_last_built, (int, float))
    ):
        _LOGGER.info("Targeted relation patch refused (no ready relation projection to patch)")
        return {
            "projection_mode": "stale",
            "rebuild_reason": "structural_tag_edit_requires_full_projection",
            "orphaned_source_artists": (
                _orphaned_structural_source_artists(connection, source_artist_names)
                if source_album_vacated
                else []
            ),
        }

    destination_artist_names = _structural_entry_artist_names(updated_entries)
    affected_rows = [
        {
            "owner_artist_name": str(
                entry.get("album_artist") or entry.get("artist") or ""
            ).strip(),
            "album_artist": str(entry.get("album_artist") or "").strip(),
            "member_artist_name": str(entry.get("artist") or "").strip(),
        }
        for entry in updated_entries.values()
    ]
    current_views = deserialize_relation_views(relation_views_payload)
    # A typo renamed to its own canonical artist, with no file moved, stays in its alias group:
    # only that group's aliases and count change, recounted from the albums crediting it.
    folds = (
        structural_alias_folds(
            current_views,
            source_artist_names=source_artist_names,
            destination_artist_names=destination_artist_names,
        )
        if set(previous_entries) == set(updated_entries)
        else None
    )
    fold_orphans: list[str] = []
    # A renamed artist no other credit uses, with no file moved, carries its families over to the
    # name that replaced it: they held it only through the renamed albums, still in those folders.
    family_rename = None
    artist_album_counts = None
    renames = (
        _structural_artist_renames(previous_entries, updated_entries)
        if not folds and source_album_vacated and set(previous_entries) == set(updated_entries)
        else None
    )
    if renames and set(renames) >= {
        name for name in source_artist_names if name.casefold() not in {d.casefold() for d in destination_artist_names}
    } and relation_families_involve(current_views, source_artist_names | destination_artist_names):
        fold_orphans = _orphaned_structural_source_artists(connection, set(renames))
        if {name.casefold() for name in fold_orphans} == {name.casefold() for name in renames}:
            family_rename = renames
            artist_album_counts = load_relation_artist_album_counts(
                connection, source_artist_names | destination_artist_names,
            )
    try:
        if folds:
            fold_orphans = _orphaned_structural_source_artists(connection, set(folds))
            group_names = {
                str(alias).strip()
                for canonical in set(folds.values())
                for alias in current_views["canonical_to_aliases"].get(canonical) or []
            }
            patched_views = fold_structural_alias_relation_views(
                current_views,
                folds=folds,
                artist_album_counts=load_relation_artist_album_counts(connection, group_names),
                orphaned_source_names=set(fold_orphans),
            )
        else:
            patched_views = patch_structural_relation_views(
                current_views,
                affected_rows=affected_rows,
                source_artist_names=source_artist_names,
                destination_artist_names=destination_artist_names,
                source_album_vacated=source_album_vacated,
                family_rename=family_rename,
                artist_album_counts=artist_album_counts,
            )
    except TargetedRelationPatchUnsupported as refusal:
        # Why this save falls back to the whole-library rebuild (each remaining trigger is
        # tracked for the incremental relation projection).
        _LOGGER.info(
            "Targeted relation patch refused (%s): %s -> %s, fold=%s, family_rename=%s",
            refusal,
            sorted(source_artist_names),
            sorted(destination_artist_names),
            bool(folds),
            bool(family_rename),
        )
        next_scan_cache[RELATION_PROJECTION_METADATA_KEY] = {
            **projection_metadata,
            "status": "stale",
            "reason": "structural_tag_edit_requires_full_projection",
        }
        connection.execute(
            _save_scan_snapshot_sql(),
            {"scan_cache": _jsonb(next_scan_cache)},
        )
        return {
            "projection_mode": "stale",
            "rebuild_reason": "structural_tag_edit_requires_full_projection",
            "orphaned_source_artists": (
                _orphaned_structural_source_artists(connection, source_artist_names)
                if source_album_vacated
                else []
            ),
        }

    next_scan_cache["relation_views"] = serialize_relation_views(patched_views)
    next_scan_cache[RELATION_PROJECTION_METADATA_KEY] = {
        **projection_metadata,
        "status": "ready",
        "targeted_patch_reason": reason,
        "targeted_patch_timestamp": datetime.now(timezone.utc).isoformat(),
    }
    connection.execute(
        _save_scan_snapshot_sql(),
        {"scan_cache": _jsonb(next_scan_cache)},
    )
    patch_artist_search_projection_in_transaction(
        connection,
        patched_views,
        affected_artist_names=source_artist_names | destination_artist_names,
        metadata=next_scan_cache[RELATION_PROJECTION_METADATA_KEY],
        relations_last_built=relations_last_built,
    )
    remaining_artist_keys = {
        local_inventory_identity_key(
            artist.get("artist") if isinstance(artist, dict) else artist
        )
        for artist in patched_views.get("artists", [])
    }
    if family_rename:
        patch_artist_family_links_in_transaction(
            connection,
            patched_views,
            affected_artist_names=folder_related_changed_artists(current_views, patched_views),
            relations_last_built=relations_last_built,
        )
    # A folded typo was never a sidebar artist: whether it is gone is the database's answer.
    orphaned_source_artists = sorted(fold_orphans) if folds or family_rename else sorted(
        artist_name
        for artist_name in source_artist_names
        if local_inventory_identity_key(artist_name) not in remaining_artist_keys
    )
    return {
        "relation_views": patched_views,
        "relations_last_built": relations_last_built,
        "projection_mode": "targeted",
        "orphaned_source_artists": orphaned_source_artists,
    }


def _commit_structural_relation_projection(
    connection: Any,
    config: dict[str, object],
    *,
    reason: str = "structural_tag_edit",
) -> dict[str, object]:
    snapshot_row = _first_row(connection.execute(_load_scan_snapshot_sql()))
    loaded_snapshot = (
        _row_mapping(snapshot_row).get("scan_cache")
        if snapshot_row is not None
        else None
    )
    next_scan_cache = dict(loaded_snapshot) if isinstance(loaded_snapshot, dict) else {}
    relation_source_rows = list(connection.execute(load_relation_source_rows_sql()).fetchall())
    source_fingerprint = relation_source_fingerprint(relation_source_rows)
    projection_metadata = next_scan_cache.get(RELATION_PROJECTION_METADATA_KEY)
    # Inventory publication marks relations stale before this transaction checks
    # whether any relation inputs actually changed. Validate a ready candidate
    # against the freshly loaded source before restoring that status.
    was_stale = (
        isinstance(projection_metadata, dict)
        and projection_metadata.get("status") == "stale"
    )
    if was_stale:
        next_scan_cache[RELATION_PROJECTION_METADATA_KEY] = {
            **projection_metadata,
            "status": "ready",
        }
    if (
        not relation_projection_stale_reason(next_scan_cache)
        and next_scan_cache[RELATION_PROJECTION_METADATA_KEY]["built_from_fingerprint"]
        == source_fingerprint
    ):
        if was_stale:
            connection.execute(_save_scan_snapshot_sql(), {"scan_cache": _jsonb(next_scan_cache)})
        persisted_projection = _relation_projection_scan_cache_from_row(
            _first_row(connection.execute(_load_relation_projection_sql()))
        )
        if artist_search_projection_stale_reason(persisted_projection):
            replace_artist_search_projection_in_transaction(
                connection,
                next_scan_cache["relation_views"],
                metadata=next_scan_cache[RELATION_PROJECTION_METADATA_KEY],
                relations_last_built=_float_or_zero(next_scan_cache.get("relations_last_built")),
            )
        return {
            "relation_views": deserialize_relation_views(next_scan_cache["relation_views"]),
            "relations_last_built": _float_or_zero(next_scan_cache.get("relations_last_built")),
        }
    relation_views = build_relation_views_from_postgres_rows(config, relation_source_rows)
    if not relation_projection_structure_complete(relation_views):
        raise RuntimeError("Relation projection builder returned an incomplete projection.")
    relations_last_built = datetime.now(timezone.utc).timestamp()
    relation_views_payload = serialize_relation_views(relation_views)
    projection_metadata = build_ready_relation_projection_metadata(
        source_fingerprint,
        reason=reason,
        duration_ms=0.0,
        source_row_count=len(relation_source_rows),
    )
    replace_artist_family_projection_in_transaction(
        connection,
        relation_views_payload,
        relations_last_built=relations_last_built,
    )
    replace_artist_search_projection_in_transaction(
        connection,
        relation_views_payload,
        metadata=projection_metadata,
        relations_last_built=relations_last_built,
    )
    next_scan_cache["relation_views"] = relation_views_payload
    next_scan_cache["relations_last_built"] = relations_last_built
    next_scan_cache[RELATION_PROJECTION_METADATA_KEY] = projection_metadata
    connection.execute(_save_scan_snapshot_sql(), {"scan_cache": _jsonb(next_scan_cache)})
    return {
        "relation_views": deserialize_relation_views(relation_views_payload),
        "relations_last_built": relations_last_built,
    }


def _load_existing_scan_snapshot(connection: Any, root_identity: object) -> dict[str, object]:
    snapshot_row = _first_row(connection.execute(_load_scan_snapshot_sql()))
    snapshot_payload = _row_mapping(snapshot_row).get("scan_cache") if snapshot_row is not None else None
    if not isinstance(snapshot_payload, dict):
        return {}
    if str(snapshot_payload.get("library_root_identity") or "") != str(root_identity):
        return {}
    return snapshot_payload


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
    matched_file_entry = False
    for track in getattr(album, "tracks", []) or []:
        track_path = str(getattr(track, "path", "") or "").strip()
        file_entry = file_entries_by_path.get(track_path)
        if not isinstance(file_entry, dict):
            continue
        matched_file_entry = True
        raw_rating = file_entry.get("album_rating")
        if raw_rating is not None:
            return raw_rating
    if matched_file_entry:
        return None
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
    preserve_tagged_compilation_owner: bool = False,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    from music_app.services.album_local_membership import rejected_local_album_paths

    rejected_paths = rejected_local_album_paths(file_cache.values())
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
        persisted_album_artist = (
            owner_name
            if preserve_tagged_compilation_owner
            and _is_various_artist(owner_name)
            else getattr(album, "album_artist", None)
        )
        member_artist_names = _deduped_artist_names(getattr(album, "artists", []) or [])
        if not member_artist_names:
            if owner_name is not None:
                member_artist_names = [owner_name]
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
            preserve_tagged_compilation_owner
            and owner_name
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
        is_split_release = (
            str(getattr(album, "release_type", "") or "").strip().casefold()
            == "split"
            or bool(split_track_member_keys)
            and set(split_track_member_keys) == member_artist_keys
            and len(member_artist_keys) >= 2
        )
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
            track_artist_name = _text_or_none(getattr(track, "artist", None) or getattr(album, "album_artist", None))
            raw_track_artist_names = file_entry.get("artists")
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
            track_artist_names.extend(attached_track_artist_names)
            for attached_artist_name in attached_track_artist_names:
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
            track_file_rows.append(
                {
                    "track_key": track_key,
                    "private_path": private_path,
                    "relative_path": None,
                    "file_size_bytes": safe_int(file_entry.get("size")),
                    "modified_at_epoch": _float_or_zero(file_entry.get("mtime")),
                    "metadata": _jsonb(
                        {
                            "source": _SOURCE,
                            "library_root_id": file_entry.get("library_root_id"),
                            "library_root_category": file_entry.get("library_root_category"),
                            "scan_cache": {
                                "source": _SOURCE,
                                "stale": False,
                                "file_entry": serialize_file_entry(file_entry),
                            },
                        }
                    ),
                }
            )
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
                and not normalize_exception_value(file_entry.get("exception_type"))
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
        track_file_rows.append(
            {
                "track_key": track_key,
                "private_path": private_path,
                "relative_path": None,
                "file_size_bytes": safe_int(file_entry.get("size")),
                "modified_at_epoch": _float_or_zero(file_entry.get("mtime")),
                "metadata": _jsonb(
                    {
                        "source": _SOURCE,
                        "library_root_id": file_entry.get("library_root_id"),
                        "library_root_category": file_entry.get("library_root_category"),
                        "scan_cache": {
                            "source": _SOURCE,
                            "stale": False,
                            "file_entry": serialize_file_entry(file_entry),
                            "cache_only": True,
                        },
                    }
                ),
            }
        )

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
    hydrated_entry["album_id"] = row_payload.get("album_id")
    return path, hydrated_entry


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
        ) as cover_mutation_revision
        from library.libraries
        join bootstrap_context on bootstrap_context.library_id = library.libraries.id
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
        update library.libraries
           set metadata = coalesce(library.libraries.metadata, '{}'::jsonb)
             || jsonb_build_object(
                  'cover_mutation_revision',
                  coalesce(
                    nullif(library.libraries.metadata ->> 'cover_mutation_revision', '')::bigint,
                    0
                  ) + 1
                ),
               updated_at = now()
        from bootstrap_context
        where library.libraries.id = bootstrap_context.library_id;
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


def _increment_inventory_mutation_revision_sql() -> str:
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
             set metadata = jsonb_set(
                   coalesce(library.libraries.metadata, '{}'::jsonb)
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
                   '{scan_cache,relation_projection,status}',
                   to_jsonb('stale'::text),
                   true
                 ),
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
        select inventory_mutation_revision
        from updated_library
        limit 1;
    """


def _reconcile_semantic_local_albums_sql(
    *,
    target_album_ids: tuple[int, ...] | None = None,
    allow_same_year_separate_release_merge: bool = False,
) -> tuple[str, ...]:
    scoped_target_ids = tuple(
        sorted(
            {
                int(album_id)
                for album_id in (target_album_ids or ())
                if int(album_id) > 0
            }
        )
    )
    if allow_same_year_separate_release_merge and not scoped_target_ids:
        raise ValueError("Explicit release consolidation requires a targeted album identity.")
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
             and target_identity.artist_id is not distinct from
                 library.local_albums.artist_id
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

        drop table if exists pg_temp.semantic_album_candidates;
        create temporary table semantic_album_candidates (
          redundant_album_id bigint primary key,
          canonical_album_id bigint not null,
          library_id bigint not null,
          redundant_album_key text not null,
          canonical_album_key text not null
        ) on commit drop;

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
            min(library.local_albums.id) over (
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
            ) as canonical_album_id,
            first_value(library.local_albums.album_key) over (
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
              order by library.local_albums.id
            ) as canonical_album_key
            from library.local_albums
            join bootstrap_context
              on bootstrap_context.library_id =
                 library.local_albums.library_id
        """
        + target_identity_join_sql
        + """
            left join library.local_artists
              on library.local_artists.id = library.local_albums.artist_id
             and library.local_artists.library_id =
                 library.local_albums.library_id
            where nullif(btrim(library.local_albums.title), '') is not null
              and library.local_albums.artist_id is not null
              and (
        """
        + ("true" if allow_same_year_separate_release_merge else "false")
        + """
                or not exists (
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
                )
              )
          ) as ranked
          where ranked.album_id <> ranked.canonical_album_id
        )
        insert into pg_temp.semantic_album_candidates (
          redundant_album_id,
          canonical_album_id,
          library_id,
          redundant_album_key,
          canonical_album_key
        )
        select
          semantic_album_candidates.redundant_album_id,
          semantic_album_candidates.canonical_album_id,
          semantic_album_candidates.library_id,
          semantic_album_candidates.redundant_album_key,
          semantic_album_candidates.canonical_album_key
        from semantic_album_candidates;

        -- Acquire all album locks in stable ID order before moving dependents.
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
          cover_path = merged_album_projection.cover_path,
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
          metadata = coalesce(
            merged_metadata.metadata,
            library.local_albums.metadata
          )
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

        drop table if exists pg_temp.semantic_album_candidates;
    """
    )
    return tuple(
        statement.strip()
        for statement in sql.split(";")
        if statement.strip()
    )


def _execute_semantic_local_album_reconciliation(
    connection: Any,
    *,
    target_album_ids: tuple[int, ...] | None = None,
    allow_same_year_separate_release_merge: bool = False,
) -> None:
    scoped_target_ids = tuple(
        sorted(
            {
                int(album_id)
                for album_id in (target_album_ids or ())
                if int(album_id) > 0
            }
        )
    )
    if allow_same_year_separate_release_merge and not scoped_target_ids:
        raise ValueError("Explicit release consolidation requires a targeted album identity.")
    if not scoped_target_ids:
        for statement in _reconcile_semantic_local_albums_sql():
            connection.execute(statement)
        return
    for statement in _reconcile_semantic_local_albums_sql(
        target_album_ids=scoped_target_ids,
        allow_same_year_separate_release_merge=allow_same_year_separate_release_merge,
    ):
        if "%(target_album_ids)s" in statement:
            connection.execute(
                statement,
                {"target_album_ids": list(scoped_target_ids)},
            )
        else:
            connection.execute(statement)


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
                       'year', %(destination_release_year)s::integer
                     )
                   ),
              true
            )
        from bootstrap_context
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
            library.local_tracks.id as track_id,
            library.local_tracks.album_id as source_album_id,
            library.local_track_files.id as track_file_id,
            input_rows.file_entry
          from bootstrap_context
          join input_rows on true
          join library.local_track_files
            on library.local_track_files.private_path = input_rows.private_path
           and library.local_track_files.scan_cache_stale is false
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = bootstrap_context.library_id
        ),
        selection_scope as materialized (
          select
            (select count(*) from unnest(%(changed_paths)s::text[])) as input_path_count,
            count(*) as resolved_path_count,
            count(distinct selected_track_files.source_album_id) as source_album_count,
            min(selected_track_files.source_album_id) as source_album_id
          from selected_track_files
        ),
        source_album_track_files as materialized (
          select library.local_track_files.id
          from bootstrap_context
          join library.local_tracks
            on library.local_tracks.library_id = bootstrap_context.library_id
           and library.local_tracks.album_id = (select source_album_id from selection_scope)
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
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
                || jsonb_build_object('album', selected_track_files.file_entry -> 'album'),
              last_seen_at = now()
          from selected_track_files
          where library.local_tracks.id = selected_track_files.track_id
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
          where library.local_track_files.id = selected_track_files.track_file_id
            and (select count(*) from updated_tracks) =
                (select input_path_count from selection_scope)
          returning library.local_track_files.id
        ),
        updated_library as (
          update library.libraries
          set metadata = jsonb_set(
                coalesce(library.libraries.metadata, '{}'::jsonb)
                  || jsonb_build_object(
                       'inventory_mutation_revision',
                       coalesce(
                         nullif(library.libraries.metadata ->> 'inventory_mutation_revision', '')::bigint,
                         0
                       ) + 1
                     ),
                '{scan_cache}',
                coalesce(library.libraries.metadata -> 'scan_cache', '{}'::jsonb)
                  || jsonb_build_object(
                       'relation_projection',
                       coalesce(
                         library.libraries.metadata #> '{scan_cache,relation_projection}',
                         '{}'::jsonb
                       ) || jsonb_build_object(
                         'status', 'stale',
                         'rebuild_reason', 'structural_tag_edit'
                       )
                     ),
                true
              ),
              updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
            and (select count(*) from updated_tracks) =
                (select input_path_count from selection_scope)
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
              metadata = coalesce(library.local_tracks.metadata, '{}'::jsonb)
                || case
                     when selected_track_files.file_entry ? 'album'
                     then jsonb_build_object(
                            'album',
                            selected_track_files.file_entry -> 'album'
                          )
                     else '{}'::jsonb
                   end,
              last_seen_at = now()
          from selected_track_files
          cross join selection_scope
          where library.local_tracks.id = selected_track_files.track_id
            and selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.input_path_count = selection_scope.resolved_track_count
            and selection_scope.input_path_count =
                selection_scope.resolved_track_file_count
            and (select count(*) from destination_album) = 1
          returning library.local_tracks.id
        ),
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
            and selection_scope.input_path_count = selection_scope.resolved_track_count
            and selection_scope.input_path_count =
                selection_scope.resolved_track_file_count
            and (select count(*) from destination_album) = 1
          returning library.local_track_files.id
        ),
        updated_library as (
          update library.libraries
          set metadata = jsonb_set(
                coalesce(library.libraries.metadata, '{}'::jsonb)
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
                '{scan_cache}',
                coalesce(
                  library.libraries.metadata -> 'scan_cache',
                  '{}'::jsonb
                ) || jsonb_build_object(
                  'relation_projection',
                  coalesce(
                    library.libraries.metadata
                      #> '{scan_cache,relation_projection}',
                    '{}'::jsonb
                  ) || jsonb_build_object(
                    'status', 'stale',
                    'rebuild_reason', 'structural_tag_edit'
                  )
                ),
                true
              ),
              updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
            and (select count(*) from updated_tracks) =
                (select input_path_count from selection_scope)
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
          select incoming.private_path, incoming.file_entry
          from jsonb_to_recordset(%(input_rows)s::jsonb)
            as incoming(private_path text, file_entry jsonb)
        ),
        selected_track_files as materialized (
          select
            library.local_tracks.id as track_id,
            library.local_track_files.id as track_file_id,
            library.local_tracks.album_id,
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
              as resolved_track_file_count,
            count(*) as source_album_track_file_count
          from selected_track_files
        ),
        updated_tracks as (
          update library.local_tracks
          set title = case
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
                || selected_track_files.file_entry,
              last_seen_at = now()
          from selected_track_files
          cross join selection_scope
          where library.local_tracks.id = selected_track_files.track_id
            and selection_scope.input_path_count = selection_scope.resolved_path_count
            and selection_scope.input_path_count = selection_scope.resolved_track_count
            and selection_scope.input_path_count =
                selection_scope.resolved_track_file_count
          returning library.local_tracks.id
        ),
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
            and selection_scope.input_path_count = selection_scope.resolved_track_count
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
                (select input_path_count from selection_scope)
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
          (select source_album_track_file_count from selection_scope)
            as source_album_track_file_count,
          (select count(*) from updated_tracks) as track_rows_updated,
          (select count(*) from updated_track_files) as track_file_rows_updated,
          coalesce(
            (select inventory_mutation_revision from updated_library),
            0
          ) as inventory_mutation_revision;
    """


def _persist_structural_album_tag_edit_sql(
    *,
    updates_release_year: bool = False,
) -> str:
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
            count(distinct selected_track_files.source_album_id) as source_album_count,
            min(selected_track_files.source_album_id) as source_album_id
          from selected_track_files
        ),
        source_album_track_files as materialized (
          select library.local_track_files.id as track_file_id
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
            library.local_albums.id,
            library.local_albums.artist_id,
            library.local_albums.release_year
          from bootstrap_context
          join selection_scope
            on selection_scope.input_path_count = selection_scope.resolved_path_count
           and selection_scope.source_album_count = 1
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.id = selection_scope.source_album_id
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
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and (
                 library.local_albums.id = selection_scope.source_album_id
                 or library.local_albums.album_key = %(destination_album_key)s
                 or (
                      library.local_albums.artist_id is not distinct from
                        source_album_identity.artist_id
                      and lower(btrim(library.local_albums.title)) =
                        lower(btrim(%(destination_album_title)s))
                      and library.local_albums.release_year is not distinct from
                        case
                          when %(updates_release_year)s::boolean
                          then %(destination_release_year)s
                          else source_album_identity.release_year
                        end
                      and lower(
                            btrim(
                              coalesce(
                                library.local_albums.metadata ->> 'edition',
                                ''
                              )
                            )
                          ) = lower(btrim(%(destination_edition)s))
                    )
               )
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
            and not (
                  %(destination_is_explicit_separate)s::boolean
                  and (select input_path_count from selection_scope) = (
                        select count(*) from source_album_track_files
                      )
                )
            and (
                  locked_album_scope.album_key = %(destination_album_key)s
                  or (
                       locked_album_scope.artist_id is not distinct from
                         (select artist_id from source_album_identity)
                       and lower(btrim(locked_album_scope.title)) =
                         lower(btrim(%(destination_album_title)s))
                       and locked_album_scope.release_year is not distinct from
                         case
                           when %(updates_release_year)s::boolean
                           then %(destination_release_year)s
                           else (
                             select release_year
                             from source_album_identity
                           )
                         end
                       and lower(
                             btrim(
                               coalesce(
                                 locked_album_scope.metadata ->> 'edition',
                                 ''
                               )
                             )
                           ) = lower(btrim(%(destination_edition)s))
                     )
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
              last_seen_at = now()
          from renamed_source_album
          join validated_source_album
            on validated_source_album.id = renamed_source_album.id
          where library.local_album_featured_artists.album_id =
                renamed_source_album.id
            and library.local_album_featured_artists.featured_kind = 'owner'
            and library.local_album_featured_artists.artist_id =
                validated_source_album.artist_id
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
        + "(" + inserted_album_metadata_sql + ") || %(destination_artist_metadata)s::jsonb"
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
          where not exists (select 1 from inserted_destination_album)
             or library.local_album_featured_artists.metadata ->> 'source'
                  is distinct from %(source)s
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
              artist_id = (
                select resolved_track_artists.id
                from resolved_track_artists
                where resolved_track_artists.artist_key =
                      selected_track_files.track_artist_key
              ),
              metadata = coalesce(library.local_tracks.metadata, '{}'::jsonb)
                || case
                     when selected_track_files.file_entry ? 'album'
                     then jsonb_build_object(
                            'album',
                            selected_track_files.file_entry -> 'album'
                          )
                     else '{}'::jsonb
                   end,
              last_seen_at = now()
          from selected_track_files
          where library.local_tracks.id = selected_track_files.track_id
            and exists (select 1 from validated_source_album)
            and exists (select 1 from destination_album)
          returning library.local_tracks.id
        ),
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
                (select input_path_count from selection_scope)
            and (select count(*) from updated_track_files) =
                (select input_path_count from selection_scope)
        ),
        updated_library as (
          update library.libraries
          set metadata = jsonb_set(
                coalesce(library.libraries.metadata, '{}'::jsonb)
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
                '{scan_cache}',
                coalesce(library.libraries.metadata -> 'scan_cache', '{}'::jsonb)
                  || jsonb_build_object(
                       'relation_projection',
                       coalesce(
                         library.libraries.metadata #> '{scan_cache,relation_projection}',
                         '{}'::jsonb
                       ) || jsonb_build_object(
                         'status', 'stale',
                         'rebuild_reason', 'structural_tag_edit'
                       )
                     ),
                true
              ),
              updated_at = now()
          from bootstrap_context
          where library.libraries.id = bootstrap_context.library_id
            and (select count(*) from updated_track_files) =
                (select input_path_count from selection_scope)
            and (select count(*) from updated_tracks) =
                (select input_path_count from selection_scope)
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
          (select source_album_count from selection_scope) as source_album_count,
          (select count(*) from source_album_track_files) as source_album_track_file_count,
          0 as destination_conflict_count,
          (select count(*) from destination_album) as destination_album_count,
          (select id from validated_source_album) as source_album_id,
          (select album_key from validated_source_album) as source_album_key,
          (select id from destination_album) as destination_album_id,
          exists (select 1 from inserted_destination_album) as inserted_destination_album,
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
          join library.local_tracks
            on library.local_tracks.library_id = bootstrap_context.library_id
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
        if metadata_only else "library.libraries.metadata -> 'scan_cache' as scan_cache"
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


def _persist_local_cover_selection_sql(
    *,
    include_origin: bool = False,
    include_linked_remote: bool = False,
    include_expected_cover_state: bool = False,
    include_clear_selection: bool = False,
    include_explicit_selection: bool = False,
    include_reject_explicit_selection: bool = False,
    include_local_dimensions: bool = False,
) -> str:
    album_origin_json = (
        ", 'cover_selection_origin', %(cover_selection_origin)s::text"
        if include_origin
        else ""
    )
    if include_explicit_selection:
        album_origin_json += ", 'cover_selection_provenance', 'explicit'"
    local_dimensions_json = (
        ", 'local_cover_width', %(local_cover_width)s::integer, 'local_cover_height', %(local_cover_height)s::integer"
        if include_local_dimensions else ""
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
                'cover_selection_origin',
                'cover_selection_provenance',
                'cover_selection_repair_previous',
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
            coalesce((
              select nullif(library.libraries.metadata ->> 'cover_mutation_revision', '')::bigint
              from library.libraries
              where library.libraries.id = bootstrap_context.library_id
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
          __BLOCKED_SELECTION__ as blocked_by_user_selection,
          __BLOCKED_EXPECTED_COVER_STATE__ as blocked_by_expected_cover_state;
    """
    return (
        sql.replace("__ALBUM_METADATA__", album_metadata)
        .replace("__FILE_ENTRY_METADATA__", file_entry_metadata)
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
    rows = connection.execute(_load_separate_release_keys_sql()).fetchall()
    release_keys: set[str] = set()
    for row in rows:
        release_key = str(
            _row_mapping(row).get("release_key") or ""
        ).strip()
        if release_key:
            release_keys.add(release_key)
    return release_keys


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
        select library.separate_releases.release_key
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
            library.local_albums.album_key,
          library.local_albums.title as album_title,
          library.local_albums.release_year,
        library.local_albums.metadata ->> 'release_date' as release_date,
          library.local_albums.metadata ->> 'edition' as edition,
            library.local_track_files.scan_file_album_artist as album_artist,
          library.local_artists.artist_key
        from bootstrap_context
        join library.local_track_files
          on library.local_track_files.private_path = any(%(active_paths)s::text[])
         and library.local_track_files.scan_cache_stale is false
        join library.local_tracks
          on library.local_tracks.id = library.local_track_files.track_id
         and library.local_tracks.library_id = bootstrap_context.library_id
        join library.local_albums
          on library.local_albums.id = library.local_tracks.album_id
         and library.local_albums.library_id = bootstrap_context.library_id
        join library.local_artists
          on library.local_artists.id = library.local_albums.artist_id
         and library.local_artists.library_id = bootstrap_context.library_id;
    """


def _synchronize_album_cover_file_entries_sql(
    *, by_album_ids: bool = False,
) -> str:
    selection_fields = ", ".join(
        f"'{field}', album.metadata -> '{field}'"
        for field in ("cover_revision", *_ALBUM_COVER_AUTHORITY_FIELDS)
    )
    structural_cover_field = (
        ", 'cover_inherited_from_structural_edit', "
        "%(cover_inherited_from_structural_edit)s::boolean"
        if by_album_ids
        else ""
    )
    album_filter = (
        """(
          album.id = any(%(album_ids)s::bigint[])
          or exists (
            select 1
            from library.local_tracks as selected_tracks
            join library.local_track_files as selected_files
              on selected_files.track_id = selected_tracks.id
             and selected_files.scan_cache_stale is false
            where selected_tracks.album_id = album.id
              and selected_tracks.library_id = album.library_id
              and selected_files.private_path = any(%(active_paths)s::text[])
          )
        )"""
        if by_album_ids
        else "album.album_key = any(%(album_keys)s::text[])"
    )
    return f"""
        with repaired_albums as (
          select album.* from library.local_albums album
          join library.libraries lib on lib.id = album.library_id
          join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
          where owner.owner_key = 'local-bootstrap-owner' and lib.library_kind = 'local'
            and {album_filter}
        )
        update library.local_track_files files
        set metadata = jsonb_set(files.metadata, '{{scan_cache,file_entry}}',
          (files.metadata #> '{{scan_cache,file_entry}}') || jsonb_build_object(
            'album_id', album.id, 'cover_path', album.cover_path,
            {selection_fields}{structural_cover_field}
          ), true)
        from library.local_tracks tracks
        join repaired_albums album on album.id = tracks.album_id and album.library_id = tracks.library_id
        join library.library_roots roots on roots.library_id = tracks.library_id and roots.is_active is true
        where files.track_id = tracks.id and files.library_root_id = roots.id
          and files.scan_cache_stale is false and files.scan_file_entry_is_object is true
          and coalesce(files.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}', '') = ''
          and coalesce(files.metadata #>> '{{scan_cache,file_entry,exception_type}}', '') = ''
        returning files.private_path, files.metadata #> '{{scan_cache,file_entry}}' as file_entry
    """


def _load_cover_selections_sql() -> str:
    return """
        select album.id as album_id, album.cover_path,
               album.metadata ->> 'cover_selection_origin' as cover_selection_origin,
               album.metadata ->> 'cover_selection_provenance' as cover_selection_provenance,
               album.metadata ->> 'cover_revision' as cover_revision,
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


def _load_file_entries_sql(
    *, targeted_albums: bool = False, targeted_paths: bool = False, cover_changed_after: bool = False,
) -> str:
    album_filter = "and library.local_albums.album_key = any(%(album_keys)s::text[])" if targeted_albums else ""
    if targeted_paths:
        album_filter += " and library.local_track_files.private_path = any(%(paths)s::text[])"
    if cover_changed_after:
        album_filter += (
            " and (library.local_track_files.metadata ->> 'cover_mutation_revision')::bigint"
            " > %(cover_changed_after)s::bigint"
        )
    album_metadata_selection = (
        "library.local_albums.metadata as album_metadata,"
        if targeted_albums
        else ""
    )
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
          track_artists.name as track_artist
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
        where library.local_track_files.metadata #>> '{scan_cache,source}' = %(source)s
          and coalesce((library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean, false) is false
          __TARGETED_ALBUM_FILTER__
        order by library.local_track_files.private_path;
    """.replace(
        "__TARGETED_ALBUM_FILTER__", album_filter
    ).replace(
        "__TARGETED_ALBUM_METADATA_SELECTION__", album_metadata_selection
    )


def _save_scan_snapshot_sql() -> str:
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
        update library.libraries
           set metadata = library.libraries.metadata || jsonb_build_object('scan_cache', %(scan_cache)s::jsonb),
               updated_at = now()
        from bootstrap_context
        where library.libraries.id = bootstrap_context.library_id;
    """


def _upsert_local_artist_sql() -> str:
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
        insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)
        select bootstrap_context.library_id, %(artist_key)s, %(name)s, %(sort_name)s, %(metadata)s::jsonb
        from bootstrap_context
        on conflict (library_id, artist_key) do update
          set name = excluded.name,
              sort_name = excluded.sort_name,
              last_seen_at = now(),
              metadata = library.local_artists.metadata || excluded.metadata;
    """


def _inherited_cover_repair_guard_sql(existing_album: str, incoming_metadata: str) -> str:
    return f"""coalesce((
        {incoming_metadata} -> 'cover_selection_repair_previous' is not null
        and coalesce({existing_album}.metadata ->> 'cover_selection_provenance', '') <> 'explicit'
        and {existing_album}.cover_path = {incoming_metadata} #>> '{{cover_selection_repair_previous,cover_path}}'
        and coalesce({existing_album}.metadata ->> 'cover_revision', '') = coalesce({incoming_metadata} #>> '{{cover_selection_repair_previous,cover_revision}}', '')
        and coalesce({existing_album}.metadata ->> 'cover_selection_origin', '') = coalesce({incoming_metadata} #>> '{{cover_selection_repair_previous,cover_selection_origin}}', '')
    ), false)"""


def _kept_user_cover_path_sql(existing_album: str, incoming_cover_path: str, incoming_metadata: str) -> str:
    """A kept user choice whose path was lost takes back the very file it recorded.

    The album's own recorded cover revision must match the incoming cover's, which
    proves the incoming file is the one the user chose; nothing else is inferred.
    """
    return f"""coalesce({existing_album}.cover_path, case
                when nullif({existing_album}.metadata ->> 'remote_cover_url', '') is null
                 and nullif({existing_album}.metadata ->> 'cover_revision', '') = {incoming_metadata} ->> 'cover_revision'
                then {incoming_cover_path}
              end)"""


def _upsert_local_album_sql(
    *, preserve_existing_cover_authority: bool = True
) -> str:
    inherited_repair_guard = _inherited_cover_repair_guard_sql("library.local_albums", "excluded.metadata")
    kept_user_cover_path = _kept_user_cover_path_sql("library.local_albums", "excluded.cover_path", "excluded.metadata")
    cover_path_update = (
        f"""case
                when library.local_albums.metadata ->> 'cover_selection_origin' = 'user' and not {inherited_repair_guard}
                then {kept_user_cover_path}
                else excluded.cover_path
              end"""
        if preserve_existing_cover_authority
        else "excluded.cover_path"
    )
    metadata_update = (
        f"""library.local_albums.metadata || case
                when library.local_albums.metadata ->> 'cover_selection_origin' = 'user' and not {inherited_repair_guard}
                then excluded.metadata - array[{', '.join(repr(field) for field in _ALBUM_COVER_METADATA_FIELDS)}]
                else excluded.metadata
              end"""
        if preserve_existing_cover_authority
        else "library.local_albums.metadata || excluded.metadata"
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
          %(metadata)s::jsonb
        from bootstrap_context
        on conflict (library_id, album_key) do update
          set artist_id = excluded.artist_id,
              title = excluded.title,
              release_year = case
                when nullif(library.local_albums.metadata ->> 'release_date', '') is not null
                then library.local_albums.release_year
                else excluded.release_year
              end,
              cover_path = {cover_path_update},
              last_seen_at = now(),
              metadata = {metadata_update};
    """


def _update_targeted_album_aggregate_sql() -> str:
    inherited_repair_guard = _inherited_cover_repair_guard_sql("album", "(%(cover_metadata)s::jsonb)")
    kept_user_cover_path = _kept_user_cover_path_sql("album", "%(cover_path)s", "(%(cover_metadata)s::jsonb)")
    return f"""
        update library.local_albums as album
        set release_year = case
              when nullif(album.metadata ->> 'release_date', '') is not null
              then album.release_year else %(release_year)s end,
            cover_path = case
              when album.metadata ->> 'cover_selection_origin' = 'user' and not {inherited_repair_guard}
              then {kept_user_cover_path} else %(cover_path)s end,
            metadata = album.metadata || %(metadata)s || case
              when album.metadata ->> 'cover_selection_origin' = 'user' and not {inherited_repair_guard}
              then '{{}}'::jsonb else %(cover_metadata)s::jsonb end
        from library.libraries as owned_library, app.bootstrap_owners as owner
        where album.library_id = owned_library.id
          and owned_library.owner_account_id = owner.account_id
          and owned_library.name = 'Local Library'
          and owned_library.library_kind = 'local'
          and owner.owner_key = 'local-bootstrap-owner'
          and album.album_key = %(album_key)s;
    """


def _load_targeted_subtree_track_paths_sql() -> str:
    return """
        select distinct file.private_path
        from library.local_track_files as file
        join library.local_tracks as track on track.id = file.track_id
        join library.library_roots as root
          on root.id = file.library_root_id and root.library_id = track.library_id
        join library.libraries as owned_library on owned_library.id = track.library_id
        join app.bootstrap_owners as owner on owner.account_id = owned_library.owner_account_id
        where owner.owner_key = 'local-bootstrap-owner'
          and owned_library.name = 'Local Library'
          and owned_library.library_kind = 'local'
          and file.metadata #>> '{scan_cache,source}' = %(source)s
          and exists (
            select 1
            from jsonb_to_recordset(%(subtrees)s::jsonb) as subtree(root_id text, path text)
            where subtree.root_id = coalesce(nullif(root.metadata ->> 'root_id', ''), file.metadata ->> 'library_root_id')
              and starts_with(
                replace(file.private_path, E'\\\\', '/'),
                rtrim(replace(subtree.path, E'\\\\', '/'), '/') || '/'
              )
          )
        order by file.private_path;
    """


def _upsert_local_album_featured_artist_sql() -> str:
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
        on conflict (library_id, album_id, artist_id, featured_kind) do update
          set last_seen_at = now(),
              metadata = library.local_album_featured_artists.metadata
                         || (excluded.metadata - 'source');
    """


def _synchronize_local_album_featured_artists_sql() -> str:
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
        current_featured_rows as (
          select
            library.local_albums.id as album_id,
            library.local_artists.id as artist_id,
            incoming.featured_kind
          from jsonb_to_recordset(%(current_featured_rows)s::jsonb)
            as incoming(album_key text, artist_key text, featured_kind text)
          join bootstrap_context on true
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.album_key = incoming.album_key
          join library.local_artists
            on library.local_artists.library_id = bootstrap_context.library_id
           and library.local_artists.artist_key = incoming.artist_key
        )
        delete from library.local_album_featured_artists
        using bootstrap_context
        where library.local_album_featured_artists.library_id = bootstrap_context.library_id
          and library.local_album_featured_artists.metadata ->> 'source'
              = any(%(synchronized_sources)s::text[])
          and not exists (
            select 1
            from current_featured_rows
            where current_featured_rows.album_id = library.local_album_featured_artists.album_id
              and current_featured_rows.artist_id = library.local_album_featured_artists.artist_id
              and current_featured_rows.featured_kind = library.local_album_featured_artists.featured_kind
          );
    """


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
        returning library.local_tracks.id, library.local_tracks.album_id
        )
        -- The outer read shares the statement snapshot, so it sees each
        -- updated track's album before this upsert moved it.
        select distinct
          previous_track.album_id as vacated_album_id,
          upserted_tracks.album_id as successor_album_id
        from upserted_tracks
        join library.local_tracks as previous_track
          on previous_track.id = upserted_tracks.id
        where previous_track.album_id is not null
          and previous_track.album_id is distinct from upserted_tracks.album_id;
    """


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
            metadata jsonb
          )
        )
        insert into library.local_track_files (
          track_id, library_root_id, private_path, relative_path, file_size_bytes, modified_at, metadata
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
          input_rows.metadata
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
              ) #- '{scan_cache,stale_marked_at}'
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
          );
    """


def _mark_stale_track_files_sql() -> str:
    return """
        -- stale_marked_at is written only on the first active-to-stale transition.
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
        update library.local_track_files
           set metadata = jsonb_set(
                 coalesce(library.local_track_files.metadata, '{}'::jsonb),
                 '{scan_cache}',
                 coalesce(library.local_track_files.metadata -> 'scan_cache', '{}'::jsonb)
                   || jsonb_build_object(
                   'source', %(source)s,
                   'stale', true,
                   'stale_marked_at', coalesce(
                     library.local_track_files.metadata
                       #>> '{scan_cache,stale_marked_at}',
                     now()::text
                   )
                 ),
                 true
               ),
               last_seen_at = now()
        from library.local_tracks
        join bootstrap_context on bootstrap_context.library_id = library.local_tracks.library_id
        join library.library_roots
          on library.library_roots.library_id = bootstrap_context.library_id
        where library.local_track_files.track_id = library.local_tracks.id
          and library.library_roots.id = library.local_track_files.library_root_id
          and coalesce(
            nullif(btrim(library.local_track_files.metadata #>> '{scan_cache,source}'), ''),
            %(source)s
          ) = %(source)s
          and library.local_track_files.scan_cache_stale is false
          and coalesce(
            nullif(library.library_roots.metadata ->> 'root_id', ''),
            library.local_track_files.metadata ->> 'library_root_id'
          ) = any(%(observed_root_ids)s::text[])
          and (
            %(current_path_count)s = 0
            or library.local_track_files.private_path <> all(%(current_paths)s::text[])
          );
    """


def _synchronize_targeted_local_album_featured_artists_sql() -> str:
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
        affected_albums as (
          select library.local_albums.id as album_id
          from unnest(%(affected_album_keys)s::text[]) as affected(album_key)
          join bootstrap_context on true
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.album_key = affected.album_key
        ),
        current_featured_rows as (
          select library.local_albums.id as album_id,
                 library.local_artists.id as artist_id,
                 incoming.featured_kind
          from jsonb_to_recordset(%(current_featured_rows)s::jsonb)
            as incoming(album_key text, artist_key text, featured_kind text)
          join bootstrap_context on true
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.album_key = incoming.album_key
          join library.local_artists
            on library.local_artists.library_id = bootstrap_context.library_id
           and library.local_artists.artist_key = incoming.artist_key
        )
        delete from library.local_album_featured_artists
        using bootstrap_context, affected_albums
        where library.local_album_featured_artists.library_id = bootstrap_context.library_id
          and library.local_album_featured_artists.album_id = affected_albums.album_id
          and library.local_album_featured_artists.metadata ->> 'source'
              = any(%(synchronized_sources)s::text[])
          and not exists (
            select 1 from current_featured_rows
            where current_featured_rows.album_id = library.local_album_featured_artists.album_id
              and current_featured_rows.artist_id = library.local_album_featured_artists.artist_id
              and current_featured_rows.featured_kind = library.local_album_featured_artists.featured_kind
          );
    """


def _mark_targeted_track_files_stale_sql() -> str:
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
        ),
        matched_files as (
          select library.local_track_files.id
          from library.local_track_files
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
            and library.local_track_files.metadata #>> '{scan_cache,source}' = %(source)s
            and library.local_track_files.scan_cache_stale is false
            and library.local_track_files.private_path
              <> all(%(active_paths)s::text[])
            and (
              library.local_track_files.private_path = any(%(deleted_paths)s::text[])
              or exists (
                select 1
                from unnest(%(deleted_subtrees)s::text[]) as deleted_subtree(path)
                where starts_with(
                  replace(library.local_track_files.private_path, E'\\', '/'),
                  rtrim(replace(deleted_subtree.path, E'\\', '/'), '/') || '/'
                )
              )
            )
        ),
        updated_files as (
          update library.local_track_files
             set metadata = jsonb_set(
                   coalesce(library.local_track_files.metadata, '{}'::jsonb),
                   '{scan_cache}',
                   coalesce(library.local_track_files.metadata -> 'scan_cache', '{}'::jsonb)
                     || jsonb_build_object(
                     'source', %(source)s,
                     'stale', true,
                     'stale_marked_at', coalesce(
                       library.local_track_files.metadata
                         #>> '{scan_cache,stale_marked_at}',
                       now()::text
                     )
                   ),
                   true
                 ),
                 last_seen_at = now()
          from matched_files
          where library.local_track_files.id = matched_files.id
          returning library.local_track_files.track_id
        )
        select distinct library.local_albums.album_key as affected_album_key
        from updated_files
        join library.local_tracks
          on library.local_tracks.id = updated_files.track_id
        join library.local_albums
          on library.local_albums.id = library.local_tracks.album_id
        where library.local_albums.album_key is not null;
    """
