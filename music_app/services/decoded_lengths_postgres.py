"""The decoded length of a file whose header gives none, measured once and read per key."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from music_app.services.postgres_connections import leased_connection


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"

_GET_SQL = """
    select lengths.frame_count, lengths.sample_rate
    from library.local_track_files as files
    join library.local_track_decoded_lengths as lengths on lengths.track_file_id = files.id
    where files.private_path = %(private_path)s
      and lengths.file_size_bytes = %(file_size_bytes)s
      and lengths.modified_at_ns = %(modified_at_ns)s
"""

_PUT_SQL = """
    insert into library.local_track_decoded_lengths (
      track_file_id, file_size_bytes, modified_at_ns, sample_rate, frame_count
    )
    select files.id, %(file_size_bytes)s, %(modified_at_ns)s, %(sample_rate)s, %(frame_count)s
    from library.local_track_files as files
    where files.private_path = %(private_path)s
    on conflict (track_file_id) do update
    set file_size_bytes = excluded.file_size_bytes,
        modified_at_ns = excluded.modified_at_ns,
        sample_rate = excluded.sample_rate,
        frame_count = excluded.frame_count,
        measured_at = now()
"""


class PostgresDecodedLengths:
    """One row per library track file, valid while the file keeps its size and modification time.

    A file outside the library stores nothing and is measured at each play.
    """

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or leased_connection

    def get(self, path: Path) -> tuple[int, int] | None:
        with self._connect(self._database_url) as connection:
            row = connection.execute(_GET_SQL, _identity(path)).fetchone()
        if row is None:
            return None
        frames, rate = (row["frame_count"], row["sample_rate"]) if isinstance(row, Mapping) else row
        return int(frames), int(rate)

    def put(self, path: Path, frame_count: int, sample_rate: int) -> None:
        with self._connect(self._database_url) as connection:
            connection.execute(
                _PUT_SQL,
                {**_identity(path), "frame_count": frame_count, "sample_rate": sample_rate},
            )


def _identity(path: Path) -> dict[str, object]:
    stat = path.stat()
    return {
        "private_path": str(path.resolve()),
        "file_size_bytes": int(stat.st_size),
        "modified_at_ns": int(stat.st_mtime_ns),
    }
