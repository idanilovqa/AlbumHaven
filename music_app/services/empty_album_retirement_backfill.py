"""The one-time retirement of the empty album and artist rows earlier code left behind (migration 0431).

Scans, the watcher and Edit Tags saves retire the album rows they empty in their own transaction
(``retire_vacated_local_albums``), and every transaction that takes an artist's last album, track or credit
retires the artist at commit (``library.local_artist_is_retirable``). This pass removes the rows left before
they did: first CUE tracks a newer sheet left with nothing to play (``library.retire_unplayable_cue_tracks``),
then every album with no track of any state, whatever it holds, then artists by that
rule, then the automatic cover-provider outcomes and cover-lookup notifications of albums already gone
(deleting an album deletes its own since 0431). It walks each in keyed batches by id,
each batch one transaction under the inventory publication lock, and records its cursors and counts in
``library.empty_album_retirement_backfill`` (shown on /status while it runs). Once ``completed_at`` is set it
never runs again: a start reads that one row and stops. No batch begins beside a request or a library scan: a
scan's publication takes the same lock and retires the albums it empties itself, so the pass waits for its end.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import os
import threading
from time import perf_counter
from typing import Any

from music_app.services import foreground_requests
from music_app.services.empty_local_album_retirement import RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL
from music_app.services.postgres_connections import MAINTENANCE_WORKLOAD, pooled_connection
from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

_LOGGER = logging.getLogger(__name__)

BATCH_SIZE = 500
# A batch's rest, as long as its work, ends here.
REST_MAX_SECONDS = 1.0
# On unless set to 0; the Python test suite turns it off (backfill tests run it directly).
ENABLED_KEY = "ALBUM_HAVEN_EMPTY_ALBUM_RETIREMENT_ENABLED"
_IN_FLIGHT_TAG_EDIT_STATUSES = ["prepared", "files_verified"]

_LIBRARY_SQL = """select libraries.id from library.libraries as libraries
join app.bootstrap_owners as owners on owners.account_id = libraries.owner_account_id
where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
and libraries.library_kind = 'local' limit 1"""

_START_SQL = f"""
    insert into library.empty_album_retirement_backfill (library_id, total_albums, total_artists)
    select library_id, (select count(*) from library.local_albums where library_id = selected.library_id),
           (select count(*) from library.local_artists where library_id = selected.library_id)
    from ({_LIBRARY_SQL}) as selected(library_id)
    where not exists (select 1 from library.empty_album_retirement_backfill as started
                      where started.library_id = selected.library_id)
    on conflict (library_id) do nothing
"""
_STATE_SQL = f"""
    select backfill.* from library.empty_album_retirement_backfill as backfill
    where backfill.library_id = ({_LIBRARY_SQL})
"""
# First, CUE tracks whose segment a newer sheet retired: the next tracks by id, through the guarded function
# CUE reconciliation uses.
_CUE_TRACK_BATCH_SQL = """
    with batch as materialized (
      select track.id, track.track_key from library.local_tracks as track
      where track.library_id = %(library_id)s and track.id > %(after)s
      order by track.id limit %(limit)s
    ), retired as materialized (
      select retired_id from library.retire_unplayable_cue_tracks(
        array(select batch.id from batch where batch.track_key like 'cue:%%')) as retired_id
    )
    select (select max(id) from batch) as last_id, (select count(*) from batch) as checked,
           (select count(*) from retired) as retired, 0 as empty
"""
_ADVANCE_CUE_TRACKS_SQL = """
    update library.empty_album_retirement_backfill
    set after_cue_track_id = coalesce(%(last_id)s, after_cue_track_id),
        retired_cue_tracks = retired_cue_tracks + %(retired)s,
        cue_tracks_completed_at = case when %(completed)s then now() end
    where library_id = %(library_id)s
    returning *
"""
# One batch: the next albums by id; the empty ones are deleted (their child rows cascade, rows keyed by their
# album key go by trigger, and the relation journal trigger marks each for the projections).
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
           (select count(*) from retired) as retired, 0 as empty
"""
# Then artists. A batch marks those the shared rule allows, and the commit retires them through the one path
# every transaction uses (library.retire_marked_local_artist); an artist with no album, track or credit that
# the rule keeps holds a choice of the owner.
_ARTIST_BATCH_SQL = """
    with batch as materialized (
      select artist.id from library.local_artists as artist
      where artist.library_id = %(library_id)s and artist.id > %(after)s
      order by artist.id limit %(limit)s
    ), empty as materialized (
      select batch.id from batch
      where not exists (select 1 from library.local_albums as album where album.artist_id = batch.id)
        and not exists (select 1 from library.local_tracks as track where track.artist_id = batch.id)
        and not exists (select 1 from library.local_album_featured_artists as featured
                        where featured.artist_id = batch.id)
    ), marked as (
      insert into library.local_artist_retirement_marks (artist_id)
      select empty.id from empty where library.local_artist_is_retirable(%(library_id)s, empty.id)
      on conflict (artist_id) do nothing
      returning artist_id
    )
    select (select max(id) from batch) as last_id, (select count(*) from batch) as checked,
           (select count(*) from marked) as retired, (select count(*) from empty) as empty
"""
# Last, automatic cover-provider outcomes whose album id (the task key's first part) no longer exists, and
# cover-lookup notifications whose album key no longer does and whose saved tracks are all gone too. A
# notification that still names a file of the library stays: the drawer finds its album again through those
# tracks after a rename or a split.
_COVER_OUTCOME_BATCH_SQL = """
    with batch as materialized (
      select tasks.id from ops.cover_lookup_tasks as tasks
      where tasks.library_id = %(library_id)s and tasks.id > %(after)s
      order by tasks.id limit %(limit)s
    ), retired as (
      delete from ops.cover_lookup_tasks as tasks using batch
      where tasks.id = batch.id
        and ((tasks.metadata ->> 'source_family' = 'automatic_cover_provider_outcomes_v1'
              and split_part(tasks.task_key, ':', 1) ~ '^[0-9]{1,18}$'
              and not exists (select 1 from library.local_albums as album
                              where album.id = case when split_part(tasks.task_key, ':', 1) ~ '^[0-9]{1,18}$'
                                                    then split_part(tasks.task_key, ':', 1)::bigint end))
          or (tasks.metadata ->> 'source_family' in ('cover_lookup_notifications',
                'runtime_cover_lookup_notifications_adapter', 'obsolete_cover_lookup_notifications')
              and coalesce(tasks.album_key, '') <> ''
              and not exists (select 1 from library.local_albums as album
                              where album.library_id = %(library_id)s and album.album_key = tasks.album_key)
              and not exists (
                select 1
                from jsonb_array_elements_text(
                       case when jsonb_typeof(tasks.metadata -> 'track_paths') = 'array'
                                 and jsonb_array_length(tasks.metadata -> 'track_paths') > 0
                            then tasks.metadata -> 'track_paths'
                            when jsonb_typeof(tasks.metadata #> '{source_payload,track_paths}') = 'array'
                            then tasks.metadata #> '{source_payload,track_paths}'
                            else '[]'::jsonb end) as saved(private_path)
                -- By the unique index on the path, then the track by its key: a path of another library keeps nothing.
                join library.local_track_files as files on files.private_path = saved.private_path
                join library.local_tracks as tracks on tracks.id = files.track_id
                 and tracks.library_id = %(library_id)s)))
      returning tasks.id
    )
    select (select max(id) from batch) as last_id, (select count(*) from batch) as checked,
           (select count(*) from retired) as retired, 0 as empty
"""
_ADVANCE_SQL = """
    update library.empty_album_retirement_backfill
    set after_album_id = coalesce(%(last_id)s, after_album_id),
        checked_albums = checked_albums + %(checked)s,
        retired_albums = retired_albums + %(retired)s,
        albums_completed_at = case when %(completed)s then now() end
    where library_id = %(library_id)s
    returning *
"""
_ADVANCE_ARTISTS_SQL = """
    update library.empty_album_retirement_backfill
    set after_artist_id = coalesce(%(last_id)s, after_artist_id),
        checked_artists = checked_artists + %(checked)s,
        retired_artists = retired_artists + %(retired)s,
        kept_artists = kept_artists + %(kept)s,
        artists_completed_at = case when %(completed)s then now() end
    where library_id = %(library_id)s
    returning *
"""
_ADVANCE_COVER_OUTCOMES_SQL = """
    update library.empty_album_retirement_backfill
    set after_cover_task_id = coalesce(%(last_id)s, after_cover_task_id),
        checked_cover_tasks = checked_cover_tasks + %(checked)s,
        retired_cover_outcomes = retired_cover_outcomes + %(retired)s,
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
        connection.execute(inventory_publication_advisory_lock_sql(caller="maintenance"))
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
        if state["cue_tracks_completed_at"] is None:
            batch_sql, advance_sql, after = _CUE_TRACK_BATCH_SQL, _ADVANCE_CUE_TRACKS_SQL, state["after_cue_track_id"]
        elif state["albums_completed_at"] is None:
            batch_sql, advance_sql, after = _BATCH_SQL, _ADVANCE_SQL, state["after_album_id"]
        elif state["artists_completed_at"] is None:
            batch_sql, advance_sql, after = _ARTIST_BATCH_SQL, _ADVANCE_ARTISTS_SQL, state["after_artist_id"]
        else:
            batch_sql, advance_sql, after = (
                _COVER_OUTCOME_BATCH_SQL, _ADVANCE_COVER_OUTCOMES_SQL, state["after_cover_task_id"])
        step = connection.execute(batch_sql, {
            "library_id": state["library_id"], "limit": limit, "after": after,
        }).fetchone()
        if step["retired"] and batch_sql is not _COVER_OUTCOME_BATCH_SQL:
            connection.execute(_BUMP_INVENTORY_REVISION_SQL, {"library_id": state["library_id"]})
        progress = connection.execute(advance_sql, {
            "library_id": state["library_id"], "last_id": step["last_id"], "checked": step["checked"],
            "retired": step["retired"], "kept": step["empty"] - step["retired"],
            "completed": step["checked"] < limit,
        }).fetchone()
    return _progress(progress)


def _progress(row: Mapping[str, Any]) -> dict[str, object]:
    return {"retired_cue_tracks": int(row["retired_cue_tracks"]), "checked": int(row["checked_albums"]), "total": int(row["total_albums"]),
            "retired": int(row["retired_albums"]),
            "checked_artists": int(row["checked_artists"]), "total_artists": int(row["total_artists"]),
            "retired_artists": int(row["retired_artists"]), "kept_artists": int(row["kept_artists"]),
            "retired_cover_outcomes": int(row["retired_cover_outcomes"]),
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
                 connect: Callable[..., Any] | None = None, scan_running: Callable[[], bool] = lambda: False):
        self._config = config
        self._logger = logger or _LOGGER
        self._scan_running = scan_running
        # One connection for the whole pass, from the maintenance pool, which is sized for it.
        self._connect = connect or (lambda url: pooled_connection(url, workload=MAINTENANCE_WORKLOAD))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, *, after_seconds: float = 0) -> None:
        """The pass begins ``after_seconds`` from now, between requests and while no scan runs, so neither an app
        start's first pages nor a scan's start compete with it."""
        enabled = str(self._config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1"))).strip()
        if (enabled == "0" or self._thread is not None or self._config.get("SHARED_LIBRARY_BROWSE_ONLY")
                or not str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
            return
        self._thread = threading.Thread(target=self._run_when_quiet, args=(after_seconds,),
                                        name="albumhaven-empty-album-retirement", daemon=True)
        self._thread.start()

    def _run_when_quiet(self, after_seconds: float) -> None:
        if self._stop.wait(after_seconds):
            return
        foreground_requests.wait_for_requests_and_scan(self._stop, self._scan_running)
        if not self._stop.is_set():
            self.run()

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
                # Ends the read's transaction. Inside it every batch was only a savepoint, and the publication lock
                # of the first one stayed taken until the pass had finished.
                connection.commit()
                self._logger.info("Empty album and artist retirement started.")
                step = None
                while not self._stop.is_set():
                    started = perf_counter()
                    batch = retire_batch(connection)
                    if batch is None:
                        break
                    step = batch
                    with _PROGRESS_LOCK:
                        _PROGRESS[identity] = step
                    if step["completed"]:
                        break
                    self._stop.wait(min(perf_counter() - started, REST_MAX_SECONDS))
                    foreground_requests.wait_for_requests_and_scan(self._stop, self._scan_running)
            if step is not None:
                self._logger.info(
                    "Empty album and artist retirement %s: CUE tracks retired=%s, albums checked=%s retired=%s, "
                    "artists checked=%s retired=%s kept=%s, cover outcomes retired=%s",
                    "finished" if step["completed"] else "paused", step["retired_cue_tracks"],
                    step["checked"], step["retired"],
                    step["checked_artists"], step["retired_artists"], step["kept_artists"],
                    step["retired_cover_outcomes"])
            return bool(step and step["completed"])
        except Exception:
            self._logger.warning("Empty album retirement failed; it resumes at the next start.", exc_info=True)
            return False
        finally:
            with _PROGRESS_LOCK:
                _PROGRESS.pop(identity, None)
