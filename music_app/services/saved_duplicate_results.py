"""A tag save's own write of the duplicate results it changes (migration 0268).

Gallery and search cards read stored results, so the save stores them before it commits: a
fresh view is then right at once, whether or not an evaluator is free. The journal marks
stay for the Problematic Files items, whose evaluation later rewrites the same rows.

Only the save's affected scope is read. Every album in it gets a row, an explicit
no-duplicate one where nothing changes a card (readers treat that as absent): the row is
what makes an evaluator with an older snapshot fail its write and retry, instead of
overwriting this save.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from music_app.services import problematic_index
from music_app.services.edit_tag_timings import persistence_stage

NO_DUPLICATE = "{}"

# The albums this transaction changed, as the journal's triggers marked them: old and new
# identities, and any stray ownership it moved. None while the results are not ready; their
# backfill and the marks then cover the save.
_CHANGED_ALBUMS_SQL = """
    select marks.library_id, array_agg(marks.album_id order by marks.album_id) as album_ids
    from library.problematic_index_dirty_albums marks
    join library.album_duplicate_results_state state
      on state.library_id = marks.library_id and state.version = %s and state.status = 'ready'
    where marks.marked_xid = pg_current_xact_id() and marks.album_id <> 0
    group by marks.library_id
"""


def _linked(connection: Any, library_id: int, album_ids: list[int]) -> list[int]:
    return sorted({
        int(problematic_index._value(row, "album_id"))
        for row in connection.execute(
            problematic_index._LINKED_ALBUMS_SQL, {"library_id": library_id, "album_ids": album_ids},
        ).fetchall()
    })


def _scope(connection: Any, library_id: int, album_ids: list[int], old_identities: list[str]) -> list[object]:
    return connection.execute(
        problematic_index._SCOPE_SQL,
        {"library_id": library_id, "album_ids": album_ids, "old_identities": old_identities},
    ).fetchall()


def write_saved_duplicate_results(connection: Any, config: Mapping[str, object]) -> None:
    """Store the duplicate results this transaction changed. Call it last before the commit."""
    if not problematic_index._enabled(config):
        return
    value = problematic_index._value
    with persistence_stage("duplicate_results.changed_albums"):
        changed = connection.execute(
            _CHANGED_ALBUMS_SQL, (problematic_index.DUPLICATE_RESULTS_VERSION,),
        ).fetchone()
    if changed is None:
        return
    library_id = int(value(changed, "library_id"))
    # Compiling these reads costs more than running them over a few albums.
    connection.execute("set local jit = off")
    with persistence_stage("duplicate_results.linked_albums"):
        album_ids = _linked(connection, library_id, [int(album_id) for album_id in value(changed, "album_ids")])
    with persistence_stage("duplicate_results.old_identities"):
        old_identities = [
            str(identity)
            for row in connection.execute(
                """select unnest(duplicate_identities) as identity from library.problematic_index_items
                   where library_id = %s and album_id = any(%s::bigint[])""",
                (library_id, album_ids),
            ).fetchall()
            if (identity := value(row, "identity"))
        ]
    import logging as _diag_logging, time as _diag_time  # DIAG-DUP-SCOPE (do not merge)
    _diag_started = _diag_time.perf_counter()
    with persistence_stage("duplicate_results.scope"):
        scope = _scope(connection, library_id, album_ids, old_identities)
        scoped_ids = sorted({int(value(row, "album_id")) for row in scope})
    _diag_scope_ms = (_diag_time.perf_counter() - _diag_started) * 1000
    _diag_log = _diag_logging.getLogger("music_app.diag_dup_scope")
    _diag_log.warning("DIAG-DUP-SCOPE sizes scope_ms=%.1f album_ids=%d old_identities=%d scope=%d pid=%s",
                      _diag_scope_ms, len(album_ids), len(old_identities), len(scope), getattr(getattr(connection, "info", None), "backend_pid", "?"))
    if _diag_scope_ms > 50:
        connection.execute("savepoint diag_dup_scope")
        try:
            plan = connection.execute(
                "explain (analyze, buffers, settings) " + problematic_index._SCOPE_SQL,
                {"library_id": library_id, "album_ids": album_ids, "old_identities": old_identities},
            ).fetchall()
            stats = connection.execute(
                """select relname, n_live_tup, n_mod_since_analyze, last_analyze, last_autoanalyze,
                          last_autovacuum from pg_stat_user_tables
                   where schemaname = 'library' and relname in
                     ('local_track_files', 'local_tracks', 'problematic_index_items', 'album_duplicate_results')"""
            ).fetchall()
            backend = connection.execute(
                "select backend_start, now() - backend_start as age, xact_start from pg_stat_activity where pid = pg_backend_pid()"
            ).fetchall()
            active = connection.execute(
                """select backend_type, state, wait_event_type, wait_event, left(query, 120) as query
                   from pg_stat_activity where pid <> pg_backend_pid() and state is distinct from 'idle'"""
            ).fetchall()
        finally:
            connection.execute("rollback to savepoint diag_dup_scope")
        _diag_log.warning("DIAG-DUP-SCOPE slow album_ids=%s old_identities=%s PLAN %s STATS %s ACTIVE %s BACKEND %s",
                          album_ids, old_identities,
                          " | ".join(str(list(row.values())[0] if hasattr(row, "values") else row[0]) for row in plan),
                          [dict(row) if hasattr(row, "keys") else tuple(row) for row in stats],
                          [dict(row) if hasattr(row, "keys") else tuple(row) for row in active],
                          [dict(row) if hasattr(row, "keys") else tuple(row) for row in backend])
    with persistence_stage("duplicate_results.candidates"):
        # An album pulled in as a peer may have peers of its own, through another identity
        # or a stray link: its result needs those as candidates, though they need no rewrite.
        known = set(old_identities)
        further = set()
        for row in scope:
            identities = set(value(row, "identities") or [])
            (known if int(value(row, "album_id")) in album_ids else further).update(identities)
        peers = _linked(connection, library_id, scoped_ids)
        candidate_ids = scoped_ids
        if further - known or set(peers) - set(scoped_ids):
            candidate_ids = sorted({*scoped_ids, *peers, *(
                int(value(row, "album_id")) for row in _scope(connection, library_id, peers, [])
            )})

    browse = problematic_index._browse()
    albums = {str(key): int(value(row, "album_id")) for row in scope if (key := value(row, "album_key"))}
    results = browse.PostgresLibraryBrowseRepository(dict(config)).compute_duplicate_results_for_album_keys(
        connection, albums, candidate_album_ids=candidate_ids,
    ) if albums else {}
    # An album this save emptied keeps a row under no key, for the same reason.
    rows = {
        album_id: {"library_id": library_id, "album_id": album_id, "album_key": "",
                   "result": NO_DUPLICATE, "linked_album_ids": []}
        for album_id in scoped_ids
    }
    for key, album_id in albums.items():
        rows[album_id]["album_key"] = key
        if key in results:
            rows[album_id].update(
                result=browse.encode_duplicate_result(results[key]),
                linked_album_ids=results[key]["_linked_album_ids"],
            )
    with persistence_stage("duplicate_results.write"):
        # In album order, as the evaluators write, so the two cannot deadlock.
        connection.cursor().executemany(
            problematic_index._DUPLICATE_RESULT_SQL, [rows[album_id] for album_id in scoped_ids],
        )
