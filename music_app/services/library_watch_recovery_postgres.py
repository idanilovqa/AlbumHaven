"""Postgres rows for the library watcher's recovery: journal checkpoints and the owner's switch."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.ntfs_change_journal import JournalCursor
from music_app.services.postgres_connections import pooled_connection as _pooled_connection

_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"

_BOOTSTRAP_LIBRARY_SQL = """
with bootstrap_library as (
  select library.libraries.id as library_id
  from app.bootstrap_owners
  join library.libraries
    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
   and library.libraries.name = 'Local Library'
   and library.libraries.library_kind = 'local'
  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
  limit 1
)
"""

_LOAD_CHECKPOINTS_SQL = _BOOTSTRAP_LIBRARY_SQL + """
select volume_key, journal_id, next_usn
from library.change_journal_checkpoints
join bootstrap_library using (library_id)
"""

_SAVE_CHECKPOINT_SQL = _BOOTSTRAP_LIBRARY_SQL + """
insert into library.change_journal_checkpoints (library_id, volume_key, journal_id, next_usn)
select library_id, %(volume_key)s, %(journal_id)s, %(next_usn)s from bootstrap_library
on conflict (library_id, volume_key) do update
  set journal_id = excluded.journal_id, next_usn = excluded.next_usn, updated_at = now()
"""

_LOAD_RECOVERY_SQL = _BOOTSTRAP_LIBRARY_SQL + """
select automatic_recovery
from app.library_watch_recovery_settings
join bootstrap_library using (library_id)
"""

_SAVE_RECOVERY_SQL = _BOOTSTRAP_LIBRARY_SQL + """
insert into app.library_watch_recovery_settings (library_id, automatic_recovery)
select library_id, %(automatic_recovery)s from bootstrap_library
on conflict (library_id) do update
  set automatic_recovery = excluded.automatic_recovery, updated_at = now()
returning automatic_recovery
"""


class LibraryWatchRecoveryRepository:
    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect

    def _connection(self):
        if not self._database_url:
            raise RuntimeError(f"{_APP_DATABASE_URL_KEY} is required for watcher recovery.")
        if self._connect is not None:
            return self._connect(self._database_url)
        return _pooled_connection(self._database_url, workload="default")

    def load_checkpoints(self) -> dict[str, JournalCursor]:
        with self._connection() as connection:
            rows = connection.execute(_LOAD_CHECKPOINTS_SQL).fetchall()
        return {
            str(_field(row, "volume_key", 0)): JournalCursor(
                int(_field(row, "journal_id", 1)), int(_field(row, "next_usn", 2)),
            )
            for row in rows
        }

    def save_checkpoint(self, volume_key: str, cursor: JournalCursor) -> None:
        with self._connection() as connection:
            connection.execute(
                _SAVE_CHECKPOINT_SQL,
                {
                    "volume_key": volume_key,
                    "journal_id": cursor.journal_id,
                    "next_usn": cursor.next_usn,
                },
            )

    def automatic_recovery_enabled(self) -> bool:
        """The owner's switch; on until the owner turns it off."""
        with self._connection() as connection:
            row = connection.execute(_LOAD_RECOVERY_SQL).fetchone()
        return True if row is None else bool(_field(row, "automatic_recovery", 0))

    def save_automatic_recovery(self, enabled: bool) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                _SAVE_RECOVERY_SQL, {"automatic_recovery": bool(enabled)},
            ).fetchone()
        if row is None:
            raise RuntimeError("Watcher recovery requires the bootstrap local library.")
        return bool(_field(row, "automatic_recovery", 0))


def _field(row: object, name: str, index: int) -> object:
    if isinstance(row, Mapping):
        return row[name]
    return row[index]  # type: ignore[index]
