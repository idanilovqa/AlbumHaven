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
import threading

from music_app.services.cover_references import REFERENCE_PATTERN, cover_library_id
from music_app.services.postgres_connections import pooled_connection

_WORKLOAD = "track-references"
_CACHE_SIZE = 100_000
_INVENTORY = """from library.local_track_files f
                join library.local_tracks t on t.id = f.track_id
                where t.library_id = %s and f.private_path = any(%s::text[])"""


class TrackReferenceStore:
    """Path <-> reference for one deployment; Postgres is the authority, the maps are caches."""

    def __init__(self, config, *, connect=pooled_connection, cache_size: int = _CACHE_SIZE):
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        # Browse-only instances on a shared database never write; they name only named files.
        self._writable = config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True
        self._connect = connect
        self._cache_size = cache_size
        self._by_path: OrderedDict[tuple[int, str], str] = OrderedDict()
        self._by_reference: OrderedDict[str, tuple[int, str]] = OrderedDict()
        self._lock = threading.Lock()

    def references_for(self, library_id: int, paths: Iterable[str]) -> dict[str, str]:
        """References for those `paths` that are track files of this library, minting missing ones.
        Cache misses cost one connection, so a response costs one at most."""
        found: dict[str, str] = {}
        missing: list[str] = []
        with self._lock:
            for path in set(paths):
                reference = self._by_path.get((library_id, path))
                if reference is None:
                    missing.append(path)
                else:
                    self._by_path.move_to_end((library_id, path))
                    found[path] = reference
        if missing:
            with self._connect(self._database_url, workload=_WORKLOAD) as connection:
                if self._writable:
                    connection.execute(
                        "insert into library.track_references (library_id, private_path) "
                        "select distinct t.library_id, f.private_path " + _INVENTORY
                        + " on conflict (library_id, private_path) do nothing",
                        (library_id, missing),
                    )
                rows = connection.execute(
                    """select private_path, reference from library.track_references
                       where library_id = %s and private_path = any(%s::text[])""",
                    (library_id, missing),
                ).fetchall()
            for row in rows:
                self._remember(library_id, row["private_path"], row["reference"])
                found[row["private_path"]] = row["reference"]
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
            with self._connect(self._database_url, workload=_WORKLOAD) as connection:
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

    def path_for(self, library_id: int, reference: str) -> str | None:
        return self.paths_for(library_id, [reference]).get(reference)

    def is_track_file(self, library_id: int, path: str) -> bool:
        """Whether `path` is a track file of this library's inventory; never mints (legacy `/track?path=`)."""
        with self._lock:
            if (library_id, path) in self._by_path:
                return True
        with self._connect(self._database_url, workload=_WORKLOAD) as connection:
            return connection.execute("select 1 " + _INVENTORY + " limit 1", (library_id, [path])).fetchone() is not None

    def _remember(self, library_id: int, path: str, reference: str) -> None:
        with self._lock:
            self._by_path[(library_id, path)] = reference
            self._by_path.move_to_end((library_id, path))
            self._by_reference[reference] = (library_id, path)
            self._by_reference.move_to_end(reference)
            for cache in (self._by_path, self._by_reference):
                while len(cache) > self._cache_size:
                    cache.popitem(last=False)


def track_path_for_actor(store: TrackReferenceStore | None, actor, reference: str) -> str | None:
    """The path of a track reference of the actor's current library (while a member), or None."""
    library_id = cover_library_id(actor)
    if store is None or library_id is None or not isinstance(reference, str):
        return None
    return store.path_for(library_id, reference)
