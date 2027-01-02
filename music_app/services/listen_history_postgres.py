from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import nullcontext
from datetime import datetime, timezone
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from music_app.services import foobar_track_numbers
from music_app.services.lastfm_track_numbers import track_numbers_sql
from music_app.services.postgres_connections import leased_connection as _leased_connection
from music_app.services.saved_lists import FORGET_COVERS_OF_PLAYED, forget_covers

try:  # pragma: no cover - exercised only when the optional runtime driver exists.
    import psycopg
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - allows import-time diagnostics without the Postgres driver.
    psycopg = None
    Jsonb = None


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_SOURCE = "runtime_listen_history_adapter"
_BACKFILL_SOURCE = "phase_6_json_file_backfill"
_MEASURED_SOURCE = "rendered_local_listen_session"
LASTFM_SCROBBLE_SOURCE_FAMILIES = (_SOURCE, _BACKFILL_SOURCE, _MEASURED_SOURCE)
# Submission states in which a listen no longer waits to be sent, and those whose outcome is
# unknown. The listen predicates in `listen_history` and their SQL forms below share them.
SETTLED_SUBMISSION_STATES = frozenset({"attempting", "sent", "uncertain", "accepted"})
UNVERIFIED_SUBMISSION_STATES = frozenset({"attempting", "uncertain"})


def is_listen_history_postgres_available(config: dict[str, object] | None) -> bool:
    if not isinstance(config, dict):
        return False
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    return bool(database_url) and psycopg is not None and callable(getattr(psycopg, "connect", None))


@dataclass(frozen=True)
class PendingListenEntry:
    entry: dict[str, object]
    account_id: int
    library_id: int
    row_id: int


class PostgresListenHistoryAdapter:
    def __init__(
        self,
        config: dict[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or _connect

    def load_items(self) -> list[dict[str, object]]:
        with self.connect() as connection:
            _ensure_bootstrap_context(connection)
            rows = list(connection.execute(_load_listen_history_sql()).fetchall())
        return [_listen_history_item_from_row(row) for row in rows]

    def load_scrobbled_play_count_lookup(
        self,
        track_refs: list[str] | tuple[str, ...],
    ) -> dict[str, int]:
        return self.load_track_play_numbers(track_refs)[0]

    def load_track_play_numbers(
        self,
        track_refs: list[str] | tuple[str, ...],
    ) -> tuple[dict[str, int], dict[str, dict[str, object]]]:
        """The named tracks' scrobbled plays here and, once the owner's Last.fm history is imported, their
        Last.fm numbers (lastfm_track_numbers) and their foobar2000 numbers (foobar_track_numbers) as the row
        fields `track_lastfm` and `track_foobar`, all by the requested name, in one statement."""
        normalized_track_refs = [
            normalize_track_ref(track_ref)
            for track_ref in track_refs
            if normalize_track_ref(track_ref)
        ]
        if not normalized_track_refs:
            return {}, {}
        with self.connect() as connection:
            _ensure_bootstrap_context(connection)
            rows = list(
                connection.execute(
                    _load_scrobbled_play_count_lookup_sql(),
                    {"track_refs": normalized_track_refs},
                ).fetchall()
            )
        lookup: dict[str, int] = {}
        carried: dict[str, dict[str, object]] = {}
        for row in rows:
            payload = _row_mapping(row, ("track_key", "scrobble_count", "track_lastfm", "track_foobar"))
            track_key = normalize_track_ref(payload.get("track_key"))
            if not track_key:
                continue
            if int(payload.get("scrobble_count") or 0):
                lookup[track_key] = int(payload["scrobble_count"])
            imported = {name: payload[name] for name in ("track_lastfm", "track_foobar")
                        if isinstance(payload.get(name), dict)}
            if imported:
                carried[track_key] = imported
        return lookup, carried

    def save_items(self, items: list[dict[str, object]]) -> None:
        normalized_items = [dict(item) for item in items if isinstance(item, dict)]
        with self.connect() as connection:
            with _transaction(connection):
                _ensure_bootstrap_context(connection)
                connection.execute(_delete_listen_history_sql())
                for index, item in enumerate(normalized_items):
                    source_entry_id = _source_entry_id(item, index)
                    connection.execute(
                        _insert_listen_history_sql(),
                        (
                            _listen_history_track_key(item),
                            _listen_history_timestamp(item) or datetime.now(timezone.utc).isoformat(),
                            source_entry_id,
                            _scrobble_status(item),
                            str(item.get("request_origin") or "").strip() or None,
                            _jsonb(
                                {
                                    "source": _SOURCE,
                                    "source_entry_id": source_entry_id,
                                    "source_payload": item,
                                }
                            ),
                        ),
                    )

    def load_pending_entries(
        self,
        *,
        limit: int | None = 25,
        eligible: Callable[[PendingListenEntry], bool] | None = None,
        connection: Any = None,
        include_unverified: bool = False,
    ):
        """Pending scrobbles with their row provenance; ``limit=None`` returns all of them.

        ``connection`` reads on the caller's connection instead of opening one, and
        ``include_unverified`` adds the listens whose submission outcome is unknown."""
        # This preserves the existing configured legacy retry family while
        # carrying its actual row provenance into delayed callbacks.
        from music_app.services.listen_history import is_pending_scrobble_entry, is_unverified_scrobble_entry
        with (nullcontext(connection) if connection is not None else self.connect()) as connection:
            rows = connection.execute(_load_listen_history_sql(include_provenance=True)).fetchall()
            measured_rows = connection.execute("""
                select * from integration.listen_history
                where measurement_version = 'rendered-pcm-v1'
                  and source_family = %s
                  and scrobble_status is distinct from 'scrobbled'
                order by played_at, id
            """, (_MEASURED_SOURCE,)).fetchall()
            rows.extend(measured_rows)
        result = []
        for row in rows:
            item = _listen_history_item_from_row(row)
            if row['account_id'] and row['library_id'] and (
                is_pending_scrobble_entry(item) or (include_unverified and is_unverified_scrobble_entry(item))
            ):
                pending = PendingListenEntry(item, row['account_id'], row['library_id'], row['id'])
                if eligible is not None and not eligible(pending):
                    continue
                result.append(pending)
                if limit is not None and len(result) >= max(1, int(limit)):
                    break
        return result

    def update_scoped_entry(self, *, account_id, library_id, row_id, entry_id, updates):
        with self.connect() as connection:
            if any(type(value) is not int or value <= 0 for value in (account_id, library_id)):
                raise ValueError("Exact listen update scope is required")
            if row_id is None:
                row = connection.execute("""select * from integration.listen_history
                    where account_id=%s and library_id=%s
                      and measurement_version='rendered-pcm-v1'
                      and metadata->'source_payload'->>'id'=%s for update""",
                    (account_id, library_id, entry_id)).fetchone()
            else:
                row = connection.execute('select * from integration.listen_history where id=%s and account_id=%s and library_id=%s for update', (row_id, account_id, library_id)).fetchone()
            if row is None:
                return None
            item = _listen_history_item_from_row(row)
            if str(item.get('id') or '') != str(entry_id):
                return None
            item.update(dict(updates))
            metadata = dict(row['metadata'] or {})
            metadata['source_payload'] = item
            connection.execute('update integration.listen_history set metadata=%s,scrobble_status=%s where id=%s and account_id=%s and library_id=%s', (_jsonb(metadata), _scrobble_status(item), row['id'], account_id, library_id))
            if row['track_id'] and _scrobble_status(item) == 'scrobbled':
                forget_covers(connection, account_id, [row['track_id']])
            return item

    def scrobble_status_counts(self, *, account_id: int, library_id: int) -> dict[str, int]:
        """The library's scrobbled, pending and too-old-for-Last.fm listens, counted in one query."""
        with self.connect() as connection:
            row = connection.execute(f"""
                with scoped as (
                    select metadata,
                        coalesce(case when metadata->'source_payload' ? 'scrobbled'
                            then metadata->'source_payload'->>'scrobbled' = 'true'
                            else scrobble_status = 'scrobbled' end, false) as accepted
                    from integration.listen_history
                    where account_id = %s and library_id = %s
                      and source_family = any(%s)
                )
                select count(*) filter (where accepted) as scrobbled,
                    count(*) filter (
                        where metadata->'source_payload'->>'scrobble_eligible' = 'true'
                        and not accepted
                        and {_waiting_to_send_sql("metadata->'source_payload'")}
                    ) as pending,
                    count(*) filter (
                        where not accepted
                        and metadata->'source_payload'->>'scrobble_submission_state' = 'too_old'
                    ) as too_old
                from scoped
            """, (account_id, library_id, list(LASTFM_SCROBBLE_SOURCE_FAMILIES))).fetchone()
        return {"listen_history_count": int(row["scrobbled"]), "pending_scrobble_count": int(row["pending"]),
                "too_old_scrobble_count": int(row["too_old"])}

    def has_sendable_scrobbles(self) -> bool:
        """Whether any account with a connected Last.fm session has a listen waiting to be sent or
        looked up on Last.fm, answered by one query that stops at the first such listen."""
        payload = "h.metadata->'source_payload'"
        with self.connect() as connection:
            row = connection.execute(f"""
                select exists (
                    select 1 from integration.listen_history h
                    join integration.lastfm_sessions k on k.account_id = h.account_id and k.is_active
                    where h.source_family = any(%s)
                      and h.scrobble_status is distinct from 'scrobbled'
                      and {payload}->>'scrobble_eligible' = 'true'
                      and coalesce({payload}->>'scrobbled', 'false') != 'true'
                      and coalesce({payload}->>'scrobble_reauthentication_required', 'false') != 'true'
                      and ({_unverified_sql(payload)} or ({_waiting_to_send_sql(payload)}))
                ) as has_sendable_scrobbles
            """, (list(LASTFM_SCROBBLE_SOURCE_FAMILIES),)).fetchone()
        return bool(row["has_sendable_scrobbles"])

    def connect(self) -> Any:
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for Postgres listen history.")
        return self._connect(self._database_url)


def _sql_states(states: frozenset[str]) -> str:
    return ", ".join(f"'{state}'" for state in sorted(states))


def _waiting_to_send_sql(payload: str) -> str:
    """The retry checks of `is_pending_scrobble_entry`, over a `source_payload` expression."""
    return f"""coalesce({payload}->>'scrobble_retryable', 'true') = 'true'
        and coalesce({payload}->>'scrobble_retry_exhausted', 'false') != 'true'
        and coalesce({payload}->>'scrobble_submission_state', '')
            not in ({_sql_states(SETTLED_SUBMISSION_STATES)})"""


def _unverified_sql(payload: str) -> str:
    """The state check of `is_unverified_scrobble_entry`, over a `source_payload` expression."""
    return f"""coalesce({payload}->>'scrobble_submission_state', '')
        in ({_sql_states(UNVERIFIED_SUBMISSION_STATES)})"""


def lock_pending_entries(connection: Any, pending: list[PendingListenEntry]) -> dict[int, PendingListenEntry]:
    """Inside the caller's transaction, locks a batch of listens and rereads them.

    Measured listens first take the provider guard their live submission holds
    (sorted, so two batches never wait on each other), then every row is locked.
    Returns the current entry of each row that still has the provenance it was
    loaded with, by row id."""
    from music_app.services.measured_listen_history import VERSION, provider_lock_key
    guard_keys = sorted({
        provider_lock_key(
            account_id=item.account_id, library_id=item.library_id,
            device_id=item.entry.get("device_id"), session_id=item.entry.get("session_id"),
        )
        for item in pending
        if item.entry.get("measurement_version") == VERSION
    })
    if guard_keys:
        connection.execute("select pg_advisory_xact_lock(key) from unnest(%s::bigint[]) as key", (guard_keys,))
    expected = {item.row_id: item for item in pending}
    rows = connection.execute(
        "select * from integration.listen_history where id = any(%s) order by id for update",
        (sorted(expected),),
    ).fetchall()
    current = {}
    for row in rows:
        loaded = expected[row["id"]]
        entry = _listen_history_item_from_row(row)
        if (row["account_id"], row["library_id"]) == (loaded.account_id, loaded.library_id) and str(
            entry.get("id") or ""
        ) == str(loaded.entry.get("id") or ""):
            current[row["id"]] = PendingListenEntry(entry, row["account_id"], row["library_id"], row["id"])
    return current


def write_listen_entries(connection: Any, entries: list[PendingListenEntry]) -> None:
    """Stores each listen's full entry and scrobble status in one statement on the caller's connection. An Album Top
    chooses its covers anew after a counted play of its albums."""
    if not entries:
        return
    connection.execute(
        f"""with written as (update integration.listen_history as history
           set metadata = jsonb_set(coalesce(history.metadata, '{{}}'::jsonb), '{{source_payload}}', item.entry),
               scrobble_status = item.scrobble_status
           from jsonb_to_recordset(%s::jsonb)
             as item(row_id bigint, account_id bigint, library_id bigint, entry jsonb, scrobble_status text)
           where history.id = item.row_id
             and history.account_id = item.account_id
             and history.library_id = item.library_id
             returning history.track_id, history.account_id, history.scrobble_status),
           played as (select distinct track_id, account_id from written where scrobble_status = 'scrobbled')
           {FORGET_COVERS_OF_PLAYED}""",
        (_jsonb([
            {
                "row_id": item.row_id,
                "account_id": item.account_id,
                "library_id": item.library_id,
                "entry": item.entry,
                "scrobble_status": _scrobble_status(item.entry),
            }
            for item in entries
        ]),),
    )


class _NoopTransaction:
    def __enter__(self) -> "_NoopTransaction":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        pass


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


def _transaction(connection: Any) -> Any:
    transaction = getattr(connection, "transaction", None)
    if callable(transaction):
        return transaction()
    return _NoopTransaction()


def _jsonb(value: object) -> object:
    if Jsonb is None:
        return value
    return Jsonb(value)


def _row_mapping(row: object, tuple_fields: tuple[str, ...]) -> dict[str, object]:
    if isinstance(row, Mapping):
        return {str(key): value for key, value in row.items()}
    if isinstance(row, (tuple, list)):
        return {
            field_name: row[index]
            for index, field_name in enumerate(tuple_fields)
            if index < len(row)
        }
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
    if _first_row(connection.execute(_bootstrap_context_ready_sql())) is None:
        raise RuntimeError("Postgres listen history requires the bootstrap local owner/library context.")


def _listen_history_item_from_row(row: object) -> dict[str, object]:
    payload = _row_mapping(
        row,
        (
            "track_key",
            "played_at",
            "source_entry_id",
            "scrobble_status",
            "request_origin",
            "metadata",
        ),
    )
    metadata = payload.get("metadata")
    if isinstance(metadata, Mapping) and isinstance(metadata.get("source_payload"), Mapping):
        item = dict(metadata["source_payload"])
    else:
        item = {}
    if not item.get("id"):
        item["id"] = str(payload.get("source_entry_id") or "").strip()
    if not item.get("track_ref") and payload.get("track_key"):
        item["track_ref"] = str(payload["track_key"])
    if not item.get("recorded_at") and payload.get("played_at"):
        item["recorded_at"] = str(payload["played_at"])
    if "scrobbled" not in item and payload.get("scrobble_status"):
        item["scrobbled"] = str(payload["scrobble_status"]) == "scrobbled"
    if not item.get("request_origin") and payload.get("request_origin"):
        item["request_origin"] = str(payload["request_origin"])
    return item


def _listen_history_track_key(row: dict[str, object]) -> str | None:
    for key in ("track_ref", "path", "track_key"):
        normalized = normalize_track_ref(row.get(key))
        if normalized:
            return normalized
    return None


def normalize_track_ref(value: object) -> str:
    return str(value or "").strip()


def _listen_history_timestamp(row: dict[str, object]) -> str | None:
    for key in ("recorded_at", "played_at", "ended_at", "started_at"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return None


def _source_entry_id(row: dict[str, object], index: int) -> str:
    explicit_id = str(row.get("id") or "").strip()
    if explicit_id:
        return explicit_id
    payload = json.dumps({"source_index": index, "row": row}, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _scrobble_status(row: dict[str, object]) -> str | None:
    if row.get("scrobble_status"):
        return str(row["scrobble_status"])
    if row.get("scrobbled"):
        return "scrobbled"
    if row.get("scrobble_eligible"):
        return "pending"
    return None


def _bootstrap_context_sql() -> str:
    return """
        with bootstrap_context as (
          select
            app.bootstrap_owners.account_id,
            library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
    """


def _bootstrap_context_ready_sql() -> str:
    return _bootstrap_context_sql() + " select 1 as bootstrap_context_ready from bootstrap_context;"


def _load_listen_history_sql(*, include_provenance: bool = False) -> str:
    provenance = (
        "integration.listen_history.id, integration.listen_history.account_id, "
        "integration.listen_history.library_id,"
        if include_provenance else ""
    )
    return (
        _bootstrap_context_sql()
        + f"""
        select {provenance}
          integration.listen_history.track_key,
          integration.listen_history.played_at,
          integration.listen_history.source_entry_id,
          integration.listen_history.scrobble_status,
          integration.listen_history.request_origin,
          integration.listen_history.metadata
        from integration.listen_history
        join bootstrap_context
          on bootstrap_context.library_id = integration.listen_history.library_id
         and bootstrap_context.account_id = integration.listen_history.account_id
        where integration.listen_history.source_family in ('{_SOURCE}', '{_BACKFILL_SOURCE}')
        order by integration.listen_history.played_at, integration.listen_history.id;
    """
    )


def _load_scrobbled_play_count_lookup_sql() -> str:
    # Keyed by the requested names (audit 2026-12-09, H10): the tracks they name, by track key or by file path,
    # then those tracks' other names, then only the listens that name one of them. Never every track's aliases.
    return (
        _bootstrap_context_sql()
        + f"""
        , requested as (
          select distinct track_ref from unnest(%(track_refs)s::text[]) as requested(track_ref)
        ), requested_alias as (
          select t.id as track_id, r.track_ref
          from requested r join library.local_tracks t on t.track_key=r.track_ref
          join bootstrap_context b on b.library_id=t.library_id
          union
          select t.id, r.track_ref
          from requested r join library.local_track_files f on f.private_path=r.track_ref
          join library.local_tracks t on t.id=f.track_id
          join bootstrap_context b on b.library_id=t.library_id
        ), historical_alias as (
          select a.track_id, t.track_key as track_ref
          from requested_alias a join library.local_tracks t on t.id=a.track_id
          union
          select a.track_id, f.private_path
          from requested_alias a join library.local_track_files f on f.track_id=a.track_id
        ), accepted as (
          select h.id,h.track_id,h.track_key,h.measurement_version
          from integration.listen_history h join bootstrap_context b
            on b.library_id=h.library_id and b.account_id=h.account_id
          where h.source_family in ('{_SOURCE}', '{_BACKFILL_SOURCE}', '{_MEASURED_SOURCE}')
            and h.scrobble_status='scrobbled'
            and h.track_id in (select track_id from requested_alias)
          union
          select h.id,h.track_id,h.track_key,h.measurement_version
          from integration.listen_history h join bootstrap_context b
            on b.library_id=h.library_id and b.account_id=h.account_id
          where h.source_family in ('{_SOURCE}', '{_BACKFILL_SOURCE}', '{_MEASURED_SOURCE}')
            and h.scrobble_status='scrobbled' and h.measurement_version is null
            and h.track_key in (select track_ref from requested union select track_ref from historical_alias)
        )
        , counted as (
        select requested.track_ref as track_key,count(distinct h.id)::int as scrobble_count
        from requested
        join accepted h on (h.measurement_version is null and h.track_key=requested.track_ref) or exists (
          select 1 from requested_alias
          where requested_alias.track_ref=requested.track_ref
            and (requested_alias.track_id=h.track_id or (h.measurement_version is null and exists (
              select 1 from historical_alias
              where historical_alias.track_id=requested_alias.track_id
                and historical_alias.track_ref=h.track_key
            )))
        )
        group by requested.track_ref
        )
        -- The same statement carries the tracks' Last.fm numbers, so the rows need no read of their own.
        select coalesce(counted.track_key, a.track_ref) as track_key, coalesce(counted.scrobble_count, 0) as scrobble_count,
          case when a.track_id is not null then {track_numbers_sql("a.track_id", "b.account_id")} end as track_lastfm,
          case when a.track_id is not null then {foobar_track_numbers.track_numbers_sql("a.track_id", "b.account_id", "a.track_ref")} end as track_foobar
        from counted
        full join requested_alias a on a.track_ref = counted.track_key
        cross join bootstrap_context b
        order by track_key;
    """
    )


def _delete_listen_history_sql() -> str:
    return (
        _bootstrap_context_sql()
        + f"""
        delete from integration.listen_history
        using bootstrap_context
        where integration.listen_history.library_id = bootstrap_context.library_id
          and integration.listen_history.account_id = bootstrap_context.account_id
          and integration.listen_history.source_family in ('{_SOURCE}', '{_BACKFILL_SOURCE}');
    """
    )


def _insert_listen_history_sql() -> str:
    return (
        _bootstrap_context_sql()
        + f"""
        insert into integration.listen_history (
          library_id,
          account_id,
          track_key,
          played_at,
          listen_source,
          source_family,
          source_entry_id,
          scrobble_status,
          request_origin,
          metadata
        )
        select
          bootstrap_context.library_id,
          bootstrap_context.account_id,
          %s,
          %s::timestamptz,
          'local',
          '{_SOURCE}',
          %s,
          %s,
          %s,
          %s::jsonb
        from bootstrap_context;
    """
    )
