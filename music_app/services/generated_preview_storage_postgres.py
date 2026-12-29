from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager, nullcontext
from typing import Any
from uuid import UUID

from music_app.services.postgres_connections import leased_connection as _leased_connection
from music_app.services.postgres_connections import tcp_keepalives

try:  # pragma: no cover - optional outside the Postgres runtime.
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None


_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_MODES = frozenset({"album_folders", "custom"})
_TERMINAL_ITEM_STATES = frozenset({"completed", "failed", "skipped"})
_PREVIEW_RELOCATION_LOCK_KEY = 1_094_735_954


class PreviewStorageConflict(RuntimeError):
    pass


def is_generated_preview_storage_postgres_available(
    config: Mapping[str, object] | None,
) -> bool:
    return bool(
        config
        and str(config.get(_DATABASE_URL_KEY) or "").strip()
        and psycopg is not None
    )


class PostgresGeneratedPreviewStorageRepository:
    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or _connect
        # The move's advisory lock is a session lock held for the whole move: it needs a connection
        # of its own, which must never go back to the shared pool while it holds the lock.
        self._lock_connect = connect or _lock_session_connect

    def load(self) -> dict[str, object]:
        """The storage state with the inventory's counts, for the Server page: it reads every recorded preview."""
        return self._load(_load_sql())

    def load_state(self) -> dict[str, object]:
        """The storage row alone, for the relocation worker, which reads it every few seconds and after each batch."""
        return self._load("select * from app.generated_preview_storage where storage_key = 1;")

    def _load(self, sql: str) -> dict[str, object]:
        with self._connect_to_database() as connection:
            row = _first_row(connection.execute(sql))
        if row is None:
            raise RuntimeError("Generated preview storage singleton is missing.")
        return _row_mapping(row)

    def request_location(
        self,
        *,
        mode: str,
        root: str | None,
        expected_revision: int,
    ) -> dict[str, object]:
        normalized_mode, normalized_root = _validate_location(mode, root)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("A non-negative expected revision is required.")
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(
                    connection.execute(
                        _request_location_sql(),
                        {
                            "requested_mode": normalized_mode,
                            "requested_root": normalized_root,
                            "expected_revision": expected_revision,
                        },
                    )
                )
        if row is None:
            raise PreviewStorageConflict("Preview storage revision conflict.")
        return _row_mapping(row)

    def begin_operation(
        self,
        *,
        operation_id: str,
    ) -> dict[str, object]:
        normalized_operation_id = str(UUID(str(operation_id)))
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(
                    connection.execute(
                        _begin_operation_sql(),
                        {
                            "operation_id": normalized_operation_id,
                        },
                    )
                )
        if row is None:
            raise PreviewStorageConflict("A preview relocation is already active.")
        return _row_mapping(row)

    def record_inventory(
        self,
        *,
        current_path: str,
        album_preview_path: str,
        managed_relative_path: str,
        byte_count: int,
        sha256: str,
    ) -> dict[str, object]:
        normalized_sha256 = str(sha256).strip().casefold()
        if byte_count < 0 or len(normalized_sha256) != 64:
            raise ValueError("Generated preview inventory checksum is invalid.")
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(
                    connection.execute(
                        _record_inventory_sql(),
                        {
                            "current_path": str(current_path),
                            "album_preview_path": str(album_preview_path),
                            "managed_relative_path": str(managed_relative_path),
                            "byte_count": int(byte_count),
                            "sha256": normalized_sha256,
                        },
                    )
                )
        if row is None:
            raise RuntimeError("Generated preview inventory was not recorded.")
        return _row_mapping(row)

    @contextmanager
    def operation_lock(self):
        with self._lock_connect(self._required_database_url()) as connection:
            row = _first_row(
                connection.execute(
                    "select pg_try_advisory_lock(%(lock_key)s) as acquired;",
                    {"lock_key": _PREVIEW_RELOCATION_LOCK_KEY},
                )
            )
            acquired = bool(_row_mapping(row).get("acquired"))
            try:
                yield acquired
            finally:
                if acquired:
                    connection.execute(
                        "select pg_advisory_unlock(%(lock_key)s) as unlocked;",
                        {"lock_key": _PREVIEW_RELOCATION_LOCK_KEY},
                    )

    def stage_inventory(self, *, operation_id: str) -> int:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(
                    connection.execute(
                        _stage_inventory_sql(),
                        {"operation_id": str(UUID(str(operation_id)))},
                    )
                )
        return int(_row_mapping(row).get("staged_count") or 0)

    def claim_batch(self, *, operation_id: str, limit: int) -> list[dict[str, object]]:
        if type(limit) is not int or limit < 1 or limit > 100:
            raise ValueError("Preview relocation batch size must be between 1 and 100.")
        with self._connect_to_database() as connection:
            with _transaction(connection):
                rows = list(
                    connection.execute(
                        _claim_batch_sql(),
                        {"operation_id": str(UUID(str(operation_id))), "limit": limit},
                    ).fetchall()
                )
        return [_row_mapping(row) for row in rows]

    def recover_interrupted_items(self, *, operation_id: str) -> int:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                cursor = connection.execute(
                    _recover_interrupted_items_sql(),
                    {"operation_id": str(UUID(str(operation_id)))},
                )
        return int(cursor.rowcount)

    def complete_item(
        self,
        *,
        operation_id: str,
        item_id: int,
        status: str,
        byte_count: int,
        sha256: str,
        error: str | None = None,
    ) -> None:
        normalized_status = str(status or "").strip().casefold()
        if normalized_status not in _TERMINAL_ITEM_STATES:
            raise ValueError("Preview relocation item status is invalid.")
        if byte_count < 0 or len(str(sha256)) != 64:
            raise ValueError("Preview relocation item checksum is invalid.")
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(
                    connection.execute(
                        _complete_item_sql(),
                        {
                            "operation_id": str(UUID(str(operation_id))),
                            "item_id": int(item_id),
                            "status": normalized_status,
                            "byte_count": byte_count,
                            "sha256": str(sha256).casefold(),
                            "last_error": str(error)[:1000] if error else None,
                        },
                    )
                )
        if row is None:
            raise PreviewStorageConflict("Preview relocation item is no longer claimable.")

    def fail_item_cleanup(
        self,
        *,
        operation_id: str,
        item_id: int,
        error: str,
    ) -> None:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(
                    connection.execute(
                        _fail_item_cleanup_sql(),
                        {
                            "operation_id": str(UUID(str(operation_id))),
                            "item_id": int(item_id),
                            "last_error": str(error)[:1000],
                        },
                    )
                )
        if row is None:
            raise PreviewStorageConflict(
                "Preview relocation cleanup failure could not be recorded."
            )

    def covered_source_paths(self, *, operation_id: str) -> list[str]:
        """Where the move's previews came from, so their album folders can be cleaned afterwards."""
        with self._connect_to_database() as connection:
            rows = connection.execute(
                "select distinct source_path from app.generated_preview_relocation_items"
                " where operation_id = %(operation_id)s::uuid",
                {"operation_id": str(UUID(str(operation_id)))},
            ).fetchall()
        return [str(_row_mapping(row).get("source_path") or "") for row in rows]

    def finish_operation(self, operation_id: str) -> dict[str, object]:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                locked = _first_row(
                    connection.execute(
                        _lock_operation_sql(),
                        {"operation_id": str(UUID(str(operation_id)))},
                    )
                )
                if locked is None:
                    raise PreviewStorageConflict(
                        "Preview relocation cannot be finished."
                    )
                row = _first_row(
                    connection.execute(
                        _finish_operation_sql(),
                        {"operation_id": str(UUID(str(operation_id)))},
                    )
                )
        if row is None:
            raise PreviewStorageConflict("Preview relocation cannot be finished.")
        return _row_mapping(row)

    def cancel(self, operation_id: str) -> dict[str, object]:
        return self._transition(
            _cancel_sql(), operation_id, "Preview relocation is not cancelable."
        )

    def retry_failed(self, operation_id: str) -> dict[str, object]:
        return self._transition(
            _retry_failed_sql(), operation_id, "Preview relocation has no failed items."
        )

    def _transition(
        self, sql: str, operation_id: str, conflict_message: str
    ) -> dict[str, object]:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(
                    connection.execute(
                        sql, {"operation_id": str(UUID(str(operation_id)))}
                    )
                )
        if row is None:
            raise PreviewStorageConflict(conflict_message)
        return _row_mapping(row)

    def _connect_to_database(self):
        return self._connect(self._required_database_url())

    def _required_database_url(self) -> str:
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for preview storage.")
        return self._database_url


def serialize_preview_storage(
    state: Mapping[str, object], *, include_paths: bool
) -> dict[str, object]:
    payload = dict(state)
    if not include_paths:
        payload.pop("active_root", None)
        payload.pop("requested_root", None)
        payload.pop("failure_summary", None)
    return payload


def _connect(database_url: str):
    return _leased_connection(database_url)


def _lock_session_connect(database_url: str):
    if psycopg is None:
        raise RuntimeError("psycopg is required for generated preview storage.")
    return psycopg.connect(database_url, row_factory=dict_row, connect_timeout=2, **tcp_keepalives(database_url))


def _transaction(connection: Any):
    transaction = getattr(connection, "transaction", None)
    return transaction() if callable(transaction) else nullcontext()


def _first_row(cursor: object) -> object | None:
    fetchone = getattr(cursor, "fetchone", None)
    return fetchone() if callable(fetchone) else None


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, Mapping):
        return {str(key): value for key, value in row.items()}
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _validate_location(mode: str, root: str | None) -> tuple[str, str | None]:
    normalized_mode = str(mode or "").strip().casefold()
    normalized_root = str(root or "").strip() or None
    if normalized_mode not in _MODES:
        raise ValueError("Preview storage mode is invalid.")
    if normalized_mode == "custom" and normalized_root is None:
        raise ValueError("Custom preview storage requires a server path.")
    return normalized_mode, normalized_root if normalized_mode == "custom" else None


def _load_sql() -> str:
    return """
        select storage.*,
               inventory.inventory_count,
               inventory.inventory_bytes,
               outcomes.rechecked_count,
               outcomes.regenerate_later_count
        from app.generated_preview_storage storage
        cross join (
          select count(*) as inventory_count,
                 coalesce(sum(byte_count), 0) as inventory_bytes
          from app.generated_preview_inventory
        ) inventory
        -- UI-8: moved with a fresh checksum, or left to be regenerated (a cancel's skips record no checksum).
        cross join lateral (
          select count(*) filter (where item.status = 'completed' and item.actual_sha256 <> item.expected_sha256)
                   as rechecked_count,
                 count(*) filter (where item.status = 'skipped' and item.actual_sha256 is not null)
                   as regenerate_later_count
          from app.generated_preview_relocation_items item
          where item.operation_id = storage.operation_id
        ) outcomes
        where storage_key = 1;
    """


def _request_location_sql() -> str:
    return """
        update app.generated_preview_storage
        set requested_mode = %(requested_mode)s,
            requested_root = %(requested_root)s,
            revision = revision + 1,
            updated_at = now()
        where storage_key = 1
          and revision = %(expected_revision)s
          and requested_mode is null
          and operation_state not in ('queued', 'running', 'cancel_requested')
          and operation_state <> 'canceled'
        returning *;
    """


def _begin_operation_sql() -> str:
    return """
        with activated as (
          update app.generated_preview_storage
          set operation_id = %(operation_id)s::uuid,
              operation_state = 'queued',
              total_count = 0,
              completed_count = 0,
              failed_count = 0,
              total_bytes = 0,
              completed_bytes = 0,
              cancel_requested = false,
              failure_summary = '[]'::jsonb,
              updated_at = now()
          where storage_key = 1
            and requested_mode is not null
            and operation_state not in ('queued', 'running', 'cancel_requested')
          returning *
        )
        select * from activated;
    """


def _other_place(current_path: str, target_path: str) -> str:
    """Whether a preview is to move: one path written with \\ and with / is one place."""
    return f"replace({current_path}, E'\\\\', '/') <> replace({target_path}, E'\\\\', '/')"


def _stage_inventory_sql() -> str:
    return f"""
        with storage_state as (
          select *
          from app.generated_preview_storage
          where storage_key = 1
            and operation_id = %(operation_id)s::uuid
            and operation_state in ('queued', 'running', 'cancel_requested')
          for update
        ), staged as (
          insert into app.generated_preview_relocation_items (
            storage_key, operation_id, inventory_id, source_path, target_path,
            expected_bytes, expected_sha256
          )
          select storage.storage_key,
                 storage.operation_id,
                 inventory.id,
                 paths.source_path,
                 paths.target_path,
                 inventory.byte_count,
                 inventory.sha256
          from app.generated_preview_inventory inventory
          cross join storage_state storage
          cross join lateral (
            select
              inventory.current_path as source_path,
              case when storage.requested_mode = 'custom'
                then storage.requested_root || '/' || inventory.managed_relative_path
                else inventory.album_preview_path
              end as target_path
          ) paths
          where {_other_place("paths.source_path", "paths.target_path")}
          on conflict (operation_id, inventory_id) do nothing
          returning expected_bytes
        ), counted as (
          update app.generated_preview_storage storage
          set total_count = total_count + (select count(*) from staged),
              total_bytes = total_bytes + (select coalesce(sum(expected_bytes), 0) from staged),
              updated_at = now()
          where storage.storage_key = 1
            and storage.operation_id = %(operation_id)s::uuid
          returning storage.*
        )
        select count(*) as staged_count from staged;
    """


def _record_inventory_sql() -> str:
    return f"""
        with storage_state as (
          select *
          from app.generated_preview_storage
          where storage_key = 1
          for update
        ), inventory as (
          insert into app.generated_preview_inventory (
            current_path, album_preview_path, managed_relative_path, byte_count, sha256
          ) values (
            %(current_path)s, %(album_preview_path)s, %(managed_relative_path)s,
            %(byte_count)s, %(sha256)s
          )
          on conflict (managed_relative_path) do update
          set current_path = excluded.current_path,
              album_preview_path = excluded.album_preview_path,
              byte_count = excluded.byte_count,
              sha256 = excluded.sha256,
              -- Unchanged when the recorded preview is identical; the row still returns for what follows.
              updated_at = case
                when (generated_preview_inventory.current_path, generated_preview_inventory.album_preview_path,
                      generated_preview_inventory.byte_count, generated_preview_inventory.sha256)
                     is distinct from
                     (excluded.current_path, excluded.album_preview_path, excluded.byte_count, excluded.sha256)
                then now()
                else generated_preview_inventory.updated_at
              end
          returning *
        ), desired as (
          select storage.*,
                 inventory.id as inventory_id,
                 inventory.current_path,
                 inventory.byte_count,
                 inventory.sha256,
                 case when storage.requested_mode = 'custom'
                   then storage.requested_root || '/' || inventory.managed_relative_path
                   when storage.requested_mode = 'album_folders'
                   then inventory.album_preview_path
                 end as requested_target_path,
                 case when storage.mode = 'custom'
                   then storage.active_root || '/' || inventory.managed_relative_path
                   else inventory.album_preview_path
                 end as active_target_path
          from inventory
          cross join storage_state storage
        ), reopen_candidates as (
          select item.id,
                 item.expected_bytes as previous_expected_bytes,
                 item.actual_bytes as previous_actual_bytes
          from app.generated_preview_relocation_items item
          cross join desired
          where item.operation_id = desired.operation_id
            and item.inventory_id = desired.inventory_id
            and item.status = 'completed'
            and desired.requested_mode is not null
            and desired.operation_state in ('queued', 'running', 'cancel_requested')
            and {_other_place("desired.current_path", "desired.requested_target_path")}
          for update of item
        ), reopened as (
          update app.generated_preview_relocation_items item
          set status = 'pending',
              source_path = desired.current_path,
              target_path = desired.requested_target_path,
              expected_bytes = desired.byte_count,
              expected_sha256 = desired.sha256,
              actual_bytes = null,
              actual_sha256 = null,
              last_error = null,
              started_at = null,
              finished_at = null
          from desired, reopen_candidates candidate
          where item.id = candidate.id
          returning candidate.previous_expected_bytes,
                    candidate.previous_actual_bytes,
                    item.expected_bytes
        ), staged as (
          insert into app.generated_preview_relocation_items (
            storage_key, operation_id, inventory_id, source_path, target_path,
            expected_bytes, expected_sha256
          )
          select desired.storage_key,
                 desired.operation_id,
                 desired.inventory_id,
                 desired.current_path,
                 desired.requested_target_path,
                 desired.byte_count,
                 desired.sha256
          from desired
          where desired.requested_mode is not null
            and desired.operation_state in ('queued', 'running', 'cancel_requested')
            and {_other_place("desired.current_path", "desired.requested_target_path")}
          on conflict (operation_id, inventory_id) do nothing
          returning expected_bytes
        ), counted as (
          update app.generated_preview_storage storage
          set total_count = total_count + (select count(*) from staged),
              total_bytes = total_bytes
                + (select coalesce(sum(expected_bytes), 0) from staged)
                + (select coalesce(sum(expected_bytes - previous_expected_bytes), 0) from reopened),
              completed_count = completed_count - (select count(*) from reopened),
              completed_bytes = completed_bytes
                - (select coalesce(sum(previous_actual_bytes), 0) from reopened),
              updated_at = now()
          where storage.storage_key = 1
            and (exists (select 1 from staged) or exists (select 1 from reopened))
          returning storage.storage_key
        ), reconciliation_requested as (
          update app.generated_preview_storage storage
          set requested_mode = storage.mode,
              requested_root = storage.active_root,
              operation_id = gen_random_uuid(),
              operation_state = 'queued',
              total_count = 0,
              completed_count = 0,
              failed_count = 0,
              total_bytes = 0,
              completed_bytes = 0,
              cancel_requested = false,
              failure_summary = '[]'::jsonb,
              updated_at = now()
          from desired
          where storage.storage_key = 1
            and desired.requested_mode is null
            and desired.operation_state not in ('queued', 'running', 'cancel_requested')
            and {_other_place("desired.current_path", "desired.active_target_path")}
          returning storage.storage_key
        )
        select inventory.*,
               -- Whether the relocation worker has something to do; it needs no wake otherwise.
               desired.operation_state in ('queued', 'running', 'cancel_requested')
                 or (desired.operation_state = 'idle' and desired.requested_mode is not null)
                 or exists (select 1 from reconciliation_requested) as move_pending
        from inventory
        join desired on desired.inventory_id = inventory.id;
    """


def _claim_batch_sql() -> str:
    return """
        with activated as (
          update app.generated_preview_storage
          set operation_state = 'running', updated_at = now()
          where storage_key = 1
            and operation_id = %(operation_id)s::uuid
            and operation_state = 'queued'
          returning storage_key
        ), claimed as (
          select id
          from app.generated_preview_relocation_items
          -- The pending items of this move, as one range of the claim index: with plain equalities, the statistics of
          -- another move could make this read every item instead.
          where (operation_id, status, id) >= (%(operation_id)s::uuid, 'pending', 0)
            and (operation_id, status, id) <= (%(operation_id)s::uuid, 'pending', 9223372036854775807)
          -- By id, as move and status are fixed; named whole, so the index gives the order and nothing is sorted.
          order by operation_id, status, id
          for update skip locked
          limit %(limit)s
        )
        update app.generated_preview_relocation_items item
        set status = 'running', started_at = now(), attempt_count = attempt_count + 1
        -- By the list of their ids: a join could read every item to find them.
        where item.id = any(array(select id from claimed))
          and item.status = 'pending'
        returning item.*;
    """


def _recover_interrupted_items_sql() -> str:
    return """
    update app.generated_preview_relocation_items
    set status = 'pending', started_at = null
    where operation_id = %(operation_id)s::uuid
      and status = 'running';
    """


def _complete_item_sql() -> str:
    return """
        with item as materialized (
          -- By its own key first: named with its move and status in one condition, it could be looked up through the
          -- move, which reads every item of it.
          select id, operation_id
          from app.generated_preview_relocation_items
          where id = %(item_id)s
        ), finished as (
          update app.generated_preview_relocation_items
          set status = %(status)s,
              actual_bytes = %(byte_count)s,
              actual_sha256 = %(sha256)s,
              last_error = %(last_error)s,
              finished_at = now()
          where id = (select id from item where operation_id = %(operation_id)s::uuid)
            and status = 'running'
          returning *
        ), inventory_moved as (
          -- A preview re-checked during the move (UI-8) records the checksum it was moved with.
          update app.generated_preview_inventory inventory
          set current_path = finished.target_path,
              byte_count = case when %(status)s = 'completed' then finished.actual_bytes else inventory.byte_count end,
              sha256 = case when %(status)s = 'completed' then finished.actual_sha256 else inventory.sha256 end,
              updated_at = now()
          from finished
          -- One row, named by value: a join on it reads the inventory in key order up to the preview when the
          -- items' statistics are those of an earlier, smaller move.
          where inventory.id = (select inventory_id from finished)
            and %(status)s <> 'failed'
          returning inventory.id
        ), counted as (
          update app.generated_preview_storage storage
          set completed_count = completed_count + case when %(status)s <> 'failed' then 1 else 0 end,
              failed_count = failed_count + case when %(status)s = 'failed' then 1 else 0 end,
              completed_bytes = completed_bytes + case when %(status)s <> 'failed' then %(byte_count)s else 0 end,
              -- The planned bytes follow what was really moved: a re-checked preview's new size, none for a skip.
              total_bytes = total_bytes + case when %(status)s <> 'failed' then %(byte_count)s - finished.expected_bytes else 0 end,
              failure_summary = case
                when %(status)s = 'failed' and jsonb_array_length(failure_summary) < 20
                then failure_summary || jsonb_build_array(jsonb_build_object('item_id', %(item_id)s, 'error', %(last_error)s))
                else failure_summary
              end,
              updated_at = now()
          from finished
          where storage.operation_id = %(operation_id)s::uuid
          returning storage.storage_key
        )
        select id from finished;
    """


def _finish_operation_sql() -> str:
    return """
        with skipped as (
          update app.generated_preview_relocation_items item
          set status = 'skipped', finished_at = now()
          from app.generated_preview_storage storage
          where item.operation_id = %(operation_id)s::uuid
            and item.status = 'pending'
            and storage.storage_key = 1
            and storage.operation_id = item.operation_id
            and storage.cancel_requested
          returning item.id
        )
        update app.generated_preview_storage
        set mode = case
              when not cancel_requested and failed_count = 0 then requested_mode
              else mode
            end,
            active_root = case
              when not cancel_requested and failed_count = 0 then requested_root
              else active_root
            end,
            requested_mode = case
              when not cancel_requested and failed_count = 0 then null
              else requested_mode
            end,
            requested_root = case
              when not cancel_requested and failed_count = 0 then null
              else requested_root
            end,
            operation_state = case
              when cancel_requested then 'canceled'
              when failed_count > 0 then 'completed_with_failures'
              else 'completed'
            end,
            revision = revision + 1,
            updated_at = now()
        where storage_key = 1
          and operation_id = %(operation_id)s::uuid
          and operation_state in ('queued', 'running', 'cancel_requested')
          and not exists (
            select 1 from app.generated_preview_relocation_items
            where operation_id = %(operation_id)s::uuid
              and status = 'running'
          )
          and (
            cancel_requested
            or not exists (
              select 1 from app.generated_preview_relocation_items
              where operation_id = %(operation_id)s::uuid
                and status = 'pending'
            )
          )
        returning *;
    """


def _lock_operation_sql() -> str:
    return """
        select storage_key
        from app.generated_preview_storage
        where storage_key = 1
          and operation_id = %(operation_id)s::uuid
          and operation_state in ('queued', 'running', 'cancel_requested')
          and not exists (
            select 1
            from app.generated_preview_relocation_items item
            where item.operation_id = %(operation_id)s::uuid
              and item.status in ('pending', 'running')
              and (item.status = 'running' or not cancel_requested)
          )
        for update;
    """


def _fail_item_cleanup_sql() -> str:
    return """
        with finished as (
          update app.generated_preview_relocation_items
          set status = 'failed',
              last_error = %(last_error)s,
              finished_at = now()
          where id = %(item_id)s
            and operation_id = %(operation_id)s::uuid
            and status = 'completed'
          returning actual_bytes
        )
        update app.generated_preview_storage storage
        set completed_count = completed_count - 1,
            failed_count = failed_count + 1,
            completed_bytes = completed_bytes - finished.actual_bytes,
            failure_summary = case
              when jsonb_array_length(failure_summary) < 20
              then failure_summary || jsonb_build_array(
                jsonb_build_object('item_id', %(item_id)s, 'error', %(last_error)s)
              )
              else failure_summary
            end,
            updated_at = now()
        from finished
        where storage.storage_key = 1
          and storage.operation_id = %(operation_id)s::uuid
        returning storage.storage_key;
    """


def _cancel_sql() -> str:
    return """
        update app.generated_preview_storage
        set cancel_requested = true,
            operation_state = 'cancel_requested',
            updated_at = now()
        where storage_key = 1
          and operation_id = %(operation_id)s::uuid
          and operation_state in ('queued', 'running', 'cancel_requested')
        returning *;
    """


def _retry_failed_sql() -> str:
    return """
        with retryable as (
          select item.id, item.status, item.actual_sha256, item.actual_bytes, item.expected_bytes
          from app.generated_preview_relocation_items item
          join app.generated_preview_storage storage
            on storage.storage_key = 1 and storage.operation_id = item.operation_id
          where item.operation_id = %(operation_id)s::uuid
            and item.status in ('failed', 'skipped')
            and storage.operation_state in ('completed_with_failures', 'failed', 'canceled')
          for update of item
        ), retried as (
          update app.generated_preview_relocation_items item
          set status = 'pending', actual_bytes = null, actual_sha256 = null,
              last_error = null, started_at = null, finished_at = null
          from retryable
          where item.id = retryable.id
          returning item.id
        ), counted_skips as (
          -- A preview the move itself skipped was completed and counted (complete_item); moving it again
          -- takes its count back first, or completed_count passes total_count (FTC-PREVIEW-STORAGE-001).
          -- A preview a cancel skipped was never completed: it has no recorded checksum.
          select count(*) as item_count,
                 coalesce(sum(actual_bytes), 0) as moved_bytes,
                 coalesce(sum(actual_bytes - expected_bytes), 0) as planned_bytes_delta
          from retryable
          where status = 'skipped' and actual_sha256 is not null
        )
        update app.generated_preview_storage storage
        set operation_state = 'queued', failed_count = 0,
            completed_count = completed_count - (select item_count from counted_skips),
            completed_bytes = completed_bytes - (select moved_bytes from counted_skips),
            total_bytes = total_bytes - (select planned_bytes_delta from counted_skips),
            failure_summary = '[]'::jsonb, cancel_requested = false,
            updated_at = now()
        where storage.storage_key = 1
          and storage.operation_id = %(operation_id)s::uuid
          and storage.operation_state in ('completed_with_failures', 'failed', 'canceled')
          and (
            exists (select 1 from retried)
            or storage.operation_state = 'canceled'
          )
        returning storage.*;
    """
