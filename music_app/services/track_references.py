"""Opaque track references: names for a library's track files that carry no path.

A reference names one track file of one library (`library.track_references`). It is minted the
first time the server names that file, only for a file in the library's inventory, and stays the
same while the file keeps its path, across restarts, rescans, tag edits and database copies. A
moved or renamed file is a new file with a new reference. Resolving a reference never grants
anything by itself: each route still checks the actor's own permission for what it does.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
import logging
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

_READ_SQL = """select private_path, reference from library.track_references
               where library_id = %(library_id)s and private_path = any(%(paths)s::text[])"""
# One statement: the references stored before it, and those it mints. A row it mints is not in the statement's
# own snapshot, so it comes back through RETURNING. One a concurrent request minted meanwhile is in neither, so
# `references_for` reads any path left unnamed once more. A browse-only instance never writes: _READ_SQL.
_MINT_AND_READ_SQL = """with minted as (
                          insert into library.track_references (library_id, private_path)
                          select t.library_id, f.private_path
                          from library.local_track_files f
                          join library.local_tracks t on t.id = f.track_id
                          where t.library_id = %(library_id)s and f.private_path = any(%(paths)s::text[])
                          on conflict (library_id, private_path) do nothing
                          returning private_path, reference)
                        select private_path, reference from minted
                        union all
                        """ + _READ_SQL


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
        # References no row holds (a cover's, a typed value): request bodies carry them often.
        self._reference_misses: OrderedDict[str, float] = OrderedDict()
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
            unnamed = set(missing) - {row["private_path"] for row in rows}
            if unnamed and self._writable:
                # A path another request minted while this one ran is in neither half of the statement's
                # snapshot; a fresh read finds it, so a track never leaves as null for that race.
                rows += connection.execute(_READ_SQL, {"library_id": library_id, "paths": sorted(unnamed)}).fetchall()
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
        now = self._clock()
        with self._lock:
            for reference in set(references):
                if not isinstance(reference, str) or not REFERENCE_PATTERN.fullmatch(reference):
                    continue
                hit = self._by_reference.get(reference)
                if hit is None:
                    if self._reference_misses.get(reference, 0.0) <= now:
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
            with self._lock:
                for reference in set(missing) - {row["reference"] for row in rows}:
                    self._reference_misses[reference] = now + _MISS_SECONDS
                    self._reference_misses.move_to_end(reference)
                while len(self._reference_misses) > _CACHE_SIZE:
                    self._reference_misses.popitem(last=False)
        return resolved

    def name_found_files(self, library_id: int, paths: Iterable[str]) -> None:
        """Mint references for track files found on disk inside the library that are not (yet) in
        its inventory, such as the tag editor's folder files, so a response can name them. The
        caller has checked that the actor may read paths and that each file is under a root."""
        wanted = sorted({path for path in paths if path})
        if not wanted or not self._writable:
            return
        with self._lease() as connection:
            connection.execute(
                """insert into library.track_references (library_id, private_path)
                   select %s, unnest(%s::text[])
                   on conflict (library_id, private_path) do nothing""",
                (library_id, wanted),
            )
        with self._lock:
            for path in wanted:
                self._misses.pop((library_id, path), None)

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

    def moved_path(self, library_id: int, path: str) -> str | None:
        """The file a moved track file's track has now, for its old ``path`` while its moved-path row lasts
        (``library.local_track_file_moves``): a page loaded before the move still plays it. None otherwise."""
        try:
            with self._lease() as connection:
                row = connection.execute(
                    """select files.private_path from library.local_track_file_moves moves
                       join library.local_track_files files on files.track_id = moves.track_id
                       where moves.library_id = %s and moves.old_path_key = library.local_path_key(%s)
                         and moves.expires_at > now() and files.scan_cache_stale is false
                       order by files.id limit 1""",
                    (library_id, path),
                ).fetchone()
        except psycopg.Error as error:
            _LOGGER.warning("track references: moved-path check failed (%s); answered not found", type(error).__name__)
            return None
        return None if row is None else str(row["private_path"])

    def _remember(self, library_id: int, path: str, reference: str) -> None:
        with self._lock:
            self._misses.pop((library_id, path), None)
            self._reference_misses.pop(reference, None)
            self._by_path[(library_id, path)] = reference
            self._by_path.move_to_end((library_id, path))
            self._by_reference[reference] = (library_id, path)
            self._by_reference.move_to_end(reference)
            for cache in (self._by_path, self._by_reference):
                while len(cache) > _CACHE_SIZE:
                    cache.popitem(last=False)


def track_path_for_actor(store: TrackReferenceStore | None, actor, reference: str) -> str | None:
    """The path of a track reference of the actor's current library (while a member), or None,
    also when the database cannot answer: every caller then refuses the track as not found."""
    library_id = cover_library_id(actor)
    if store is None or library_id is None:
        return None
    try:
        return store.paths_for(library_id, [reference]).get(reference)
    except psycopg.Error as error:
        _LOGGER.warning("track references: lookup failed (%s); answered not found", type(error).__name__)
        return None
