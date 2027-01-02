"""The persisted Series tree (migration 0398).

The Series tree used to count every series' albums and their tracks on each open. Now each
visible local album and the series it belongs to is stored once (``series_tree_albums``), a
trigger keeps albums per series and category set (``series_tree_counts``), and the tree is one
read of a library's counts. Album changes are marked by the database journal and by triggers on
MusicBrainz decisions and series links; the albums a mark names are evaluated again with the
gallery's own visibility and eligible-track rules. Each row also has the album's place in the
series' gallery (migration 0943), which reads one page of rows at a time (``read_page``) and its
total from the counts; ``series_tree_revisions`` tells a later page that the series changed. A
series' name and kind are read live by key, so hiding or reclassifying one needs no mark.

A series names an album, not its editions: of a release group's local editions only the one nearest to the original
release is shown (``series_editions``, migration 0957), and the others are kept in ``series_hidden_editions``. One of
another source than every nearer edition has a row too, with those editions' sources in ``behind``: it is shown where
none of them is. A marked album is therefore evaluated together with its group's other editions.

Before a builder version's one-time backfill completes, the tree answers with its progress. The
backfill runs in keyed batches over the library's album decisions in the background pass
(``queue_maintenance``: the worker's projections lane, or this process's own thread), which then
evaluates the marks no read took. A tree read or a save queues it; nothing waits on the
MusicBrainz worker, which may be off.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from functools import cache
from threading import Lock
from typing import Any

from music_app.services.edition_title_normalization import split_edition
from music_app.services.runtime_shutdown import create_daemon_executor
from music_app.services.series_editions import hidden_editions

_LOGGER = logging.getLogger(__name__)

# Bump when a stored row changes for the same library data; a different version backfills again, over the stored
# rows, which stay shown meanwhile (served_at). 2: each row's place in its series' gallery (migration 0943).
BUILDER_VERSION = "2"
# A read evaluates at most this many marked albums itself; a larger backlog is the drains'.
INLINE_ALBUM_LIMIT = 50
BATCH_SIZE = 500
# One page of a series' gallery, as long as an Album Top's or a playlist's.
PAGE_SIZE = 200
# Two texts of 250 characters at most, up to four bytes each, in base64.
_CURSOR_MAX_LENGTH = 4096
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


# An album's place in its series' gallery; the album's id tells apart what is equal in all of them.
_PLACE_COLUMNS = ("place_year", "place_number", "place_date", "place_title", "place_key")
_PLACE = ", ".join((*_PLACE_COLUMNS, "album_id"))


# The named albums' release groups, with those they stood for so far, and every local edition of each.
_EDITIONS_SQL = """
    with release_groups as materialized (
      select decisions.release_group_mbid
      from library.local_albums albums
      join library.local_album_musicbrainz_releases decisions
        on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
      where albums.library_id = %(library_id)s and albums.id = any(%(album_ids)s::bigint[])
        and decisions.state <> 'unresolved' and decisions.release_group_mbid is not null
      union
      select hidden.release_group_mbid
      from library.series_hidden_editions hidden
      where hidden.library_id = %(library_id)s and hidden.shown_album_id = any(%(album_ids)s::bigint[])
    )
    select albums.id as album_id, decisions.release_group_mbid::text as release_group_mbid
    from release_groups
    join library.local_album_musicbrainz_releases decisions
      on decisions.library_id = %(library_id)s and decisions.release_group_mbid = release_groups.release_group_mbid
     and decisions.state <> 'unresolved'
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
"""
_FORGET_HIDDEN_SQL = """
    delete from library.series_hidden_editions
    where library_id = %(library_id)s and album_id = any(%(album_ids)s::bigint[])
"""
_STORE_HIDDEN_SQL = """
    insert into library.series_hidden_editions (library_id, album_id, series_mbid, release_group_mbid, shown_album_id,
                                                behind)
    select %(library_id)s, hidden.album_id, hidden.series_mbid, hidden.release_group_mbid, hidden.shown_album_id,
           hidden.behind
    from jsonb_to_recordset(%(hidden)s::jsonb)
      as hidden(album_id bigint, series_mbid uuid, release_group_mbid uuid, shown_album_id bigint, behind text[])
"""
# An album's root categories, sorted. An empty primary category is none, as in the gallery's rule; listed categories
# count as given.
_CATEGORIES_SQL = """array(select distinct category from (
                   select albums.metadata #>> '{root_provenance,primary_category}'
                   where coalesce(albums.metadata #>> '{root_provenance,primary_category}', '') <> ''
                   union all
                   select jsonb_array_elements_text(coalesce(albums.metadata #> '{root_provenance,categories}',
                                                             '[]'::jsonb))
                 ) named(category) order by category)"""


@cache
def _rivals_sql() -> str:
    """The named albums a series lists beside another edition of their release group, with an eligible track: what
    ``hidden_editions`` compares them by."""
    from music_app.services.library_browse_postgres import _eligible_album_tracks_cte_sql

    return f"""
        with bootstrap_context as (select %(library_id)s::bigint as library_id),
        decided as materialized (
          select albums.id as album_id, decisions.release_group_mbid,
                 case when decisions.state = 'release' then decisions.release_mbid end as release_mbid
          from library.local_albums albums
          join library.local_album_musicbrainz_releases decisions
            on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
          where albums.library_id = %(library_id)s and albums.id = any(%(album_ids)s::bigint[])
            and not (albums.metadata ? 'stray_duplicate_of')
            and decisions.state <> 'unresolved' and decisions.release_group_mbid is not null
        ),
        memberships as materialized (
          select named.series_mbid, named.album_id, named.release_group_mbid, max(named.release) as release_mbid
          from (
            select links.series_mbid, decided.album_id, decided.release_group_mbid, null::text as release
            from decided
            join integration.musicbrainz_release_group_series links
              on links.release_group_mbid = decided.release_group_mbid
            union all
            select links.series_mbid, decided.album_id, decided.release_group_mbid, decided.release_mbid::text
            from decided
            join integration.musicbrainz_release_series links on links.release_mbid = decided.release_mbid
          ) named
          group by named.series_mbid, named.album_id, named.release_group_mbid
        ),
        rivals as materialized (
          select listed.album_id, listed.release_group_mbid,
                 jsonb_agg(jsonb_build_object('series_mbid', listed.series_mbid,
                                              'release_mbid', listed.release_mbid)) as memberships
          from (select memberships.*, count(*) over (
                  partition by memberships.series_mbid, memberships.release_group_mbid) as editions
                from memberships) listed
          where listed.editions > 1
          group by listed.album_id, listed.release_group_mbid
        ),
        search_candidate_album_ids as materialized (
          select %(library_id)s::bigint as library_id, rivals.album_id from rivals
        ),
        {_eligible_album_tracks_cte_sql(candidate_albums_only=True)}
        select rivals.album_id, rivals.release_group_mbid::text as release_group_mbid, rivals.memberships,
               coalesce(albums.corrected_title, albums.title) as title,
               nullif(btrim(coalesce(albums.corrected_edition, albums.metadata ->> 'edition')), '') as edition,
               {_CATEGORIES_SQL} as categories, held.songs, originals.tracks as original
        from rivals
        join library.local_albums albums on albums.id = rivals.album_id
        cross join lateral (
          select jsonb_agg(jsonb_build_array(
                   tracks.disc_number, coalesce(tracks.corrected_track_number, tracks.track_number),
                   coalesce(tracks.corrected_title, tracks.title), eligible_album_tracks.duration_seconds)
                   order by tracks.disc_number, tracks.track_number, tracks.id) as songs
          from eligible_album_tracks
          join library.local_tracks tracks on tracks.id = eligible_album_tracks.track_id
          where eligible_album_tracks.album_id = rivals.album_id
        ) held
        left join integration.musicbrainz_release_group_originals originals
          on originals.release_group_mbid = rivals.release_group_mbid
        where held.songs is not null
    """


@cache
def _evaluate_sql() -> str:
    """The series of the named albums, as the Series view counts them: decided (a release
    group, or a certain release), not a stray copy, with an eligible track, and not always hidden behind
    nearer editions; with the album's category set (sorted; empty: uncategorized) and theirs (``behind``)."""
    from music_app.services.library_browse_postgres import _eligible_album_tracks_cte_sql

    places = ", ".join(_PLACE_COLUMNS)
    stored = ", ".join(f"library.series_tree_albums.{column}" for column in _PLACE_COLUMNS)
    excluded = ", ".join(f"excluded.{column}" for column in _PLACE_COLUMNS)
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
                 described.categories, coalesce(hidden.behind, '{{}}') as behind,
                 placed.place_year, placed.place_number, placed.place_date, placed.place_title, placed.place_key
          from memberships
          join library.local_albums albums on albums.id = memberships.album_id
          cross join lateral (select {_CATEGORIES_SQL} as categories) described
          cross join lateral library.series_tree_album_place(memberships.album_id, memberships.series_mbid) placed
          left join library.series_hidden_editions hidden
            on hidden.library_id = %(library_id)s and hidden.album_id = memberships.album_id
           and hidden.series_mbid = memberships.series_mbid
          where exists (select 1 from eligible_album_tracks where eligible_album_tracks.album_id = memberships.album_id)
            -- An album without a category is the main library's.
            and (hidden.album_id is null
                 or not coalesce(nullif(described.categories, '{{}}'), '{{main_library}}') <@ hidden.behind)
        ),
        removed as (
          delete from library.series_tree_albums stored
          where stored.library_id = %(library_id)s and stored.album_id = any(%(album_ids)s::bigint[])
            and not exists (select 1 from fresh where fresh.album_id = stored.album_id
                                                  and fresh.series_mbid = stored.series_mbid)
        )
        insert into library.series_tree_albums (library_id, album_id, series_mbid, categories, behind, {places})
        select library_id, album_id, series_mbid, categories, behind, {places} from fresh
        on conflict (library_id, album_id, series_mbid) do update set categories = excluded.categories,
            behind = excluded.behind, ({places}) = row({excluded})
          where (library.series_tree_albums.categories, library.series_tree_albums.behind, {stored})
                is distinct from (excluded.categories, excluded.behind, {excluded})
    """


_TAKE_MARKS_SQL = """
    select album_id, marked_xid::text as marked_xid
    from library.series_tree_dirty_albums
    where library_id = %(library_id)s
    order by album_id
    limit %(limit)s
"""
# A mark that an open transaction is writing again is left where it is, never waited for: that transaction marks
# its albums in its own order and may be waiting for a row this one holds, and its mark must stay anyway.
_CLEAR_MARKS_SQL = """
    delete from library.series_tree_dirty_albums dirty
    using (
      select waiting.library_id, waiting.album_id
      from unnest(%(album_ids)s::bigint[], %(marked_xids)s::text[]) taken(album_id, marked_xid)
      join library.series_tree_dirty_albums waiting
        on waiting.library_id = %(library_id)s and waiting.album_id = taken.album_id
       and waiting.marked_xid::text = taken.marked_xid
      for update of waiting skip locked
    ) cleared
    where dirty.library_id = cleared.library_id and dirty.album_id = cleared.album_id
"""
# The library, its backfill state and how many marks wait (counted no further than the read would evaluate).
_STATE_SQL = f"""
    with selected as ({_LIBRARY_SQL})
    select selected.library_id, backfill.builder_version, backfill.total_albums, backfill.checked_albums,
           backfill.completed_at, backfill.served_at,
           (select count(*) from (select 1 from library.series_tree_dirty_albums dirty
                                  where dirty.library_id = selected.library_id limit %(limit)s) waiting) as marks
    from selected
    left join library.series_tree_backfill backfill on backfill.library_id = selected.library_id
"""


def _shown_categories_sql(stored: str) -> str:
    """Whether a row is shown: its category set by the gallery's rule, and no nearer edition of its album is."""
    return f"""({stored}.behind = '{{}}' or %(category_count)s > 0
                and not {stored}.behind && %(visible_categories)s::text[])
      and (%(category_count)s = 0 or {stored}.categories && %(visible_categories)s::text[]
           or ({stored}.categories = '{{}}' and 'main_library' = any(%(visible_categories)s::text[])))"""


# A library's counts for the shown categories, by series name (the client groups them by kind).
_TREE_SQL = f"""
    select series.mbid::text as mbid, series.name, coalesce(series.owner_kind, series.computed_kind) as kind,
           series.owner_kind, sum(counts.album_count)::bigint as count
    from library.series_tree_counts counts
    join integration.musicbrainz_series series on series.mbid = counts.series_mbid
    where counts.library_id = %(library_id)s
      and coalesce(series.owner_kind, series.computed_kind) <> 'hidden'
      and {_shown_categories_sql("counts")}
    group by series.mbid, series.name, series.owner_kind, series.computed_kind
    order by lower(series.name), series.mbid
"""
# One series, unless it is hidden, with its stored MusicBrainz facts, Wikipedia introduction and count.
_SERIES_SQL = f"""
    select series.mbid::text as series_mbid, series.name as series_name, series.series_type,
           coalesce(series.owner_kind, series.computed_kind) as series_kind,
           nullif(btrim(series.disambiguation), '') as disambiguation, series.member_count,
           wikipedia.extract, wikipedia.url,
           (select coalesce(sum(counts.album_count), 0)::bigint from library.series_tree_counts counts
            where counts.library_id = %(library_id)s and counts.series_mbid = series.mbid
              and {_shown_categories_sql("counts")}) as album_count,
           (select revisions.revision from library.series_tree_revisions revisions
            where revisions.library_id = %(library_id)s and revisions.series_mbid = series.mbid) as revision
    from integration.musicbrainz_series series
    left join integration.musicbrainz_series_wikipedia wikipedia on wikipedia.series_mbid = series.mbid
    where series.mbid = %(series_mbid)s::uuid
      and coalesce(series.owner_kind, series.computed_kind) <> 'hidden'
"""
_AT_CURSOR = ("(%(year)s::text collate \"C\", %(number)s::integer, %(date)s::text collate \"C\", %(title)s::text,"
              " %(key)s::text, %(album_id)s::bigint)")
_PLACE_SQL = f"""
    select {_PLACE} from library.series_tree_albums
    where library_id = %(library_id)s and album_id = %(album_id)s and series_mbid = %(series_mbid)s::uuid
"""


def _page_sql(bounds: str) -> str:
    """The series' shown albums in its order, from series_tree_albums_place_idx."""
    return f"""
    select {_PLACE} from library.series_tree_albums stored
    where stored.library_id = %(library_id)s and stored.series_mbid = %(series_mbid)s::uuid
      and {_shown_categories_sql("stored")} {bounds}
    order by {_PLACE}
    limit %(limit)s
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
    select builder_version, after_album_key, completed_at, served_at from library.series_tree_backfill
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
        completed_at = case when %(completed)s then %(observed_at)s end,
        served_at = case when %(completed)s then %(observed_at)s else served_at end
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
    """Stores the series of the named albums and of their groups' other editions: which edition a series shows
    depends on all of them."""
    if not album_ids:
        return
    editions = [_row(row) for row in connection.execute(
        _EDITIONS_SQL, {"library_id": library_id, "album_ids": album_ids}).fetchall()]
    params = {"library_id": library_id,
              "album_ids": sorted({*album_ids, *(int(edition["album_id"]) for edition in editions)})}
    # Before any row goes, so that none is taken for the shown edition of an album read here anyway (0957).
    connection.execute(_FORGET_HIDDEN_SQL, params)
    held = Counter(edition["release_group_mbid"] for edition in editions)
    rivals = [int(edition["album_id"]) for edition in editions if held[edition["release_group_mbid"]] > 1]
    if rivals and (hidden := hidden_editions(_rivals(connection, library_id, rivals))):
        connection.execute(_STORE_HIDDEN_SQL, {"library_id": library_id, "hidden": json.dumps(hidden)})
    connection.execute(_evaluate_sql(), params)


def _rivals(connection: Any, library_id: int, album_ids: list[int]) -> list[dict[str, Any]]:
    rows = [_row(row) for row in connection.execute(
        _rivals_sql(), {"library_id": library_id, "album_ids": album_ids}).fetchall()]
    return [{**row, "label": row["edition"] or split_edition(row["title"])[1],
             **{key: json.loads(row[key]) if isinstance(row[key], str) else row[key]
                for key in ("memberships", "songs", "original")}} for row in rows]


def _drain(connection: Any, library_id: int, limit: int) -> int:
    marks = [_row(row) for row in connection.execute(
        _TAKE_MARKS_SQL, {"library_id": library_id, "limit": limit}).fetchall()]
    if not marks:
        return 0
    album_ids = [int(mark["album_id"]) for mark in marks]
    _evaluate(connection, library_id, album_ids)
    cleared = connection.execute(_CLEAR_MARKS_SQL, {"library_id": library_id, "album_ids": album_ids,
                                                    "marked_xids": [mark["marked_xid"] for mark in marks]}).rowcount
    # None cleared: every mark is being written again. The pass ends here; those marks wait for the next one.
    return len(marks) if cleared else 0


def drain(connection: Any, *, limit: int = BATCH_SIZE) -> int:
    """Evaluates up to ``limit`` marked albums of the library and clears their marks, in one
    transaction; how many it evaluated, or none when every mark it took stays (an open transaction holds it)."""
    with connection.transaction():
        library_id = _library_id(connection)
        if library_id is None:
            return 0
        connection.execute(_LOCK_SQL, {"library_id": library_id})
        return _drain(connection, library_id, limit)


def _ready(state: Mapping[str, object]) -> bool:
    """Whether every album of a series is stored: some backfill finished, though a newer one may still run."""
    return state.get("served_at") is not None


def _backfilled(state: Mapping[str, object]) -> bool:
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
    with connection.transaction():
        state = _current_state(connection, queue)
        library_id = state.get("library_id")
        if library_id is None:
            return {"series_sidebar": []}
        if not _ready(state):
            return {"series_sidebar": None, "indexing": _progress(state)}
        rows = connection.execute(_TREE_SQL, _shown_params(library_id, query_params)).fetchall()
    return {"series_sidebar": [{**item, "count": int(item["count"])} for item in map(_row, rows)]}


def _current_state(connection: Any, queue: Callable[[], None]) -> dict[str, Any]:
    """The library and its backfill, after evaluating the few albums marked since; ``queue`` takes an unfinished
    backfill or a larger backlog to the background pass."""
    state = _row(connection.execute(_STATE_SQL, {"limit": INLINE_ALBUM_LIMIT + 1}).fetchone())
    library_id = state.get("library_id")
    waiting = int(state.get("marks") or 0)
    if library_id is None:
        return state
    if not _backfilled(state) or waiting > INLINE_ALBUM_LIMIT:
        queue()
    if _ready(state) and 0 < waiting <= INLINE_ALBUM_LIMIT and _row(connection.execute(
            _TRY_LOCK_SQL, {"library_id": library_id}).fetchone()).get("locked"):
        _drain(connection, library_id, INLINE_ALBUM_LIMIT)
    return state


def _shown_params(library_id: int, query_params: Mapping[str, object] | None) -> dict[str, object]:
    from music_app.services.library_browse_postgres import _root_sidebar_params, _root_sidebar_view_state

    return {"library_id": library_id, **_root_sidebar_params(_root_sidebar_view_state(query_params or {}))}


class SeriesPagesPending(RuntimeError):
    """The first backfill has not finished: which albums a series holds is not known yet."""


class SeriesPagesChanged(ValueError):
    """The series' albums or their order changed since the page the cursor ends."""


def read_page(connection: Any, series_mbid: str, query_params: Mapping[str, object] | None, *,
              queue: Callable[[], None] = lambda: None) -> dict[str, object] | None:
    """One page of a series' gallery: ``series`` (its stored facts and ``album_count``), ``album_ids`` in the
    series' order and ``gallery_page``. None for a hidden, unknown or empty series.

    ``gallery_cursor`` is the last place shown, in the series as it was then (its revision): after a change of its
    albums or their order the reading starts again (``SeriesPagesChanged``). A view that shows several pages is read
    again whole, up to and with the place ``gallery_through`` or the album ``gallery_through_album``: as much as was
    on screen, never more."""
    params = query_params or {}
    cursor = _cursor_place(params.get("gallery_cursor"))
    with connection.transaction():
        state = _current_state(connection, queue)
        library_id = state.get("library_id")
        if library_id is None:
            return None
        if not _ready(state):
            raise SeriesPagesPending("The series are being prepared.")
        base = {**_shown_params(library_id, params), "series_mbid": series_mbid}
        # The revision is read before the page: a change in between restarts the next page, never hides itself.
        series = _row(connection.execute(_SERIES_SQL, base).fetchone())
        if not series or not series["album_count"]:
            return None
        revision = int(series["revision"] or 0)
        places: list[tuple] = []
        after = None
        if cursor:
            if cursor[0] != revision:
                raise SeriesPagesChanged("The series changed; restart required.")
            after = cursor[1:]
        elif (through := _through(connection, base, params)) is not None:
            places = _read_places(connection, base, f"and ({_PLACE}) <= {_AT_CURSOR}", through, None)
            after = through
        start = f"and ({_PLACE}) > {_AT_CURSOR}" if after is not None else ""
        # A view read again needs no more albums, only whether there are any; one more tells it.
        wanted = max(0, PAGE_SIZE - len(places))
        following = _read_places(connection, base, start, after, wanted + 1)
        places += following[:wanted]
        has_more = len(following) > wanted
    end = _cursor((revision, *places[-1])) if places else None
    return {"series": series, "album_ids": [place[-1] for place in places], "gallery_page": {
        "revision": f"{series_mbid}.{revision}", "page_size": PAGE_SIZE, "has_previous": False, "previous_cursor": None,
        "has_more": has_more, "next_cursor": end if has_more else None, "end_cursor": end}}


def _through(connection: Any, base: Mapping[str, object], params: Mapping[str, object]) -> tuple | None:
    """The place a view is read again up to: the last one shown, or that of an album of the series."""
    if (shown := _cursor_place(params.get("gallery_through"))) is not None:
        return shown[1:]
    album = str(params.get("gallery_through_album") or "")
    if not album:
        return None
    if not album.isascii() or not album.isdecimal() or len(album) > 18:
        raise ValueError("Invalid series album.")
    row = _row(connection.execute(_PLACE_SQL, {**base, "album_id": int(album)}).fetchone())
    return _place(row) if row else None


def _read_places(connection: Any, base: Mapping[str, object], bounds: str, place: tuple | None,
                 limit: int | None) -> list[tuple]:
    at = {} if place is None else dict(zip(("year", "number", "date", "title", "key", "album_id"), place))
    return [_place(_row(row)) for row in connection.execute(
        _page_sql(bounds), {**base, **at, "limit": limit}).fetchall()]


def _place(row: Mapping[str, object]) -> tuple:
    return (*(row[column] for column in _PLACE_COLUMNS), int(row["album_id"]))


def _cursor(place: tuple) -> str:
    return base64.urlsafe_b64encode(json.dumps(place, ensure_ascii=False).encode()).decode().rstrip("=")


def _cursor_place(cursor: object) -> tuple | None:
    """The revision and the place a cursor names; None without one."""
    if not cursor:
        return None
    try:
        text = str(cursor)
        if len(text) > _CURSOR_MAX_LENGTH:
            raise ValueError
        place = json.loads(base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True))
        if not isinstance(place, list) or [type(value) for value in place] != [int, str, int, str, str, str, int] \
                or not all(abs(place[index]) < limit for index, limit in ((0, 2**63), (2, 2**31), (6, 2**63))) \
                or any("\0" in value for value in place if isinstance(value, str)):
            raise ValueError
    except ValueError as error:  # also a wrong encoding or no JSON
        raise ValueError("Invalid gallery cursor.") from error
    return tuple(place)


def backfill_batch(connection: Any, *, limit: int = BATCH_SIZE, observed_at: datetime) -> dict[str, object] | None:
    """One keyed batch of the current builder version's one-time backfill: the next album
    decisions in key order are evaluated, and the cursor moves with them in one transaction. Its
    progress, or None once the completion marker is set (a new builder version starts again
    over the stored rows)."""
    limit = max(1, int(limit))
    with connection.transaction():
        library_id = _library_id(connection)
        if library_id is None:
            return None
        connection.execute(_LOCK_SQL, {"library_id": library_id})
        params = {"library_id": library_id, "builder_version": BUILDER_VERSION, "observed_at": observed_at}
        restarted = connection.execute(_START_BACKFILL_SQL, params).rowcount
        state = _row(connection.execute(_CLAIM_BACKFILL_SQL, params).fetchone())
        if restarted and not _ready(state):
            # Rows no backfill finished are begun again. It evaluates every decided album from here on, so the marks
            # made before it are spent; a later change marks again. Finished rows stay shown and are filled in place.
            connection.execute("delete from library.series_hidden_editions where library_id = %(library_id)s", params)
            connection.execute("delete from library.series_tree_albums where library_id = %(library_id)s", params)
            connection.execute("delete from library.series_tree_dirty_albums where library_id = %(library_id)s",
                               params)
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
