"""A one-file album's loudness (one_file_gaps.Levels), measured once in the background and read per key."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from music_app.services.one_file_gaps import ANALYZER_VERSION, Levels
from music_app.services.postgres_connections import leased_connection

_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
READY, FAILED, WAITING = "ready", "failed", "waiting"

_GET_SQL = """
    select levels.levels, levels.problem
    from library.local_track_files as files
    join library.local_track_file_levels as levels on levels.track_file_id = files.id
    where files.private_path = %(private_path)s
      and levels.file_size_bytes = %(file_size_bytes)s
      and levels.modified_at_ns = %(modified_at_ns)s
      and levels.analyzer_version = %(analyzer_version)s
"""

_PUT_SQL = """
    insert into library.local_track_file_levels (
      track_file_id, file_size_bytes, modified_at_ns, analyzer_version, frame_count, levels, problem
    )
    select files.id, %(file_size_bytes)s, %(modified_at_ns)s, %(analyzer_version)s, %(frame_count)s, %(levels)s,
           %(problem)s
    from library.local_track_files as files
    where files.private_path = %(private_path)s
    on conflict (track_file_id) do update
    set file_size_bytes = excluded.file_size_bytes,
        modified_at_ns = excluded.modified_at_ns,
        analyzer_version = excluded.analyzer_version,
        frame_count = excluded.frame_count,
        levels = excluded.levels,
        problem = excluded.problem,
        measured_at = now()
"""


class PostgresOneFileLevels:
    """One row per library track file, valid while the file keeps its size and modification time and its levels
    were measured the current way. A file outside the library stores nothing."""

    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or leased_connection

    def get(self, path: Path) -> Levels | None:
        state, levels = self.levels_state(path)
        return levels if state == READY else None  # type: ignore[return-value]

    def levels_state(self, path: Path) -> tuple[str, Levels | str | None]:
        """READY with the file's levels, FAILED with the reason it could not be decoded, or WAITING (not measured
        as it is now): one keyed read, for one dialog or one write."""
        try:
            identity = _identity(path)
        except OSError:
            return WAITING, None
        with self._connect(self._database_url) as connection:
            row = connection.execute(_GET_SQL, identity).fetchone()
        if row is None:
            return WAITING, None
        values, problem = (row["levels"], row["problem"]) if isinstance(row, Mapping) else row
        return (READY, Levels(bytes(values))) if values is not None else (FAILED, str(problem))

    def put(self, path: Path, levels: Levels, measured: Mapping[str, object]) -> bool:
        """Store ``levels`` as the file ``measured`` (``file_identity`` taken before the decode), only while the file
        is still that one: a file changed during its decode stores nothing (False), and is measured again."""
        return self._put(path, measured, frame_count=levels.frame_count, levels=levels.values, problem=None)

    def put_problem(self, path: Path, problem: str, measured: Mapping[str, object]) -> bool:
        """Keep why the file ``measured`` could not be decoded, so it is not tried again until it changes."""
        return self._put(path, measured, frame_count=None, levels=None, problem=str(problem)[:1024] or "Unreadable")

    def _put(self, path: Path, measured: Mapping[str, object], **values: object) -> bool:
        if not unchanged_since(path, measured):
            return False
        with self._connect(self._database_url) as connection:
            connection.execute(_PUT_SQL, {"private_path": str(path.resolve()), **_measured(measured),
                                          "analyzer_version": ANALYZER_VERSION, **values})
        return True


def file_identity(path: Path) -> dict[str, int]:
    """The file as it is now (its size and modification time). An approval of a split or CUE sheet keeps it beside
    the start frames the dialog showed, and writes nothing once ``unchanged_since`` says the file changed."""
    stat = path.stat()
    return {"file_size_bytes": int(stat.st_size), "modified_at_ns": int(stat.st_mtime_ns)}


def unchanged_since(path: Path, identity: Mapping[str, object]) -> bool:
    try:
        return file_identity(path) == _measured(identity)
    except (OSError, TypeError, ValueError):
        return False


def _measured(identity: Mapping[str, object]) -> dict[str, int]:
    return {key: int(str(identity.get(key, -1))) for key in ("file_size_bytes", "modified_at_ns")}


def _identity(path: Path) -> dict[str, object]:
    return {"private_path": str(path.resolve()), **file_identity(path), "analyzer_version": ANALYZER_VERSION}
