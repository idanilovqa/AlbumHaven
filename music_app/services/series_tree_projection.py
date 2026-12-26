"""The persisted Series tree (migration 0398).

The Series tree used to count every series' albums and their tracks on each open. Now each
visible local album and the series it belongs to is stored once (``series_tree_albums``), a
trigger keeps albums per series and category set (``series_tree_counts``), and the tree is one
read of a library's counts. Album changes are marked by the database journal and by triggers on
MusicBrainz decisions and series links; the albums a mark names are evaluated again with the
gallery's own visibility and eligible-track rules, so a stored row equals what the Series view
counts. A series' name and kind are read live by key, so hiding or reclassifying one needs no mark.

Before a builder version's one-time backfill completes, the tree answers with its progress. The
backfill runs in keyed batches over the library's album decisions in the background pass
(``queue_maintenance``: the worker's projections lane, or this process's own thread), which then
evaluates the marks no read took. A tree read or a save queues it; nothing waits on the
MusicBrainz worker, which may be off.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from functools import cache
from threading import Lock
from typing import Any

from music_app.services.runtime_shutdown import create_daemon_executor

_LOGGER = logging.getLogger(__name__)

# Bump when a stored row changes for the same library data; a different version backfills again.
BUILDER_VERSION = "1"
# A read evaluates at most this many marked albums itself; a larger backlog is the drains'.
INLINE_ALBUM_LIMIT = 50
BATCH_SIZE = 500
JOB_KIND = "series.tree_maintenance"
# On unless set to 0 (tests: a pass queued by one test's scan must not run inside another's measurement).
ENABLED_KEY = "ALBUM_HAVEN_SERIES_TREE_PASS_ENABLED"

_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-series-tree")
_QUEUED_LOCK = Lock()
_QUEUED: set[str] = set()

_LIBRARY_SQL = """
    select library.libraries.id as library_id
    from app.bootstrap_owners
    join library.libraries
      on library.libraries.owner_account_id = app.bootstrap_owners.account_id
     and library.libraries.name = 'Local Library'
     and library.libraries.library_kind = 'local'
    where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
    limit 1
"""
# Drains for one library never interleave; a read that finds the lock taken serves stored counts.
_LOCK_SQL = "select pg_advisory_xact_lock(hashtext('library.series_tree'), %(library_id)s::integer)"
_TRY_LOCK_SQL = ("select pg_try_advisory_xact_lock(hashtext('library.series_tree'), %(library_id)s::integer)"
                 " as locked")


@cache
def _evaluate_sql() -> str:
    """The series of the named albums, as the Series view counts them: decided (a release
    group, or a certain release), not a stray copy, with an eligible track; with the album's
    category set (sorted; empty: uncategorized)."""
    from music_app.services.library_browse_postgres import _eligible_album_tracks_cte_sql

    return f"""
        with bootstrap_context as (select %(library_id)s::bigint as library_id),
        search_candidate_album_ids as materialized (
          select albums.library_id, albums.id as album_id
          from library.local_albums albums
          where albums.library_id = %(library_id)s and albums.id = any(%(album_ids)s::bigint[])
            and not (albums.metadata ? 'stray_duplicate_of')
        ),
        {_eligible_album_tracks_cte_sql(candidate_albums_only=True)},
        memberships as (
          select albums.id as album_id, links.series_mbid
          from search_candidate_album_ids candidates
          join library.local_albums albums on albums.id = candidates.album_id
          join library.local_album_musicbrainz_releases decisions
            on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
          join integration.musicbrainz_release_group_series links
            on links.release_group_mbid = decisions.release_group_mbid
          where decisions.state <> 'unresolved'
          union
          select albums.id, links.series_mbid
          from search_candidate_album_ids candidates
          join library.local_albums albums on albums.id = candidates.album_id
          join library.local_album_musicbrainz_releases decisions
            on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
          join integration.musicbrainz_release_series links on links.release_mbid = decisions.release_mbid
          where decisions.state = 'release'
        ),
        fresh as (
          select %(library_id)s::bigint as library_id, memberships.album_id, memberships.series_mbid,
                 -- An empty primary category is none, as in the gallery's rule; listed categories count as given.
                 array(select distinct category from (
                   select albums.metadata #>> '{{root_provenance,primary_category}}'
                   where coalesce(albums.metadata #>> '{{root_provenance,primary_category}}', '') <> ''
                   union all
                   select jsonb_array_elements_text(coalesce(albums.metadata #> '{{root_provenance,categories}}',
                                                             '[]'::jsonb))
                 ) named(category) order by category) as categories
          from memberships
          join library.local_albums albums on albums.id = memberships.album_id
          where exists (select 1 from eligible_album_tracks where eligible_album_tracks.album_id = memberships.album_id)
        ),
        removed as (
          delete from library.series_tree_albums stored
          where stored.library_id = %(library_id)s and stored.album_id = any(%(album_ids)s::bigint[])
            and not exists (select 1 from fresh where fresh.album_id = stored.album_id
                                                  and fresh.series_mbid = stored.series_mbid)
        )
        insert into library.series_tree_albums (library_id, album_id, series_mbid, categories)
        select library_id, album_id, series_mbid, categories from fresh
        on conflict (library_id, album_id, series_mbid) do update set categories = excluded.categories
          where library.series_tree_albums.categories is distinct from excluded.categories
    """


_TAKE_MARKS_SQL = """
    select album_id, marked_xid::text as marked_xid
    from library.series_tree_dirty_albums
    where library_id = %(library_id)s
    order by album_id
    limit %(limit)s
"""
_CLEAR_MARKS_SQL = """
    delete from library.series_tree_dirty_albums dirty
    using unnest(%(album_ids)s::bigint[], %(marked_xids)s::text[]) taken(album_id, marked_xid)
    where dirty.library_id = %(library_id)s and dirty.album_id = taken.album_id
      and dirty.marked_xid::text = taken.marked_xid
"""
# The library, its backfill state and how many marks wait (counted no further than the read would evaluate).
_STATE_SQL = f"""
    with selected as ({_LIBRARY_SQL})
    select selected.library_id, backfill.builder_version, backfill.total_albums, backfill.checked_albums,
           backfill.completed_at,
           (select count(*) from (select 1 from library.series_tree_dirty_albums dirty
                                  where dirty.library_id = selected.library_id limit %(limit)s) waiting) as marks
    from selected
    left join library.series_tree_backfill backfill on backfill.library_id = selected.library_id
"""
# A library's counts for the shown categories, by series name (the client groups them by kind).
_TREE_SQL = """
    select series.mbid::text as mbid, series.name, coalesce(series.owner_kind, series.computed_kind) as kind,
           series.owner_kind, sum(counts.album_count)::bigint as count
    from library.series_tree_counts counts
    join integration.musicbrainz_series series on series.mbid = counts.series_mbid
    where counts.library_id = %(library_id)s
      and coalesce(series.owner_kind, series.computed_kind) <> 'hidden'
      and (%(category_count)s = 0 or counts.categories && %(visible_categories)s::text[]
           or (counts.categories = '{}' and 'main_library' = any(%(visible_categories)s::text[])))
    group by series.mbid, series.name, series.owner_kind, series.computed_kind
    order by lower(series.name), series.mbid
"""
_START_BACKFILL_SQL = """
    insert into library.series_tree_backfill (library_id, builder_version, total_albums, started_at)
    values (%(library_id)s, %(builder_version)s,
            (select count(*) from library.local_album_musicbrainz_releases where library_id = %(library_id)s),
            %(observed_at)s)
    on conflict (library_id) do update
      set builder_version = excluded.builder_version, total_albums = excluded.total_albums, checked_albums = 0,
          after_album_key = null, started_at = excluded.started_at, completed_at = null
      where library.series_tree_backfill.builder_version is distinct from excluded.builder_version
"""
_CLAIM_BACKFILL_SQL = """
    select builder_version, after_album_key, completed_at from library.series_tree_backfill
    where library_id = %(library_id)s for update
"""
_BACKFILL_BATCH_SQL = """
    select decisions.album_key, albums.id as album_id
    from library.local_album_musicbrainz_releases decisions
    left join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.library_id = %(library_id)s
      and (%(after)s::text is null or decisions.album_key > %(after)s::text)
    order by decisions.album_key
    limit %(limit)s
"""
_ADVANCE_BACKFILL_SQL = """
    update library.series_tree_backfill
    set checked_albums = checked_albums + %(checked)s, after_album_key = %(after)s,
        completed_at = case when %(completed)s then %(observed_at)s end
    where library_id = %(library_id)s
    returning total_albums, checked_albums, completed_at
"""


def _row(row: object) -> dict[str, Any]:
    if row is None:
        return {}
    return dict(row) if isinstance(row, Mapping) else dict(getattr(row, "_mapping", {}))


def _library_id(connection: Any) -> int | None:
    return _row(connection.execute(_LIBRARY_SQL).fetchone()).get("library_id")


def _evaluate(connection: Any, library_id: int, album_ids: list[int]) -> None:
    if album_ids:
        connection.execute(_evaluate_sql(), {"library_id": library_id, "album_ids": album_ids})


def _drain(connection: Any, library_id: int, limit: int) -> int:
    marks = [_row(row) for row in connection.execute(
        _TAKE_MARKS_SQL, {"library_id": library_id, "limit": limit}).fetchall()]
    if not marks:
        return 0
    album_ids = [int(mark["album_id"]) for mark in marks]
    _evaluate(connection, library_id, album_ids)
    connection.execute(_CLEAR_MARKS_SQL, {"library_id": library_id, "album_ids": album_ids,
                                          "marked_xids": [mark["marked_xid"] for mark in marks]})
    return len(marks)


def drain(connection: Any, *, limit: int = BATCH_SIZE) -> int:
    """Evaluates up to ``limit`` marked albums of the library and clears their marks, in one
    transaction; how many it evaluated."""
    with connection.transaction():
        library_id = _library_id(connection)
        if library_id is None:
            return 0
        connection.execute(_LOCK_SQL, {"library_id": library_id})
        return _drain(connection, library_id, limit)


def _ready(state: Mapping[str, object]) -> bool:
    return state.get("builder_version") == BUILDER_VERSION and state.get("completed_at") is not None


def _progress(state: Mapping[str, object]) -> dict[str, int]:
    if state.get("builder_version") != BUILDER_VERSION:
        return {"done": 0, "total": 0}
    return {"done": int(state.get("checked_albums") or 0), "total": int(state.get("total_albums") or 0)}


def read_tree(connection: Any, query_params: Mapping[str, object] | None, *,
              queue: Callable[[], None] = lambda: None) -> dict[str, object]:
    """The Series tree for the shown categories: ``{"series_sidebar": [...]}`` from the stored
    counts, after evaluating the few albums marked since (``queue`` hands a larger backlog to the
    background pass); before the backfill completes, ``{"series_sidebar": None, "indexing":
    progress}``, and the pass is queued."""
    from music_app.services.library_browse_postgres import _root_sidebar_params, _root_sidebar_view_state

    with connection.transaction():
        state = _row(connection.execute(_STATE_SQL, {"limit": INLINE_ALBUM_LIMIT + 1}).fetchone())
        library_id = state.get("library_id")
        if library_id is None:
            return {"series_sidebar": []}
        if not _ready(state):
            queue()
            return {"series_sidebar": None, "indexing": _progress(state)}
        waiting = int(state.get("marks") or 0)
        if waiting > INLINE_ALBUM_LIMIT:
            queue()
        elif waiting and _row(connection.execute(
                _TRY_LOCK_SQL, {"library_id": library_id}).fetchone()).get("locked"):
            _drain(connection, library_id, INLINE_ALBUM_LIMIT)
        rows = connection.execute(_TREE_SQL, {
            "library_id": library_id, **_root_sidebar_params(_root_sidebar_view_state(query_params or {}))}).fetchall()
    return {"series_sidebar": [{**item, "count": int(item["count"])} for item in map(_row, rows)]}


def backfill_batch(connection: Any, *, limit: int = BATCH_SIZE, observed_at: datetime) -> dict[str, object] | None:
    """One keyed batch of the current builder version's one-time backfill: the next album
    decisions in key order are evaluated, and the cursor moves with them in one transaction. Its
    progress, or None once the completion marker is set (a new builder version starts again,
    replacing the stored rows)."""
    limit = max(1, int(limit))
    with connection.transaction():
        library_id = _library_id(connection)
        if library_id is None:
            return None
        connection.execute(_LOCK_SQL, {"library_id": library_id})
        params = {"library_id": library_id, "builder_version": BUILDER_VERSION, "observed_at": observed_at}
        restarted = connection.execute(_START_BACKFILL_SQL, params).rowcount
        if restarted:
            # One-time and visible: a new builder version replaces every stored row of the library. It evaluates
            # every decided album from here on, so the marks made before it are spent; a later change marks again.
            connection.execute("delete from library.series_tree_albums where library_id = %(library_id)s", params)
            connection.execute("delete from library.series_tree_dirty_albums where library_id = %(library_id)s",
                               params)
        state = _row(connection.execute(_CLAIM_BACKFILL_SQL, params).fetchone())
        if state.get("completed_at") is not None:
            return None
        rows = [_row(row) for row in connection.execute(_BACKFILL_BATCH_SQL, {
            "library_id": library_id, "after": state.get("after_album_key"), "limit": limit}).fetchall()]
        _evaluate(connection, library_id, [int(row["album_id"]) for row in rows if row.get("album_id") is not None])
        progress = _row(connection.execute(_ADVANCE_BACKFILL_SQL, {
            "library_id": library_id, "checked": len(rows), "observed_at": observed_at,
            "after": rows[-1]["album_key"] if rows else state.get("after_album_key"),
            "completed": len(rows) < limit}).fetchone())
    return {"checked": int(progress["checked_albums"]), "total": int(progress["total_albums"]),
            "completed": progress["completed_at"] is not None}


def maintain(config: Mapping[str, object], *, report: Callable[[dict[str, object]], None] = lambda _step: None,
             checkpoint: Callable[[], None] = lambda: None, now: Callable[[], datetime] | None = None) -> None:
    """The background pass on one connection: the backfill's keyed batches until its completion
    marker, then the marked albums, each batch its own transaction, until none wait."""
    clock = now or (lambda: datetime.now(timezone.utc))
    with _pass_connection(config) as connection:
        while (step := backfill_batch(connection, observed_at=clock())) is not None:
            report(step)
            checkpoint()
        while drain(connection) >= BATCH_SIZE:
            checkpoint()


def _pass_connection(config: Mapping[str, object]) -> Any:
    """The pass's one connection, from the maintenance pool."""
    from music_app.services.postgres_connections import MAINTENANCE_WORKLOAD, leased_connection

    return leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""), workload=MAINTENANCE_WORKLOAD)


def _enabled(config: Mapping[str, object]) -> bool:
    return str(config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1"))).strip().casefold() not in {"0", "false", "no"}


def queue_maintenance(config: Mapping[str, object]) -> None:
    """Queue the background pass: one keyed job upsert in worker mode (a waiting job absorbs this
    request), else this process's single thread, once per database while one waits. Constant work."""
    from music_app.worker import enqueue, web_runs_background

    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    if not database_url or config.get("SHARED_LIBRARY_BROWSE_ONLY") or not _enabled(config):
        return
    if not web_runs_background(config):
        try:
            enqueue(config, JOB_KIND, dedupe_key="local")
        except Exception:
            _LOGGER.warning("The Series tree pass could not be queued for the worker.", exc_info=True)
        return
    with _QUEUED_LOCK:
        if database_url in _QUEUED:
            return
        _QUEUED.add(database_url)
    _EXECUTOR.submit(_maintain_in_process, dict(config), database_url)


def _maintain_in_process(config: dict[str, object], database_url: str) -> None:
    with _QUEUED_LOCK:
        _QUEUED.discard(database_url)  # from now on a request queues another pass for marks made meanwhile
    try:
        maintain(config)
    except Exception:
        _LOGGER.warning("The Series tree pass failed; the next tree read or save queues it again.", exc_info=True)


def run_maintenance_job(context: Any) -> None:
    """The worker's pass (worker mode), its backfill progress on the job row."""
    maintain(context.config, checkpoint=context.checkpoint,
             report=lambda step: context.progress(albums_done=step["checked"], albums_total=step["total"]))


def wait_for_background_work(timeout: float = 600) -> None:
    """Tests: wait until a queued in-process pass has finished."""
    _EXECUTOR.submit(lambda: None).result(timeout=timeout)
