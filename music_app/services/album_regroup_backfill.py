"""The one-time regroup backfill (migration 0444): albums scanned before the current grouping rules are decided
again by the folder rule, the albums that separate or join again are published, and only those are queued for
MusicBrainz matching again.

It runs only from ``scripts/regroup_albums_once.py``, never at startup, on a request or in a watcher pass. The
library's albums go in keyed batches by album id. Each batch is one short transaction under the inventory and
relation publication locks (as the journal replay takes them): the batch's families are decided and stored by
album_separation_postgres, the albums whose parts changed are published by publish_affected_relation_projection,
their matching is queued, and the backfill's row moves its resume point (``last_album_id``) in the same
commit. A stopped run resumes after the last committed batch; a row of the current version with status
'ready' is the completion marker. The dry run reads the same batches and writes nothing.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
import re

# A new version re-runs the backfill once more: raise it only when the grouping rules change again.
VERSION = 1
BATCH_ALBUMS = 250
REASON = "album_regroup_backfill"

_ACTIVE_LIBRARY_SQL = """
    select libraries.id as library_id from app.bootstrap_owners owners
    join library.libraries libraries on libraries.owner_account_id = owners.account_id
    where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
      and libraries.library_kind = 'local'
    limit 1
"""
_STATE_SQL = "select * from library.album_regroup_backfill_state where library_id = %(library_id)s for update"
_ALBUM_COUNT_SQL = "select count(*) as total from library.local_albums where library_id = %(library_id)s"
# A new run, or a run of an older version started again from the beginning; a run of this version resumes.
_START_SQL = """
    insert into library.album_regroup_backfill_state (library_id, version, status, last_album_id, done, total)
    values (%(library_id)s, %(version)s, 'building', 0, 0, %(total)s)
    on conflict (library_id) do update
      set version = excluded.version, status = 'building', last_album_id = 0, done = 0, total = excluded.total,
          updated_at = now()
      where album_regroup_backfill_state.version <> excluded.version
    returning *
"""
_BATCH_SQL = """
    select id from library.local_albums where library_id = %(library_id)s and id > %(after)s order by id limit %(limit)s
"""
# A split's new part albums take later ids, so later batches read them too: the total grows with them, and the
# progress never shows more albums done than in all.
_ADVANCE_SQL = """
    update library.album_regroup_backfill_state
    set last_album_id = %(last_album_id)s, done = done + %(albums)s, total = greatest(total, done + %(albums)s),
        updated_at = now()
    where library_id = %(library_id)s
    returning done, total
"""
_READY_SQL = """
    update library.album_regroup_backfill_state set status = 'ready', updated_at = now()
    where library_id = %(library_id)s
"""
_STORED_PARTS_SQL = """
    select album_key, folder, part_index, part_count, decided_by from library.album_separation_parts
    where library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
"""
_CHANGED_ALBUMS_SQL = """
    select id, artist_id from library.local_albums where library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
"""
# An album with no local artist has its own matching job (0403), queued like the sweep queues one.
_QUEUE_ALBUM_JOBS_SQL = """
    insert into ops.metadata_enrichment_jobs (
      library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
    select %(library_id)s, album_id, 'album', %(job_kind)s, %(reason)s, 'queued', %(now)s, %(now)s, %(now)s
    from unnest(%(album_ids)s::bigint[]) album_id
    on conflict (library_id, local_album_id, job_kind)
      where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
    do nothing
"""


def _name(folder: object) -> str:
    return re.split(r"[\\/]", str(folder or "").rstrip("\\/"))[-1]


def planned_changes(connection, library_id: int, album_ids: Iterable[int],
                    config: Mapping[str, object] | None = None) -> list[dict[str, object]]:
    """How the batch's families would change, nothing written: each family whose stored parts or track places
    the folder rule would change, with its album id, its parts (folder names and track counts) and how many of
    its tracks would move to another album. Two keyed reads: the families' tracks and their stored parts."""
    from music_app.services.album_separation_postgres import _TRACKS_SQL, decide_album_separation, matching_parameters

    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return []
    rows = connection.execute(_TRACKS_SQL, {"library_id": int(library_id), "album_ids": ids,
                                            **matching_parameters(config)}).fetchall()
    tracks_by_album, stored_keys, decided, moves = decide_album_separation(rows)
    stored: dict[str, set[tuple]] = {}
    if stored_keys:
        for row in connection.execute(_STORED_PARTS_SQL, {"library_id": int(library_id),
                                                          "album_keys": stored_keys}).fetchall():
            stored.setdefault(str(row["album_key"]), set()).add(
                (str(row["folder"]), int(row["part_index"]), int(row["part_count"]), str(row["decided_by"])))
    wanted: dict[str, dict[int, list[str]]] = {}
    decided_rows: dict[str, set[tuple]] = {}
    for key, folder, index, count in zip(decided["album_keys"], decided["folders"], decided["indexes"],
                                         decided["counts"]):
        wanted.setdefault(key, {}).setdefault(index, []).append(folder)
        decided_rows.setdefault(key, set()).add((folder, index, count, "folder_rule"))
    moving: dict[str, int] = {}
    family_of = {int(track["track_id"]): key for key, tracks in tracks_by_album.items() for track in tracks}
    for track_id, *_rest in moves:
        moving[family_of[track_id]] = moving.get(family_of[track_id], 0) + 1
    plans = []
    for key, tracks in tracks_by_album.items():
        if decided_rows.get(key, set()) == stored.get(key, set()) and not moving.get(key):
            continue
        base_ids = [int(track["album_id"]) for track in tracks if track["current_key"] == key]
        counts: dict[str, int] = {}
        for track in tracks:
            counts[str(track["folder"])] = counts.get(str(track["folder"]), 0) + 1
        parts = [{"folders": [_name(folder) for folder in sorted(folders)],
                  "tracks": sum(counts.get(folder, 0) for folder in folders)}
                 for _index, folders in sorted(wanted.get(key, {}).items())]
        plans.append({"album_id": min(base_ids) if base_ids else min(int(t["album_id"]) for t in tracks),
                      "album_key": key, "parts": parts, "moving_tracks": moving.get(key, 0)})
    return sorted(plans, key=lambda plan: plan["album_id"])


def describe(plan: Mapping[str, object]) -> str:
    """One line of the dry run for a family that would change."""
    parts = plan["parts"]
    if not parts:
        shape = "becomes one album again"
    else:
        shape = f"splits into {len(parts)} albums: " + "; ".join(
            ", ".join(f'"{folder}"' for folder in part["folders"]) + f" ({part['tracks']} tracks)" for part in parts)
    return f"album {plan['album_id']} {shape}; {plan['moving_tracks']} tracks move"


def _batches(connection, library_id: int, after: int, limit: int):
    while True:
        ids = [int(row["id"]) for row in connection.execute(
            _BATCH_SQL, {"library_id": library_id, "after": after, "limit": limit}).fetchall()]
        if not ids:
            return
        yield ids
        after = ids[-1]


def dry_run(connection, *, report: Callable[[str], None], batch_albums: int = BATCH_ALBUMS,
            config: Mapping[str, object] | None = None) -> dict[str, object]:
    """Every family that would change, batch by batch from the first album, nothing written."""
    library_id = int(connection.execute(_ACTIVE_LIBRARY_SQL).fetchone()["library_id"])
    total = int(connection.execute(_ALBUM_COUNT_SQL, {"library_id": library_id}).fetchone()["total"])
    seen: set[str] = set()
    changed, done = [], 0
    for ids in _batches(connection, library_id, 0, batch_albums):
        for plan in planned_changes(connection, library_id, ids, config):
            if plan["album_key"] not in seen:  # A family whose albums fall in two batches is listed once.
                seen.add(plan["album_key"])
                changed.append(plan)
                report(describe(plan))
        done += len(ids)
        report(f"Read {done} of {total} albums")
    report(f"Albums that would change: {len(changed)}")
    return {"total": total, "changed": changed}


def queue_matching(connection, library_id: int, albums: Iterable[Mapping[str, object]], now: datetime) -> None:
    """Queue MusicBrainz matching for these albums only: their artists' jobs (matching runs per artist) and an
    album job for an album with no local artist, in the caller's transaction."""
    from music_app.services.musicbrainz_release_identity_postgres import (
        _ENQUEUE_ALBUMS, JOB_KIND, _enqueue_params)

    albums = list(albums)
    artist_ids = sorted({int(album["artist_id"]) for album in albums if album.get("artist_id") is not None})
    album_ids = sorted({int(album["id"]) for album in albums if album.get("artist_id") is None})
    if artist_ids:
        connection.execute(_ENQUEUE_ALBUMS, _enqueue_params(reason=REASON, observed_at=now, force=True,
                                                            local_artist_ids=artist_ids))
    if album_ids:
        connection.execute(_QUEUE_ALBUM_JOBS_SQL, {"library_id": library_id, "album_ids": album_ids,
                                                   "job_kind": JOB_KIND, "reason": REASON, "now": now})


def apply(connection, config, *, report: Callable[[str], None], batch_albums: int = BATCH_ALBUMS,
          refresh=None, publish=None, queue=None, now: Callable[[], datetime] | None = None) -> dict[str, object]:
    """Run or resume the backfill. ``connection`` is a connection of its own: each batch commits on it."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.album_separation_postgres import refresh_album_separation_parts
    from music_app.services.scoped_relation_projection import (
        _CONTEXT, _first_row, publish_affected_relation_projection)

    refresh = refresh or refresh_album_separation_parts
    publish = publish or publish_affected_relation_projection
    queue = queue or queue_matching
    now = now or (lambda: datetime.now(timezone.utc))
    changed_total = 0
    while True:
        connection.execute(relations.inventory_publication_advisory_lock_sql())
        connection.execute(relations.relation_projection_advisory_lock_sql())
        context = _first_row(connection.execute(_CONTEXT))
        if context is None:
            raise RuntimeError("The library is not set up yet. Start the app once, then run the backfill.")
        library_id = int(context["library_id"])
        state = connection.execute(_STATE_SQL, {"library_id": library_id}).fetchone()
        if state is None or int(state["version"]) != VERSION:
            total = int(connection.execute(_ALBUM_COUNT_SQL, {"library_id": library_id}).fetchone()["total"])
            state = connection.execute(_START_SQL, {"library_id": library_id, "version": VERSION,
                                                    "total": total}).fetchone()
        if state["status"] == "ready":
            connection.commit()
            report("The regroup backfill already finished; nothing to do.")
            return {"done": int(state["done"]), "total": int(state["total"]), "changed": 0, "ready": True}
        ids = [int(row["id"]) for row in connection.execute(_BATCH_SQL, {
            "library_id": library_id, "after": int(state["last_album_id"]), "limit": batch_albums}).fetchall()]
        if not ids:
            connection.execute(_READY_SQL, {"library_id": library_id})
            connection.commit()
            report(f"Done: {changed_total} albums changed; the backfill is marked ready.")
            return {"done": int(state["done"]), "total": int(state["total"]), "changed": changed_total,
                    "ready": True}
        changed = refresh(connection, library_id, ids, config)
        if changed:
            albums = connection.execute(_CHANGED_ALBUMS_SQL, {"library_id": library_id,
                                                              "album_keys": list(changed)}).fetchall()
            publish(connection, album_ids=sorted(int(album["id"]) for album in albums), album_keys=list(changed),
                    reason=REASON, config=config, context=context)
            queue(connection, library_id, albums, now())
            changed_total += len(changed)
        progress = connection.execute(_ADVANCE_SQL, {"library_id": library_id, "last_album_id": ids[-1],
                                                     "albums": len(ids)}).fetchone()
        connection.commit()
        report(f"Regrouped {int(progress['done'])} of {int(progress['total'])} albums "
               f"({len(changed)} changed in this batch)")
