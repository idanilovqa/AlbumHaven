"""The background pass that decides album separation again for the albums 0464's triggers queued.

A scan, watcher pass or save that changes a track's album, title, disc, number or length, or a file's place or
presence, queues the album (library.album_separation_due); so do a MusicBrainz decision or Discogs lookup of the
family, and a rating or artist identity of a family that has parts. A Full Rescan that changes nothing queues
nothing; a first build queues every album once; startup, a library-wide marker and a journal replay never do.

The pass takes the queued albums by key, in batches. Saves wait for the publication locks, so a batch holds them only
while it writes albums whose decision changed, a few at a time. An album
whose songs lie in one folder, with no parts and no join to look after, cannot separate: a batch clears up to
``TAKE_ALBUMS`` of those by one keyed read, and decides the families of at most ``BATCH_ALBUMS`` others
(album_separation_postgres), publishes the albums whose parts changed, and clears the marks it read and those its own
moves made. The first changed albums raise the inventory revision in their transaction, so an open page shows them as
after a save; a longer pass raises it for the rest every ``ANNOUNCE_SECONDS`` and at its end (_OpenPages). Every
transaction marks an album by a row of its own (0945), so no writer waits for another, and a mark made meanwhile
stays for the next batch. A family MusicBrainz or Discogs is still working on is set waiting, which the pass does
not read: the end of a matching job of any album in the family, a change
of its artist's MusicBrainz match or an album's identity, a new decision, or a source switched off makes the
whole family due again (0464), by a mark that a batch in flight neither clears nor parks.
Between batches the pass steps aside for requests in flight, then rests as long as the batch worked.
"""
from __future__ import annotations

import functools
import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping
from threading import Lock, Thread
from typing import Any

from music_app.services.runtime_shutdown import create_daemon_executor

_LOGGER = logging.getLogger(__name__)

BATCH_ALBUMS = 100
# How many due albums a batch reads to clear those that cannot separate.
TAKE_ALBUMS = 500
# How many albums are written in one transaction under the publication locks: a save waits for no more than these.
LOCKED_ALBUMS = 10
# A batch's rest, as long as its work, ends here.
REST_MAX_SECONDS = 1.0
# An announcement makes every open page read its gallery again: a long pass makes one at most this often.
ANNOUNCE_SECONDS = 3.0
JOB_KIND = "album.separation_drain"
REASON = "album_separation_drain"
# On unless set to 0 (tests: a pass queued by one test's scan must not run inside another's measurement).
ENABLED_KEY = "ALBUM_HAVEN_ALBUM_SEPARATION_PASS_ENABLED"

_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-album-separation")
_STARTS: list[Thread] = []  # the starts still waiting for their time (under _QUEUED_LOCK)
_QUEUED_LOCK = Lock()
_QUEUED: set[str] = set()

# The due albums with every mark the batch sees, waiting ones included. `settled`: gone, or nothing the pass decides can
# change it: no part of a family, no stored parts, separation join or bonus-only join, and every file of its songs in one
# folder (as written: a folder spelled two ways is left to the decision). Its songs' tags are not read.
_TAKE_SQL = r"""
    with due as (
      select distinct queued.album_id from library.album_separation_due queued
      where queued.library_id = %(library_id)s and not queued.waiting
      order by queued.album_id limit %(limit)s
    ), marks as materialized (
      -- One row with every mark by album: a read of the queue for each album may read it whole each time.
      select jsonb_object_agg(held.album_id::text, held.marked_xids) as held
      from (select queued.album_id, jsonb_agg(queued.marked_xid::text) as marked_xids
            from library.album_separation_due queued
            where queued.library_id = %(library_id)s and queued.album_id = any(array(select album_id from due))
            group by queued.album_id) held
    )
    select due.album_id,
      (select marks.held from marks) -> due.album_id::text as marked_xids,
      (select count(distinct counted.album_id) from library.album_separation_due counted
       where counted.library_id = %(library_id)s and not counted.waiting) as remaining,
      case
        when albums.id is null then true
        when position('::part::' in albums.album_key) > 0 then false
        when exists (select 1 from library.album_separation_parts parts
                     where parts.library_id = %(library_id)s and parts.album_key = albums.album_key) then false
        when exists (select 1 from library.album_separation_joins joins
                     where joins.library_id = %(library_id)s and joins.album_key = albums.album_key) then false
        when exists (select 1 from library.album_bonus_joins joins
                     where joins.library_id = %(library_id)s and joins.bonus_album_key = albums.album_key) then false
        when exists (select 1 from library.album_bonus_joins joins
                     where joins.library_id = %(library_id)s and joins.main_album_key = albums.album_key) then false
        when exists (select 1 from library.local_albums sibling
                     where sibling.library_id = %(library_id)s
                       and split_part(sibling.album_key, '::part::', 1) = albums.album_key
                       and sibling.id <> albums.id) then false
        else (select min(held.folder collate "C") is not distinct from max(held.folder collate "C")
              from (select files.library_root_id::text || ' ' || regexp_replace(files.private_path, '[^\\/]*$', '') as folder
                    from library.local_tracks tracks
                    join library.local_track_files files on files.track_id = tracks.id
                    where tracks.album_id = albums.id and files.scan_cache_stale is false offset 0) held)
      end as settled
    from due
    left join lateral (select keyed.id, keyed.album_key from library.local_albums keyed
                       where keyed.id = due.album_id offset 0) albums on true
    order by due.album_id
"""
# The marks the batch read, and those this transaction's own moves made. A mark made since stays.
_CLEAR_SQL = """
    delete from library.album_separation_due due
    where due.library_id = %(library_id)s
      and ((due.album_id, due.marked_xid::text) in (
             select * from unnest(%(album_ids)s::bigint[], %(marked_xids)s::text[]))
           or due.marked_xid = pg_current_xact_id())
"""
# The same without the publication locks, for albums the batch leaves as they are. A mark another writer is deleting is
# skipped, not waited for: that writer holds the locks, and may next want a mark this statement holds.
_CLEAR_READ_SQL = """
    delete from library.album_separation_due due
    where due.ctid = any(array(
      select queued.ctid from library.album_separation_due queued
      where queued.library_id = %(library_id)s and queued.album_id = any(%(album_ids)s::bigint[])
        and (queued.album_id, queued.marked_xid::text) in (
          select * from unnest(%(album_ids)s::bigint[], %(marked_xids)s::text[]))
      for update skip locked))
"""
# A family still being matched: out of the pass's reads until its job ends or a decision changes.
_WAIT_SQL = """
    insert into library.album_separation_due (library_id, album_id, waiting)
    select %(library_id)s, waiting_id, true from unnest(%(waiting_ids)s::bigint[]) waiting_id
    on conflict (library_id, album_id, marked_xid) do update set waiting = true
"""
# The sources the pass waits for, kept per library: when one is switched off, every album waiting on it is
# due again, once.
_SOURCES_SQL = """
    with previous as (
      select sources from library.album_separation_sources where library_id = %(library_id)s for update
    ), stored as (
      insert into library.album_separation_sources (library_id, sources) values (%(library_id)s, %(sources)s)
      on conflict (library_id) do update set sources = excluded.sources, updated_at = now()
        where library.album_separation_sources.sources is distinct from excluded.sources
      returning 1
    )
    insert into library.album_separation_due (library_id, album_id)
    select distinct due.library_id, due.album_id from library.album_separation_due due
    where due.library_id = %(library_id)s and due.waiting
      and exists (select 1 from previous where not (previous.sources <@ %(sources)s::text[]))
    on conflict (library_id, album_id, marked_xid) do update set waiting = false
"""
_FAMILY_ALBUMS_SQL = """
    select id from library.local_albums
    where library_id = %(library_id)s and split_part(album_key, '::part::', 1) = any(%(base_keys)s::text[])
"""
_CHANGED_ALBUMS_SQL = """
    select id from library.local_albums where library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
"""


def albums_to_write(connection: Any, library_id: int, album_ids: list[int],
                    config: Mapping[str, object]) -> tuple[set[int], set[int]]:
    """Reads only: the due albums whose decision changes something stored, and those whose family is still being
    matched."""
    from music_app.services.album_bonus_join_apply import bonus_joins_to_write
    from music_app.services.album_separation_postgres import separations_to_write

    changing, waiting = separations_to_write(connection, library_id, album_ids, config)
    return changing | bonus_joins_to_write(connection, library_id, album_ids), waiting


class _OpenPages:
    """What one pass tells the open pages: the inventory revision, raised (its trigger notes the change, 0189) and
    announced as a gallery catch-up batch is: with `announce_in` inside the transaction (the worker's NOTIFY), else to
    this process's library once it is committed. Changes between two announcements are owed to the next one."""

    def __init__(self, config: Mapping[str, object], announce_in: Callable[[Any, int], None] | None = None) -> None:
        self._config, self._announce_in = config, announce_in
        self._owed: dict[str, None] = {}
        self._next_at = 0.0

    def due(self) -> bool:
        return time.monotonic() >= self._next_at

    def owe(self, album_keys: Iterable[str]) -> None:
        self._owed.update(dict.fromkeys(album_keys))

    def raise_revision(self, connection: Any) -> int:
        """In the caller's transaction, under the inventory lock; `told` follows its commit."""
        from music_app.services.scan_cache_persistence import _increment_inventory_mutation_revision_sql

        revision = int(connection.execute(
            _increment_inventory_mutation_revision_sql()).fetchone()["inventory_mutation_revision"])
        if self._announce_in is not None:
            self._announce_in(connection, revision)
        return revision

    def told(self, revision: int) -> None:
        from music_app.services.gallery_membership_catch_up import ANNOUNCE_CONFIG_KEY

        album_keys, self._owed = tuple(self._owed), {}
        self._next_at = time.monotonic() + ANNOUNCE_SECONDS
        announce = self._config.get(ANNOUNCE_CONFIG_KEY)
        if self._announce_in is None and callable(announce):
            announce(revision, album_keys)

    def settle(self, connection: Any, *, last: bool) -> None:
        """Between transactions: what is owed, once it is due or nothing more will follow."""
        from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

        if not self._owed or not (last or self.due()):
            return
        connection.execute(inventory_publication_advisory_lock_sql(caller="album_separation"))
        revision = self.raise_revision(connection)
        connection.commit()
        self.told(revision)


def drain_batch(connection: Any, config: Mapping[str, object], *, limit: int = BATCH_ALBUMS,
                refresh=None, publish=None, look=None, pages: _OpenPages | None = None) -> dict[str, int] | None:
    """One batch, committed here; its counts, or None when no album is due (or the library is not ready to publish,
    which leaves the rows for a later pass). Every save waits for the publication locks, so the batch is read, and
    the marks of the albums it leaves as they are cleared, without them. Only albums whose decision changes something
    are decided again under the locks, LOCKED_ALBUMS in a transaction. `pages` is the pass's own; a batch without one
    tells the open pages of all its changes."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.scoped_relation_projection import _CONTEXT, _first_row

    context = _first_row(connection.execute(_CONTEXT))
    if context is None:
        connection.rollback()
        return None
    library_id = int(context["library_id"])
    taken = connection.execute(_TAKE_SQL, {"library_id": library_id, "limit": max(TAKE_ALBUMS, int(limit))}).fetchall()
    if not taken:
        connection.rollback()
        return None
    remaining = int(taken[0]["remaining"])
    album_ids = [int(row["album_id"]) for row in taken if not row["settled"]][:int(limit)]
    decided = set(album_ids)
    marks = {int(row["album_id"]): row["marked_xids"] for row in taken
             if row["settled"] or int(row["album_id"]) in decided}
    changing, waiting = set(), set()
    if album_ids:
        changing, waiting = (look or albums_to_write)(connection, library_id, album_ids, config)
    left = sorted(set(marks) - changing)
    if left:
        connection.execute(_CLEAR_READ_SQL, {"library_id": library_id, **_read_marks(marks, left)})
    if waiting - changing:
        connection.execute(_WAIT_SQL, {"library_id": library_id, "waiting_ids": sorted(waiting - changing)})
    connection.commit()
    changed, held_ms, ordered = 0, 0.0, sorted(changing)
    batch_pages = pages or _OpenPages(config)
    try:
        for start in range(0, len(ordered), LOCKED_ALBUMS):
            step = _write_albums(connection, config, library_id, ordered[start:start + LOCKED_ALBUMS], marks,
                                 refresh=refresh, publish=publish, pages=batch_pages)
            changed, held_ms = changed + step[0], max(held_ms, step[1])
    except relations.RelationReconciliationRequired:
        connection.rollback()
        _LOGGER.info("Album separation waits for the relation index; the queued albums stay queued.")
        return None
    batch_pages.settle(connection, last=pages is None or remaining <= len(marks))
    _LOGGER.info("Album separation batch albums=%s decided=%s changed=%s waiting=%s locked=%s held_ms=%.0f",
                 len(marks), len(album_ids), changed, len(waiting), len(ordered), held_ms)
    return {"albums": len(marks), "changed": changed, "waiting": len(waiting),
            "remaining": max(remaining - len(marks), 0)}


def _read_marks(marks: Mapping[int, list], album_ids: list[int]) -> dict[str, list]:
    pairs = [(album_id, str(xid)) for album_id in album_ids for xid in marks[album_id]]
    return {"album_ids": [album_id for album_id, _xid in pairs], "marked_xids": [xid for _album_id, xid in pairs]}


def _write_albums(connection: Any, config: Mapping[str, object], library_id: int, album_ids: list[int],
                  marks: Mapping[int, list], *, refresh, publish, pages: _OpenPages) -> tuple[int, float]:
    """Decide the albums again under the publication locks, in one transaction committed here: another writer may have
    changed them since they were read. The number of changed albums, and the milliseconds the locks were held."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.album_bonus_join_apply import apply_bonus_joins
    from music_app.services.album_separation_postgres import refresh_album_separation_parts
    from music_app.services.scoped_relation_projection import (
        _CONTEXT, _first_row, publish_affected_relation_projection)

    connection.execute(relations.inventory_publication_advisory_lock_sql(caller="album_separation"))
    held_from = time.perf_counter()  # From the first of the two: a save asks for it first as well.
    connection.execute(relations.relation_projection_advisory_lock_sql())
    context = _first_row(connection.execute(_CONTEXT))
    if context is None or int(context["library_id"]) != library_id:
        connection.rollback()
        return 0, 0.0
    outcome: dict[str, object] = {}
    revision = None
    changed = (refresh or refresh_album_separation_parts)(connection, library_id, album_ids, config, outcome)
    changed = (*changed, *apply_bonus_joins(connection, library_id, album_ids))
    if changed:
        published = [int(row["id"]) for row in connection.execute(
            _CHANGED_ALBUMS_SQL, {"library_id": library_id, "album_keys": list(changed)}).fetchall()]
        (publish or publish_affected_relation_projection)(
            connection, album_ids=published, album_keys=list(changed), reason=REASON, config=config, context=context)
        if pages.due():  # After the gallery's own rows, as a catch-up batch takes them.
            revision = pages.raise_revision(connection)
    waiting_keys = sorted(key for key, reason in dict(outcome.get("held") or {}).items() if reason == "waiting")
    waiting_ids = sorted(set(album_ids) & {int(row["id"]) for row in connection.execute(
        _FAMILY_ALBUMS_SQL, {"library_id": library_id, "base_keys": waiting_keys}).fetchall()}) if waiting_keys else []
    connection.execute(_CLEAR_SQL, {"library_id": library_id, **_read_marks(marks, album_ids)})
    if waiting_ids:
        connection.execute(_WAIT_SQL, {"library_id": library_id, "waiting_ids": waiting_ids})
    connection.commit()
    held_ms = (time.perf_counter() - held_from) * 1000
    pages.owe(changed)
    if revision is not None:
        pages.told(revision)
    return len(changed), held_ms


# The albums this transaction's own writes queued, of whichever library it wrote: the writer decides them before
# it commits (album_separation_due_marked_xid_idx).
# More albums than this in one write (a first build, a whole-library change) are left to the background pass,
# which decides them in batches with visible progress.
OWN_MARKS_LIMIT = 1000
_CLEAR_OWN_SQL = """
    delete from library.album_separation_due
    where marked_xid = pg_current_xact_id() and library_id = %(library_id)s
"""


class _LeftForThePass(Exception):
    """More marks than OWN_MARKS_LIMIT: the savepoint puts back the ones the read took."""


# The albums this transaction queued and then deleted (album_separation_due has no foreign key: a statement's
# triggers queue an album that a later statement of the same write retires), with every mark they have: an earlier
# write's mark is a row of its own (0945). Lists, not joins: a join may loop over the queue for each mark.
_DROP_GONE_SQL = """
    with own as materialized (
      select array_agg(distinct marks.library_id) as library_ids, array_agg(marks.album_id) as album_ids
      from library.album_separation_due marks where marks.marked_xid = pg_current_xact_id()
    )
    delete from library.album_separation_due due
    where due.library_id = any(array(select unnest(own.library_ids) from own))
      and due.album_id = any(array(
        select unnest(own.album_ids) from own
        except
        select albums.id from library.local_albums albums
        where albums.id = any(array(select unnest(own.album_ids) from own))))
"""
# The waiting marks of albums a scan has removed since: no job's end wakes a family that is gone.
_DROP_GONE_WAITING_SQL = """
    delete from library.album_separation_due due
    where due.library_id = %(library_id)s and due.waiting
      and not exists (select 1 from library.local_albums albums where albums.id = due.album_id)
"""


def drop_marks_of_gone_albums(connection: Any) -> None:
    """A write that removes albums leaves nothing of them in the separation queue: one statement, by the queue's
    own-marks index and then by album. The caller holds the publication locks, as the pass does when it deletes
    another write's marks."""
    connection.execute(_DROP_GONE_SQL)


def decide_own_marks(connection: Any, config: Mapping[str, object] | None) -> tuple[str, ...]:
    """Decide, inside the caller's transaction, the albums its own writes queued, so the first state anyone
    reads is the decided one; returns the album keys whose rows changed. Their rows are cleared; a family still
    being matched is set waiting and left to the background pass, and so is a write that queued more than
    OWN_MARKS_LIMIT albums, and the albums of any library but the first. One indexed read, in a savepoint, finds
    the marks and reads their families (_own_families_sql)."""
    from music_app.services.album_bonus_join_apply import apply_bonus_joins
    from music_app.services.album_separation_postgres import matching_parameters, store_album_separation_parts

    def rows(sql: str, parameters: Mapping[str, object]) -> list[dict]:
        # By name, whatever row factory the caller's connection uses.
        cursor = connection.execute(sql, parameters)
        fetched = cursor.fetchall()
        return [dict(row) if isinstance(row, Mapping) else dict(zip(
            [column.name for column in cursor.description], row)) for row in fetched]

    outcome: dict[str, object] = {}
    try:
        # A savepoint: separation is derived work, and a failed read or decision never fails the write; its
        # albums stay queued for the background pass, as do more than OWN_MARKS_LIMIT.
        with connection.transaction():
            read = rows(_own_families_sql(), {"limit": OWN_MARKS_LIMIT + 1, **matching_parameters(config)})
            marks = int(read[0]["own_marks"] or 0) if read else 0
            if not marks:
                return ()
            if marks > OWN_MARKS_LIMIT:
                raise _LeftForThePass
            library_id = int(read[0]["own_library_id"])
            keys = store_album_separation_parts(
                connection, library_id, [row for row in read if row.get("album_key") is not None], outcome)
            if read[0].get("own_bonus_joins"):
                keys = (*keys, *apply_bonus_joins(connection, library_id, read[0]["own_ids"]))
            parameters = {"library_id": library_id, "waiting_ids": []}
            if keys:
                # The decision moved tracks, which queued their albums again: decided here, so cleared.
                connection.execute(_CLEAR_OWN_SQL, parameters)
            waiting_keys = sorted(key for key, reason in dict(outcome.get("held") or {}).items()
                                  if reason == "waiting")
            if waiting_keys:
                marked = {int(album_id) for album_id in read[0]["own_ids"]}
                parameters["waiting_ids"] = sorted(marked & {int(row["id"]) for row in rows(
                    _FAMILY_ALBUMS_SQL, {"library_id": library_id, "base_keys": waiting_keys})})
                connection.execute(_WAIT_SQL, parameters)
    except _LeftForThePass:
        return ()
    except Exception:
        _LOGGER.warning("Album separation is left to the background pass for this write's albums.", exc_info=True)
        return ()
    return tuple(sorted(set(keys)))


@functools.cache
def _own_families_sql() -> str:
    """separation_tracks_sql for the albums this transaction queued in its first library (at most
    OWN_MARKS_LIMIT + 1 marks taken off the queue), every row carrying the library, the number of marks and
    their albums. One row with no album when the marks name no album, and none of the families' rows past
    OWN_MARKS_LIMIT marks."""
    from music_app.services.album_separation_postgres import separation_tracks_sql

    families = separation_tracks_sql("(select own.ids from own where own.marks < %(limit)s)::bigint[]").replace(
        "%(library_id)s", "(select own.library_id from own)")
    return f"""
with taken as (
  -- This transaction's marks, taken by the read: a decision that moves no track leaves nothing to clear.
  -- By their row ids, found by one read: joined to itself, the queue was read whole for each mark when its statistics
  -- were older than its rows (1,000 marks read 501,501 rows).
  delete from library.album_separation_due due
  where due.marked_xid = pg_current_xact_id() and due.ctid = any(array(
    select queued.ctid from library.album_separation_due queued
    where queued.marked_xid = pg_current_xact_id() and not queued.waiting
      and queued.library_id = (select min(lowest.library_id) from library.album_separation_due lowest
                              where lowest.marked_xid = pg_current_xact_id() and not lowest.waiting)
    order by queued.album_id limit %(limit)s))
  returning due.library_id, due.album_id
), own as materialized (
  select min(taken.library_id) as library_id, count(*) as marks, array_agg(taken.album_id) as ids from taken
)
select own.library_id as own_library_id, own.marks as own_marks, own.ids as own_ids,
  -- Whether a bonus-only join names any of them (album_bonus_joins), so the write reads the records only then.
  exists (select 1 from library.local_albums albums
          join library.album_bonus_joins joins
            on joins.library_id = albums.library_id
           and joins.bonus_album_key = albums.album_key
          where albums.id = any(own.ids)
          union all
          select 1 from library.local_albums albums
          join library.album_bonus_joins joins
            on joins.library_id = albums.library_id
           and joins.main_album_key = albums.album_key
          where albums.id = any(own.ids)) as own_bonus_joins,
  families.*
from own left join ({families}) families on true
"""


def wake_for_switched_off_sources(connection: Any, config: Mapping[str, object]) -> None:
    """Record the sources the pass waits for; when one was switched off since, the albums waiting on it are
    due again. One keyed upsert, and the update only when a source went away. The waiting marks of albums that
    are gone are dropped. Committed on its own, before any batch, so no batch clears what it woke."""
    from music_app.services.album_separation_postgres import matching_parameters
    from music_app.services.scoped_relation_projection import _CONTEXT, _first_row

    context = _first_row(connection.execute(_CONTEXT))
    if context is None:
        connection.rollback()
        return
    matching = matching_parameters(config)
    sources = sorted(matching["waiting_job_kinds"]) + (["musicbrainz_answers"] if matching["musicbrainz_answers"] else [])
    connection.execute(_DROP_GONE_WAITING_SQL, {"library_id": int(context["library_id"])})
    connection.execute(_SOURCES_SQL, {"library_id": int(context["library_id"]), "sources": sources})
    connection.commit()


def drain(config: Mapping[str, object], *, connect=None, report: Callable[[dict[str, int]], None] = lambda _step: None,
          checkpoint: Callable[[], None] = lambda: None, limit: int = BATCH_ALBUMS,
          announce_in: Callable[[Any, int], None] | None = None) -> dict[str, int]:
    """Every due album, batch by batch on one connection, resting between batches; the totals."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.foreground_requests import step_aside

    connector = connect or relations._connect
    totals = {"albums": 0, "changed": 0, "batches": 0}
    with connector(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        wake_for_switched_off_sources(connection, config)
        pages = _OpenPages(config, announce_in)
        try:
            started = time.perf_counter()
            while (step := drain_batch(connection, config, limit=limit, pages=pages)) is not None:
                worked = time.perf_counter() - started
                totals["albums"] += step["albums"]
                totals["changed"] += step["changed"]
                totals["batches"] += 1
                report({**step, "done": totals["albums"]})
                checkpoint()
                step_aside()
                time.sleep(min(worked, REST_MAX_SECONDS))
                started = time.perf_counter()
        except BaseException:
            # A stopped or failed pass still tells of the albums it committed; its own error is the one raised.
            try:
                connection.rollback()
                pages.settle(connection, last=True)
            except Exception:
                _LOGGER.warning("Open pages were not told of the last albums the pass changed.", exc_info=True)
            raise
        pages.settle(connection, last=True)
    if totals["changed"]:
        # A part takes over its album's release: the Edits Queue compares it with that.
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.musicbrainz_corrections_postgres import request_correction_refresh

        request_correction_refresh(config)
        # A gallery scope that was behind when the pass published keeps the pass's albums journaled: the relation
        # drain brings them, as after a save.
        queue_journaled_relation_drain(config, connect=connect)
    return totals


def _enabled(config: Mapping[str, object]) -> bool:
    return str(config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1"))).strip().casefold() not in {"0", "false", "no"}


def queue_drain(config: Mapping[str, object]) -> None:
    """Queue the pass: one keyed job upsert in worker mode (a waiting job absorbs this request), else this
    process's single thread, once per database while one waits. Constant work."""
    from music_app.worker import enqueue, web_runs_background

    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    if not database_url or config.get("SHARED_LIBRARY_BROWSE_ONLY") or not _enabled(config):
        return
    if not web_runs_background(config):
        try:
            enqueue(config, JOB_KIND, dedupe_key="local")
        except Exception:
            _LOGGER.warning("The album separation pass could not be queued for the worker.", exc_info=True)
        return
    with _QUEUED_LOCK:
        if database_url in _QUEUED:
            return
        _QUEUED.add(database_url)
    _EXECUTOR.submit(_drain_in_process, dict(config), database_url)


def queue_drain_after_start(config: Mapping[str, object], *, after_seconds: float = 0) -> None:
    """The application's start: albums queued while it was down (a migration's marks, a stopped pass) are decided
    ``after_seconds`` from now and between requests, as the other warm-ups are. Left to the first save's request for
    the pass, the whole queue was first taken beside that save's own publications. Constant work here."""
    from music_app.worker import web_runs_background

    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    if not database_url or config.get("SHARED_LIBRARY_BROWSE_ONLY") or not _enabled(config):
        return
    if not web_runs_background(config):
        queue_drain(config)  # the worker's job: it paces itself
        return
    with _QUEUED_LOCK:
        if database_url in _QUEUED:
            return
        _QUEUED.add(database_url)  # a save's request meanwhile is taken by this pass
    # The wait is a thread of its own: the pass's single thread only ever runs passes, so neither another pass nor
    # the shutdown's wait for that thread stands behind a start that is still waiting.
    waiting = Thread(target=_drain_after_start, args=(dict(config), database_url, after_seconds), daemon=True,
                     name="albumhaven-album-separation-start")
    with _QUEUED_LOCK:
        _STARTS[:] = [*(start for start in _STARTS if start.is_alive()), waiting]
    waiting.start()


def _drain_after_start(config: dict[str, object], database_url: str, after_seconds: float) -> None:
    from music_app.services import foreground_requests

    if after_seconds:
        time.sleep(after_seconds)
    foreground_requests.wait_between_requests()
    try:
        _EXECUTOR.submit(_drain_in_process, config, database_url)
    except RuntimeError:  # the application shut down meanwhile: the albums stay queued for the next start
        with _QUEUED_LOCK:
            _QUEUED.discard(database_url)


def _drain_in_process(config: dict[str, object], database_url: str) -> None:
    with _QUEUED_LOCK:
        _QUEUED.discard(database_url)  # from now on a request queues another pass for albums queued meanwhile
    try:
        drain(config)
    except Exception:
        _LOGGER.warning("The album separation pass failed; the next publication queues it again.", exc_info=True)


def run_drain_job(context: Any) -> None:
    """The worker's pass (worker mode), its progress on the job row; web hears of each transaction's albums."""
    from music_app.services.gallery_membership_catch_up import INVENTORY_REVISION_ANNOUNCEMENT
    from music_app.worker import announce_to_web

    drain(context.config, checkpoint=context.checkpoint,
          announce_in=lambda connection, revision: announce_to_web(
              connection, INVENTORY_REVISION_ANNOUNCEMENT, revision=revision),
          report=lambda step: context.progress(albums_done=step["done"], albums_total=step["done"] + step["remaining"]))


def wait_for_background_work(timeout: float = 600) -> None:
    """Tests: wait until a queued in-process pass has finished, a start's waiting one included."""
    with _QUEUED_LOCK:
        starts = list(_STARTS)
    for start in starts:
        start.join(timeout)
    _EXECUTOR.submit(lambda: None).result(timeout=timeout)
