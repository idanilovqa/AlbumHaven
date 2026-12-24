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
# 5: rows keep a collection key ("c:" + the custom collection's name, "c:@interviews" for interviews) beside the
#    artist keys (0300), so opening one collection reads only its own rows.
# 6: rows keep their list order key and their listed files' tally (0361), so the library-wide list reads one
#    page by key and its counts from the tallies.
BUILDER_VERSION = 6
# The collection key of the Interviews page (the client's LOOSE_TRACKS_INTERVIEWS_KEY).
INTERVIEWS_COLLECTION_KEY = "@interviews"
# Tracks one page of the library-wide list holds: a round 100, which keeps a page's read within its 120-row budget;
# a page re-read after the list changed asks for the rows already shown, up to the loader's cap.
PAGE_SIZE = 100
# Separates the parts of a list key; below every character a tag holds, so a shorter part sorts first.
_KEY_SEPARATOR = "\x01"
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
              progress_after, build_started_at, build_horizon, updated_at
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


def revision(state: Mapping[str, object] | None, *, waiting: bool) -> str | None:
    """The Loose Tracks list's own revision: it moves only when the stored list does (a drain that changed or
    removed a row, a build), and says so while marked tracks wait for the drain (a read answers them fresh).
    Album-only work that moves the library's inventory revision (cover lookups, album saves) leaves it as it is,
    so an open Loose Tracks page is never read again for it. None while the store is not ready."""
    if not is_ready(state):
        return None
    updated_at = state.get("updated_at")
    stamp = int(updated_at.timestamp() * 1_000_000) if hasattr(updated_at, "timestamp") else str(updated_at or "")
    return f"{BUILDER_VERSION}.{stamp}{'.w' if waiting else ''}"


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
    """A candidate row as the loader returned it, with its sort key in the loader's exact order."""
    stored = _jsonable(dict(candidate))
    stored["_order"] = [
        str(candidate.get("artist_sort_name") or "") or str(candidate.get("artist_name") or ""),
        candidate.get("track_title"),
        candidate.get("private_path"),
        int(candidate.get("track_file_id") or 0),
    ]
    return stored


def _section(exception_type: str, collection_name: str) -> tuple[int, str, str]:
    """A listed file's section, in the page's order: Non-album rarity, Interviews, each other exception (a custom
    collection by its name), then the files with none (the client's planNonAlbumTrackSections)."""
    if exception_type == "Non-album rarity":
        return 0, exception_type, ""
    if exception_type == "Interview":
        return 1, exception_type, ""
    if not exception_type:
        return 3, "", ""
    return 2, exception_type, collection_name if exception_type == "Custom Collection" else ""


def section_order(exception_type: str, collection_name: str) -> tuple[int, str, str]:
    """Where a section's rows sit in the list (the start of each listed file's list key)."""
    rank, section_type, section_name = _section(exception_type, collection_name)
    return rank, section_type.casefold(), section_name.casefold()


def _list_fields(files: list[dict[str, object]]) -> tuple[str | None, list[dict[str, object]]]:
    """Mark each listed file with its list key (``_list_key``) and return the track's key, its first listed
    file's, and its tally: one entry per listed file (root, source category, section, length). A file the list
    never shows has neither; a track with no listed file has no key and counts nothing."""
    from music_app.services.library_browse_postgres import (
        _non_album_entry_from_inventory_candidate,
        is_listed_loose_entry,
    )
    from music_app.services.library_roots import library_category_slug
    from music_app.services.metadata import normalize_exception_value
    from music_app.services.non_album_view_payloads import (
        _display_track_title,
        _normalized_artist,
        _normalized_year,
    )

    keys: list[str] = []
    tally: list[dict[str, object]] = []
    for file in files:
        file.pop("_list_key", None)
        entry = _non_album_entry_from_inventory_candidate(file)
        exception_type = normalize_exception_value(entry.get("exception_type"))
        if not is_listed_loose_entry(entry, exception_type):
            continue
        name = str(entry.get("custom_collection_name") or "").strip()
        rank, section_type, section_name = _section(exception_type, name)
        year = _normalized_year(entry.get("year"))
        key = _KEY_SEPARATOR.join((
            str(rank), section_type.casefold(), section_name.casefold(), _normalized_artist(entry).casefold(),
            "1" if year is None else f"0{year:010d}", _display_track_title(entry).casefold(),
            str(entry.get("path") or ""),
        ))
        file["_list_key"] = key
        keys.append(key)
        duration = entry.get("duration_seconds")
        tally.append({
            "root_id": int(file.get("root_id") or 0),
            "library_category": library_category_slug(entry.get("library_root_category")),
            "exception_type": section_type, "collection_name": section_name,
            "duration_seconds": float(duration) if isinstance(duration, (int, float)) else 0.0,
        })
    return (min(keys) if keys else None), tally


def _rows_by_track(candidates: Iterable[Mapping[str, object]]) -> dict[int, dict[str, object]]:
    tracks: dict[int, dict[str, object]] = {}
    for candidate in candidates:
        track_id = int(candidate.get("track_id") or 0)
        if track_id:
            tracks.setdefault(track_id, {"files": []})["files"].append(_stored_file(candidate))
    for track in tracks.values():
        _list_fields(track["files"])  # each listed file keeps its list key, so the stored row is the full read's
    return tracks


def _load_candidates(inventory: Any, connection: Any, track_ids: Iterable[int] | None = None) -> list[dict[str, object]]:
    if connection is None:  # the loader would lease a connection of its own, once per batch
        raise TypeError("A Loose Tracks store batch loads on its caller's connection; none was given.")
    return inventory.load_non_album_candidates(
        track_ids=track_ids, connection=connection, all_roots=True, unlimited=True,
    )


def collection_key(exception_type: object, collection_name: object) -> str | None:
    """The key a track's collection page reads it by (the client's trackBelongsToLooseTracksPage): "c:" and the
    custom collection's trimmed name, or "c:@interviews" for an interview; None for any other loose track."""
    from music_app.services.metadata import normalize_exception_value

    exception = normalize_exception_value(exception_type)
    name = str(collection_name or "").strip()
    if exception == "Custom Collection" and name:
        return "c:" + name
    if exception == "Interview":
        return "c:" + INTERVIEWS_COLLECTION_KEY
    return None


def scope_keys(candidates: Iterable[Mapping[str, object]]) -> list[str]:
    """Every key the artist scope can match a track's files on (non_album_scope_keys, the matcher's own):
    each file's artist and album artist, and each folder of its path. Alias-derived names are not stored;
    the read expands the selected family through the aliases instead. Plus each file's collection key."""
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
        collection = collection_key(entry.get("exception_type"), entry.get("custom_collection_name"))
        if collection:
            keys.add(collection)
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


def encode_cursor(after: tuple[str, int]) -> str:
    """The opaque "after" a page answer names: the last track's list key and id."""
    import base64

    return base64.urlsafe_b64encode(json.dumps([after[0], int(after[1])]).encode("utf-8")).decode("ascii")


def decode_cursor(value: object) -> tuple[str, int] | None:
    """The page position an "after" names; None for none or one this store never wrote."""
    import base64
    import binascii

    text = str(value or "").strip()
    if not text:
        return None
    try:
        key, track_id = json.loads(base64.urlsafe_b64decode(text.encode("ascii")).decode("utf-8"))
    except (ValueError, TypeError, UnicodeError, binascii.Error):
        return None
    if not isinstance(key, str) or isinstance(track_id, bool) or not isinstance(track_id, int):
        return None
    return key, track_id


# The library-wide list's counts and lengths per section for the active roots and the asked source categories
# (none: every category), from the tallies (0361): a few rows, never the stored list.
_TOTALS_SQL = f"""select tallies.exception_type, tallies.collection_name, sum(tallies.tracks)::bigint as tracks,
      sum(tallies.duration_seconds) as duration_seconds
    from library.non_album_track_tallies tallies
    join library.library_roots roots on roots.id = tallies.root_id and roots.is_active is true
    where tallies.library_id = {_LIBRARY_SQL}
      and (cardinality(%(categories)s::text[]) = 0 or tallies.library_category = any(%(categories)s::text[]))
    group by tallies.exception_type, tallies.collection_name
    having sum(tallies.tracks) > 0"""


def read_page(
    connection: Any, *, after: tuple[str, int] | None, limit: int, categories: Iterable[str],
) -> tuple[list[dict[str, object]], tuple[str, int] | None, list[dict[str, object]]]:
    """One page of the library-wide list: the active roots' stored candidate rows of the next ``limit`` listed
    tracks after ``after``, in list order (the 0361 keyset index), the position after them while more tracks
    follow, and the whole list's totals for these source categories (see ``read_totals``), all in one
    statement. Each track is read by key; the page never reads the rest of the store."""
    rows = [dict(row) for row in connection.execute(
        f"""with page as (
              select track_rows.track_id, track_rows.list_key, stored.value as candidate,
                roots.id is not null as active, {_PENDING_OVERRIDE_SQL} as pending_override,
                row_number() over (order by track_rows.list_key, track_rows.track_id,
                  stored.value ->> '_list_key' collate "C" nulls last) as row_index
              from (
                select library_id, track_id, list_key, track from library.non_album_track_rows
                where library_id = {_LIBRARY_SQL} and list_key is not null
                  and (%(after_key)s::text is null or (list_key, track_id) > (%(after_key)s::text, %(after_id)s::bigint))
                order by list_key, track_id limit %(limit)s) track_rows
              cross join lateral jsonb_array_elements(track_rows.track -> 'files') as stored(value)
              left join library.library_roots roots
                on roots.id = (stored.value ->> 'root_id')::bigint and roots.is_active is true),
            totals as (
              select coalesce(jsonb_agg(to_jsonb(sections)), '[]'::jsonb) as sections from ({_TOTALS_SQL}) sections)
            -- The totals ride once, on the first row (or alone when the page is empty).
            select page.*, case when coalesce(page.row_index, 1) = 1 then totals.sections end as totals
            from totals left join page on true
            order by page.row_index""",
        {"after_key": after[0] if after else None, "after_id": after[1] if after else None, "limit": int(limit) + 1,
         "categories": sorted(set(categories))},
    ).fetchall()]
    totals = list(rows[0]["totals"] or []) if rows else []
    rows = [row for row in rows if row["track_id"] is not None]
    tracks: list[tuple[str, int]] = []
    for row in rows:
        position = (str(row["list_key"]), int(row["track_id"]))
        if not tracks or tracks[-1] != position:
            tracks.append(position)
    kept = set(tracks[: int(limit)])
    candidates = [
        _with_pending_override(row) for row in rows
        if row["active"] and (str(row["list_key"]), int(row["track_id"])) in kept
    ]
    return candidates, (tracks[int(limit) - 1] if len(tracks) > int(limit) else None), totals


def page_rows_through(
    connection: Any, *, after: tuple[str, int] | None, path: str, limit: int, at_most: int,
) -> int:
    """The tracks a page after ``after`` asks for to reach the listed track of the file at ``path`` (a cleared
    search's found track, LOOSE-SEARCH-CLEAR-01): whole pages of ``limit``, at most ``at_most``. ``limit`` when
    that track is not listed after ``after``. The file is found by its path index and the tracks before it are
    counted on the 0361 keyset index, never past ``at_most``."""
    row = connection.execute(
        f"""with target as (
              select track_rows.list_key, track_rows.track_id
              from library.local_track_files files
              join library.non_album_track_rows track_rows
                on track_rows.track_id = files.track_id and track_rows.library_id = {_LIBRARY_SQL}
              where files.private_path = %(path)s and track_rows.list_key is not null
              limit 1)
            select count(*) as reach from (
              select 1 from target, library.non_album_track_rows track_rows
              where track_rows.library_id = {_LIBRARY_SQL} and track_rows.list_key is not null
                and (%(after_key)s::text is null
                     or (track_rows.list_key, track_rows.track_id) > (%(after_key)s::text, %(after_id)s::bigint))
                and (track_rows.list_key, track_rows.track_id) <= (target.list_key, target.track_id)
              limit %(at_most)s) reach""",
        {"path": path, "after_key": after[0] if after else None, "after_id": after[1] if after else None,
         "at_most": int(at_most)},
    ).fetchone()
    reach = int(dict(row)["reach"])
    return min(int(at_most), max(int(limit), -(-reach // int(limit)) * int(limit)))


def read_totals(connection: Any, *, categories: Iterable[str]) -> list[dict[str, object]]:
    """The library-wide list's counts and lengths per section for the active roots and these source categories
    (none: every category), from the tallies (0361): a few rows, never the stored list."""
    return [dict(row) for row in connection.execute(_TOTALS_SQL, {"categories": sorted(set(categories))}).fetchall()]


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


def _write_rows(connection: Any, rows: Mapping[int, Mapping[str, object]]) -> int:
    """Upsert the rows (every one, so a build's sweep keeps them) and return how many differ from what was
    stored: new rows and rows whose content changed."""
    if not rows:
        return 0
    from music_app.services.library_browse_postgres import non_album_search_text

    items = []
    # Written in track_id order, so concurrent drains lock rows in one order.
    for track_id in sorted(rows):
        files = rows[track_id]["files"]
        search_folded, search_plain = non_album_search_text(files)
        list_key, tally = _list_fields(files)
        items.append({
            "track_id": track_id, "track": rows[track_id], "scope_keys": scope_keys(files),
            "search_folded": search_folded, "search_plain": search_plain, "list_key": list_key, "tally": tally,
        })
    # One statement: the comparison reads the rows as they were before the upsert (one snapshot).
    row = connection.execute(
        f"""with incoming as (
              select {_LIBRARY_SQL} as library_id, (item ->> 'track_id')::bigint as track_id, item -> 'track' as track,
                array(select jsonb_array_elements_text(item -> 'scope_keys')) as scope_keys,
                item ->> 'search_folded' as search_folded, item ->> 'search_plain' as search_plain,
                item ->> 'list_key' as list_key, item -> 'tally' as tally
              from jsonb_array_elements(%(rows)s::jsonb) as rows(item)),
            written as (
              insert into library.non_album_track_rows
                (library_id, track_id, track, scope_keys, search_folded, search_plain, list_key, tally, updated_at)
              select library_id, track_id, track, scope_keys, search_folded, search_plain, list_key, tally, now()
              from incoming
              on conflict (library_id, track_id) do update
                set track = excluded.track, scope_keys = excluded.scope_keys,
                  search_folded = excluded.search_folded, search_plain = excluded.search_plain,
                  list_key = excluded.list_key, tally = excluded.tally, updated_at = now()
              returning 1)
            select count(*) as changed from incoming
            left join library.non_album_track_rows stored
              on stored.library_id = incoming.library_id and stored.track_id = incoming.track_id
            where stored.track_id is null or stored.track is distinct from incoming.track
              or stored.scope_keys is distinct from incoming.scope_keys""",
        {"rows": json.dumps(items)},
    ).fetchone()
    return int(dict(row)["changed"])


def _delete_rows(connection: Any, track_ids: list[int]) -> int:
    """Delete the rows of tracks that are no longer loose (or gone); return how many there were."""
    if not track_ids:
        return 0
    # Locked in track_id order, as rows are written, so two writers never wait on each other in a cycle.
    return connection.execute(
        f"""delete from library.non_album_track_rows track_rows
            using (select library_id, track_id from library.non_album_track_rows
                   where library_id = {_LIBRARY_SQL} and track_id = any(%(track_ids)s::bigint[])
                   order by track_id for update) locked
            where track_rows.library_id = locked.library_id and track_rows.track_id = locked.track_id""",
        {"track_ids": track_ids},
    ).rowcount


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
    changed = _write_rows(connection, rows)
    changed += _delete_rows(connection, sorted(set(track_ids) - set(rows)))
    # Only the marks read here: a track marked again meanwhile keeps its newer mark. A drain that changed the
    # stored list moves its revision (the state row's updated_at) in the same statement.
    cleared = connection.execute(
        f"""with cleared as (
              delete from library.non_album_track_marks marks
              using unnest(%(track_ids)s::bigint[], %(xids)s::text[]) as read(track_id, marked_xid)
              where marks.library_id = {_LIBRARY_SQL} and marks.track_id = read.track_id
                and marks.marked_xid = read.marked_xid::xid8
              returning marks.track_id),
            revised as (
              update library.non_album_track_store_state set updated_at = clock_timestamp()
              where %(changed)s and library_id = {_LIBRARY_SQL}
              returning 1)
            select track_id from cleared""",
        {"track_ids": track_ids, "xids": [mark["marked_xid"] for mark in marks], "changed": changed > 0},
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


def build(inventory: Any, connect: Any, *, progress=None, hold: Any = None) -> int | None:
    """Build every row once (start-up, builder change or owner rebuild); return the tracks written, or None
    while another process holds the build (its "building" state is then not an interrupted build). `hold` opens
    the connection that keeps the build lock for the whole build, when it is not one of `connect`'s."""
    with (hold or connect)() as owner:
        if not dict(owner.execute(_BUILD_LOCK_SQL).fetchone())["held"]:
            return None
        return _build_rows(inventory, connect, progress=progress)


# The oldest transaction open in this database when the build starts, or the snapshot's xmax when none is: a mark
# older than it is committed and covered by the batches. pg_snapshot_xmin would be the oldest open anywhere on the
# server, and another database's transaction writes no mark here. The snapshot lists open top-level ids; this
# database's sessions own theirs as a transactionid lock (pg_locks and pg_stat_activity.pid/datname are readable
# by every role, unlike backend_xid). A session that commits between the snapshot and these reads is covered too.
_BUILD_HORIZON_SQL = """
    with snapshot as (select pg_current_snapshot() as value),
    local_ids as (
      select locks.transactionid as id
      from pg_catalog.pg_locks locks
      join pg_catalog.pg_stat_activity sessions on sessions.pid = locks.pid
      where locks.locktype = 'transactionid' and locks.mode = 'ExclusiveLock' and locks.granted
        and sessions.datname = current_database()
      union all
      select transaction from pg_catalog.pg_prepared_xacts where database = current_database()
    )
    select coalesce(
             (select min(open_id) from snapshot, pg_snapshot_xip(snapshot.value) open_id
              where xid(open_id) in (select id from local_ids)),
             (select pg_snapshot_xmax(value) from snapshot))::text as horizon,
           clock_timestamp() as build_started
"""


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
                started_row = dict(connection.execute(_BUILD_HORIZON_SQL).fetchone())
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
        from music_app.services.postgres_connections import MAINTENANCE_WORKLOAD, leased_connection

        repository = self._repository()
        database_url = str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        # The build's lock connection is held for the whole build: from the maintenance pool, never a request
        # connection, which would keep the request pool's start-up warm-up waiting. A lease not served there
        # fails this preparation, and run_once retries it after its wait. Without a database (a test's own
        # repository) the lock stays on the repository's connection.
        hold = {"hold": lambda: leased_connection(database_url, workload=MAINTENANCE_WORKLOAD)} if database_url else {}
        return prepare(repository._inventory_repository, repository._owned_connection_context, **hold)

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


def prepare(inventory: Any, connect: Any, *, progress=None, hold: Any = None) -> float | None:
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
        if needs_build(state) and build(inventory, connect, progress=progress, hold=hold) is None:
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
