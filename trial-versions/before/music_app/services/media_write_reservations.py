"""Media-write reservations in Postgres (design 2026-12-08, step 3; migration 0359).

An Edit Tags save, a Cover Look Up preparation and a watcher reconcile reserve the albums and files they write
before writing them. The reservation lives in Postgres, so it holds across processes:

* ``library.media_write_reservations`` is the FIFO queue. A reservation is granted once no earlier live
  reservation shares one of its keys, so overlapping writes keep their submission order and a disjoint write
  never waits behind a queue of overlapping ones (GIN on the keys).
* A granted reservation holds a session advisory lock per key, taken in sorted key order (no deadlock), on a
  ``session_connection`` lease whose connection is never reused (BI-15). No transaction stays open while the
  media is written. Release closes that connection: its locks end with it, and its row is dead from then on
  (pruned by a later reservation).
* Locks stay bounded: a reservation of more than ``LOCKED_KEYS_MAX`` keys (a whole-root watcher catch-up reserves
  every file of the root; sandbox1 ran out of lock-table memory at ~163k files on 2026-12-10) takes no per-key
  locks. The queue excludes it from overlapping writes; what the locks did for it, catching a save whose grant
  raced its own, it does by settling before it writes: it waits out every grant statement that began before it
  was granted (they carry ``GRANT_STATEMENT_MARK``), then every overlapping granted save and every earlier
  overlapping large reservation. Granted saves never wait on it and a large one waits only on earlier ones, so
  the waits stay acyclic. A waiter is granted only while no earlier live reservation and no granted one shares
  a key, checked again in its grant statement.

An uncontended reservation is one statement: it adds each file's stored identity key (``file:<volume>:<object>``,
read through the path-key index, so two indexed paths of one file serialize), queues the reservation, finds no
earlier live overlap, grants it and takes its locks. A contended one waits on one session lease, holding no lock: it
renews its claim with one short statement per poll, woken early by a release in this process, and takes its
grant on that lease, then its locks once on a fresh session lease.

At the write itself (design section 4) the writer compares the identity of the file it opened with the stored
one. On a mismatch it re-reads that one file: when it is still the same track it writes; otherwise it stops with
a readable error and never writes the edit onto another track.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any, NamedTuple

from music_app.services.edit_tag_timings import file_write_step, persistence_stage
from music_app.services.file_lock_keys import local_path_key
from music_app.services.library_watch_suppression import suppress_library_watch_events
from music_app.services.postgres_connections import session_connection
from music_app.services.storage_devices import file_identity

FileIdentity = tuple[int, int]


class StoredFile(NamedTuple):
    """A reserved file's stored identity and the other indexed paths of that file (aliases recorded before the
    scan prevented them; design 2026-12-08, section 6)."""

    identity: FileIdentity
    aliases: tuple[str, ...] = ()

# A waiting reservation's claim lasts this long without renewal; a waiter renews it at every poll.
CLAIM_SECONDS = 30
POLL_SECONDS_MIN = 0.02
POLL_SECONDS_MAX = 0.25
PRUNE_LIMIT = 100
# The most per-key advisory locks one reservation holds; a larger one holds none and settles instead.
LOCKED_KEYS_MAX = 1024
# Leads every statement that may grant a reservation, so a large reservation can wait out those in flight.
GRANT_STATEMENT_MARK = "/* media-write-grant */"
# Who asks. The word follows the mark in the statement's text, so a slow one in the server's log names its caller; one
# that gives no name is logged as "unnamed", never as another.
CALLERS = ("unnamed", "tag_edit", "watcher", "duplicate_removal")

REPLACED_ERROR = "This file was replaced on disk; reopen Edit Tags to see its current tags."
GONE_ERROR = "This file is no longer on disk; reopen Edit Tags to see the album as it is now."

# A row is live while its holder's backend is (pid and start, so a reused pid does not count) or, waiting,
# while its claim is unexpired.
_LIVE = """
    case when {row}.holder_pid is null then {row}.expires_at > now()
    else exists (
      select 1 from pg_stat_activity activity
      where activity.pid = {row}.holder_pid and activity.backend_start = {row}.holder_started_at
    ) end
"""

# Sorted, so two holders never wait on each other's keys in opposite orders. The lock function is named only
# where a session lease runs the statement (BI-15): these templates cannot take a lock on any other connection.
_LOCKS = """
    (select count(__SESSION_LOCK__(hashtextextended(lock_key, 0)))
     from (select unnest({keys}) as lock_key order by 1) as ordered)
"""


def _locks_if_bounded(keys: str) -> str:
    return f"case when cardinality({keys}) <= {LOCKED_KEYS_MAX} then {_LOCKS.format(keys=keys)} end"


def _grant_statement_mark(caller: str, keys: list[str]) -> str:
    """The mark, first and unchanged (`_SETTLE_SQL` finds grants by it), then fixed words only: the caller and
    whether it asked for more keys than one reservation locks. Asked: the file identity keys the statement adds
    are not counted."""
    if caller not in CALLERS:
        raise ValueError("Unknown caller of a media-write reservation.")
    size = "up to" if len(keys) <= LOCKED_KEYS_MAX else "over"
    return f"{GRANT_STATEMENT_MARK} /* {caller}, {size} {LOCKED_KEYS_MAX} keys asked */"


def _blocks(other: str, mine: str) -> str:
    """`other` keeps `mine` from its grant: a live reservation sharing a key, earlier or already granted."""
    return f"""
      {other}.ticket <> {mine}.ticket and {other}.resource_keys && {mine}.resource_keys
      and ({other}.ticket < {mine}.ticket or {other}.holder_pid is not null)
      and ({_LIVE.format(row=other)})
    """


_ENQUEUE_SQL = f"""{GRANT_STATEMENT_MARK}
    with requested as (
      select distinct key from unnest(%(keys)s::text[]) as key
    ),
    identified as (
      select requested.key as path_key, files.file_volume_id, files.file_object_id
      from requested
      join lateral (
        select files.file_volume_id, files.file_object_id
        from library.local_track_files files
        where library.local_path_key(files.private_path) = substr(requested.key, 6)
          and files.file_object_id is not null
        order by files.scan_cache_stale, files.id
        limit 1
      ) files on true
      where requested.key like 'path:%%'
    ),
    aliases as (
      select identified.path_key, array_agg(others.private_path order by others.private_path) as paths
      from identified
      join library.local_track_files others
        on others.file_volume_id = identified.file_volume_id and others.file_object_id = identified.file_object_id
       and library.local_path_key(others.private_path) <> substr(identified.path_key, 6)
      group by identified.path_key
    ),
    reservation as (
      select array_agg(key order by key) as keys
      from (
        select key from requested
        union
        select 'file:' || file_volume_id || ':' || file_object_id from identified
      ) as all_keys
    ),
    pruned as (
      delete from library.media_write_reservations
      where ticket in (
        select candidate.ticket from library.media_write_reservations candidate
        where not ({_LIVE.format(row="candidate")})
        order by candidate.ticket
        limit {PRUNE_LIMIT}
      )
    ),
    -- Materialized: inlined, Postgres ran this check once per use of its answer below (three times), each a GIN
    -- search over every key of a whole-root reservation (CI, 2026-12-21: 199 s at 163k files).
    free as materialized (
      select not exists (
        select 1 from library.media_write_reservations earlier, reservation
        where earlier.resource_keys && reservation.keys and ({_LIVE.format(row="earlier")})
      ) as free
    ),
    holder as (
      select activity.pid, activity.backend_start from pg_stat_activity activity
      where activity.pid = pg_backend_pid()
    ),
    queued as (
      insert into library.media_write_reservations (resource_keys, holder_pid, holder_started_at, granted_at, expires_at)
      select reservation.keys,
        case when free.free then holder.pid end,
        case when free.free then holder.backend_start end,
        case when free.free then now() end,
        now() + make_interval(secs => {CLAIM_SECONDS})
      from reservation, free, holder
      returning ticket, resource_keys, granted_at is not null as granted
    )
    select queued.ticket, queued.resource_keys, queued.granted,
      case when queued.granted then {_locks_if_bounded("queued.resource_keys")} end as locked,
      (select coalesce(json_agg(json_build_array(
         identified.path_key, identified.file_volume_id, identified.file_object_id::text, aliases.paths
       )), '[]'::json)
       from identified left join aliases on aliases.path_key = identified.path_key) as stored_files
    from queued
"""

# A waiter's poll: renew its claim and say whether a reservation still keeps it from its grant.
_CHECK_SQL = f"""
    with mine as (
      update library.media_write_reservations
      set expires_at = now() + make_interval(secs => {CLAIM_SECONDS})
      where ticket = %(ticket)s and holder_pid is null
      returning ticket, resource_keys
    )
    select
      exists (select 1 from mine) as present,
      not exists (
        select 1 from mine, library.media_write_reservations other
        where {_blocks("other", "mine")}
      ) as free
"""

# The grant checks again in its own statement: a reservation granted since the waiter's last poll keeps it waiting.
_GRANT_SQL = f"""{GRANT_STATEMENT_MARK}
    with granted as (
      update library.media_write_reservations reservation
      set holder_pid = activity.pid, holder_started_at = activity.backend_start, granted_at = now()
      from pg_stat_activity activity
      where reservation.ticket = %(ticket)s and reservation.holder_pid is null
        and activity.pid = pg_backend_pid()
        and not exists (
          select 1 from library.media_write_reservations other where {_blocks("other", "reservation")}
        )
      returning reservation.resource_keys
    )
    select
      exists (select 1 from library.media_write_reservations where ticket = %(ticket)s) as present,
      exists (select 1 from granted) as granted
"""

# A granted waiter's locks, taken once on a session lease of their own, which becomes its holder (BI-15).
_HOLD_SQL = f"""
    with moved as (
      update library.media_write_reservations reservation
      set holder_pid = activity.pid, holder_started_at = activity.backend_start
      from pg_stat_activity activity
      where reservation.ticket = %(ticket)s and reservation.holder_pid is not null
        and activity.pid = pg_backend_pid()
      returning reservation.resource_keys
    )
    select {_LOCKS.format(keys="moved.resource_keys")} as locked from moved
"""

# A granted reservation past the cap, before it writes: no grant statement that began before its first settle
# poll (it may not have seen this reservation) is still running, and no granted save or earlier large reservation
# shares a key. pg_stat_activity holds one row per connection, so the check is bounded by the server, not the library.
_SETTLE_SQL = f"""
    select coalesce(%(since)s::timestamptz, statement_timestamp()) as since,
      not exists (
        select 1 from pg_stat_activity activity
        where activity.datname = current_database() and activity.pid <> pg_backend_pid()
          and activity.state = 'active' and activity.query like %(mark)s
          and activity.query_start < coalesce(%(since)s::timestamptz, statement_timestamp())
      )
      and not exists (
        select 1 from library.media_write_reservations mine
        join library.media_write_reservations other
          on other.ticket <> mine.ticket and other.resource_keys && mine.resource_keys
        where mine.ticket = %(ticket)s and other.holder_pid is not null
          and (other.ticket < mine.ticket or cardinality(other.resource_keys) <= {LOCKED_KEYS_MAX})
          and ({_LIVE.format(row="other")})
      ) as settled
"""

_WITHDRAW_SQL = "delete from library.media_write_reservations where ticket = %(ticket)s and holder_pid is null"

# The identity read from the handle a write opened, when it differs from the stored one: one statement for the
# whole save, at its release.
_STORE_IDENTITIES_SQL = """
    update library.local_track_files files
    set file_volume_id = written.volume_id,
        file_object_id = written.object_id,
        file_identity_checked_at = now()
    from unnest(%(path_keys)s::text[], %(volume_ids)s::bigint[], %(object_ids)s::numeric[])
      as written(path_key, volume_id, object_id)
    where library.local_path_key(files.private_path) = written.path_key
      and (files.file_volume_id, files.file_object_id) is distinct from (written.volume_id, written.object_id)
"""


class MediaFileChanged(RuntimeError):
    """A file's identity on disk no longer matches the track the editor loaded."""


_WAKE = threading.Condition()


def _wake_waiters() -> None:
    with _WAKE:
        _WAKE.notify_all()


def _normalize_keys(resource_keys: Iterable[str]) -> list[str]:
    keys = sorted({str(key or "").strip() for key in resource_keys} - {""})
    if not keys:
        raise ValueError("Structural tag edits require at least one reservation resource.")
    return keys


def _value(row: object, key: str) -> Any:
    return row[key] if isinstance(row, Mapping) else getattr(row, key)


def _same_track(loaded: Mapping[str, object], current: Mapping[str, object]) -> bool:
    """Still the track the editor loaded: same album, disc and track position, duration within one second.

    A field either side does not know (an index row without a duration, a file without a disc tag) is not
    evidence either way; the track number must be known on both sides."""
    def text(entry: Mapping[str, object], field: str) -> str:
        return " ".join(str(entry.get(field) or "").casefold().split())

    def number(entry: Mapping[str, object], field: str) -> int | None:
        try:
            return int(float(str(entry.get(field)).partition("/")[0]))
        except (TypeError, ValueError):
            return None

    if any(
        text(loaded, field) and text(current, field) and text(loaded, field) != text(current, field)
        for field in ("album", "album_artist")
    ):
        return False
    loaded_track, current_track = number(loaded, "track_number"), number(current, "track_number")
    if loaded_track is None or loaded_track != current_track:
        return False
    loaded_disc, current_disc = number(loaded, "disc_number"), number(current, "disc_number")
    if None not in (loaded_disc, current_disc) and loaded_disc != current_disc:
        return False
    loaded_seconds, current_seconds = number(loaded, "duration_seconds"), number(current, "duration_seconds")
    return None in (loaded_seconds, current_seconds) or abs(loaded_seconds - current_seconds) <= 1


class MediaWriteReservation:
    """A granted reservation: its session lease holds the advisory locks until release."""

    def __init__(self, lease: Any, keys: list[str], stored_files: Mapping[str, StoredFile]):
        self._lease = lease
        self.resource_keys = frozenset(keys)
        self._stored_files = dict(stored_files)
        self._written: dict[str, FileIdentity] = {}
        self._lock = threading.Lock()
        self._released = False
        self.queue_reconcile: Callable[[str], object] | None = None

    def stored_identity(self, path: object) -> FileIdentity | None:
        stored = self._stored_files.get(local_path_key(path))
        return stored.identity if stored is not None else None

    @contextmanager
    def verified_media_write(
        self,
        raw_path: str,
        loaded_entry: Mapping[str, object],
        *,
        read_current: Callable[[Path], Mapping[str, object]] | None = None,
        queue_reconcile: Callable[[str], object] | None = None,
    ) -> Iterator[None]:
        """Open the file, compare its identity with the stored one, and keep it open while the tags are written.

        A mismatch re-reads that one file: the same track is written and its new identity stored at release;
        anything else stops the file with a readable error and queues a reconcile of it.
        """
        queue_reconcile = queue_reconcile or self.queue_reconcile
        expected = self.stored_identity(raw_path)
        try:
            with file_write_step("open"):
                handle = open(raw_path, "rb")  # noqa: SIM115 - held open through the write below
        except FileNotFoundError as error:
            if queue_reconcile is not None:
                queue_reconcile(raw_path)
            raise MediaFileChanged(GONE_ERROR) from error
        with handle:
            actual = file_identity(raw_path, os.fstat(handle.fileno()))
            if expected is not None and actual is not None and actual != expected:
                if read_current is None:
                    from music_app.services.metadata import read_metadata_for_file as read_current
                with persistence_stage("identity_reread"):
                    current = read_current(Path(raw_path))
                reread = (current.get("file_volume_id"), current.get("file_object_id"))
                # Replaced again between the open and the re-read: stop rather than guess.
                replaced_again = None not in reread and (int(reread[0]), int(reread[1])) != actual
                if replaced_again or not _same_track(loaded_entry, current):
                    if queue_reconcile is not None:
                        queue_reconcile(raw_path)
                    raise MediaFileChanged(REPLACED_ERROR)
            stored = self._stored_files.get(local_path_key(raw_path))
            # The file's other indexed paths change with it: the watcher must not re-read it under those either.
            with suppress_library_watch_events(stored.aliases if stored is not None else ()):
                yield
        if actual is not None and actual != expected:
            with self._lock:
                self._written[local_path_key(raw_path)] = actual

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            written = dict(self._written)
        try:
            if written:
                path_keys = sorted(written)
                self._lease.execute(_STORE_IDENTITIES_SQL, {
                    "path_keys": path_keys,
                    "volume_ids": [written[key][0] for key in path_keys],
                    "object_ids": [str(written[key][1]) for key in path_keys],
                })
        finally:
            # The session lease's connection is never reused: closing it ends the locks, and the row is dead.
            self._lease.__exit__(None, None, None)
            _wake_waiters()


def _stored_files(raw: object) -> dict[str, StoredFile]:
    import json

    rows = json.loads(raw) if isinstance(raw, str) else (raw or [])
    return {
        str(path_key)[len("path:"):]: StoredFile((int(volume), int(obj)), tuple(aliases or ()))
        for path_key, volume, obj, aliases in rows
    }


class _Queued:
    """A queued reservation and its session lease. A waiter keeps the lease for its polls, so waiting never leases
    a connection per poll (BI-05); once granted, it takes its locks once on a fresh session lease (`hold`)."""

    def __init__(self, database_url: str, keys: list[str], caller: str):
        self.database_url = database_url
        self._mark = _grant_statement_mark(caller, keys)
        # The advisory locks are session state: this lease's connection is never reused (BI-15).
        self.lease = session_connection(database_url)
        try:
            self.lease.autocommit = True
            enqueue = _ENQUEUE_SQL.replace("__SESSION_LOCK__", "pg_advisory_lock").replace(
                GRANT_STATEMENT_MARK, self._mark, 1,
            )
            row = self.lease.execute(enqueue, {"keys": keys}).fetchone()
        except BaseException:
            self.close()
            raise
        self.ticket = int(_value(row, "ticket"))
        self.keys = list(_value(row, "resource_keys"))
        self.stored_files = _stored_files(_value(row, "stored_files"))
        self.granted = bool(_value(row, "granted"))
        # Granted in its enqueue statement, it took its locks there.
        self.held_locks = self.granted
        self._settle_since: object = None

    def free(self) -> bool:
        """Renew the claim; True once no earlier live or granted reservation shares a key."""
        row = self.lease.execute(_CHECK_SQL, {"ticket": self.ticket}).fetchone()
        if not bool(_value(row, "present")):
            raise RuntimeError("The media-write reservation expired before it was granted.")
        return bool(_value(row, "free"))

    def grant(self) -> bool:
        """Take the grant on the waiting lease, without locks; False when a reservation granted since the last poll
        still shares a key."""
        grant = _GRANT_SQL.replace(GRANT_STATEMENT_MARK, self._mark, 1)
        row = self.lease.execute(grant, {"ticket": self.ticket}).fetchone()
        if not bool(_value(row, "present")):
            raise RuntimeError("The media-write reservation expired before it was granted.")
        self.granted = bool(_value(row, "granted"))
        return self.granted

    def hold(self) -> None:
        """Once granted: take the locks on a session lease of their own, which becomes the holder; the waiting
        lease, which holds nothing, closes. A reservation past the cap takes no locks and keeps its lease."""
        if self.held_locks or len(self.keys) > LOCKED_KEYS_MAX:
            return
        lease = session_connection(self.database_url)
        try:
            lease.autocommit = True
            hold = _HOLD_SQL.replace("__SESSION_LOCK__", "pg_advisory_lock")
            if lease.execute(hold, {"ticket": self.ticket}).fetchone() is None:
                raise RuntimeError("The media-write reservation ended before it took its locks.")
        except BaseException:
            lease.__exit__(None, None, None)
            raise
        self.lease.__exit__(None, None, None)
        self.lease = lease
        self.held_locks = True

    def reservation_may_write(self) -> bool:
        """True once a granted reservation may write: at once when it holds its per-key locks; past the cap, once
        no raced grant or overlapping save is left (`_SETTLE_SQL`)."""
        if len(self.keys) <= LOCKED_KEYS_MAX:
            return True
        row = self.lease.execute(_SETTLE_SQL, {
            "ticket": self.ticket, "since": self._settle_since, "mark": GRANT_STATEMENT_MARK + "%",
        }).fetchone()
        self._settle_since = _value(row, "since")
        return bool(_value(row, "settled"))

    def held(self) -> MediaWriteReservation:
        return MediaWriteReservation(self.lease, self.keys, self.stored_files)

    def withdraw(self) -> None:
        try:
            self.lease.execute(_WITHDRAW_SQL, {"ticket": self.ticket})
        except Exception:
            pass  # its claim expires on its own
        finally:
            self.close()

    def close(self) -> None:
        self.lease.__exit__(None, None, None)
        _wake_waiters()


def _backoff_seconds(waited: float) -> float:
    return min(POLL_SECONDS_MAX, max(POLL_SECONDS_MIN, waited / 4))


class MediaWriteReservations:
    """The app's media-write reservations, in its database."""

    def __init__(self, database_url: str, *, queue_reconcile: Callable[[str], object] | None = None):
        """`queue_reconcile(path)` queues the keyed reconcile of a file found replaced or gone at its write."""
        if not database_url:
            raise RuntimeError("Media-write reservations need the app database.")
        self._database_url = database_url
        self._queue_reconcile = queue_reconcile

    def _held(self, reservation: MediaWriteReservation) -> MediaWriteReservation:
        reservation.queue_reconcile = self._queue_reconcile
        return reservation

    def acquire(
        self, resource_keys: Iterable[str], *, caller: str = "unnamed", cancel_event: Event | None = None,
    ) -> MediaWriteReservation | None:
        """Wait for the keys in FIFO order and hold them; None when `cancel_event` is set first."""
        queued = _Queued(self._database_url, _normalize_keys(resource_keys), caller)
        started = monotonic()
        cancelled = cancel_event.is_set if cancel_event is not None else (lambda: False)
        try:
            while not queued.granted:
                if cancelled():
                    queued.withdraw()
                    return None
                if queued.free():
                    if cancelled():
                        queued.withdraw()
                        return None
                    if queued.grant():
                        break
                with _WAKE:
                    _WAKE.wait(_backoff_seconds(monotonic() - started))
            queued.hold()
            while not queued.reservation_may_write():
                if cancelled():
                    queued.withdraw()
                    return None
                with _WAKE:
                    _WAKE.wait(_backoff_seconds(monotonic() - started))
            return self._held(queued.held())
        except BaseException:
            queued.withdraw()
            raise

    async def acquire_async(self, resource_keys: Iterable[str], *, caller: str = "unnamed") -> MediaWriteReservation:
        """`acquire` for a request: its database calls run off the event loop, and it waits without blocking it."""
        enqueue = asyncio.ensure_future(
            asyncio.to_thread(_Queued, self._database_url, _normalize_keys(resource_keys), caller)
        )
        try:
            queued = await asyncio.shield(enqueue)
        except asyncio.CancelledError:
            # Cancelled while its statement ran: the row it queued is withdrawn, not left to expire.
            queued = await enqueue
            await asyncio.to_thread(queued.withdraw)
            raise
        if queued.held_locks:
            return self._held(queued.held())
        started = monotonic()
        try:
            while not queued.granted:
                if await asyncio.to_thread(queued.free) and await asyncio.to_thread(queued.grant):
                    break
                await asyncio.sleep(_backoff_seconds(monotonic() - started))
            await asyncio.to_thread(queued.hold)
            while not await asyncio.to_thread(queued.reservation_may_write):
                await asyncio.sleep(_backoff_seconds(monotonic() - started))
            return self._held(queued.held())
        except BaseException:
            await asyncio.shield(asyncio.to_thread(queued.withdraw))
            raise
