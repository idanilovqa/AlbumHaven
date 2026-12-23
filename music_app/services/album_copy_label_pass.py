"""The one-time copy label pass (migration 0464, section 4): files a folder of their own album's songs holds, stored
with "Duplicate track outside album folder" before such a folder counted as the album's copy, lose the label.

A publication labels its albums under the current rule (album_local_membership); this pass is for the albums no
publication has touched since. It runs only from ``scripts/relabel_album_copies_once.py``, never at startup, on a
request or in a watcher pass. It reads only labelled files, by file id on the sparse 0112 index, in keyed batches;
for each batch it reads the files of the batch's albums and of the labelled files' folders (0088), decides them
with ``rejected_local_album_paths`` and clears the label from the files the old rule labels on that context and the
current rule doesn't. It never writes
another label: a file the rule now leaves unlabelled sits in a folder of its album's songs alone, where neither
the loose-track rule nor the missing-tag rule gives one. The cleared albums are marked for the Problematic Files
index and published; the pass's row moves its resume point in the same commit. A stopped run resumes after the
last committed batch; a row of the current version with status 'ready' is the completion marker.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json

from music_app.services.album_local_membership import physical_album_folder_sql, rejected_local_album_paths

# A new version runs the pass once more: raise it only when the copy rule changes again.
VERSION = 1
BATCH_FILES = 500
REASON = "album_copy_label_pass"
LABEL = "Duplicate track outside album folder"

_LABEL_PATH = "'{scan_cache,file_entry,local_album_membership_problem}'"
_STATE_SQL = "select * from library.album_copy_label_pass where library_id = %(library_id)s for update"
# The labelled files, by id on the sparse 0112 index (its predicate repeated so the planner can use it).
_LABELLED = f"""
    files.scan_cache_stale is false
    and nullif(files.metadata #>> {_LABEL_PATH}, '') is not null
    and files.metadata #>> {_LABEL_PATH} = %(label)s
"""
_TOTAL_SQL = f"""
    select count(*) as total from library.local_track_files files
    join library.library_roots roots on roots.id = files.library_root_id and roots.library_id = %(library_id)s
    where {_LABELLED}
"""
_START_SQL = """
    insert into library.album_copy_label_pass as pass (library_id, version, status, last_file_id, done, cleared, total)
    values (%(library_id)s, %(version)s, 'building', 0, 0, 0, %(total)s)
    on conflict (library_id) do update
      set version = excluded.version, status = 'building', last_file_id = 0, done = 0, cleared = 0,
          total = excluded.total, updated_at = now()
      where pass.version <> excluded.version
    returning *
"""
_BATCH_SQL = f"""
    select files.id, files.private_path, tracks.album_id
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = %(library_id)s
    where files.id > %(after)s and {_LABELLED}
    order by files.id limit %(limit)s
"""
_FOLDER = physical_album_folder_sql("files.private_path")
_NEIGHBOUR_FOLDER = physical_album_folder_sql("neighbours.private_path")
# The batch's albums' files and the files of the labelled files' folders, with their stored scan entries.
_CONTEXT_SQL = f"""
    with labelled_folders as materialized (
      select distinct files.library_root_id, {_FOLDER} as folder
      from library.local_track_files files where files.id = any(%(file_ids)s)
    ),
    context as materialized (
      select files.id from library.local_tracks tracks
      join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
      where tracks.library_id = %(library_id)s and tracks.album_id = any(%(album_ids)s)
      union
      select neighbours.id from labelled_folders
      join library.local_track_files neighbours
        on neighbours.library_root_id = labelled_folders.library_root_id
       and neighbours.scan_cache_stale is false
       and {_NEIGHBOUR_FOLDER} = labelled_folders.folder
    )
    select files.private_path, files.library_root_id, files.metadata #> '{{scan_cache,file_entry}}' as entry
    from context join library.local_track_files files on files.id = context.id
"""
_CLEAR_SQL = f"""
    update library.local_track_files files
    set metadata = files.metadata #- {_LABEL_PATH}
    where files.id = any(%(file_ids)s) and files.metadata #>> {_LABEL_PATH} = %(label)s
"""
_MARK_SQL = """
    select library.mark_problematic_album_dirty(%(library_id)s, album_id)
    from unnest(%(album_ids)s::bigint[]) album_id
"""
_ALBUM_KEYS_SQL = "select album_key from library.local_albums where id = any(%(album_ids)s)"
_ADVANCE_SQL = """
    update library.album_copy_label_pass
    set last_file_id = %(last_file_id)s, done = done + %(files)s, cleared = cleared + %(cleared)s, updated_at = now()
    where library_id = %(library_id)s
"""
_READY_SQL = """
    update library.album_copy_label_pass set status = 'ready', updated_at = now() where library_id = %(library_id)s
"""


def _entries(rows) -> list[dict[str, object]]:
    entries = []
    for row in rows:
        stored = row["entry"]
        stored = json.loads(stored) if isinstance(stored, str) else dict(stored or {})
        entries.append({**stored, "path": row["private_path"], "library_root_id": row["library_root_id"]})
    return entries


def apply(connection, config, *, report: Callable[[str], None], batch_files: int = BATCH_FILES,
          publish=None) -> dict[str, object]:
    """Run or resume the pass. ``connection`` is a connection of its own: each batch commits on it."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.scoped_relation_projection import (
        _CONTEXT, _first_row, publish_affected_relation_projection)

    publish = publish or publish_affected_relation_projection
    read_albums: set[int] = set()
    while True:
        connection.execute(relations.inventory_publication_advisory_lock_sql())
        connection.execute(relations.relation_projection_advisory_lock_sql())
        context = _first_row(connection.execute(_CONTEXT))
        if context is None:
            raise RuntimeError("The library is not set up yet. Start the app once, then run the pass.")
        library_id = int(context["library_id"])
        state = connection.execute(_STATE_SQL, {"library_id": library_id}).fetchone()
        if state is None or int(state["version"]) != VERSION:
            total = int(connection.execute(_TOTAL_SQL, {"library_id": library_id, "label": LABEL}).fetchone()["total"])
            state = connection.execute(_START_SQL, {"library_id": library_id, "version": VERSION,
                                                    "total": total}).fetchone()
        result = {"done": int(state["done"]), "total": int(state["total"]), "cleared": int(state["cleared"]),
                  "read_albums": read_albums}
        if state["status"] == "ready":
            connection.commit()
            report("The copy label pass already finished; nothing to do.")
            return {**result, "ready": True}
        batch = connection.execute(_BATCH_SQL, {"library_id": library_id, "after": int(state["last_file_id"]),
                                                "label": LABEL, "limit": batch_files}).fetchall()
        if not batch:
            connection.execute(_READY_SQL, {"library_id": library_id})
            connection.commit()
            report(f"Done: {result['cleared']} files are their album's copy again; the pass is marked ready.")
            return {**result, "ready": True}
        file_ids = [int(row["id"]) for row in batch]
        album_ids = sorted({int(row["album_id"]) for row in batch})
        read_albums.update(album_ids)
        rows = connection.execute(_CONTEXT_SQL, {"library_id": library_id, "file_ids": file_ids,
                                                 "album_ids": album_ids}).fetchall()
        # Only a file the old rule labels on this context and the new one doesn't: a label this context can't
        # explain (its fuller copy in another album row) stays.
        entries = _entries(rows)
        before = rejected_local_album_paths(entries, own_folder_copies=False)
        labels = rejected_local_album_paths(entries)
        unlabelled = [row for row in batch if before.get(str(row["private_path"])) == LABEL
                      and labels.get(str(row["private_path"])) != LABEL]
        if unlabelled:
            cleared_albums = sorted({int(row["album_id"]) for row in unlabelled})
            connection.execute(_CLEAR_SQL, {"file_ids": [int(row["id"]) for row in unlabelled], "label": LABEL})
            connection.execute(_MARK_SQL, {"library_id": library_id, "album_ids": cleared_albums})
            keys = [row["album_key"] for row in connection.execute(
                _ALBUM_KEYS_SQL, {"album_ids": cleared_albums}).fetchall()]
            publish(connection, album_ids=cleared_albums, album_keys=keys, reason=REASON, config=config,
                    context=context)
        connection.execute(_ADVANCE_SQL, {"library_id": library_id, "last_file_id": file_ids[-1],
                                          "files": len(batch), "cleared": len(unlabelled)})
        connection.commit()
        report(f"Checked {int(state['done']) + len(batch)} of {int(state['total'])} labelled files "
               f"({len(unlabelled)} cleared in this batch)")
