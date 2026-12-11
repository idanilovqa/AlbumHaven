"""Loose Tracks kept one row per track (freeze guard case 64; migration 0295).

Triggers mark the tracks a write may have changed. A drain rebuilds only those tracks' rows and deletes the
rows of tracks that are no longer loose. A read returns the stored rows and never builds the store. Only the
start-up preparation, a builder change or an owner rebuild builds it whole.

A row stores the loader's raw candidate rows for the track's files, for every root and uncapped. The read
applies what may change without a mark: root activity, the loader's cap in its exact order, and the relation
alias maps (canonical artist names).

The build commits its rows in keyed batches while its state stays "building", so a read can show the rows
stored so far (owner, 2026-11-22: "If at least one loose track is already indexed let that page show it").
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterable, Mapping
from typing import Any

# 3: rows keep every artist scope key the matcher tests (0300), so a selected artist reads only its own rows.
# 4: rows keep the text the search matcher tests (0318), so a search answer finds its loose matches by index.
# 5: each listed file keeps its section and sort key (0373), so the library-wide page reads one keyset page.
BUILDER_VERSION = 5
# Files a library-wide Loose Tracks page lists (0373): a page reads at most this many plus one per active root
# and category, at any store size.
LIST_PAGE_SIZE = 50
# A read drains inline only while this few tracks wait; more wait for the background drain.
INLINE_DRAIN_LIMIT = 50
DRAIN_BATCH = 500
# Tracks a build loads and commits at a time (keyed, like a drain).
BUILD_BATCH = 500
FAILED_BUILD_RETRY_SECONDS = 300

_LOGGER = logging.getLogger("music_app")
_PREPARE_LOCK = threading.Lock()
_BUSY_RECHECK_SECONDS = 1.0
# Held by a transaction that stays open for the whole build, on a connection of its own: the "building"
# state's owner across processes. It ends with that transaction, however the build ends. Known cost: that
# open transaction pins the database's xmin horizon (vacuum keeps dead rows) for the build's duration,
# about 14 s at production calibration, and only on the one-time build or a builder-version change. A
# session lock would need a session_connection lease, which the store's own-connection contract forbids.
_BUILD_LOCK_SQL = "select pg_try_advisory_xact_lock(hashtextextended('album-haven.loose-track-store.build', 0)) as held"

_LIBRARY_SQL = """(
  select libraries.id
  from app.bootstrap_owners owners
  join library.libraries libraries
    on libraries.owner_account_id = owners.account_id
   and libraries.name = 'Local Library'
   and libraries.library_kind = 'local'
  where owners.owner_key = 'local-bootstrap-owner'
  limit 1)"""


def load_state(connection: Any) -> dict[str, object] | None:
    row = connection.execute(
        f"""select builder_version, status, error, retry_after, built_at, progress_done, progress_total,
              progress_after, build_started_at, build_horizon
            from library.non_album_track_store_state where library_id = {_LIBRARY_SQL}"""
    ).fetchone()
    return dict(row) if row else None


def preparation(state: Mapping[str, object] | None) -> dict[str, int] | None:
    """How far the one-time build has come while the page waits for it: no store or a builder change has not
    started it yet (0%), or its committed batches so far. None once ready, and for a failed build (it says so)."""
    if state and state.get("status") == "building":
        total = int(state.get("progress_total") or 0)
        return {"percent": min(100, int(state.get("progress_done") or 0) * 100 // total) if total else 0}
    if is_ready(state) or (state and state.get("status") == "failed"):
        return None
    return {"percent": 0}


def is_ready(state: Mapping[str, object] | None) -> bool:
    return bool(state) and state.get("status") == "ready" and state.get("builder_version") == BUILDER_VERSION


def waiting_marks(connection: Any, *, at_most: int) -> int:
    row = connection.execute(
        f"""select count(*) as waiting from (
              select 1 from library.non_album_track_marks
              where library_id = {_LIBRARY_SQL} limit %(at_most)s) waiting""",
        {"at_most": at_most},
    ).fetchone()
    return int(dict(row)["waiting"])


def marked_track_ids(connection: Any, *, at_most: int) -> list[int]:
    """The tracks waiting for the drain, at most ``at_most`` of them, by key."""
    return [int(dict(row)["track_id"]) for row in connection.execute(
        f"""select track_id from library.non_album_track_marks
            where library_id = {_LIBRARY_SQL} order by track_id limit %(at_most)s""",
        {"at_most": at_most},
    ).fetchall()]


def _jsonable(value: object) -> object:
    return json.loads(json.dumps(value, default=str))


def _stored_file(candidate: Mapping[str, object]) -> dict[str, object]:
    """A candidate row as the loader returned it, with its sort key in the loader's exact order, and its section
    and sort key on the library-wide page, which 0373's trigger lists (null when the page would not list it)."""
    from music_app.services.library_browse_postgres import non_album_list_fields

    stored = _jsonable(dict(candidate))
    listed = non_album_list_fields(candidate)
    stored["_list"] = _jsonable(listed) if listed and listed["root_id"] else None
    stored["_order"] = [
        str(candidate.get("artist_sort_name") or "") or str(candidate.get("artist_name") or ""),
        candidate.get("track_title"),
        candidate.get("private_path"),
        int(candidate.get("track_file_id") or 0),
    ]
    return stored


def _rows_by_track(candidates: Iterable[Mapping[str, object]]) -> dict[int, dict[str, object]]:
    tracks: dict[int, dict[str, object]] = {}
    for candidate in candidates:
        track_id = int(candidate.get("track_id") or 0)
        if track_id:
            tracks.setdefault(track_id, {"files": []})["files"].append(_stored_file(candidate))
    return tracks


def _load_candidates(inventory: Any, connection: Any, track_ids: Iterable[int] | None = None) -> list[dict[str, object]]:
    if connection is None:  # the loader would lease a connection of its own, once per batch
        raise TypeError("A Loose Tracks store batch loads on its caller's connection; none was given.")
    return inventory.load_non_album_candidates(
        track_ids=track_ids, connection=connection, all_roots=True, unlimited=True,
    )


def scope_keys(candidates: Iterable[Mapping[str, object]]) -> list[str]:
    """Every key the artist scope can match a track's files on (non_album_scope_keys, the matcher's own):
    each file's artist and album artist, and each folder of its path. Alias-derived names are not stored;
    the read expands the selected family through the aliases instead."""
    from music_app.services.library_browse_postgres import (
        _non_album_entry_from_inventory_candidate,
        non_album_scope_keys,
    )

    keys: set[str] = set()
    for candidate in candidates:
        entry = _non_album_entry_from_inventory_candidate(candidate)
        keys |= non_album_scope_keys(
            (entry.get("artist"), entry.get("album_artist")),
            candidate.get("relative_path") or candidate.get("private_path"),
        )
    return sorted(keys)


def _pending_override_sql() -> str:
    from music_app.services.rule_state_postgres import pending_exception_override_payload_sql

    return pending_exception_override_payload_sql("track_rows.library_id", "(stored.value ->> 'private_path')")


_PENDING_OVERRIDE_SQL = _pending_override_sql()


def _with_pending_override(row: Mapping[str, object]) -> dict[str, object]:
    """A stored candidate with the override a held publication kept back laid over it, as the loader would
    read it once the drain stores it: a reload shows the new exception at once."""
    candidate = dict(row["candidate"])
    pending = row.get("pending_override")
    if not isinstance(pending, Mapping):
        return candidate
    stored = candidate.get("exception_override_payload")
    payload = {**(stored if isinstance(stored, Mapping) else {}), **pending}
    candidate.update(
        exception_override_payload=payload,
        # As the loader derives it: the payload's trimmed value, null when blank.
        exception_type=str(payload.get("exception_type") or "").strip() or None,
        custom_collection_name=payload.get("custom_collection_name"),
        exception_override_present=True,
    )
    return candidate


def read_scoped_candidates(connection: Any, keys: Iterable[str], *, limit: int) -> list[dict[str, object]]:
    """Active roots' stored candidate rows of the tracks whose scope keys meet ``keys`` (the 0300 index)."""
    rows = connection.execute(
        f"""select stored.value as candidate, {_PENDING_OVERRIDE_SQL} as pending_override
            from library.non_album_track_rows track_rows
            cross join lateral jsonb_array_elements(track_rows.track -> 'files') as stored(value)
            join library.library_roots roots
              on roots.id = (stored.value ->> 'root_id')::bigint and roots.is_active is true
            where track_rows.library_id = {_LIBRARY_SQL} and track_rows.scope_keys && %(keys)s::text[]
            order by stored.value -> '_order' ->> 0, stored.value -> '_order' ->> 1,
              stored.value -> '_order' ->> 2, (stored.value -> '_order' ->> 3)::bigint
            limit %(limit)s""",
        {"keys": sorted(set(keys)), "limit": int(limit)},
    ).fetchall()
    return [_with_pending_override(dict(row)) for row in rows]


def read_candidates(connection: Any, *, limit: int) -> list[dict[str, object]]:
    """Active roots' stored candidate rows, in the loader's order, capped as the loader caps them."""
    rows = connection.execute(
        f"""select stored.value as candidate, {_PENDING_OVERRIDE_SQL} as pending_override
            from library.non_album_track_rows track_rows
            cross join lateral jsonb_array_elements(track_rows.track -> 'files') as stored(value)
            join library.library_roots roots
              on roots.id = (stored.value ->> 'root_id')::bigint and roots.is_active is true
            where track_rows.library_id = {_LIBRARY_SQL}
            order by stored.value -> '_order' ->> 0, stored.value -> '_order' ->> 1,
              stored.value -> '_order' ->> 2, (stored.value -> '_order' ->> 3)::bigint
            limit %(limit)s""",
        {"limit": int(limit)},
    ).fetchall()
    return [_with_pending_override(dict(row)) for row in rows]


# A listed file's place on the page (0373): its section, then its sort key and identity.
LIST_SECTION_COLUMNS = ("section_rank", "section_type", "section_collection")
LIST_KEY_COLUMNS = (*LIST_SECTION_COLUMNS, "sort_artist", "sort_year", "sort_title", "track_id", "file_index")
_LIST_PARTITIONS_SQL = """library.library_roots roots
            cross join unnest(%(categories)s::text[]) as categories(category)"""


def _list_order_sql(alias: str) -> str:
    return ", ".join(f"{alias}.{column}" for column in LIST_KEY_COLUMNS)


def _list_pending_override_sql() -> str:
    from music_app.services.rule_state_postgres import pending_exception_override_payload_sql

    return pending_exception_override_payload_sql("page.library_id", "(page.candidate ->> 'private_path')")


_LIST_PENDING_OVERRIDE_SQL = _list_pending_override_sql()


def read_list_sections(connection: Any, categories: Iterable[str]) -> list[dict[str, object]]:
    """The library-wide page's sections in page order, each with its file count and length, read by key from the
    0373 counts of the active roots in ``categories``: never from the listed rows."""
    return [dict(row) for row in connection.execute(
        f"""select counts.section_rank, counts.section_type, counts.section_collection,
              sum(counts.file_count)::bigint as file_count, sum(counts.duration_seconds) as duration_seconds
            from {_LIST_PARTITIONS_SQL}
            join library.loose_track_list_counts counts
              on counts.library_id = roots.library_id and counts.root_id = roots.id
             and counts.category = categories.category
            where roots.library_id = {_LIBRARY_SQL} and roots.is_active is true
            group by counts.section_rank, counts.section_type, counts.section_collection
            having sum(counts.file_count) > 0
            order by counts.section_rank, counts.section_type, counts.section_collection""",
        {"categories": sorted(set(categories))},
    ).fetchall()]


def read_list_page(
    connection: Any,
    categories: Iterable[str],
    *,
    section: tuple[object, ...] | None = None,
    after: tuple[object, ...] | None = None,
    limit: int,
) -> list[dict[str, object]]:
    """Up to ``limit`` listed files of the active roots in ``categories`` in page order (0373), after the key
    ``after``, only of ``section`` when given. Each active root and category is read by its own keyset index
    range, at most ``limit`` rows: a page never reads the rows it does not return, at any store size."""
    conditions = []
    params: dict[str, object] = {"categories": sorted(set(categories)), "limit": int(limit)}
    compared = LIST_KEY_COLUMNS
    if section is not None:
        conditions.append("(listed.section_rank, listed.section_type, listed.section_collection)"
                          " = (%(section_rank)s::smallint, %(section_type)s, %(section_collection)s)")
        params.update(zip(LIST_SECTION_COLUMNS, section))
        compared = LIST_KEY_COLUMNS[len(LIST_SECTION_COLUMNS):]
    if after is not None:
        conditions.append(
            "(" + ", ".join(f"listed.{column}" for column in compared) + ") > ("
            + ", ".join(f"%(after_{column})s" for column in compared) + ")"
        )
        params.update({f"after_{column}": value for column, value in zip(compared, after[-len(compared):])})
    where = "".join(f" and {condition}" for condition in conditions)
    rows = connection.execute(
        f"""select page.*, {_LIST_PENDING_OVERRIDE_SQL} as pending_override
            from (
              select listed.*
              from {_LIST_PARTITIONS_SQL}
              cross join lateral (
                select * from library.loose_track_list_rows listed
                where listed.library_id = roots.library_id and listed.root_id = roots.id
                  and listed.category = categories.category{where}
                order by {_list_order_sql("listed")}
                limit %(limit)s) listed
              where roots.library_id = {_LIBRARY_SQL} and roots.is_active is true
              order by {_list_order_sql("listed")}
              limit %(limit)s) page
            order by {_list_order_sql("page")}""",
        params,
    ).fetchall()
    return [
        {"candidate": _with_pending_override(dict(row)), "key": tuple(row[column] for column in LIST_KEY_COLUMNS)}
        for row in rows
    ]


def read_search_candidates(
    connection: Any,
    *,
    folded_pattern: str,
    plain_pattern: str,
    artist_keys: Iterable[str],
    limit: int,
) -> tuple[list[dict[str, object]], bool]:
    """Active roots' stored candidate rows of at most ``limit`` tracks whose stored search text (the 0318 indexes)
    or artist scope keys (the 0300 index) can meet a search, and whether more tracks can. The caller's matcher
    decides which of them match."""
    rows = [dict(row) for row in connection.execute(
        f"""select track_rows.track_id,
              coalesce(jsonb_agg(stored.value) filter (where roots.id is not null), '[]'::jsonb) as files
            from (
              select track_id, track from library.non_album_track_rows
              where library_id = {_LIBRARY_SQL}
                and (search_folded like %(folded)s or search_plain like %(plain)s
                     or scope_keys && %(keys)s::text[])
              order by track_id limit %(limit)s) track_rows
            cross join lateral jsonb_array_elements(track_rows.track -> 'files') as stored(value)
            left join library.library_roots roots
              on roots.id = (stored.value ->> 'root_id')::bigint and roots.is_active is true
            group by track_rows.track_id""",
        {"folded": folded_pattern, "plain": plain_pattern, "keys": sorted(set(artist_keys)), "limit": int(limit) + 1},
    ).fetchall()]
    more = len(rows) > int(limit)
    tracks = sorted(rows, key=lambda row: int(row["track_id"]))[: int(limit)]
    return [dict(candidate) for row in tracks for candidate in row["files"]], more


def _write_rows(connection: Any, rows: Mapping[int, Mapping[str, object]]) -> None:
    if not rows:
        return
    from music_app.services.library_browse_postgres import non_album_search_text

    items = []
    # Written in track_id order, so concurrent drains lock rows in one order.
    for track_id in sorted(rows):
        files = rows[track_id]["files"]
        search_folded, search_plain = non_album_search_text(files)
        items.append({
            "track_id": track_id, "track": rows[track_id], "scope_keys": scope_keys(files),
            "search_folded": search_folded, "search_plain": search_plain,
        })
    connection.execute(
        f"""insert into library.non_album_track_rows
              (library_id, track_id, track, scope_keys, search_folded, search_plain, updated_at)
            select {_LIBRARY_SQL}, (item ->> 'track_id')::bigint, item -> 'track',
              array(select jsonb_array_elements_text(item -> 'scope_keys')),
              item ->> 'search_folded', item ->> 'search_plain', now()
            from jsonb_array_elements(%(rows)s::jsonb) as rows(item)
            on conflict (library_id, track_id) do update
              set track = excluded.track, scope_keys = excluded.scope_keys,
                search_folded = excluded.search_folded, search_plain = excluded.search_plain, updated_at = now()""",
        {"rows": json.dumps(items)},
    )


def _delete_rows(connection: Any, track_ids: list[int]) -> None:
    """Delete the rows of tracks that are no longer loose (or gone)."""
    if not track_ids:
        return
    # Locked in track_id order, as rows are written, so two writers never wait on each other in a cycle.
    connection.execute(
        f"""delete from library.non_album_track_rows track_rows
            using (select library_id, track_id from library.non_album_track_rows
                   where library_id = {_LIBRARY_SQL} and track_id = any(%(track_ids)s::bigint[])
                   order by track_id for update) locked
            where track_rows.library_id = locked.library_id and track_rows.track_id = locked.track_id""",
        {"track_ids": track_ids},
    )


def drain(inventory: Any, connection: Any, *, limit: int = DRAIN_BATCH) -> int:
    """Rebuild the rows of up to ``limit`` marked tracks; return how many marks were cleared."""
    # Claimed in this transaction; a concurrent drain skips them and takes others. Only while no build runs, in
    # any instance: the build key held shared to the commit keeps a build (exclusive) from starting meanwhile,
    # whose `updated_at < build_started` sweep would delete rows this drain writes. A running build drains the
    # marks itself afterwards.
    marks = [dict(row) for row in connection.execute(
        f"""with build_idle as materialized (
              select pg_try_advisory_xact_lock_shared(hashtextextended('album-haven.loose-track-store.build', 0))
                as held)
            select marks.track_id, marks.marked_xid::text as marked_xid
            from build_idle, library.non_album_track_marks marks
            where build_idle.held and marks.library_id = {_LIBRARY_SQL} order by marks.track_id limit %(limit)s
            for update of marks skip locked""",
        {"limit": int(limit)},
    ).fetchall()]
    if not marks:
        return 0
    track_ids = [int(mark["track_id"]) for mark in marks]
    rows = _rows_by_track(_load_candidates(inventory, connection, track_ids))
    _write_rows(connection, rows)
    _delete_rows(connection, sorted(set(track_ids) - set(rows)))
    # Only the marks read here: a track marked again meanwhile keeps its newer mark.
    cleared = connection.execute(
        f"""delete from library.non_album_track_marks marks
            using unnest(%(track_ids)s::bigint[], %(xids)s::text[]) as read(track_id, marked_xid)
            where marks.library_id = {_LIBRARY_SQL} and marks.track_id = read.track_id
              and marks.marked_xid = read.marked_xid::xid8
            returning marks.track_id""",
        {"track_ids": track_ids, "xids": [mark["marked_xid"] for mark in marks]},
    ).fetchall()
    return len(cleared)


def _set_state(connection: Any, status: str, *, error: str | None = None, retry_seconds: int | None = None) -> None:
    # A new build starts its progress again; ready and failed keep the last one (nothing reads it then).
    connection.execute(
        f"""insert into library.non_album_track_store_state
              (library_id, builder_version, status, error, retry_after, built_at, updated_at)
            select {_LIBRARY_SQL}, %(version)s, %(status)s, %(error)s,
              case when %(retry)s::int is null then null else now() + %(retry)s::int * interval '1 second' end,
              case when %(status)s = 'ready' then now() end, now()
            on conflict (library_id) do update set builder_version = excluded.builder_version,
              status = excluded.status, error = excluded.error, retry_after = excluded.retry_after,
              built_at = coalesce(excluded.built_at, library.non_album_track_store_state.built_at),
              progress_done = case when excluded.status = 'building' then null
                else library.non_album_track_store_state.progress_done end,
              progress_total = case when excluded.status = 'building' then null
                else library.non_album_track_store_state.progress_total end,
              progress_after = case when excluded.status = 'building' then null
                else library.non_album_track_store_state.progress_after end,
              build_started_at = case when excluded.status = 'building' then null
                else library.non_album_track_store_state.build_started_at end,
              build_horizon = case when excluded.status = 'building' then null
                else library.non_album_track_store_state.build_horizon end,
              updated_at = now()""",
        {"version": BUILDER_VERSION, "status": status, "error": error, "retry": retry_seconds},
    )


def _set_progress(connection: Any, done: int, total: int, after: int) -> None:
    """Committed with the batch it counts, so a reader never sees progress ahead of the stored rows, and a build
    stopped by a restart continues after the last track id it committed."""
    connection.execute(
        f"""update library.non_album_track_store_state
            set progress_done = %(done)s, progress_total = %(total)s, progress_after = %(after)s
            where library_id = {_LIBRARY_SQL}""",
        {"done": done, "total": total, "after": after},
    )


def _resumable(state: Mapping[str, object] | None) -> bool:
    """A build of this builder version that a restart stopped after it recorded where it started."""
    return (
        bool(state) and state.get("status") == "building" and state.get("builder_version") == BUILDER_VERSION
        and state.get("build_started_at") is not None and state.get("build_horizon") is not None
    )


def _seconds_until_retry(state: Mapping[str, object] | None) -> float | None:
    """How long a failed build still waits for its retry (0 once due); None when the store is not failed."""
    if not state or state.get("status") != "failed":
        return None
    from datetime import datetime, timezone

    retry_after = state.get("retry_after")
    return 0.0 if retry_after is None else max(0.0, (retry_after - datetime.now(timezone.utc)).total_seconds())


def needs_build(state: Mapping[str, object] | None) -> bool:
    """Start-up preparation: no store, a builder change, or a failed build whose retry time has come."""
    if not state or state.get("builder_version") != BUILDER_VERSION:
        return True
    if state.get("status") == "building":
        return True  # a build a restart stopped continues; a running one holds the build lock
    return _seconds_until_retry(state) == 0.0


def build(inventory: Any, connect: Any, *, progress=None) -> int | None:
    """Build every row once (start-up, builder change or owner rebuild); return the tracks written, or None
    while another process holds the build (its "building" state is then not an interrupted build)."""
    with connect() as owner:
        if not dict(owner.execute(_BUILD_LOCK_SQL).fetchone())["held"]:
            return None
        return _build_rows(inventory, connect, progress=progress)


def _build_rows(inventory: Any, connect: Any, *, progress=None) -> int:
    import time

    report = progress or (lambda stage, **values: _LOGGER.info("Loose Tracks store: %s %s", stage, values))
    started = time.monotonic()
    with connect() as connection:
        state = load_state(connection)
        resume = _resumable(state)
        if not resume:
            _set_state(connection, "building")
        connection.commit()
    try:
        with connect() as connection:
            # Marks committed before this snapshot are covered by the batches; later ones stay for the drain.
            # Rows a batch does not touch keep their older updated_at and are removed at the end, so readers
            # see the earlier list replaced gradually, never emptied (6.5). A retry builds over what is there.
            # A resumed build keeps its first start's horizon and start time, so both rules hold for it too.
            if resume:
                horizon, build_started = state["build_horizon"], state["build_started_at"]
                total, done, after = (int(state.get(key) or 0) for key in ("progress_total", "progress_done",
                                                                           "progress_after"))
                report("resuming", done=done, total=total)
            else:
                started_row = dict(connection.execute(
                    """select pg_snapshot_xmin(pg_current_snapshot())::text as horizon,
                          clock_timestamp() as build_started"""
                ).fetchone())
                horizon, build_started = started_row["horizon"], started_row["build_started"]
                # Only tracks that may be loose are read (owner, 2026-11-29), never every track.
                total = inventory.count_non_album_candidate_tracks(connection=connection)
                done = after = 0
                connection.execute(
                    f"""update library.non_album_track_store_state
                        set build_started_at = %(started)s, build_horizon = %(horizon)s
                        where library_id = {_LIBRARY_SQL}""",
                    {"started": build_started, "horizon": horizon},
                )
                _set_progress(connection, 0, total, 0)
                report("reading", total=total)
            connection.commit()
            written = 0
            while True:
                # Keyed batches of candidate tracks in id order: each loads and commits only its own tracks.
                track_ids = inventory.load_non_album_candidate_track_ids(
                    connection=connection, after=after, limit=BUILD_BATCH)
                if not track_ids:
                    break
                rows = _rows_by_track(_load_candidates(inventory, connection, track_ids))
                _write_rows(connection, rows)
                _delete_rows(connection, sorted(set(track_ids) - set(rows)))
                after, done, written = track_ids[-1], done + len(track_ids), written + len(rows)
                _set_progress(connection, done, max(total, done), after)
                connection.commit()
                report("batch", done=done, total=max(total, done), tracks=written)
            # Rows no batch touched belong to tracks that are gone.
            connection.execute(
                f"""delete from library.non_album_track_rows
                    where library_id = {_LIBRARY_SQL} and updated_at < %(build_started)s""",
                {"build_started": build_started},
            )
            connection.execute(
                f"""delete from library.non_album_track_marks
                    where library_id = {_LIBRARY_SQL} and marked_xid < %(horizon)s::xid8""",
                {"horizon": horizon},
            )
            _set_state(connection, "ready")
            connection.commit()
        # The phase 2 dry run reads this duration to decide whether "preparing" needs a progress line.
        report("ready", tracks=written, seconds=round(time.monotonic() - started, 1))
        return written
    except Exception as error:
        _LOGGER.exception("Loose Tracks store build failed; it is retried after its own backoff.")
        with connect() as connection:
            _set_state(connection, "failed", error=str(error)[:500], retry_seconds=FAILED_BUILD_RETRY_SECONDS)
            connection.commit()
        raise


class LooseTrackStoreOwner:
    """The start-up owner: prepares the store once in the background, then re-runs ``prepare`` when a failed
    build's retry time has come. That time comes from its own ``prepare``; it waits on a timer, never on a read,
    and with nothing failed it only waits on its stop event, touching no database."""

    def __init__(self, config: Mapping[str, object], *, repository_factory=None, logger=None):
        self._config = config
        self._repository_factory = repository_factory
        self._logger = logger or _LOGGER
        self._stop = None
        self._thread = None

    def _repository(self):
        if self._repository_factory is not None:
            return self._repository_factory()
        from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

        return PostgresLibraryBrowseRepository(self._config)

    def prepare_now(self) -> float | None:
        """Prepare on the caller's thread and raise its failure (fixture loading publishes the store)."""
        repository = self._repository()
        return prepare(repository._inventory_repository, repository._owned_connection_context)

    def run_once(self) -> float | None:
        """One owner pass: prepare, and return how long until a failed build's retry (None: nothing failed)."""
        try:
            return self.prepare_now()
        except Exception:
            self._logger.exception("Loose Tracks store preparation failed; its retry waits for its backoff.")
            return float(FAILED_BUILD_RETRY_SECONDS)

    def _run(self) -> None:
        wait = self.run_once()
        while wait is not None:
            if self._stop.wait(wait):
                return
            wait = self.run_once()
        self._stop.wait()

    def start(self) -> None:
        import threading

        if self._config.get("SHARED_LIBRARY_BROWSE_ONLY") or self._thread is not None:
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="albumhaven-loose-track-store", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout)


def prepare(inventory: Any, connect: Any, *, progress=None) -> float | None:
    """The background owner: build when start-up preparation needs it, then drain every waiting mark. Returns
    how long a failed build still waits for its retry, or None once the store is ready and drained."""
    # The start-up owner and a queued drain both prepare. One at a time, and never waiting: the running
    # preparation drains every mark, and the single prewarm worker's rules and duplicate-identity work must
    # not queue behind a build. The owner checks again shortly; a queued drain just returns.
    if not _PREPARE_LOCK.acquire(blocking=False):
        return _BUSY_RECHECK_SECONDS
    try:
        with connect() as connection:
            state = load_state(connection)
        wait = _seconds_until_retry(state)
        if wait:
            return wait  # a failed build whose retry time has not come
        if needs_build(state) and build(inventory, connect, progress=progress) is None:
            return _BUSY_RECHECK_SECONDS  # another process holds the build
        while True:
            with connect() as connection:
                cleared = drain(inventory, connection)
                connection.commit()
            if not cleared:
                return None
    finally:
        _PREPARE_LOCK.release()


def serving_readiness(connect: Any) -> str:
    """For the pre-start step: "ready", or the store's state ("missing", "building", "failed", "outdated")."""
    with connect() as connection:
        state = load_state(connection)
    if is_ready(state):
        return "ready"
    if not state:
        return "missing"
    return "outdated" if state.get("builder_version") != BUILDER_VERSION else str(state.get("status"))


def drain_waiting(inventory: Any, connect: Any) -> None:
    """A read's or a write's queued drain: every waiting mark of a ready store, by key. It never builds: a
    store that is not ready (none yet, a builder change, building, failed) is the start-up owner's, and a
    request that queued this must not start the whole-library build. Skipped while a preparation runs; that
    one drains every mark itself."""
    if not _PREPARE_LOCK.acquire(blocking=False):
        return
    try:
        with connect() as connection:
            if not is_ready(load_state(connection)):
                return
        while True:
            with connect() as connection:
                cleared = drain(inventory, connection)
                connection.commit()
            if not cleared:
                return
    finally:
        _PREPARE_LOCK.release()
