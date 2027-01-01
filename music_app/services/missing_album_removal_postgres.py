"""Transactional confirmation of missing-album inventory removal."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from music_app.services.library_inventory_postgres import read_without_sequential_scans
from music_app.services.postgres_connections import leased_connection as _leased_connection


class MissingAlbumReappeared(RuntimeError):
    """Raised when an album has an active file at confirmation time."""


class MissingAlbumNotFound(RuntimeError):
    """Raised when the requested album is outside the current library."""


class MissingAlbumRootUnavailable(RuntimeError):
    """Raised when absence cannot be confirmed because an owning root is offline."""


class PostgresMissingAlbumRemovalService:
    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
        root_health_check: Callable[[str], bool] | None = None,
    ) -> None:
        self._config = config
        self._database_url = str(
            config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""
        ).strip()
        self._connect = connect or _connect
        self._root_health_check = root_health_check

    def keep_missing(self, album_key: object) -> None:
        """Record "Keep": a kept album is the user's and is never removed automatically, and Problematic Files does
        not list it until its files change again (``library_browse_postgres._missing_album_is_kept``)."""
        normalized_key = str(album_key or "").strip()
        if not normalized_key:
            raise ValueError("Invalid album key")
        with self._connect(self._database_url) as connection:
            row = connection.execute(_KEEP_MISSING_SQL, {"album_key": normalized_key}).fetchone()
        if row is None:
            raise MissingAlbumNotFound()
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

        queue_journaled_relation_drain(self._config)

    def confirm_removal(self, album_key: object) -> dict[str, object]:
        normalized_key = str(album_key or "").strip()
        if not normalized_key:
            raise ValueError("Invalid album key")
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required")
        from music_app.services.gallery_projection_postgres import gallery_projection_context
        from music_app.services.relation_projection_postgres import (
            inventory_publication_advisory_lock_sql,
            relation_projection_advisory_lock_sql,
        )
        from music_app.services.scoped_relation_projection import publish_affected_relation_projection_or_defer

        with self._connect(self._database_url) as connection:
            with connection.transaction():
                # The same locks and publication as every other inventory writer:
                # resolve ownership after publication is locked, then publish the
                # removal's relation journal before commit, so the gallery baseline
                # never trails a removed album.
                connection.execute(inventory_publication_advisory_lock_sql(caller="missing_album_removal"))
                connection.execute(relation_projection_advisory_lock_sql())
                gallery_context_before = gallery_projection_context(connection)
                root_ids: list[str] = []
                if self._root_health_check is not None:
                    root_ids = [
                        str(_row_mapping(root).get("root_id") or "").strip()
                        for root in connection.execute(
                            _missing_album_root_ids_sql(), {"album_key": normalized_key},
                        ).fetchall()
                    ]
                # The function and the triggers its deletes fire look rows up by key; on a small library the
                # planner would scan whole tables for each.
                row = read_without_sequential_scans(connection, lambda: connection.execute(
                    _confirm_missing_album_removal_sql(),
                    {"album_key": normalized_key},
                ).fetchone())
                result = _row_mapping(row)
                if not result.get("album_found"):
                    raise MissingAlbumNotFound()
                if int(result.get("active_file_count") or 0):
                    raise MissingAlbumReappeared()
                root_paths = [
                    Path(str(path))
                    for path in (result.get("root_private_paths") or [])
                    if str(path).strip()
                ]
                if (
                    int(result.get("unresolved_root_count") or 0)
                    or int(result.get("unhealthy_root_count") or 0)
                    or any(not path.is_dir() for path in root_paths)
                ):
                    raise MissingAlbumRootUnavailable()
                if any(
                    Path(str(path)).exists()
                    for path in (result.get("stale_private_paths") or [])
                    if str(path).strip()
                ):
                    raise MissingAlbumReappeared()
                if int(result.get("removed_album_count") or 0) != 1:
                    raise RuntimeError("Missing album removal did not remove one album")
                if self._root_health_check is not None:
                    try:
                        healthy = bool(root_ids) and all(
                            root_id and self._root_health_check(root_id)
                            for root_id in root_ids
                        )
                    except Exception:
                        healthy = False
                    if not healthy:
                        # This also rolls back changes made by the SQL function.
                        raise MissingAlbumRootUnavailable()
                # The removal's own track deletes queued the album for separation (0464), as an earlier write may
                # have; it is gone, so nothing of it is left to decide.
                from music_app.services.album_separation_drain import drop_marks_of_gone_albums

                drop_marks_of_gone_albums(connection)
                publish_affected_relation_projection_or_defer(
                    connection, album_keys=(normalized_key,), reason="missing_album_removal",
                    config=self._config,
                    expected_gallery_generation=(gallery_context_before or {}).get("generation"),
                )
                return {
                    "removed_album_key": str(result.get("removed_album_key") or ""),
                    "library_revision": int(
                        result.get("inventory_mutation_revision") or 0
                    ),
                }


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, Mapping):
        return dict(row)
    if row is None:
        return {}
    try:
        return dict(row)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return {}


def _connect(database_url: str):
    return _leased_connection(database_url)


# With the reason its files are missing now, as library_browse_postgres._album_missing_reason names it.
_KEEP_MISSING_SQL = """
    update library.local_albums albums
       set metadata = albums.metadata || jsonb_build_object('missing_kept_at', now()::text, 'missing_kept_reason', (
             select case when bool_or(files.metadata #>> '{scan_cache,missing_reason}' = 'unreachable') then 'unreachable'
                         when bool_and(files.metadata #>> '{scan_cache,missing_reason}' is not distinct from 'deleted')
                           then 'deleted' end
             from library.local_tracks tracks
             join library.local_track_files files on files.track_id = tracks.id
             where tracks.album_id = albums.id))
      from app.bootstrap_owners owners
      join library.libraries libraries
        on libraries.owner_account_id = owners.account_id
       and libraries.name = 'Local Library' and libraries.library_kind = 'local'
     where owners.owner_key = 'local-bootstrap-owner'
       and albums.library_id = libraries.id and albums.album_key = %(album_key)s
    returning albums.id, library.mark_problematic_album_dirty(albums.library_id, albums.id)
"""


def _confirm_missing_album_removal_sql() -> str:
    return "select * from library.confirm_missing_album_removal(%(album_key)s);"


def _missing_album_root_ids_sql() -> str:
    return """
select distinct coalesce(
  nullif(library.library_roots.metadata ->> 'root_id', ''),
  library.local_track_files.metadata ->> 'library_root_id'
) as root_id
from app.bootstrap_owners
join library.libraries
  on library.libraries.owner_account_id = app.bootstrap_owners.account_id
 and library.libraries.name = 'Local Library'
 and library.libraries.library_kind = 'local'
join library.local_albums
  on library.local_albums.library_id = library.libraries.id
join library.local_tracks
  on library.local_tracks.album_id = library.local_albums.id
join library.local_track_files
  on library.local_track_files.track_id = library.local_tracks.id
left join library.library_roots
  on library.library_roots.id = library.local_track_files.library_root_id
where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
  and library.local_albums.album_key = %(album_key)s;
"""
