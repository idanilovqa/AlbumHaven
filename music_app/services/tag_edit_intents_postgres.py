from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timezone
from typing import Any
import uuid

from music_app.services.musicbrainz_tag_edit_choice import (
    RECORD_CHOICE_SQL, apply_tag_edit_match_choice, with_waiting_song_answers)
from music_app.services.postgres_connections import leased_connection as _leased_connection
from music_app.services.postgres_connections import session_connection

try:  # pragma: no cover - exercised only when the optional runtime driver exists.
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - keeps non-Postgres tooling importable.
    Jsonb = None


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_UNFINISHED_STATUSES = frozenset({"prepared", "files_verified", "recovery_failed"})
_TERMINAL_STATUSES = frozenset({"completed", "rolled_back", "reconciled_external"})


class DuplicateTagEditRequest(RuntimeError):
    """The page resent a save the server already received (same client request id)."""


def normalize_client_request_id(value: object) -> str:
    """A page-made save id is a UUID; anything else is ignored rather than trusted."""
    try:
        return str(uuid.UUID(str(value or "").strip()))
    except ValueError:
        return ""


class PostgresTagEditIntentRepository:
    """Durable journal for Edit Tags operations that cross file and DB boundaries."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._config = config
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or _connect
        # The intent's advisory lock is a session lock held through the media writes: never on a
        # connection that a request could borrow next.
        self._lock_connect = connect or session_connection

    def intent_lease(self, request_id: str = ""):
        """Own a journal session until the edit's background finalizer releases it.

        ``request_id`` is the page's id for this save; it becomes the intent id so a resent save is
        recognised (owner, 2026-11-17: a save without a server answer is kept and sent again)."""
        return _TagEditIntentLease(self, request_id)

    def request_status(self, request_id: str) -> str | None:
        """The journal status of a page's save, or None when the server never received it."""
        return self.request_statuses([request_id]).get(normalize_client_request_id(request_id))

    def request_statuses(self, request_ids: list[str]) -> dict[str, str | None]:
        """Each valid save id's journal status (None: never received), read in one statement.

        A retry pass asks about all its waiting saves at once (6.5, 11-22); ids that are not
        UUIDs are left out, so the rows read never exceed the distinct ids sent."""
        intent_ids = list(dict.fromkeys(filter(None, map(normalize_client_request_id, request_ids))))
        if not intent_ids:
            return {}
        with self._connect_to_database() as connection:
            rows = connection.execute(
                "select id::text as id, status from library.tag_edit_intents where id = any(%(intent_ids)s::uuid[])",
                {"intent_ids": intent_ids},
            ).fetchall()
        statuses = {str(_row_mapping(row).get("id")): str(_row_mapping(row).get("status") or "") or None for row in rows}
        return {intent_id: statuses.get(intent_id) for intent_id in intent_ids}

    @contextmanager
    def claim_unfinished_intent(self, intent_id: str, *, library_root_identity: str):
        lease = self.intent_lease()
        try:
            if not lease._acquire(intent_id, wait=False):
                yield None
                return
            with _transaction(lease._connection):
                row = _first_row(lease._connection.execute(
                    "select * from (" + _load_unfinished_sql() + ") unfinished where id = %(intent_id)s",
                    {"intent_id": str(intent_id), "library_root_identity": library_root_identity},
                ))
            yield _intent_from_row(row) if row is not None else None
        finally:
            lease.release()

    def prepare_intent(
        self,
        *,
        library_root_identity: str,
        changes: list[dict[str, object]],
    ) -> str:
        normalized_changes = _validate_changes(changes)
        intent_id = str(uuid.uuid4())
        params = {
            "intent_id": intent_id,
            "library_root_identity": str(library_root_identity or "").strip(),
            "changes": _jsonb(normalized_changes),
        }
        if not params["library_root_identity"]:
            raise ValueError("Tag edit intent requires a library root identity.")
        with self._connect_to_database() as connection:
            with _transaction(connection):
                row = _first_row(connection.execute(_prepare_intent_sql(), params))
        return str(_row_mapping(row).get("id") or intent_id)

    def narrow_changes(self, intent_id: str, *, unsaved_paths: Collection[str]) -> None:
        """EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): a partly saved edit drops the files it did not save from
        its unfinished record, on its own, before the files are marked verified."""
        with self._connect_to_database() as connection:
            with _transaction(connection):
                _require_updated_intent(
                    connection.execute(
                        _narrow_changes_sql(),
                        {"intent_id": str(intent_id), "unsaved_paths": _paths(unsaved_paths)},
                    ),
                    intent_id,
                )

    def settle_failed_save(self, intent_id: str, *, left_alone: Mapping[str, str]) -> None:
        """A failed save has put its files back, all but [left_alone] (path to reason): what the record held to tell
        which writes had begun says nothing any more."""
        self._update_changes(_settle_failed_save_sql(), intent_id, left_alone)

    def leave_files_alone(self, intent_id: str, reasons: Mapping[str, str]) -> None:
        """Keep the record open with only the files that were left alone, and why."""
        self._update_changes(_leave_files_alone_sql(), intent_id, reasons)

    def _update_changes(self, sql: str, intent_id: str, reasons: Mapping[str, str]) -> None:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                _require_updated_intent(
                    connection.execute(sql, {"intent_id": str(intent_id), "reasons": _jsonb(dict(reasons))}), intent_id,
                )

    def mark_files_verified(self, intent_id: str) -> None:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                _require_updated_intent(
                    connection.execute(
                        _mark_files_verified_sql(),
                        {"intent_id": str(intent_id)},
                    ),
                    intent_id,
                )

    def mark_terminal_in_transaction(
        self,
        connection: Any,
        intent_id: str,
        *,
        status: str,
        last_error: str | None = None,
        unsaved_paths: Collection[str] = (),
    ) -> bool:
        """True when the completed save holds a MusicBrainz answer to apply."""
        normalized_status = str(status or "").strip().casefold()
        if normalized_status not in _TERMINAL_STATUSES:
            raise ValueError("Tag edit intent terminal status is invalid.")
        return _require_updated_intent(
            connection.execute(
                _mark_terminal_sql(),
                {
                    "intent_id": str(intent_id),
                    "status": normalized_status,
                    "last_error": str(last_error) if last_error else None,
                    "unsaved_paths": _paths(unsaved_paths),
                },
            ),
            intent_id,
        )

    def mark_terminal(
        self,
        intent_id: str,
        *,
        status: str,
        last_error: str | None = None,
        unsaved_paths: Collection[str] = (),
    ) -> None:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                self.mark_terminal_in_transaction(
                    connection,
                    intent_id,
                    status=status,
                    last_error=last_error,
                    unsaved_paths=unsaved_paths,
                )

    def complete_in_transaction(
        self,
        connection: Any,
        intent_id: str,
        *,
        exception_updates: Mapping[str, object] | None = None,
        status: str = "completed",
        last_error: str | None = None,
        holds_inventory_lock: bool = True,
        unsaved_paths: Collection[str] = (),
    ) -> str:
        """Write the edit's exception overrides and its terminal status in the caller's transaction.

        A tag save calls this before its commit, holding the inventory publication lock: overrides kept
        earlier as intents apply first, so this save never overtakes them. Otherwise (``holds_inventory_lock``
        false) the overrides take the bounded write an override always takes (rule_state_postgres); the
        result is "pending" when a publication held the lock and they were kept as an intent."""
        from music_app.services.rule_state_postgres import (
            apply_pending_exception_override_intents,
            write_exception_overrides_bounded,
        )

        outcome = "applied"
        normalized_updates = _normalize_exception_updates(exception_updates)
        if normalized_updates:
            if _first_row(connection.execute(_bootstrap_context_ready_sql())) is None:
                raise RuntimeError(
                    "Postgres tag edit intent requires the bootstrap local library context."
                )
        if normalized_updates and not holds_inventory_lock:
            outcome = write_exception_overrides_bounded(connection, "upsert", normalized_updates)
        elif normalized_updates:
            apply_pending_exception_override_intents(connection)
            for track_key, override_payload in sorted(normalized_updates.items()):
                connection.execute(
                    _upsert_exception_override_sql(),
                    {
                        "track_key": track_key,
                        "override_payload": _jsonb(
                        override_payload
                        ),
                    },
                )
        # After the terminal mark, which refuses an intent already finished: the answer applies once, and a
        # save without one reads nothing more.
        if self.mark_terminal_in_transaction(
            connection,
            intent_id,
            status=status,
            last_error=last_error,
            unsaved_paths=unsaved_paths,
        ):
            apply_tag_edit_match_choice(connection, intent_id, datetime.now(timezone.utc))
        return outcome

    def complete(
        self,
        intent_id: str,
        *,
        exception_updates: Mapping[str, object] | None = None,
        status: str = "completed",
        last_error: str | None = None,
        unsaved_paths: Collection[str] = (),
    ) -> None:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                outcome = self.complete_in_transaction(
                    connection,
                    intent_id,
                    exception_updates=exception_updates,
                    status=status,
                    last_error=last_error,
                    holds_inventory_lock=False,
                    unsaved_paths=unsaved_paths,
                )
        if exception_updates and outcome == "pending":
            # A publication held the library: the background drain applies the overrides after it.
            from music_app.services import ignored_repair_intents

            ignored_repair_intents.queue_drain(self._config)
        elif exception_updates:
            # Completed on its own, outside the tag save: its overrides' albums go to the relation owner.
            from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

            queue_journaled_relation_drain(self._config)

    def mark_recovery_failed(self, intent_id: str, error: object, *, unsaved_paths: Collection[str] = ()) -> None:
        with self._connect_to_database() as connection:
            with _transaction(connection):
                _require_updated_intent(
                    connection.execute(
                        _mark_recovery_failed_sql(),
                        {
                            "intent_id": str(intent_id),
                            "last_error": str(error),
                            "unsaved_paths": _paths(unsaved_paths),
                        },
                    ),
                    intent_id,
                )

    def load_unfinished_intents(
        self,
        *,
        library_root_identity: str,
    ) -> list[dict[str, object]]:
        normalized_identity = str(library_root_identity or "").strip()
        if not normalized_identity:
            raise ValueError(
                "Tag edit intent recovery requires a library root identity."
            )
        with self._connect_to_database() as connection:
            rows = list(
                connection.execute(
                    _load_unfinished_sql(),
                    {"library_root_identity": normalized_identity},
                ).fetchall()
            )
        return [_intent_from_row(row) for row in rows]

    def files_known_at(self, numbers: Mapping[str, str], *, also_missed: bool) -> set[str]:
        """The paths where the library still holds exactly this file (path to file number), and with [also_missed]
        those it found deleted there since."""
        with self._connect_to_database() as connection:
            rows = connection.execute(_files_known_at_sql(), {
                "paths": sorted(numbers), "numbers": _jsonb(dict(numbers)), "also_missed": also_missed}).fetchall()
        return {str(_row_mapping(row)["private_path"]) for row in rows}

    def files_saved_since(self, intent_id: str) -> dict[str, bool]:
        """The record's files that a later save took up, and whether one of those wrote the file whole. A save that
        ended with its files put back does not count."""
        with self._connect_to_database() as connection:
            rows = connection.execute(_files_saved_since_sql(), {"intent_id": str(intent_id)}).fetchall()
        return {str(row["path"]): bool(row["written_whole"]) for row in map(_row_mapping, rows)}

    def exceptions_set_since(self, intent_id: str) -> dict[str, dict[str, object]]:
        """The exception overrides of the record's files that were written after the record, by path."""
        with self._connect_to_database() as connection:
            rows = [_row_mapping(row) for row in connection.execute(
                _exceptions_set_since_sql(), {"intent_id": str(intent_id)}).fetchall()]
        return {str(row["path"]): dict(row["override_payload"] or {}) for row in rows}

    def _connect_to_database(self) -> Any:
        return self._connect(self._required_database_url())

    def _required_database_url(self) -> str:
        if not self._database_url:
            raise RuntimeError(
                "ALBUM_HAVEN_APP_DATABASE_URL is required for tag edit intents."
            )
        return self._database_url

    def _connect_for_lock(self) -> Any:
        return self._lock_connect(self._required_database_url())


class _FallbackJsonb:
    def __init__(self, value: object) -> None:
        self.obj = value


class _TagEditIntentLease:
    """A dedicated session lock; no transaction stays open during media writes."""

    def __init__(self, repository, request_id: str = ""):
        self._repository = repository
        self._request_id = normalize_client_request_id(request_id)
        self._stack = ExitStack()
        self._connection = None
        self._intent_id = ""
        self._locked = False
        self._released = False
        self._prepared = False

    @property
    def prepared_intent_id(self) -> str:
        """The intent this lease journaled, or "" when it journaled none (a resent save included)."""
        return self._intent_id if self._prepared else ""

    def _acquire(self, intent_id: str, *, wait: bool) -> bool:
        if self._released or self._connection is not None:
            raise RuntimeError("Tag edit lease has already been used.")
        self._intent_id = str(uuid.UUID(intent_id))
        self._connection = self._stack.enter_context(self._repository._connect_for_lock())
        function = "pg_advisory_lock" if wait else "pg_try_advisory_lock"
        with _transaction(self._connection):
            row = _first_row(self._connection.execute(
                f"select {function}(hashtextextended(%(lock_key)s, 0)) as locked",
                {"lock_key": "album-haven:tag-edit:" + self._intent_id},
            ))
        self._locked = wait or bool(_row_mapping(row).get("locked"))
        return self._locked

    def prepare_intent(self, *, library_root_identity: str, changes: list[dict[str, object]],
                       match_choice: tuple[str, int | None] | None = None) -> str:
        """``match_choice``: the save's answer to "This edit no longer matches MusicBrainz" and who gave it,
        stored with the intent so completing it, recovery included, applies the same answer."""
        normalized_changes = _validate_changes(changes)
        if match_choice is not None:
            normalized_changes = with_waiting_song_answers(normalized_changes)
        identity = str(library_root_identity or "").strip()
        if not identity:
            raise ValueError("Tag edit intent requires a library root identity.")
        try:
            self._acquire(self._request_id or str(uuid.uuid4()), wait=True)
            with _transaction(self._connection):
                inserted = _first_row(self._connection.execute(_prepare_intent_sql(), {
                    "intent_id": self._intent_id,
                    "library_root_identity": identity,
                    "changes": _jsonb(normalized_changes),
                }))
                if inserted is not None and match_choice is not None:
                    self._connection.execute(RECORD_CHOICE_SQL, {
                        "intent_id": self._intent_id, "choice": match_choice[0], "account_id": match_choice[1]})
            if inserted is None:
                # The same save arrived twice: the first one owns it, so this one writes nothing.
                raise DuplicateTagEditRequest(self._intent_id)
            self._prepared = True
            return self._intent_id
        except BaseException:
            self.release()
            raise

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            if self._locked and not getattr(self._connection, "closed", False):
                with _transaction(self._connection):
                    self._connection.execute(
                        "select pg_advisory_unlock(hashtextextended(%(lock_key)s, 0))",
                        {"lock_key": "album-haven:tag-edit:" + self._intent_id},
                    )
        finally:
            self._stack.close()


def _normalize_exception_updates(exception_updates: Mapping[str, object] | None) -> dict[str, object]:
    return {
        str(path or "").strip(): (
            {
                "exception_type": str(value.get("exception_type") or "").strip(),
                "custom_collection_name": str(
                    value.get("custom_collection_name") or ""
                ).strip(),
            }
            if isinstance(value, Mapping)
            else {"exception_type": str(value or "").strip()}
        )
        for path, value in (exception_updates or {}).items()
        if str(path or "").strip()
    }


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


def _transaction(connection: Any) -> Any:
    transaction = getattr(connection, "transaction", None)
    return transaction() if callable(transaction) else nullcontext()


def _jsonb(value: object) -> object:
    return Jsonb(value) if Jsonb is not None else _FallbackJsonb(value)


def _first_row(cursor: object) -> object | None:
    fetchone = getattr(cursor, "fetchone", None)
    return fetchone() if callable(fetchone) else None


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, Mapping):
        return {str(key): value for key, value in row.items()}
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _validate_changes(changes: list[dict[str, object]]) -> list[dict[str, object]]:
    if not changes:
        raise ValueError("Tag edit intent requires at least one changed path.")
    normalized: list[dict[str, object]] = []
    for raw_change in changes:
        path = str(raw_change.get("path") or "").strip()
        old_values = raw_change.get("old_values")
        requested_values = raw_change.get("requested_values")
        if not path:
            raise ValueError("Tag edit intent requires every changed path.")
        if (
            not isinstance(old_values, Mapping)
            or not isinstance(requested_values, Mapping)
            or not old_values
            or set(old_values) != set(requested_values)
        ):
            raise ValueError(
                "Tag edit intent requires matching old and requested values."
            )
        change = {
            "path": path,
            "old_values": dict(old_values),
            "requested_values": dict(requested_values),
        }
        if raw_change.get("file_before"):
            change["file_before"] = list(raw_change["file_before"])
        if raw_change.get("file_number") is not None:
            change["file_number"] = str(raw_change["file_number"])
        if isinstance(raw_change.get("held_tags"), Mapping):
            change["held_tags"] = dict(raw_change["held_tags"])
        if isinstance(raw_change.get("text_correction_write"), Mapping):
            change["text_correction_write"] = dict(raw_change["text_correction_write"])
        normalized.append(change)
    return normalized


def _intent_from_row(row: object) -> dict[str, object]:
    payload = _row_mapping(row)
    changes = payload.get("changes")
    payload["changes"] = [dict(change) for change in changes] if isinstance(changes, list) else []
    return payload


def _require_updated_intent(cursor: object, intent_id: object) -> bool:
    """The updated row's ``has_match_choice`` (false where a statement does not return it)."""
    row = _first_row(cursor)
    if row is None:
        raise RuntimeError(f"Tag edit intent {intent_id!s} was not updated.")
    return bool(_row_mapping(row).get("has_match_choice"))


def _prepare_intent_sql() -> str:
    return """
        insert into library.tag_edit_intents (
          id, library_root_identity, status, changes
        ) values (
          %(intent_id)s::uuid, %(library_root_identity)s, 'prepared', %(changes)s::jsonb
        )
        on conflict (id) do nothing
        returning id::text as id
    """


# EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): the record's changes without the files a partial save did not save.
_NARROWED_CHANGES_SQL = """
            changes = (
              select coalesce(jsonb_agg(change order by position), '[]'::jsonb)
              from jsonb_array_elements(changes) with ordinality as kept(change, position)
              where not (change ->> 'path' = any(%(unsaved_paths)s::text[]))
            )"""


def _paths(paths: Collection[str]) -> list[str]:
    return sorted({str(path) for path in paths})


def _narrow_changes_sql() -> str:
    return f"""
        update library.tag_edit_intents
        set updated_at = now(),{_NARROWED_CHANGES_SQL}
        where id = %(intent_id)s::uuid
          and status in ('prepared', 'files_verified', 'recovery_failed')
        returning id::text as id
    """


# A file left alone carries its reason, every other change stays; no file keeps its size and time from before the save.
_SETTLED_CHANGE_SQL = """(change - 'file_before') || case when %(reasons)s::jsonb -> (change ->> 'path') is null
                then '{}'::jsonb
                else jsonb_build_object('left_alone', %(reasons)s::jsonb -> (change ->> 'path')) end"""


def _settle_failed_save_sql() -> str:
    return f"""
        update library.tag_edit_intents
        set updated_at = now(), changes = (
              select jsonb_agg({_SETTLED_CHANGE_SQL} order by position)
              from jsonb_array_elements(changes) with ordinality as recorded(change, position)
            )
        where id = %(intent_id)s::uuid
          and status in ('prepared', 'files_verified', 'recovery_failed')
        returning id::text as id
    """


def _leave_files_alone_sql() -> str:
    return f"""
        update library.tag_edit_intents
        set status = 'recovery_failed', updated_at = now(),
            last_error = 'A file whose tag write broke off, or may have, is left alone.',
            changes = (
              select jsonb_agg({_SETTLED_CHANGE_SQL} order by position)
              from jsonb_array_elements(changes) with ordinality as recorded(change, position)
              where %(reasons)s::jsonb -> (change ->> 'path') is not null
            )
        where id = %(intent_id)s::uuid
          and status in ('prepared', 'files_verified', 'recovery_failed')
        returning id::text as id
    """


def _mark_files_verified_sql() -> str:
    return """
        update library.tag_edit_intents
        set status = 'files_verified', updated_at = now(), last_error = null
        where id = %(intent_id)s::uuid
          and status in ('prepared', 'recovery_failed')
        returning id::text as id
    """


def _mark_terminal_sql() -> str:
    # A "Write in tags" correction is recorded as written only by the commit that completes its save.
    return f"""
        with terminal as (
          update library.tag_edit_intents
          set status = %(status)s,
              updated_at = now(),
              completed_at = now(),
              last_error = %(last_error)s,{_NARROWED_CHANGES_SQL}
          where id = %(intent_id)s::uuid
            and status in ('prepared', 'files_verified', 'recovery_failed')
          returning id, status, changes
        ), written as (
          insert into library.local_track_file_text_correction_writes (track_file_id, text_corrections)
          select files.id, change -> 'text_correction_write' -> 'text_corrections'
          from terminal
          cross join lateral jsonb_array_elements(terminal.changes) change
          join library.local_track_files files
            on files.id = (change -> 'text_correction_write' ->> 'track_file_id')::bigint
          where terminal.status = 'completed'
          on conflict (track_file_id) do update
            set text_corrections = excluded.text_corrections, written_at = now()
        )
        -- Whether the save holds an answer to "This edit no longer matches MusicBrainz" (rows 7–8).
        select terminal.id::text as id, exists (
          select 1 from ops.tag_edit_match_choices choice
          where choice.intent_id = terminal.id and terminal.status = 'completed') as has_match_choice
        from terminal
    """


def _mark_recovery_failed_sql() -> str:
    # Verified files were written whole. The status says so no longer, so their record must not raise the question.
    narrowed = _NARROWED_CHANGES_SQL.replace(
        "jsonb_agg(change ", "jsonb_agg(case when status = 'files_verified' then change - 'file_before' else change end ",
    )
    return f"""
        update library.tag_edit_intents
        set status = 'recovery_failed', updated_at = now(), last_error = %(last_error)s,{narrowed}
        where id = %(intent_id)s::uuid
          and status in ('prepared', 'files_verified', 'recovery_failed')
        returning id::text as id
    """


def _load_unfinished_sql() -> str:
    return """
        select id::text as id,
               library_root_identity,
               status,
               changes,
               created_at,
               updated_at,
               completed_at,
               last_error
        from library.tag_edit_intents
        where status in ('prepared', 'files_verified', 'recovery_failed')
          and library_root_identity = %(library_root_identity)s
        order by created_at, id
    """


def _files_known_at_sql() -> str:
    return """
        select files.private_path from library.local_track_files files
        where files.private_path = any(%(paths)s::text[])
          and files.file_volume_id || ':' || files.file_object_id = %(numbers)s::jsonb ->> files.private_path
          and (%(also_missed)s or files.scan_cache_stale is false)
    """


def _files_saved_since_sql() -> str:
    return """
        select change ->> 'path' as path, bool_or(later.status in ('completed', 'files_verified')) as written_whole
        from library.tag_edit_intents record
        cross join lateral jsonb_array_elements(record.changes) change
        cross join lateral (
          select status from library.tag_edit_intents
          where changes @> jsonb_build_array(jsonb_build_object('path', change ->> 'path'))
            and created_at > record.created_at and id <> record.id and status <> 'rolled_back'
        ) later
        where record.id = %(intent_id)s::uuid
        group by 1
    """


def _exceptions_set_since_sql() -> str:
    return """
        select change ->> 'path' as path, overrides.override_payload
        from library.tag_edit_intents record
        cross join lateral jsonb_array_elements(record.changes) change
        join library.exception_overrides overrides
          on overrides.track_key = change ->> 'path' and overrides.updated_at > record.created_at
        join library.libraries
          on library.libraries.id = overrides.library_id
         and library.libraries.name = 'Local Library'
         and library.libraries.library_kind = 'local'
        join app.bootstrap_owners
          on app.bootstrap_owners.account_id = library.libraries.owner_account_id
         and app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
        where record.id = %(intent_id)s::uuid
    """


def _bootstrap_context_ready_sql() -> str:
    return """
        select true as ready
        from app.bootstrap_owners
        join library.libraries
          on library.libraries.owner_account_id = app.bootstrap_owners.account_id
         and library.libraries.name = 'Local Library'
         and library.libraries.library_kind = 'local'
        where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
        limit 1
    """


def _upsert_exception_override_sql() -> str:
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
        ), track_match as (
          select library.local_tracks.id as track_id
          from library.local_tracks
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id
          where library.local_tracks.track_key = %(track_key)s
          limit 1
        )
        insert into library.exception_overrides (
          library_id, track_id, track_key, override_payload
        )
        select
          bootstrap_context.library_id,
          (select track_id from track_match),
          %(track_key)s,
          %(override_payload)s::jsonb
        from bootstrap_context
        on conflict (library_id, track_key) do update
          set track_id = coalesce(
                excluded.track_id,
                library.exception_overrides.track_id
              ),
              override_payload = library.exception_overrides.override_payload
                || excluded.override_payload,
              updated_at = now()
    """
