"""Postgres rows for the background library folder check (migration 0366).

The check's own state is one row per library. Stored folders are read through the existing
``local_track_files_active_physical_parent_idx`` (0088): a batch's folders by key, and the next
folders after a key one index probe each.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.library_folder_check import FolderCheckState
from music_app.services.postgres_connections import pooled_connection as _pooled_connection

_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"

_BOOTSTRAP_CTE = """
bootstrap_library as (
  select library.libraries.id as library_id
  from app.bootstrap_owners
  join library.libraries
    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
   and library.libraries.name = 'Local Library'
   and library.libraries.library_kind = 'local'
  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
  limit 1
)"""
_LIBRARY_SQL = "with " + _BOOTSTRAP_CTE

_CHECK_ROOTS_CTE = """
check_roots as (
  select roots.id, roots.metadata ->> 'root_id' as root_id
  from library.library_roots roots
  join bootstrap_library on bootstrap_library.library_id = roots.library_id
  where roots.metadata ->> 'root_id' = any(%(root_ids)s::text[])
)"""
_ROOTS_SQL = "with " + _BOOTSTRAP_CTE + "," + _CHECK_ROOTS_CTE

_FILE_FOLDER = physical_album_folder_sql("files.private_path")

_LOAD_SQL = _LIBRARY_SQL + """
select requested_root_ids, running_root_ids, root_id, phase, cursor, processed, total
from library.library_folder_checks
join bootstrap_library using (library_id)
"""

_REQUEST_SQL = _LIBRARY_SQL + """
insert into library.library_folder_checks (library_id, requested_root_ids, requested_at)
select library_id, %(root_ids)s::text[], now() from bootstrap_library
on conflict (library_id) do update
  set requested_root_ids = array(
        select distinct root_id
        from unnest(library.library_folder_checks.requested_root_ids || excluded.requested_root_ids) as root_id
        order by root_id),
      requested_at = now(), updated_at = now()
"""

_BEGIN_SQL = _LIBRARY_SQL + """
update library.library_folder_checks checks
   set requested_root_ids = array(
         select root_id from unnest(checks.requested_root_ids) as root_id
         where root_id <> all(%(running_root_ids)s::text[]) order by root_id),
       running_root_ids = %(running_root_ids)s::text[],
       root_id = %(root_id)s, phase = %(phase)s, cursor = null, processed = 0, total = %(total)s,
       started_at = now(), finished_at = null, updated_at = now()
  from bootstrap_library
 where checks.library_id = bootstrap_library.library_id
"""

_SAVE_PROGRESS_SQL = _LIBRARY_SQL + """
update library.library_folder_checks checks
   set root_id = %(root_id)s, phase = %(phase)s, cursor = %(cursor)s, processed = %(processed)s,
       updated_at = now()
  from bootstrap_library
 where checks.library_id = bootstrap_library.library_id
"""

_FINISH_SQL = _LIBRARY_SQL + """
update library.library_folder_checks checks
   set running_root_ids = '{}', root_id = null, phase = null, cursor = null,
       finished_at = now(), updated_at = now()
  from bootstrap_library
 where checks.library_id = bootstrap_library.library_id
"""

_COUNT_FOLDERS_SQL = _ROOTS_SQL + f"""
select count(distinct {_FILE_FOLDER})::integer as folders
from check_roots
join library.local_track_files files on files.library_root_id = check_roots.id
where files.scan_cache_stale is false
"""

_STORED_FILES_SQL = _ROOTS_SQL + f""",
probes as (
  select probe.folder, {physical_album_folder_sql("probe.child")} as folder_key
  from unnest(%(folders)s::text[], %(children)s::text[]) as probe(folder, child)
)
select probes.folder, files.private_path,
       coalesce((files.metadata #>> '{{scan_cache,file_entry,size}}')::bigint, files.file_size_bytes) as size,
       (files.metadata #>> '{{scan_cache,file_entry,mtime}}')::float8 as mtime
from probes
cross join check_roots
join library.local_track_files files
  on files.library_root_id = check_roots.id
 and {_FILE_FOLDER} = probes.folder_key
 and files.scan_cache_stale is false
"""

# A loose index scan: each step is one probe of the 0088 index for the next folder key.
_STORED_FOLDERS_AFTER_SQL = "with recursive " + _BOOTSTRAP_CTE + "," + _CHECK_ROOTS_CTE + f""",
folders(folder_key, sample_path) as (
  (select {_FILE_FOLDER}, files.private_path
     from library.local_track_files files
    where files.library_root_id = (select id from check_roots) and files.scan_cache_stale is false
      and {_FILE_FOLDER} > coalesce(%(after)s::text, '')
    order by {_FILE_FOLDER} limit 1)
  union all
  select next_folder.folder_key, next_folder.sample_path
    from folders
    cross join lateral (
      select {_FILE_FOLDER} as folder_key, files.private_path as sample_path
        from library.local_track_files files
       where files.library_root_id = (select id from check_roots) and files.scan_cache_stale is false
         and {_FILE_FOLDER} > folders.folder_key
       order by {_FILE_FOLDER} limit 1
    ) next_folder
)
select folder_key, sample_path from folders limit %(limit)s
"""


class LibraryFolderCheckRepository:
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
            raise RuntimeError(f"{_APP_DATABASE_URL_KEY} is required for the library folder check.")
        if self._connect is not None:
            return self._connect(self._database_url)
        return _pooled_connection(self._database_url, workload="default")

    def _execute(self, sql: str, params: Mapping[str, object] | None = None):
        with self._connection() as connection:
            return connection.execute(sql, params or {}).fetchall()

    def load(self) -> FolderCheckState:
        rows = self._execute(_LOAD_SQL)
        if not rows:
            return FolderCheckState()
        row = _mapping(rows[0], ("requested_root_ids", "running_root_ids", "root_id", "phase", "cursor",
                                 "processed", "total"))
        return FolderCheckState(
            requested_root_ids=frozenset(row["requested_root_ids"] or ()),
            running_root_ids=tuple(row["running_root_ids"] or ()),
            root_id=str(row["root_id"] or ""),
            phase=str(row["phase"] or ""),
            cursor=row["cursor"],
            processed=int(row["processed"] or 0),
            total=int(row["total"] or 0),
        )

    def request(self, root_ids: Sequence[str]) -> None:
        with self._connection() as connection:
            connection.execute(_REQUEST_SQL, {"root_ids": list(root_ids)})

    def begin(self, state: FolderCheckState) -> None:
        with self._connection() as connection:
            connection.execute(_BEGIN_SQL, {
                "running_root_ids": list(state.running_root_ids), "root_id": state.root_id,
                "phase": state.phase, "total": state.total,
            })

    def save_progress(self, state: FolderCheckState) -> None:
        with self._connection() as connection:
            connection.execute(_SAVE_PROGRESS_SQL, {
                "root_id": state.root_id, "phase": state.phase, "cursor": state.cursor,
                "processed": state.processed,
            })

    def finish(self) -> None:
        with self._connection() as connection:
            connection.execute(_FINISH_SQL)

    def count_stored_folders(self, root_ids: Sequence[str]) -> int:
        rows = self._execute(_COUNT_FOLDERS_SQL, {"root_ids": list(root_ids)})
        return int(_mapping(rows[0], ("folders",))["folders"] or 0) if rows else 0

    def stored_files(self, root_id: str, folders: Sequence[str]) -> dict[str, dict[str, tuple[int, float]]]:
        """Each folder's stored media files directly in it: path -> (size, mtime)."""
        rows = self._execute(_STORED_FILES_SQL, {
            "root_ids": [root_id], "folders": list(folders),
            "children": [os.path.join(folder, "x") for folder in folders],
        })
        stored: dict[str, dict[str, tuple[int, float]]] = {}
        for row in rows:
            values = _mapping(row, ("folder", "private_path", "size", "mtime"))
            stored.setdefault(str(values["folder"]), {})[str(values["private_path"])] = (
                int(values["size"] or 0), float(values["mtime"] or 0.0),
            )
        return stored

    def stored_folders_after(self, root_id: str, after: str | None, limit: int) -> list[tuple[str, str]]:
        """The next stored folders of the root after the key ``after``: (key, folder path)."""
        rows = self._execute(_STORED_FOLDERS_AFTER_SQL, {"root_ids": [root_id], "after": after, "limit": limit})
        return [
            (str(values["folder_key"]), os.path.dirname(str(values["sample_path"])))
            for values in (_mapping(row, ("folder_key", "sample_path")) for row in rows)
        ]


def _mapping(row: object, names: tuple[str, ...]) -> Mapping[str, Any]:
    if isinstance(row, Mapping):
        return row
    return dict(zip(names, row))  # type: ignore[arg-type]
