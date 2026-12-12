from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.album_cover_candidate_publisher import (
    sanitize_persisted_candidate_snapshot,
)
from music_app.services.cover_mutation import guarded_cover_transaction
from music_app.services.postgres_connections import pooled_connection as _pooled_connection
from music_app.services.postgres_connections import leased_connection as _leased_connection

try:  # pragma: no cover - exercised only when the optional runtime driver exists.
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - keeps non-Postgres tooling importable.
    Jsonb = None


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_SEARCH_KINDS = frozenset({"automatic", "manual"})
_TERMINAL_STATUSES = frozenset({"completed", "failed"})
_ACTIVE_STATUSES = frozenset({"pending", "running"})
_SNAPSHOT_FIELDS = (
    "album_id",
    "search_generation",
    "search_kind",
    "status",
    "revision",
    "candidates",
    "best_candidate_id",
    "automatic_improvement_revision",
    "seen_automatic_improvement_revision",
    "automatic_improvement_candidate_id",
    "started_at",
    "updated_at",
    "finished_at",
)


class AlbumCoverCandidateSnapshotRepository:
    """Postgres authority for one cover-candidate snapshot per local album."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
        task_id: str = "",
    ) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._use_shared_connection_pool = connect is None
        self._connect = connect or _connect
        self._commit_guard = commit_guard
        self._task_id = str(task_id or "").strip()

    def _owns_search_generation(self, connection: Any, generation: str, *, finishing: bool = False) -> bool:
        # Publishing needs the task still searching. Ending the generation only needs it to still be the task's
        # current one: a lookup the server already interrupted ends its own snapshot too, which was left
        # "running" forever otherwise (sandbox2 album 405109, interrupted 11-17).
        if not self._task_id:
            return True
        row = connection.execute("""
            select task_key from ops.cover_lookup_tasks
            where task_key = %s
              and metadata #>> '{source_payload,search_generation}' = %s
              and (%s or status in ('pending', 'running'))
              and coalesce(metadata #>> '{source_payload,job_contract,job_kind}', '') <> 'save_remote_selection'
            for share
        """, (self._task_id, generation, finishing)).fetchone()
        return row is not None

    def get_for_album_context(
        self, *, album_id: int, finish_stale_before: datetime | None = None,
    ) -> dict[str, object] | None:
        """The album's snapshot. With `finish_stale_before` (a writing app), a generation still "running" with no
        activity since then and no running lookup task is first ended as failed: its search stopped without
        ending it (a server restart). Keyed by album; status housekeeping only, never a cover choice."""
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(connection.execute(_get_for_album_context_sql(), {"album_id": album_id}))
                if (
                    finish_stale_before is not None
                    and str(_row_mapping(row).get("status") or "") in _ACTIVE_STATUSES
                ):
                    row = _first_row(connection.execute(
                        _finish_stale_generation_sql(),
                        {"album_id": album_id, "stale_before": finish_stale_before},
                    )) or row
        return _snapshot_from_row(row)

    def stale_running_album_ids(self, *, stale_before: datetime) -> list[int]:
        """For the one-time repair only: albums whose snapshot the same rule would end, read once, never on requests."""
        with self._connect_to_database() as connection:
            rows = connection.execute(_stale_running_album_ids_sql(), {"stale_before": stale_before}).fetchall()
        return [int(_row_mapping(row)["album_id"]) for row in rows]

    def resolve_album_id_for_track_paths(
        self,
        *,
        track_paths: set[str],
    ) -> int | None:
        return self.resolve_album_ids_for_track_path_sets([track_paths])[0]

    def resolve_album_ids_for_track_path_sets(
        self,
        track_path_sets: list[set[str]],
    ) -> list[int | None]:
        """The album holding each set of track paths, over one connection."""
        normalized_sets = [
            sorted({str(path or "").strip() for path in track_paths if str(path or "").strip()})
            for track_paths in track_path_sets
        ]
        if not any(normalized_sets):
            return [None] * len(normalized_sets)
        with self._connect_to_database() as connection:
            return [
                _album_id_for_track_paths(connection, normalized_paths) if normalized_paths else None
                for normalized_paths in normalized_sets
            ]

    def current_album_key_replacing(self, *, stale_album_id: int, album_id: int) -> str | None:
        """The current album's key when the stale album holds no current track (a save retired it), else None."""
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(
                """
                select albums.album_key
                from library.local_albums as albums
                where albums.id = %(album_id)s::bigint
                  and not exists (
                    select 1
                    from library.local_tracks as tracks
                    join library.local_track_files as files
                      on files.track_id = tracks.id and files.scan_cache_stale is false
                    where tracks.album_id = %(stale_album_id)s::bigint
                  )
                """,
                {"album_id": album_id, "stale_album_id": stale_album_id},
            ))
        key = row[0] if isinstance(row, (tuple, list)) else _row_mapping(row).get("album_key")
        return str(key) if key else None

    def resolve_album_track_context(
        self,
        *,
        album_id: int | None,
        album_key: str | None,
    ) -> dict[str, object] | None:
        normalized_key = str(album_key or "").strip() or None
        if album_id is None and normalized_key is None:
            return None
        with self._connect_to_database() as connection:
            row = _first_row(
                connection.execute(
                    _resolve_album_track_context_sql(),
                    {"album_id": album_id, "album_key": normalized_key},
                )
            )
        payload = _row_mapping(row)
        track_paths = [
            str(path).strip()
            for path in list(payload.get("track_paths") or [])
            if str(path or "").strip()
        ]
        if payload.get("album_id") is None or not track_paths:
            return None
        return {
            "album_id": int(payload["album_id"]),
            **({"library_id": int(payload["library_id"])} if payload.get("library_id") is not None else {}),
            "album_key": str(payload.get("album_key") or ""),
            "track_paths": track_paths,
        }

    def publish_generation(
        self,
        *,
        album_id: int,
        search_generation: str,
        search_kind: str,
        search_started_at: str,
        candidates: list[dict[str, object]],
        best_candidate_id: str | None,
        automatic_improvement: bool,
    ) -> bool:
        normalized_kind = str(search_kind or "").strip().casefold()
        if normalized_kind not in _SEARCH_KINDS:
            raise ValueError("search_kind must be 'automatic' or 'manual'")
        normalized_candidates = [dict(item) for item in candidates if isinstance(item, Mapping)]
        if not normalized_candidates:
            return False
        params = {
            "album_id": album_id,
            "search_generation": str(search_generation),
            "search_kind": normalized_kind,
            "search_started_at": str(search_started_at),
            "candidates": _jsonb(normalized_candidates),
            "best_candidate_id": str(best_candidate_id).strip() if best_candidate_id else None,
            "automatic_improvement": bool(automatic_improvement),
        }
        with self._connect_to_database() as connection:
            with guarded_cover_transaction(_transaction(connection), self._commit_guard):
                if not self._owns_search_generation(connection, str(search_generation)):
                    return False
                row = _first_row(connection.execute(_publish_generation_sql(), params))
        return bool(_row_mapping(row).get("accepted"))

    def finish_generation(
        self,
        *,
        album_id: int,
        search_generation: str,
        status: str,
        candidates: list[dict[str, object]] | None = None,
        best_candidate_id: str | None = None,
    ) -> bool:
        normalized_status = str(status or "").strip().casefold()
        if normalized_status not in _TERMINAL_STATUSES:
            raise ValueError("status must be 'completed' or 'failed'")
        params = {
            "album_id": album_id,
            "search_generation": str(search_generation),
            "status": normalized_status,
            "candidates": _jsonb(candidates) if candidates is not None else None,
            "best_candidate_id": best_candidate_id,
        }
        with self._connect_to_database() as connection:
            with guarded_cover_transaction(_transaction(connection), self._commit_guard):
                if not self._owns_search_generation(connection, str(search_generation), finishing=True):
                    return False
                row = _first_row(connection.execute(_finish_generation_sql(), params))
        return bool(_row_mapping(row).get("accepted"))

    def mark_automatic_improvement(
        self,
        *,
        album_id: int,
        search_generation: str,
        candidate_id: str,
    ) -> bool:
        params = {
            "album_id": album_id,
            "search_generation": str(search_generation),
            "candidate_id": str(candidate_id or "").strip(),
        }
        if not params["candidate_id"]:
            return False
        with self._connect_to_database() as connection:
            with guarded_cover_transaction(_transaction(connection), self._commit_guard):
                row = _first_row(
                    connection.execute(_mark_automatic_improvement_sql(), params)
                )
        return bool(_row_mapping(row).get("accepted"))

    def mark_seen(self, *, album_id: int) -> dict[str, object] | None:
        with self._connect_to_database() as connection:
            with guarded_cover_transaction(_transaction(connection), self._commit_guard):
                row = _first_row(
                    connection.execute(_mark_seen_sql(), {"album_id": album_id})
                )
        return _snapshot_from_row(row)

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError(
                "ALBUM_HAVEN_APP_DATABASE_URL is required for cover candidate snapshots."
            )
        if self._use_shared_connection_pool:
            return _pooled_connection(self._database_url, workload="default")
        return self._connect(self._database_url)


class _NoopTransaction:
    def __enter__(self) -> "_NoopTransaction":
        return self

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        pass


def _album_id_for_track_paths(connection: Any, normalized_paths: list[str]) -> int | None:
    row = _first_row(
        connection.execute(
            _resolve_album_id_for_track_paths_sql(),
            {"track_paths": normalized_paths},
        )
    )
    album_id = _row_mapping(row).get("album_id")
    try:
        return int(album_id) if album_id is not None else None
    except (TypeError, ValueError):
        return None


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


def _transaction(connection: Any) -> Any:
    transaction = getattr(connection, "transaction", None)
    return transaction() if callable(transaction) else _NoopTransaction()


class _FallbackJsonb:
    def __init__(self, value: object) -> None:
        self.obj = value


def _jsonb(value: object) -> object:
    return Jsonb(value) if Jsonb is not None else _FallbackJsonb(value)


def _first_row(cursor: object) -> object | None:
    fetchone = getattr(cursor, "fetchone", None)
    if callable(fetchone):
        return fetchone()
    return None


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, Mapping):
        return {str(key): value for key, value in row.items()}
    if isinstance(row, (tuple, list)):
        return {
            field: row[index]
            for index, field in enumerate(_SNAPSHOT_FIELDS)
            if index < len(row)
        }
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _snapshot_from_row(row: object) -> dict[str, object] | None:
    if row is None:
        return None
    payload = _row_mapping(row)
    shaped_candidates, malformed = sanitize_persisted_candidate_snapshot(
        payload.get("candidates")
    )
    snapshot = {field: payload.get(field) for field in _SNAPSHOT_FIELDS}
    snapshot["candidates"] = shaped_candidates
    if malformed:
        snapshot["diagnostic"] = "malformed_candidate_snapshot"
    return snapshot


def _active_album_context_sql() -> str:
    return """
        with active_album as (
          select library.local_albums.id as album_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          join library.local_albums
            on library.local_albums.library_id = library.libraries.id
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            and library.local_albums.id = %(album_id)s
          limit 1
        )
    """


def _resolve_album_id_for_track_paths_sql() -> str:
    return """
        with active_library as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        requested_paths as (
          select distinct requested_path as private_path
          from unnest(%(track_paths)s::text[]) as requested_path
        ),
        resolved_tracks as (
          select
            requested_paths.private_path,
            library.local_tracks.album_id,
            library.local_track_files.scan_cache_stale as scan_cache_stale
          from requested_paths
          join library.local_track_files
            on library.local_track_files.private_path = requested_paths.private_path
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
          join active_library
            on active_library.library_id = library.local_tracks.library_id
          join library.local_albums as resolved_albums
            on resolved_albums.id = library.local_tracks.album_id
           and resolved_albums.library_id = active_library.library_id
          left join library.local_artists as resolved_artists
            on resolved_artists.id = resolved_albums.artist_id
          where library.local_tracks.album_id is not null
            and not (
              lower(btrim(coalesce(resolved_albums.title, ''))) in (
                '', 'unknown', 'unknown artist', 'unknown album', 'none', 'null'
              )
              and lower(btrim(coalesce(resolved_artists.name, ''))) in (
                '', 'unknown', 'unknown artist', 'unknown album', 'none', 'null'
              )
            )
        )
        select case
          when count(distinct resolved_tracks.album_id) = 1
           and count(distinct resolved_tracks.private_path)
               = cardinality(%(track_paths)s::text[])
           and bool_or(resolved_tracks.scan_cache_stale is false)
            then min(resolved_tracks.album_id)
          else null
        end as album_id
        from resolved_tracks;
    """


def _resolve_album_track_context_sql() -> str:
    return """
        with active_library as (
            select library.libraries.id as library_id
            from app.bootstrap_owners
            join library.libraries
              on library.libraries.owner_account_id = app.bootstrap_owners.account_id
             and library.libraries.name = 'Local Library'
             and library.libraries.library_kind = 'local'
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            limit 1
        ),
        selected_album as (
            select albums.id, albums.album_key
            from active_library
            join library.local_albums as albums
              on albums.library_id = active_library.library_id
            where (%(album_id)s::bigint is null or albums.id = %(album_id)s::bigint)
              and (%(album_key)s::text is null or albums.album_key = %(album_key)s::text)
        ),
        resolved_album as (
            select min(id) as album_id, min(album_key) as album_key
            from selected_album
            having count(*) = 1
        )
        select
            resolved_album.album_id,
            active_library.library_id,
            resolved_album.album_key,
            array_agg(distinct files.private_path order by files.private_path) as track_paths
        from active_library
        join resolved_album on true
        join library.local_tracks as tracks
          on tracks.album_id = resolved_album.album_id
         and tracks.library_id = active_library.library_id
        join library.local_track_files as files
          on files.track_id = tracks.id
         and files.scan_cache_stale is false
        group by resolved_album.album_id, resolved_album.album_key, active_library.library_id;
    """


def _returning_snapshot_sql() -> str:
    return """
          library.local_album_cover_candidate_snapshots.album_id,
          library.local_album_cover_candidate_snapshots.search_generation,
          library.local_album_cover_candidate_snapshots.search_kind,
          library.local_album_cover_candidate_snapshots.status,
          library.local_album_cover_candidate_snapshots.revision,
          library.local_album_cover_candidate_snapshots.candidates,
          library.local_album_cover_candidate_snapshots.best_candidate_id,
          library.local_album_cover_candidate_snapshots.automatic_improvement_revision,
          library.local_album_cover_candidate_snapshots.seen_automatic_improvement_revision,
          library.local_album_cover_candidate_snapshots.automatic_improvement_candidate_id,
          library.local_album_cover_candidate_snapshots.started_at,
          library.local_album_cover_candidate_snapshots.updated_at,
          library.local_album_cover_candidate_snapshots.finished_at
    """


def _get_for_album_context_sql() -> str:
    return (
        _active_album_context_sql()
        + """
        select
    """
        + _returning_snapshot_sql()
        + """
        from library.local_album_cover_candidate_snapshots
        join active_album
          on active_album.album_id = library.local_album_cover_candidate_snapshots.album_id;
    """
    )


# A generation nothing is running any more: no activity since `stale_before` and no pending or running lookup
# task for it (the status index finds the few running tasks).
_STALE_GENERATION_CONDITION_SQL = """
          library.local_album_cover_candidate_snapshots.status in ('pending', 'running')
          and library.local_album_cover_candidate_snapshots.updated_at < %(stale_before)s
          and not exists (
            select 1 from ops.cover_lookup_tasks
            where ops.cover_lookup_tasks.status in ('pending', 'running')
              and ops.cover_lookup_tasks.metadata #>> '{source_payload,search_generation}'
                = library.local_album_cover_candidate_snapshots.search_generation::text
          )
"""


def _finish_stale_generation_sql() -> str:
    return (
        _active_album_context_sql()
        + """
        update library.local_album_cover_candidate_snapshots
        set status = 'failed', updated_at = now(), finished_at = now()
        from active_album
        where library.local_album_cover_candidate_snapshots.album_id = active_album.album_id
          and """
        + _STALE_GENERATION_CONDITION_SQL
        + """
        returning """
        + _returning_snapshot_sql()
        + ";"
    )


def _stale_running_album_ids_sql() -> str:
    return """
        select album_id from library.local_album_cover_candidate_snapshots
        where """ + _STALE_GENERATION_CONDITION_SQL + """
        order by album_id;
    """


def _publish_generation_sql() -> str:
    return (
        _active_album_context_sql()
        + """
        insert into library.local_album_cover_candidate_snapshots (
          album_id,
          search_generation,
          search_kind,
          status,
          revision,
          candidates,
          best_candidate_id,
          automatic_improvement_revision,
          seen_automatic_improvement_revision,
          started_at,
          updated_at,
          finished_at
        )
        select
          active_album.album_id,
          %(search_generation)s::uuid,
          %(search_kind)s,
          'running',
          1,
          %(candidates)s::jsonb,
          %(best_candidate_id)s,
          case when %(automatic_improvement)s then 1 else 0 end,
          0,
          %(search_started_at)s::timestamptz,
          now(),
          null
        from active_album
        on conflict (album_id) do update
        set search_generation = excluded.search_generation,
            search_kind = excluded.search_kind,
            status = 'running',
            revision = case
              when library.local_album_cover_candidate_snapshots.candidates
                     is distinct from excluded.candidates
                or library.local_album_cover_candidate_snapshots.best_candidate_id
                     is distinct from excluded.best_candidate_id
                then library.local_album_cover_candidate_snapshots.revision + 1
              else library.local_album_cover_candidate_snapshots.revision
            end,
            candidates = excluded.candidates,
            best_candidate_id = excluded.best_candidate_id,
            automatic_improvement_revision =
              library.local_album_cover_candidate_snapshots.automatic_improvement_revision
              + case
                  when %(automatic_improvement)s
                   and (
                     library.local_album_cover_candidate_snapshots.candidates
                       is distinct from excluded.candidates
                     or library.local_album_cover_candidate_snapshots.best_candidate_id
                       is distinct from excluded.best_candidate_id
                   )
                    then 1
                  else 0
                end,
            started_at = case
              when library.local_album_cover_candidate_snapshots.search_generation
                   = excluded.search_generation
                then library.local_album_cover_candidate_snapshots.started_at
              else excluded.started_at
            end,
            updated_at = now(),
            finished_at = null
        where (
          library.local_album_cover_candidate_snapshots.search_generation
            = excluded.search_generation
          and library.local_album_cover_candidate_snapshots.status = 'running'
        )
        or (
          excluded.started_at > library.local_album_cover_candidate_snapshots.started_at
          and (
            library.local_album_cover_candidate_snapshots.status in ('completed', 'failed')
            or (
              library.local_album_cover_candidate_snapshots.status = 'running'
              and excluded.search_kind = 'manual'
              and library.local_album_cover_candidate_snapshots.search_kind = 'automatic'
            )
          )
        )
        returning true as accepted;
    """
    )


def _finish_generation_sql() -> str:
    return (
        _active_album_context_sql()
        + """
        update library.local_album_cover_candidate_snapshots
        set status = %(status)s,
            candidates = coalesce(%(candidates)s::jsonb, library.local_album_cover_candidate_snapshots.candidates),
            best_candidate_id = case when %(candidates)s::jsonb is null
              then library.local_album_cover_candidate_snapshots.best_candidate_id
              else %(best_candidate_id)s end,
            revision = library.local_album_cover_candidate_snapshots.revision
              + case when %(candidates)s::jsonb is null then 0 else 1 end,
            updated_at = now(),
            finished_at = now()
        from active_album
        where library.local_album_cover_candidate_snapshots.album_id = active_album.album_id
          and library.local_album_cover_candidate_snapshots.search_generation = %(search_generation)s::uuid
        returning true as accepted;
    """
    )


def _mark_automatic_improvement_sql() -> str:
    return (
        _active_album_context_sql()
        + """
        update library.local_album_cover_candidate_snapshots
        set automatic_improvement_revision = automatic_improvement_revision + 1,
            automatic_improvement_candidate_id = %(candidate_id)s,
            updated_at = now()
        from active_album
        where library.local_album_cover_candidate_snapshots.album_id = active_album.album_id
          and library.local_album_cover_candidate_snapshots.search_generation = %(search_generation)s::uuid
          and library.local_album_cover_candidate_snapshots.search_kind = 'automatic'
          and library.local_album_cover_candidate_snapshots.automatic_improvement_candidate_id
                is distinct from %(candidate_id)s
          and exists (
            select 1
            from jsonb_array_elements(
              library.local_album_cover_candidate_snapshots.candidates
            ) as candidate
            where candidate ->> 'id' = %(candidate_id)s
          )
        returning true as accepted;
    """
    )


def _mark_seen_sql() -> str:
    return (
        _active_album_context_sql()
        + """
        update library.local_album_cover_candidate_snapshots
        set seen_automatic_improvement_revision =
              library.local_album_cover_candidate_snapshots.automatic_improvement_revision,
            updated_at = now()
        from active_album
        where library.local_album_cover_candidate_snapshots.album_id = active_album.album_id
        returning
    """
        + _returning_snapshot_sql()
        + ";"
    )
