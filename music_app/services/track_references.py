"""Opaque track references: names for a library's track files that carry no path.

A reference names one track file of one library (`library.track_references`). It is minted the
first time the server names that file, only for a file in the library's inventory, and stays the
same while the file keeps its path, across restarts, rescans, tag edits and database copies. A
moved or renamed file is a new file with a new reference. Resolving a reference never grants
anything by itself: each route still checks the actor's own permission for what it does.

Anyone who may not read library paths (COL-07) receives a track's reference in place of its path, in
the member form `ahtrack.<reference>[.<extension>]`, which every request may send back where it sent
the path (`member_track_value`, `member_track_reference`).
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
import logging
from pathlib import PureWindowsPath
import re
import threading
import time

import psycopg

from music_app.services.cover_references import REFERENCE_PATTERN, cover_library_id
from music_app.services.postgres_connections import pooled_connection

_LOGGER = logging.getLogger(__name__)
_WORKLOAD = "track-references"
_CACHE_SIZE = 100_000
# Paths that are not track files (folders, settings, loops) are asked about again only after this.
# A miss only leaves a `track_id` off a response; nothing is authorized from it.
_MISS_SECONDS = 60.0
# A page waits this long at most for a lease; past it the page leaves without track references.
_CHECKOUT_TIMEOUT_SECONDS = 2.0
MEMBER_TRACK_PREFIX = "ahtrack."
_MEMBER_TRACK = re.compile(r"ahtrack\.([A-Za-z0-9_-]{22})(?:\.[A-Za-z0-9]{1,8})?")
_EXTENSION = re.compile(r"\.([A-Za-z0-9]{1,8})$")


def member_track_value(reference: str, path: str) -> str:
    """What a member receives in place of a track's path: its reference, keeping only the file's
    extension (the player's format checks read it)."""
    extension = _EXTENSION.search(PureWindowsPath(path).name)
    return MEMBER_TRACK_PREFIX + reference + (f".{extension.group(1).lower()}" if extension else "")


def member_track_reference(value: object) -> str | None:
    """The reference inside a member track value, or None for anything else."""
    match = _MEMBER_TRACK.fullmatch(value) if isinstance(value, str) else None
    return match.group(1) if match else None


_READ_SQL = """select private_path, reference from library.track_references
               where library_id = %(library_id)s and private_path = any(%(paths)s::text[])"""
# One statement: each inventory track file among the paths with its reference, stored before or minted now (a row
# it mints is not in its own snapshot, so it comes back through RETURNING), plus stored references of the other
# paths. An inventory file that comes back with no reference was minted meanwhile by another request, after this
# statement's snapshot: the caller reads those few again. A browse-only instance never writes: _READ_SQL.
_MINT_AND_READ_SQL = """with eligible as (
                          select t.library_id, f.private_path
                          from library.local_track_files f
                          join library.local_tracks t on t.id = f.track_id
                          where t.library_id = %(library_id)s and f.private_path = any(%(paths)s::text[])),
                        minted as (
                          insert into library.track_references (library_id, private_path)
                          select library_id, private_path from eligible
                          on conflict (library_id, private_path) do nothing
                          returning private_path, reference)
                        select distinct on (eligible.private_path) eligible.private_path,
                          coalesce(minted.reference, stored.reference) as reference
                        from eligible
                        left join minted on minted.private_path = eligible.private_path
                        left join library.track_references stored
                          on stored.library_id = %(library_id)s and stored.private_path = eligible.private_path
                        union all
                        select stored.private_path, stored.reference from library.track_references stored
                        where stored.library_id = %(library_id)s and stored.private_path = any(%(paths)s::text[])
                          and stored.private_path not in (select private_path from eligible)"""


class TrackReferenceStore:
    """Path <-> reference for one deployment; Postgres is the authority, the maps are caches."""

    def __init__(self, config, *, connect=pooled_connection, clock=time.monotonic):
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        # Browse-only instances on a shared database never write; they name only named files.
        self._writable = config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True
        self._connect = connect
        self._clock = clock
        self._by_path: OrderedDict[tuple[int, str], str] = OrderedDict()
        self._by_reference: OrderedDict[str, tuple[int, str]] = OrderedDict()
        self._misses: OrderedDict[tuple[int, str], float] = OrderedDict()
        self._lock = threading.Lock()

    def _lease(self):
        return self._connect(self._database_url, workload=_WORKLOAD, checkout_timeout_seconds=_CHECKOUT_TIMEOUT_SECONDS)

    def references_for(self, library_id: int, paths: Iterable[str]) -> dict[str, str]:
        """References for those `paths` that are track files of this library, minting missing ones.
        Cache misses cost one connection, so a response costs one at most."""
        found: dict[str, str] = {}
        missing: list[str] = []
        now = self._clock()
        with self._lock:
            for path in set(paths):
                key = (library_id, path)
                reference = self._by_path.get(key)
                if reference is not None:
                    self._by_path.move_to_end(key)
                    found[path] = reference
                elif self._misses.get(key, 0.0) <= now:
                    missing.append(path)
        if not missing:
            return found
        with self._lease() as connection:
            rows = connection.execute(
                _MINT_AND_READ_SQL if self._writable else _READ_SQL,
                {"library_id": library_id, "paths": missing},
            ).fetchall()
            raced = sorted(row["private_path"] for row in rows if row["reference"] is None)
            if raced:
                rows = [row for row in rows if row["reference"] is not None] + connection.execute(
                    _READ_SQL, {"library_id": library_id, "paths": raced}).fetchall()
        for row in rows:
            self._remember(library_id, row["private_path"], row["reference"])
            found[row["private_path"]] = row["reference"]
        with self._lock:
            for path in set(missing) - set(found):
                self._misses[(library_id, path)] = now + _MISS_SECONDS
                self._misses.move_to_end((library_id, path))
            while len(self._misses) > _CACHE_SIZE:
                self._misses.popitem(last=False)
        return found

    def paths_for(self, library_id: int, references: Iterable[str]) -> dict[str, str]:
        """`{reference: path}` for those of this library; unknown, foreign or malformed ones are left out."""
        resolved: dict[str, str] = {}
        missing: list[str] = []
        with self._lock:
            for reference in set(references):
                if not isinstance(reference, str) or not REFERENCE_PATTERN.fullmatch(reference):
                    continue
                hit = self._by_reference.get(reference)
                if hit is None:
                    missing.append(reference)
                    continue
                self._by_reference.move_to_end(reference)
                if hit[0] == library_id:
                    resolved[reference] = hit[1]
        if missing:
            with self._lease() as connection:
                rows = connection.execute(
                    """select library_id, private_path, reference from library.track_references
                       where reference = any(%s::text[])""",
                    (missing,),
                ).fetchall()
            for row in rows:
                self._remember(int(row["library_id"]), row["private_path"], row["reference"])
                if int(row["library_id"]) == library_id:
                    resolved[row["reference"]] = row["private_path"]
        return resolved

    def is_track_file(self, library_id: int, path: str) -> bool:
        """Whether `path` is a track file of this library's inventory (legacy `/track?path=`).
        A named file answers from memory; anything else asks the inventory itself, never a miss."""
        with self._lock:
            if (library_id, path) in self._by_path:
                return True
        try:
            with self._lease() as connection:
                return connection.execute(
                    """select 1 from library.local_track_files f
                       join library.local_tracks t on t.id = f.track_id
                       where t.library_id = %s and f.private_path = %s""",
                    (library_id, path),
                ).fetchone() is not None
        except psycopg.Error as error:
            _LOGGER.warning("track references: inventory check failed (%s); answered not found", type(error).__name__)
            return False

    def _remember(self, library_id: int, path: str, reference: str) -> None:
        with self._lock:
            self._misses.pop((library_id, path), None)
            self._by_path[(library_id, path)] = reference
            self._by_path.move_to_end((library_id, path))
            self._by_reference[reference] = (library_id, path)
            self._by_reference.move_to_end(reference)
            for cache in (self._by_path, self._by_reference):
                while len(cache) > _CACHE_SIZE:
                    cache.popitem(last=False)


def track_path_for_actor(store: TrackReferenceStore | None, actor, reference: str) -> str | None:
    """The path of a track reference (bare or in its member form) of the actor's current library
    (while a member), or None, also when the database cannot answer: every caller then refuses the
    track as not found."""
    reference = member_track_reference(reference) or reference
    library_id = cover_library_id(actor)
    if store is None or library_id is None:
        return None
    try:
        return store.paths_for(library_id, [reference]).get(reference)
    except psycopg.Error as error:
        _LOGGER.warning("track references: lookup failed (%s); answered not found", type(error).__name__)
        return None
