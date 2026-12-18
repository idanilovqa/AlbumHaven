"""The one-time retirement of empty local album rows earlier code left behind (migration 0431).

Scans, the watcher and Edit Tags saves retire the album rows they empty in their own transaction
(``retire_vacated_local_albums``). This pass removes the rows left before they did: albums with no
track and no user decision, by the guards of ``RETIREMENT_GUARDS`` (the rules of
``scripts/retire_empty_local_albums.py``). It walks the library's albums in keyed batches by id, each
batch one transaction under the inventory publication lock, and records its cursor and counts in
``library.empty_album_retirement_backfill`` (shown on /status while it runs). Once ``completed_at`` is
set it never runs again: a start reads that one row and stops.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import os
import threading
from typing import Any

from music_app.services.empty_local_album_retirement import RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL
from music_app.services.postgres_connections import pooled_connection
from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

_LOGGER = logging.getLogger(__name__)

BATCH_SIZE = 500
# On unless set to 0; the Python test suite turns it off (backfill tests run it directly).
ENABLED_KEY = "ALBUM_HAVEN_EMPTY_ALBUM_RETIREMENT_ENABLED"
_IN_FLIGHT_TAG_EDIT_STATUSES = ["prepared", "files_verified"]

_LIBRARY_SQL = """select libraries.id from library.libraries as libraries
join app.bootstrap_owners as owners on owners.account_id = libraries.owner_account_id
where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
and libraries.library_kind = 'local' limit 1"""

_START_SQL = f"""
    insert into library.empty_album_retirement_backfill (library_id, total_albums)
    select library_id, (select count(*) from library.local_albums where library_id = selected.library_id)
    from ({_LIBRARY_SQL}) as selected(library_id)
    where not exists (select 1 from library.empty_album_retirement_backfill as started
                      where started.library_id = selected.library_id)
    on conflict (library_id) do nothing
"""
_STATE_SQL = f"""
    select backfill.* from library.empty_album_retirement_backfill as backfill
    where backfill.library_id = ({_LIBRARY_SQL})
"""
# One batch: the next albums by id; the empty ones that pass every guard are deleted (their child rows
# cascade, and the relation journal trigger marks each for the projections).
_BATCH_SQL = f"""
    with batch as materialized (
      select album.id from library.local_albums as album
      where album.library_id = %(library_id)s and album.id > %(after)s
      order by album.id limit %(limit)s
    ), retired as (
      delete from library.local_albums as album using batch
      where album.id = batch.id and {RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL}
      returning album.id
    )
    select (select max(id) from batch) as last_id, (select count(*) from batch) as checked,
           (select count(*) from retired) as retired,
           (select count(*) from batch where not exists (
              select 1 from library.local_tracks as track where track.album_id = batch.id)) as empty
"""
_ADVANCE_SQL = """
    update library.empty_album_retirement_backfill
    set after_album_id = coalesce(%(last_id)s, after_album_id),
        checked_albums = checked_albums + %(checked)s,
        retired_albums = retired_albums + %(retired)s,
        kept_albums = kept_albums + %(kept)s,
        completed_at = case when %(completed)s then now() end
    where library_id = %(library_id)s
    returning *
"""
_BUMP_INVENTORY_REVISION_SQL = """
    update library.libraries
    set metadata = jsonb_set(metadata, '{inventory_mutation_revision}', to_jsonb(
      coalesce(nullif(metadata ->> 'inventory_mutation_revision', '')::bigint, 0) + 1))
    where id = %(library_id)s
"""


def retire_batch(connection: Any, *, limit: int | None = None) -> dict[str, object] | None:
    """One keyed batch in its own transaction; None once the pass has completed (or has no library).
    Refuses while a tag edit is between its file writes and its save, as the script does."""
    limit = limit or BATCH_SIZE
    with connection.transaction():
        connection.execute(inventory_publication_advisory_lock_sql())
        connection.execute(_START_SQL)
        state = connection.execute(_STATE_SQL + " for update").fetchone()
        if state is None or state["completed_at"] is not None:
            return None
        in_flight = connection.execute(
            "select exists (select 1 from library.tag_edit_intents where status = any(%(statuses)s)) as busy",
            {"statuses": _IN_FLIGHT_TAG_EDIT_STATUSES},
        ).fetchone()["busy"]
        if in_flight:
            raise RuntimeError("A tag edit is in flight; empty album retirement resumes at the next start.")
        step = connection.execute(_BATCH_SQL, {
            "library_id": state["library_id"], "after": state["after_album_id"], "limit": limit,
        }).fetchone()
        if step["retired"]:
            connection.execute(_BUMP_INVENTORY_REVISION_SQL, {"library_id": state["library_id"]})
        progress = connection.execute(_ADVANCE_SQL, {
            "library_id": state["library_id"], "last_id": step["last_id"], "checked": step["checked"],
            "retired": step["retired"], "kept": step["empty"] - step["retired"],
            "completed": step["checked"] < limit,
        }).fetchone()
    return _progress(progress)


def _progress(row: Mapping[str, Any]) -> dict[str, object]:
    return {"checked": int(row["checked_albums"]), "total": int(row["total_albums"]),
            "retired": int(row["retired_albums"]), "kept": int(row["kept_albums"]),
            "completed": row["completed_at"] is not None}


# Per database: the running pass's progress, for /status.
_PROGRESS: dict[str, dict[str, object]] = {}
_PROGRESS_LOCK = threading.Lock()


def backfill_progress(config: Mapping[str, object]) -> dict[str, object] | None:
    """The running pass's progress in this process; None when none runs."""
    with _PROGRESS_LOCK:
        progress = _PROGRESS.get(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))
        return dict(progress) if progress is not None else None


class EmptyAlbumRetirementBackfill:
    """Starts the pass on a thread of its own at app start; it stops at once when the marker is set."""

    def __init__(self, config: Mapping[str, object], *, logger: logging.Logger | None = None,
                 connect: Callable[..., Any] | None = None):
        self._config = config
        self._logger = logger or _LOGGER
        self._connect = connect or pooled_connection
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        enabled = str(self._config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1"))).strip()
        if (enabled == "0" or self._thread is not None or self._config.get("SHARED_LIBRARY_BROWSE_ONLY")
                or not str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
            return
        self._thread = threading.Thread(target=self.run, name="albumhaven-empty-album-retirement", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def run(self) -> bool:
        """Every remaining batch; True when the pass is complete."""
        identity = str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        try:
            with self._connect(identity) as connection:
                state = connection.execute(_STATE_SQL).fetchone()
                if state is not None and state["completed_at"] is not None:
                    return True
                self._logger.info("Empty album retirement started.")
                step = None
                while not self._stop.is_set() and (batch := retire_batch(connection)) is not None:
                    step = batch
                    with _PROGRESS_LOCK:
                        _PROGRESS[identity] = step
                    if step["completed"]:
                        break
                if step is not None:
                    self._logger.info("Empty album retirement %s: checked=%s retired=%s kept=%s",
                                      "finished" if step["completed"] else "paused",
                                      step["checked"], step["retired"], step["kept"])
                return bool(step and step["completed"])
        except Exception:
            self._logger.warning("Empty album retirement failed; it resumes at the next start.", exc_info=True)
            return False
        finally:
            with _PROGRESS_LOCK:
                _PROGRESS.pop(identity, None)
