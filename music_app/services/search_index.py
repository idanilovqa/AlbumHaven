"""The stored search rows (migration 0902).

Library search decided on every search which tracks of every candidate album count, and read every track title
and file name of the library. These rows keep that per album: whether it has tracks that count, their number
and duration, whether it is a missing album, and the text a search matches, per track artist. They are written
with the eligibility text search itself uses (``_eligible_album_tracks_cte_sql``), so a row equals what the
live statement would decide.

Album changes are marked in the database (a trigger on the journal's Problematic Files mark, and the CUE
triggers);
the marked albums are evaluated again, up to ``INLINE_ALBUM_LIMIT`` by the search that finds them, more by a
background pass. A search is answered from the rows only when ``usable`` says so inside the search's own
snapshot; otherwise by the live statement, unchanged.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Any

from music_app.services.postgres_connections import tcp_keepalives
from music_app.services.runtime_shutdown import create_daemon_executor

_LOGGER = logging.getLogger(__name__)

# Bump when a row's content for the same library data changes; a different version backfills again, and search
# reads the live tables until that backfill is complete.
BUILDER_VERSION = "1"
# More marked albums than this are evaluated in the background, not by a search.
INLINE_ALBUM_LIMIT = 50
# Albums evaluated per transaction by the backfill and the background pass.
BATCH = 500
# Tracks (or files) whose lines share one stored row: no row grows beyond a part of one album.
TRACKS_PER_ROW = 200
# The one switch for what a search reads while marked albums wait for their evaluation (a scan, a removed
# root). False: the live statement answers, as before these rows existed. True: the rows answer, and a marked
# album shows its state from before its change until the pass reaches it.
ANSWER_WHILE_MARKED = False
_LOCK_NAMESPACE = 902  # pg advisory lock (namespace, library id)
# On unless set to 0; the Python test suite turns it off so a background pass never races another test's
# database reset (the index's own tests turn it back on).
ENABLED_KEY = "ALBUM_HAVEN_SEARCH_INDEX_ENABLED"
RETRY_AFTER_FAILURE_SECONDS = 300

_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-search-index")
_QUEUED: set[str] = set()
_QUEUED_LOCK = Lock()
_RETRY_NOT_BEFORE: dict[str, float] = {}
# Databases without the tables (a migration not applied yet): asked once per process.
_UNAVAILABLE_DATABASES: set[str] = set()
# Albums a running backfill of this process has written, per database.
_PROGRESS: dict[str, dict[str, int]] = {}
# Whether the search running in this context is answered from the rows (``answering``).
_ANSWERING: ContextVar[bool] = ContextVar("search_index_answering", default=False)

_LIBRARY_SQL = """
    select libraries.id
    from app.bootstrap_owners owners
    join library.libraries libraries
      on libraries.owner_account_id = owners.account_id
     and libraries.name = 'Local Library'
     and libraries.library_kind = 'local'
    where owners.owner_key = 'local-bootstrap-owner'
    limit 1
"""

_FILE_NAME_SQL = "lower(btrim(regexp_replace(coalesce({file}.private_path, ''), '^.*[\\\\/]', '')))"
_DISC_NAME_SQL = "btrim({file}.metadata #>> '{{scan_cache,file_entry,disc_subtitle}}')"


def _value(row: object, key: str) -> Any:
    return row[key] if isinstance(row, Mapping) else getattr(row, key)


def _evaluate_sql() -> str:
    """One statement: the named albums' rows, from the eligibility text the live search uses."""
    from music_app.services.library_browse_postgres import _eligible_album_tracks_cte_sql, _file_root_active_sql

    file_lines = f"""
            select 1 as ordinal, {_FILE_NAME_SQL.format(file="files")} as line
            from library.local_track_files files
            where files.track_id = eligible_album_tracks.track_id and files.scan_cache_stale is false
            union all
            select 2, lower({_DISC_NAME_SQL.format(file="files")})
            from library.local_track_files files
            where files.track_id = eligible_album_tracks.track_id and files.scan_cache_stale is false
              and {_DISC_NAME_SQL.format(file="files")} <> ''"""
    return f"""
        with bootstrap_context as (
          select %(library_id)s::bigint as library_id
        ),
        search_candidate_album_ids as materialized (
          select library.local_albums.library_id, library.local_albums.id as album_id
          from library.local_albums
          where library.local_albums.library_id = %(library_id)s
            and library.local_albums.id = any(%(album_ids)s::bigint[])
        ),
        {_eligible_album_tracks_cte_sql(candidate_albums_only=True)},
        active_albums as (
          select
            eligible_album_tracks.library_id,
            eligible_album_tracks.album_id,
            count(distinct eligible_album_tracks.track_id)::integer as track_count,
            coalesce(sum(eligible_album_tracks.duration_seconds), 0)::integer as total_duration_seconds
          from eligible_album_tracks
          group by eligible_album_tracks.library_id, eligible_album_tracks.album_id
        ),
        -- A missing album: only stale files left, at least one under a root that is still there.
        missing_albums as (
          select search_candidate_album_ids.library_id, search_candidate_album_ids.album_id
          from search_candidate_album_ids
          where exists (
              select 1
              from library.local_tracks
              join library.local_track_files
                on library.local_track_files.track_id = library.local_tracks.id
               and library.local_track_files.scan_cache_stale is true
              where library.local_tracks.library_id = search_candidate_album_ids.library_id
                and library.local_tracks.album_id = search_candidate_album_ids.album_id
                and {_file_root_active_sql("library.local_track_files")}
            )
            and not exists (
              select 1
              from library.local_tracks as active_tracks
              join library.local_track_files as active_files
                on active_files.track_id = active_tracks.id
               and active_files.scan_cache_stale is false
              where active_tracks.library_id = search_candidate_album_ids.library_id
                and active_tracks.album_id = search_candidate_album_ids.album_id
            )
        ),
        track_lines as (
          select
            eligible_album_tracks.library_id,
            eligible_album_tracks.album_id,
            'track'::text as kind,
            coalesce(library.local_tracks.artist_id, 0) as artist_id,
            eligible_album_tracks.track_id as line_id,
            concat_ws(E'\\n', lower(btrim(coalesce(library.local_tracks.title, ''))), file_names.lines) as line
          from eligible_album_tracks
          join library.local_tracks
            on library.local_tracks.id = eligible_album_tracks.track_id
          left join lateral (
            select string_agg(named.line, E'\\n' order by named.ordinal, named.line) as lines
            from ({file_lines}
            ) as named
          ) as file_names on true
          union all
          select
            missing_albums.library_id,
            missing_albums.album_id,
            'missing_title',
            0,
            library.local_tracks.id,
            lower(btrim(coalesce(library.local_tracks.title, '')))
          from missing_albums
          join library.local_tracks
            on library.local_tracks.library_id = missing_albums.library_id
           and library.local_tracks.album_id = missing_albums.album_id
          union all
          select
            missing_albums.library_id,
            missing_albums.album_id,
            'missing_file',
            0,
            library.local_track_files.id,
            concat_ws(
              E'\\n',
              {_FILE_NAME_SQL.format(file="library.local_track_files")},
              nullif(lower({_DISC_NAME_SQL.format(file="library.local_track_files")}), '')
            )
          from missing_albums
          join library.local_tracks
            on library.local_tracks.library_id = missing_albums.library_id
           and library.local_tracks.album_id = missing_albums.album_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and library.local_track_files.scan_cache_stale is true
          where {_file_root_active_sql("library.local_track_files")}
        ),
        numbered_lines as (
          select
            track_lines.*,
            ((row_number() over (
              partition by track_lines.album_id, track_lines.kind, track_lines.artist_id
              order by track_lines.line_id
            ) - 1) / {TRACKS_PER_ROW})::integer as chunk
          from track_lines
        ),
        written_albums as (
          insert into library.search_index_albums
            (library_id, album_id, is_active, is_missing, track_count, total_duration_seconds)
          select
            coalesce(active_albums.library_id, missing_albums.library_id),
            coalesce(active_albums.album_id, missing_albums.album_id),
            active_albums.album_id is not null,
            missing_albums.album_id is not null,
            coalesce(active_albums.track_count, 0),
            coalesce(active_albums.total_duration_seconds, 0)
          from active_albums
          full join missing_albums
            on missing_albums.library_id = active_albums.library_id
           and missing_albums.album_id = active_albums.album_id
          on conflict (library_id, album_id) do update set
            is_active = excluded.is_active,
            is_missing = excluded.is_missing,
            track_count = excluded.track_count,
            total_duration_seconds = excluded.total_duration_seconds
        )
        insert into library.search_index_track_texts (library_id, album_id, kind, artist_id, chunk, track_text)
        select
          numbered_lines.library_id,
          numbered_lines.album_id,
          numbered_lines.kind,
          numbered_lines.artist_id,
          numbered_lines.chunk,
          string_agg(numbered_lines.line, E'\\n' order by numbered_lines.line_id)
        from numbered_lines
        group by
          numbered_lines.library_id, numbered_lines.album_id, numbered_lines.kind,
          numbered_lines.artist_id, numbered_lines.chunk
        on conflict (library_id, album_id, kind, artist_id, chunk) do update set track_text = excluded.track_text
    """


def evaluate(connection: Any, library_id: int, album_ids: list[int]) -> None:
    """Write the named albums' rows anew (an album that no longer counts loses its rows). Inside the caller's
    transaction."""
    if not album_ids:
        return
    params = {"library_id": library_id, "album_ids": sorted(set(album_ids))}
    for table in ("search_index_track_texts", "search_index_albums"):
        connection.execute(
            f"delete from library.{table} where library_id = %(library_id)s and album_id = any(%(album_ids)s::bigint[])",
            params,
        )
    connection.execute(_evaluate_sql(), params)


def _enabled(config: Mapping[str, object]) -> bool:
    enabled = str(config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1")))
    return enabled.strip().casefold() not in {"0", "false", "no"}


def _available(repository: Any) -> bool:
    return (
        _enabled(repository._config)
        and repository._use_shared_connection_pool
        and repository._database_url not in _UNAVAILABLE_DATABASES
    )


def _library_id(connection: Any) -> int | None:
    row = connection.execute(_LIBRARY_SQL).fetchone()
    return int(_value(row, "id")) if row is not None else None


def _ready(connection: Any, library_id: int) -> bool:
    row = connection.execute(
        "select builder_version, status from library.search_index_state where library_id = %s", (library_id,),
    ).fetchone()
    return row is not None and _value(row, "builder_version") == BUILDER_VERSION and _value(row, "status") == "ready"


def _marks(connection: Any, library_id: int, limit: int) -> list[object]:
    return connection.execute(
        """select album_id, marked_xid::text as marked_xid from library.search_index_dirty_albums
           where library_id = %s order by album_id limit %s""",
        (library_id, limit),
    ).fetchall()


def _drain(connection: Any, library_id: int, marks: list[object], *, try_lock: bool) -> int:
    """Evaluate ``marks`` and clear exactly those (a later mark of the same album survives); how many it
    cleared. With ``try_lock`` (a search, on a pool lease) only when no other evaluator holds the lock: that
    lock ends with the transaction and is never waited for."""
    with connection.transaction():
        connection.execute("set transaction isolation level repeatable read")
        if try_lock and not bool(_value(connection.execute(
            "select pg_try_advisory_xact_lock(%s, %s::integer) as locked", (_LOCK_NAMESPACE, library_id),
        ).fetchone(), "locked")):
            return 0
        evaluate(connection, library_id, [int(_value(row, "album_id")) for row in marks])
    return connection.execute(
        """with free as (
             select dirty.album_id from library.search_index_dirty_albums dirty
             join unnest(%(album_ids)s::bigint[], %(xids)s::text[]) claimed(album_id, marked_xid)
               on dirty.album_id = claimed.album_id and dirty.marked_xid = claimed.marked_xid::xid8
             where dirty.library_id = %(library_id)s
             order by dirty.album_id for update skip locked)
           delete from library.search_index_dirty_albums dirty using free
           where dirty.library_id = %(library_id)s and dirty.album_id = free.album_id""",
        {
            "library_id": library_id,
            "album_ids": [int(_value(row, "album_id")) for row in marks],
            "xids": [str(_value(row, "marked_xid")) for row in marks],
        },
    ).rowcount


def refresh(repository: Any) -> bool:
    """Before a search takes its snapshot: evaluate a few marked albums, or queue the pass for many or for a
    missing backfill. Whether the rows exist and are ready, so that the search may ask ``usable``.

    Never waits: when another evaluator holds the lock the marks stay, and this search is answered by the live
    statement."""
    if not _available(repository):
        return False
    try:
        with repository._browse_connection_context() as connection:
            library_id = _library_id(connection)
            if library_id is None:
                return False
            ready = _ready(connection, library_id)
            marks = _marks(connection, library_id, INLINE_ALBUM_LIMIT + 1) if ready else []
        if not ready:
            queue_maintenance(repository)
            return False
        if len(marks) > INLINE_ALBUM_LIMIT:
            queue_maintenance(repository)
        elif marks:
            with repository._connect_to_database() as connection:
                _drain(connection, library_id, marks, try_lock=True)
        return True
    except Exception as error:
        if getattr(error, "sqlstate", None) == "42P01":  # undefined_table: migration 0902 not applied
            _UNAVAILABLE_DATABASES.add(repository._database_url)
            return False
        if getattr(error, "sqlstate", None) == "40001":  # another evaluator wrote these albums meanwhile
            return True
        _LOGGER.warning("The search rows could not be brought up to date; search reads the live tables.",
                        exc_info=True)
        return False


def usable(connection: Any) -> bool:
    """Inside the search's snapshot, after ``refresh`` returned true: whether the rows answer this search.
    They do when they are ready and, unless ``ANSWER_WHILE_MARKED``, no album visible to this snapshot waits
    for its evaluation. One keyed read."""
    row = connection.execute(
        f"""select exists (
              select 1 from library.search_index_state state
              where state.library_id = library.id and state.builder_version = %(version)s
                and state.status = 'ready'
            ) and (%(while_marked)s or not exists (
              select 1 from library.search_index_dirty_albums dirty where dirty.library_id = library.id
            )) as usable
            from ({_LIBRARY_SQL}) as library""",
        {"version": BUILDER_VERSION, "while_marked": ANSWER_WHILE_MARKED},
    ).fetchone()
    return row is not None and bool(_value(row, "usable"))


@contextmanager
def answering(answers: bool) -> Iterator[None]:
    """The search built inside is answered from the rows (``answers``) or from the live statement."""
    token = _ANSWERING.set(bool(answers))
    try:
        yield
    finally:
        _ANSWERING.reset(token)


def answers_this_search() -> bool:
    return _ANSWERING.get()


def backfill_progress(config: Mapping[str, object]) -> dict[str, int] | None:
    """Albums written by a backfill running in this process, for /status; none when none runs."""
    progress = _PROGRESS.get(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))
    return dict(progress) if progress else None


def _backfill(connection: Any, library_id: int, database_url: str) -> None:
    """Write every album's rows, ``BATCH`` albums a transaction, then mark the rows ready. Marks are left alone:
    an album changed while the backfill ran is evaluated again by the pass that follows."""
    total = int(_value(connection.execute(
        "select count(*) as total from library.local_albums where library_id = %s", (library_id,),
    ).fetchone(), "total"))
    connection.execute(
        """insert into library.search_index_state (library_id, builder_version, status, done_albums, total_albums)
           values (%s, %s, 'building', 0, %s)
           on conflict (library_id) do update set builder_version = excluded.builder_version, status = 'building',
             done_albums = 0, total_albums = excluded.total_albums, updated_at = now()""",
        (library_id, BUILDER_VERSION, total),
    )
    connection.execute("delete from library.search_index_track_texts where library_id = %s", (library_id,))
    connection.execute("delete from library.search_index_albums where library_id = %s", (library_id,))
    started = time.monotonic()
    done = 0
    after = 0
    _PROGRESS[database_url] = {"done": 0, "total": total}
    try:
        while True:
            album_ids = [int(_value(row, "id")) for row in connection.execute(
                "select id from library.local_albums where library_id = %s and id > %s order by id limit %s",
                (library_id, after, BATCH),
            ).fetchall()]
            if not album_ids:
                break
            with connection.transaction():
                connection.execute("set transaction isolation level repeatable read")
                evaluate(connection, library_id, album_ids)
            after = album_ids[-1]
            done += len(album_ids)
            _PROGRESS[database_url] = {"done": done, "total": max(total, done)}
            connection.execute(
                "update library.search_index_state set done_albums = %s, updated_at = now() where library_id = %s",
                (done, library_id),
            )
        connection.execute(
            """update library.search_index_state set status = 'ready', done_albums = %s, total_albums = %s,
                 updated_at = now()
               where library_id = %s and builder_version = %s""",
            (done, done, library_id, BUILDER_VERSION),
        )
    finally:
        _PROGRESS.pop(database_url, None)
    _LOGGER.info("Search rows backfill completed", extra={"event": {
        "albums": done, "elapsed_ms": round((time.monotonic() - started) * 1000),
    }})


def _worker_connection(repository: Any) -> Any:
    """The pass's own connection: it keeps a session lock for a whole pass, which a pool lease must not. Opened
    here, in this module, so that the lock is provably never taken on a borrowed connection."""
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(
        repository._database_url, row_factory=dict_row, autocommit=True, **tcp_keepalives(repository._database_url),
    )


def _maintain(repository: Any) -> None:
    """Backfill when no ready rows of this version exist, then evaluate every marked album. On a connection of
    its own: it keeps a session lock for the whole pass, which a pool lease must not."""
    database_url = repository._database_url
    with _QUEUED_LOCK:
        _QUEUED.discard(database_url)  # a request arriving from now on queues another pass
    try:
        with _worker_connection(repository) as connection:
            library_id = _library_id(connection)
            if library_id is None or not bool(_value(connection.execute(
                "select pg_try_advisory_lock(%s, %s::integer) as locked", (_LOCK_NAMESPACE, library_id),
            ).fetchone(), "locked")):
                return
            try:
                if not _ready(connection, library_id):
                    _backfill(connection, library_id, database_url)
                while True:
                    marks = _marks(connection, library_id, BATCH)
                    if not marks or not _drain(connection, library_id, marks, try_lock=False):
                        break  # a mark a writer still holds stays for the next pass
            finally:
                connection.execute("select pg_advisory_unlock(%s, %s::integer)", (_LOCK_NAMESPACE, library_id))
    except Exception as error:
        if getattr(error, "sqlstate", None) == "42P01":
            _UNAVAILABLE_DATABASES.add(database_url)
            return
        _LOGGER.warning("The search rows pass failed; retrying in %d s.", RETRY_AFTER_FAILURE_SECONDS, exc_info=True)
        with _QUEUED_LOCK:
            _RETRY_NOT_BEFORE[database_url] = time.monotonic() + RETRY_AFTER_FAILURE_SECONDS


def queue_maintenance(repository: Any) -> None:
    """Backfill or evaluate marked albums in the background (start-up, saves, watcher passes, a search that
    found many marks)."""
    if not _available(repository) or repository._config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return
    with _QUEUED_LOCK:
        if repository._database_url in _QUEUED or time.monotonic() < _RETRY_NOT_BEFORE.get(repository._database_url, 0):
            return
        _QUEUED.add(repository._database_url)
    _EXECUTOR.submit(_maintain, repository)


def wait_for_background_work(timeout: float = 600) -> None:
    """Tests: wait until queued work has finished."""
    for _ in range(3):
        _EXECUTOR.submit(lambda: None).result(timeout=timeout)
