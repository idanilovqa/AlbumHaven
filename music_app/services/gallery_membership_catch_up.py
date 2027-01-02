"""Gallery membership headers behind the current generation catch up by key (owner, 2026-12-04: "I want the
gallery to be updated on the fly on UI, even with restore case"). Migration 0344.

Every relation publication logs the albums it patched into membership at the gallery generation it published
(``log_published_albums``). A header behind that generation (a startup preparation that published from a
snapshot older than a scan, an interrupted startup, a restored database) then catches up:

* by key, when the log covers its gap: the albums logged above its generation are patched into it, as any save
  patches its albums (``catch_up_lagging_headers``), inside the drain that found it;
* otherwise by the one-time background catch-up: every album of the library in key order, a bounded batch per
  transaction on a connection of its own, each batch published as it commits so the open gallery refreshes to
  it, with progress on the status's relations step and a cursor row that resumes it after an interruption.

Neither loads the whole relation alias map nor snapshots a whole gallery scope (BI-18).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
import logging
import os
from threading import Lock
import time
from typing import Any

from music_app.services.album_top_updates import NOTE_CHANGED_ALBUMS_CTE

_LOGGER = logging.getLogger(__name__)

CATCH_UP_BATCH_ALBUMS = 250
# Test-only pacing (docs/local-functional-e2e.md), so an end-to-end case can watch the progress: read once when a
# catch-up starts, from the environment only, and clamped. Unset, a catch-up runs at the production defaults.
PACING_BATCH_ALBUMS_ENV = "ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_ALBUMS"
PACING_PAUSE_MS_ENV = "ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_PAUSE_MS"
# The live library's announcement of a committed batch: (inventory revision, the batch's album keys).
ANNOUNCE_CONFIG_KEY = "_GALLERY_CATCH_UP_ANNOUNCE"

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="albumhaven-gallery-catch-up")
_LOCK = Lock()
_RUNNING: set[str] = set()
_FUTURES: set[Future] = set()
_PROGRESS: dict[str, tuple[int, int]] = {}
_PACING_LOGGED = False
# /status schedules at most one coverage check per database every this many seconds, whatever the polling tabs.
STATUS_CHECK_INTERVAL_SECONDS = 10.0
_LAST_STATUS_CHECK: dict[str, float] = {}


def _value(row: object, key: str) -> object:
    return row.get(key) if isinstance(row, Mapping) else None


def _first(cursor: Any) -> Mapping[str, object] | None:
    if callable(getattr(cursor, "fetchone", None)):
        return cursor.fetchone()
    rows = list(cursor.fetchall())
    return rows[0] if rows else None


def _covered_from(connection: Any, library_id: int, generation: int) -> int:
    """The generation above which the log holds every published change; a library first seen now starts here."""
    connection.execute(
        """insert into library.gallery_membership_change_log_state (library_id, covered_from_generation)
           values (%s, %s) on conflict (library_id) do nothing""",
        (library_id, generation),
    )
    return int(_value(_first(connection.execute(
        "select covered_from_generation from library.gallery_membership_change_log_state where library_id = %s",
        (library_id,),
    )), "covered_from_generation") or 0)


def close_coverage_for_an_unlogged_publication(connection: Any) -> None:
    """In the caller's transaction, after its inventory writes: a whole snapshot save (a full scan's publication)
    moves the gallery generation without journaling its albums, so the log holds none of its changes. Coverage
    moves up to that generation; a header behind it then goes to the background catch-up instead of patching
    from a log that misses the save's albums. One keyed statement."""
    connection.execute("""
        insert into library.gallery_membership_change_log_state (library_id, covered_from_generation)
        select state.library_id, state.generation
        from app.bootstrap_owners owner
        join library.libraries library on library.owner_account_id = owner.account_id
          and library.name = 'Local Library' and library.library_kind = 'local'
        join library.gallery_projection_state state on state.library_id = library.id
        where owner.owner_key = 'local-bootstrap-owner'
        on conflict (library_id) do update set covered_from_generation = greatest(
          library.gallery_membership_change_log_state.covered_from_generation, excluded.covered_from_generation)
    """)


# The change log's write as data-modifying CTEs (``change_log_params`` names their parameters), so a publication
# carries it in the statement that patches its headers and pays no round trip of its own (the root-change
# contract's 125 statements). One row per album id, and the keys that have none (a removed album's) under album
# id 0; nothing at or below the oldest header, which is never replayed; the log pruned to the oldest header; a
# library first seen here starts its coverage at the publication's generation, which then follows the oldest
# header up. The headers are read as the statement starts, before its own patch moves them. The Album Tops that
# follow the library are told of the same albums.
CHANGE_LOG_CTES = NOTE_CHANGED_ALBUMS_CTE + """,
    change_log_oldest as (
      select min(source_generation) as generation
      from library.gallery_membership_headers
      where library_id = %(change_log_library_id)s and builder_version = %(change_log_builder_version)s),
    change_log_by_id as (
      select albums.id as album_id, array_agg(distinct key order by key) as album_keys
      from unnest(%(change_log_keys)s::text[]) key
      -- By the unique album key: a join read every album of the library once the keys were many.
      cross join lateral (
        select id from library.local_albums
        where library_id = %(change_log_library_id)s and album_key = key limit 1) albums
      group by albums.id),
    change_log_rows as (
      select id as album_id,
        coalesce((select album_keys from change_log_by_id where change_log_by_id.album_id = id), '{}') as album_keys
      from unnest(%(change_log_ids)s::bigint[]) id
      union all
      select 0, coalesce(array_agg(key order by key), '{}') from unnest(%(change_log_keys)s::text[]) key
      where not exists (select 1 from change_log_by_id where key = any(change_log_by_id.album_keys))),
    change_log_logged as (
      insert into library.gallery_membership_change_log (library_id, generation, album_id, album_keys)
      select %(change_log_library_id)s, %(change_log_generation)s, album_id, album_keys from change_log_rows
      where (album_id <> 0 or cardinality(album_keys) > 0)
        and %(change_log_generation)s > coalesce((select generation from change_log_oldest), -1)
      on conflict (library_id, generation, album_id) do update
        -- array_agg over no keys is null: an album id logged twice in one generation without keys stays '{}'.
        set album_keys = coalesce((select array_agg(distinct key order by key)
                          from unnest(library.gallery_membership_change_log.album_keys || excluded.album_keys) key),
                          '{}')
      returning 1),
    change_log_pruned as (
      delete from library.gallery_membership_change_log
      where library_id = %(change_log_library_id)s and generation <= (select generation from change_log_oldest)
      returning 1),
    change_log_coverage as (
      insert into library.gallery_membership_change_log_state (library_id, covered_from_generation)
      values (%(change_log_library_id)s,
              greatest(%(change_log_generation)s,
                       coalesce((select generation from change_log_oldest), %(change_log_generation)s)))
      on conflict (library_id) do update set covered_from_generation = greatest(
        library.gallery_membership_change_log_state.covered_from_generation,
        coalesce((select generation from change_log_oldest),
                 library.gallery_membership_change_log_state.covered_from_generation))
      returning 1)
"""


def change_log_params(
    library_id: int, generation: int, album_ids: Iterable[int], album_keys: Iterable[str],
) -> dict[str, object]:
    from music_app.services.gallery_projection_postgres import BUILDER_VERSION

    return {
        "change_log_builder_version": BUILDER_VERSION,
        "change_log_library_id": library_id,
        "change_log_generation": generation,
        "change_log_ids": sorted({int(value) for value in album_ids} - {0}),
        "change_log_keys": sorted({str(value) for value in album_keys if str(value)}),
    }


def log_published_albums(
    connection: Any, library_id: int, generation: int,
    album_ids: Iterable[int], album_keys: Iterable[str],
) -> None:
    """Log the albums a relation publication patched into membership at ``generation`` (``CHANGE_LOG_CTES``), in
    one statement of its own: only for a publication whose headers were not patched in a statement to carry it."""
    connection.execute(f"with {CHANGE_LOG_CTES} select 1",
                       change_log_params(library_id, generation, album_ids, album_keys))


def catch_up_lagging_headers(connection: Any, config: Mapping[str, object], *,
                             read_current_keys: bool = False) -> dict[str, object]:
    """In the caller's transaction: patch each header behind the current generation with the albums logged above
    its own generation. Headers whose gap the log does not cover are handed to the background catch-up, which
    the caller starts after its commit (``start_queued_catch_up``). Returns the scope keys of each kind; a refused
    one is as it was. ``read_current_keys``, for a try after a refused one: beside the keys the log names, the key each
    logged album has now, which the save that got in between may have changed."""
    from music_app.services import gallery_projection_postgres as gallery

    if not gallery._membership_installed(connection):
        return {"caught_up": [], "queued": [], "refused": []}
    context = gallery.gallery_projection_context(connection)
    if not context:
        return {"caught_up": [], "queued": [], "refused": []}
    library_id, generation = int(context["library_id"]), int(context["generation"])
    headers = [
        header for header in gallery._membership_headers(connection, {**context, "builder_version": gallery.BUILDER_VERSION})
        if int(header["source_generation"]) < generation
    ]
    if not headers:
        return {"caught_up": [], "queued": [], "refused": []}
    covered_from = _covered_from(connection, library_id, generation)
    covered = [header for header in headers if int(header["source_generation"]) >= covered_from]
    uncovered = [header for header in headers if int(header["source_generation"]) < covered_from]
    refused: list[str] = []
    if covered:
        oldest = min(int(header["source_generation"]) for header in covered)
        keys = """log.album_keys || array(
            select albums.album_key from library.local_albums albums where albums.id = log.album_id
          ) as album_keys""" if read_current_keys else "log.album_keys"
        logged = connection.execute(
            f"""select log.album_id, {keys} from library.gallery_membership_change_log log
               where log.library_id = %s and log.generation > %s""",
            (library_id, oldest),
        ).fetchall()
        album_ids = sorted({int(row["album_id"]) for row in logged} - {0})
        album_keys = sorted({str(key) for row in logged for key in row["album_keys"] or ()})
        publish_all = gallery._header_membership_publisher(connection, config, context, album_keys, album_ids, {})
        refused = publish_all([(header, int(header["source_generation"])) for header in covered],
                              refuse_other_keys=True)
    if uncovered:
        _queue_catch_up(connection, library_id, [str(header["scope_key"]) for header in uncovered])
    return {
        "caught_up": [str(header["scope_key"]) for header in covered if header["scope_key"] not in refused],
        "queued": [str(header["scope_key"]) for header in uncovered],
        "refused": refused,
    }


def _queue_catch_up(connection: Any, library_id: int, scope_keys: list[str]) -> None:
    """Record (or widen) the background catch-up's cursor: a resumed catch-up keeps its place."""
    connection.execute(
        """insert into library.gallery_membership_catch_up (library_id, scope_keys)
           values (%(library_id)s, %(scope_keys)s)
           on conflict (library_id) do update set
             scope_keys = (select array_agg(distinct key order by key)
                           from unnest(library.gallery_membership_catch_up.scope_keys || excluded.scope_keys) key),
             updated_at = now()""",
        {"library_id": library_id, "scope_keys": sorted(set(scope_keys))},
    )


def start_queued_catch_up(config: Mapping[str, object], connect: Callable[[], Any]) -> bool:
    """Start the background catch-up when a cursor row waits for it and none runs; whether it started. In worker
    mode it is queued as a job (one keyed upsert; a waiting one absorbs this request) for the worker's
    projections lane (`run_catch_up_job`)."""
    from music_app.worker import enqueue, web_runs_background

    if not web_runs_background(config):
        enqueue(config, CATCH_UP_JOB_KIND, dedupe_key="local")
        return True
    identity = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    with _LOCK:
        if identity in _RUNNING:
            return False
        _RUNNING.add(identity)
    try:
        future = _EXECUTOR.submit(_run, dict(config), connect, identity)
        with _LOCK:
            _FUTURES.add(future)
        future.add_done_callback(lambda done: _discard_future(done))
    except BaseException:
        with _LOCK:
            _RUNNING.discard(identity)
        raise
    return True


def _discard_future(future: Future) -> None:
    with _LOCK:
        _FUTURES.discard(future)


def wait_for_background_work(timeout: float = 600) -> None:
    """Tests and shutdown: wait for the catch-ups this process started."""
    with _LOCK:
        pending = set(_FUTURES)
    wait(pending, timeout=timeout)


_COVERAGE_SQL = """
    with scope as (
      select libraries.id as library_id
      from app.bootstrap_owners owners
      join library.libraries libraries on libraries.owner_account_id = owners.account_id
       and libraries.name = 'Local Library' and libraries.library_kind = 'local'
      where owners.owner_key = 'local-bootstrap-owner' limit 1)
    select scope.library_id, coalesce(array_agg(headers.scope_key) filter (
             -- A library whose log was never started covers nothing below the current generation. While a save's
             -- replay is still open, that is the generation before the first journaled album: the replay brings
             -- the scopes from there to the current one.
             where headers.source_generation < coalesce(state.covered_from_generation, least(projection.generation,
               (select min(open_replay.first_gallery_generation) from library.local_relation_dirty_albums open_replay
                where open_replay.library_id = scope.library_id)))),
             '{}') as uncovered,
           exists (select 1 from library.gallery_membership_catch_up waiting
                   where waiting.library_id = scope.library_id) as waiting
    from scope
    join library.gallery_projection_state projection on projection.library_id = scope.library_id
    left join library.gallery_membership_change_log_state state on state.library_id = scope.library_id
    -- Only the current builder's headers: an older builder's header is never served and never patched (the
    -- catch-up patches the current builder's), so counting it restarted a whole-library catch-up on every poll,
    -- each batch moving the inventory revision (Sandbox1, 12-08: four revisions a second, every page reloading).
    left join library.gallery_membership_headers headers on headers.library_id = scope.library_id
     and headers.builder_version = %(builder_version)s
    group by scope.library_id, state.covered_from_generation, projection.generation
"""


def schedule_status_check(
    config: Mapping[str, object], connect: Callable[[], Any], *, library_state: Mapping[str, object],
) -> bool:
    """From /status (owner, 12-04: the gallery updates on the fly even after a live restore): at most once every
    STATUS_CHECK_INTERVAL_SECONDS per database, schedule the coverage check; never awaited, no database work on the
    request. Whether it scheduled one.

    Only once start-up preparation has finished with servable relations: until then the headers are its own (it
    republishes any behind the current generation and resumes a waiting catch-up itself), so the poll never starts
    a whole-library catch-up next to its rebuild (FTC-GALLERY-STARTUP-005Q: a stale projection's start-up)."""
    identity = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    if not identity or config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return False
    if not (library_state.get("startup_warmup_complete") and library_state.get("relation_projection_ready")):
        return False
    now = time.monotonic()
    with _LOCK:
        if now - _LAST_STATUS_CHECK.get(identity, float("-inf")) < STATUS_CHECK_INTERVAL_SECONDS:
            return False
        _LAST_STATUS_CHECK[identity] = now
    _EXECUTOR.submit(check_coverage, dict(config), connect)
    return True


def check_coverage(config: Mapping[str, object], connect: Callable[[], Any]) -> bool:
    """One single-row read: whether a header is older than the change log covers. Then (only then) the catch-up's
    cursor is recorded and the catch-up started; idempotent while a cursor exists. Whether it started one."""
    try:
        with connect() as connection:
            from music_app.services.gallery_projection_postgres import BUILDER_VERSION

            row = _first(connection.execute(_COVERAGE_SQL, {"builder_version": BUILDER_VERSION}))
            uncovered = list((row or {}).get("uncovered") or [])
            if not uncovered and not (row or {}).get("waiting"):
                return False
            if uncovered:
                _queue_catch_up(connection, int(row["library_id"]), uncovered)
            connection.commit()
        # Once per started catch-up: a catch-up that keeps restarting shows in the log (Sandbox1, 12-08, was silent).
        _LOGGER.info("Gallery catch-up queued by the coverage check: %s scopes behind the change log.", len(uncovered))
    except Exception:
        _LOGGER.warning("The gallery coverage check failed; the next status poll retries.", exc_info=True)
        return False
    return start_queued_catch_up(config, connect)


def progress(config: Mapping[str, object]) -> tuple[int, int] | None:
    """For /status: (albums done, albums to do) while the catch-up runs in this process."""
    with _LOCK:
        return _PROGRESS.get(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))


_NEXT_KEYS_SQL = """
    select key from (
      select album_key as key from library.local_albums
      where library_id = %(library_id)s and album_key > %(after)s
      union
      select album_key from library.gallery_membership_entries
      where library_id = %(library_id)s and scope_key = any(%(scope_keys)s) and album_key > %(after)s
    ) keys
    order by key collate "C"
    limit %(limit)s
"""


def _clamped_int(name: str, low: int, high: int) -> int | None:
    value = str(os.environ.get(name) or "").strip()
    if not value:
        return None
    try:
        return max(low, min(high, int(value)))
    except ValueError:
        return None


def pacing() -> tuple[int, float]:
    """(albums per batch, seconds between batches): production defaults unless the test-only variables set them."""
    global _PACING_LOGGED
    batch = _clamped_int(PACING_BATCH_ALBUMS_ENV, 1, CATCH_UP_BATCH_ALBUMS)
    pause_ms = _clamped_int(PACING_PAUSE_MS_ENV, 0, 2000)
    if (batch is not None or pause_ms is not None) and not _PACING_LOGGED:
        _PACING_LOGGED = True
        _LOGGER.warning("Gallery catch-up test pacing in effect: %s albums per batch, %s ms between batches.",
                        batch or CATCH_UP_BATCH_ALBUMS, pause_ms or 0)
    return batch or CATCH_UP_BATCH_ALBUMS, (pause_ms or 0) / 1000


def _run(config: dict[str, object], connect: Callable[[], Any], identity: str) -> None:
    batch_albums, pause_seconds = pacing()
    try:
        while run_catch_up_batch(config, connect, batch_albums=batch_albums):
            if pause_seconds:
                time.sleep(pause_seconds)
    except Exception:
        _LOGGER.warning("Gallery catch-up stopped; its cursor resumes it on the next drain or start-up.", exc_info=True)
    finally:
        with _LOCK:
            _RUNNING.discard(identity)
            _PROGRESS.pop(identity, None)


CATCH_UP_JOB_KIND = "gallery.membership_catch_up"
INVENTORY_REVISION_ANNOUNCEMENT = "inventory_revision"


def run_catch_up_job(context) -> None:
    """The worker's catch-up (worker mode): the same batches from the same cursor row, so a stopped or failed job
    resumes where it was. Each batch announces its revision to web in its own transaction (`announce_to_web`), so
    the open gallery refreshes to it as it does in process; progress goes to the job row for /status."""
    from contextlib import nullcontext

    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, announce_to_web

    identity = str(context.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    batch_albums, pause_seconds = pacing()

    def announce(connection: Any, revision: int) -> None:
        announce_to_web(connection, INVENTORY_REVISION_ANNOUNCEMENT, revision=revision)

    # One connection for the whole job; each batch commits (or rolls back) its own transaction on it.
    with leased_connection(identity, workload=DATABASE_WORKLOAD) as held:
        _run_job_batches(context, lambda: nullcontext(held), identity, batch_albums, pause_seconds, announce)


def _run_job_batches(context, connect, identity: str, batch_albums: int, pause_seconds: float, announce) -> None:
    try:
        while run_catch_up_batch(context.config, connect, batch_albums=batch_albums, announce_in=announce):
            done, total = progress(context.config) or (0, 0)
            context.progress(albums_done=done, albums_total=total)
            context.checkpoint()
            if pause_seconds and context.wait(pause_seconds):
                context.checkpoint()
    finally:
        with _LOCK:
            _PROGRESS.pop(identity, None)


def apply_inventory_revision_announcement(library_state: dict[str, object], config: dict[str, object]):
    """Web's handler for a worker batch's announcement: the live library takes its revision, as in process."""
    from music_app.services.state import announce_gallery_catch_up_batch

    announce = announce_gallery_catch_up_batch(library_state, config)
    return lambda message: announce(int(message.get("revision") or 0), ())


def run_catch_up_batch(
    config: Mapping[str, object], connect: Callable[[], Any], *, batch_albums: int | None = None,
    announce_in: Callable[[Any, int], None] | None = None,
) -> bool:
    """One bounded batch in its own transaction on its own connection; whether more remain. With `announce_in`,
    the batch is announced inside its transaction (the worker's NOTIFY) instead of to this process's library."""
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
    from music_app.services.scan_cache_persistence import _increment_inventory_mutation_revision_sql

    identity = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    with connect() as connection:
        # The inventory lock first, as every inventory writer takes it. The batch locks the gallery state row
        # (patch_gallery_membership) and then moves the inventory revision; a save holding this lock has moved the
        # revision when its album write invalidates the gallery. Without it the two deadlocked (PR Gates, a6a06f016).
        connection.execute(inventory_publication_advisory_lock_sql(caller="gallery_catch_up"))
        context = gallery.gallery_projection_context(connection)
        if not context:
            return False
        library_id = int(context["library_id"])
        cursor = _first(connection.execute(
            """select scope_keys, after_album_key, albums_done, albums_total
               from library.gallery_membership_catch_up where library_id = %s for update skip locked""",
            (library_id,),
        ))
        if cursor is None:
            connection.commit()
            return False
        scope_keys = list(cursor["scope_keys"] or [])
        total = int(cursor["albums_total"] or 0)
        if not total:
            total = int(_value(_first(connection.execute(
                f"select count(*) as albums from ({_NEXT_KEYS_SQL.replace('limit %(limit)s', '')}) every_key",
                {"library_id": library_id, "after": "", "scope_keys": scope_keys},
            )), "albums") or 0)
        keys = [str(row["key"]) for row in connection.execute(_NEXT_KEYS_SQL, {
            "library_id": library_id, "after": str(cursor["after_album_key"] or ""), "scope_keys": scope_keys,
            "limit": batch_albums or CATCH_UP_BATCH_ALBUMS,
        }).fetchall()]
        if not keys:
            connection.execute("delete from library.gallery_membership_catch_up where library_id = %s", (library_id,))
            connection.commit()
            return False
        album_ids = [int(row["id"]) for row in connection.execute(
            "select id from library.local_albums where library_id = %s and album_key = any(%s::text[])",
            (library_id, keys),
        ).fetchall()]
        headers = [
            header for header in gallery._membership_headers(connection, {**context, "builder_version": gallery.BUILDER_VERSION})
            if header["scope_key"] in scope_keys
        ]
        publish_all = gallery._header_membership_publisher(connection, config, context, keys, album_ids, {})
        refused = publish_all([(header, int(header["source_generation"])) for header in headers])
        if refused:
            # The library changed under this batch: retry it from the same cursor in a fresh transaction.
            connection.rollback()
            return True
        done = int(cursor["albums_done"] or 0) + len(keys)
        connection.execute(
            """update library.gallery_membership_catch_up
               set after_album_key = %s, albums_done = %s, albums_total = %s, updated_at = now()
               where library_id = %s""",
            (keys[-1], done, max(total, done), library_id),
        )
        revision = int(_value(_first(connection.execute(_increment_inventory_mutation_revision_sql())),
                              "inventory_mutation_revision") or 0)
        if announce_in is not None:
            announce_in(connection, revision)
        connection.commit()
    with _LOCK:
        _PROGRESS[identity] = (done, max(total, done))
    announce = config.get(ANNOUNCE_CONFIG_KEY)
    if announce_in is None and callable(announce):
        announce(revision, tuple(keys))
    return True
