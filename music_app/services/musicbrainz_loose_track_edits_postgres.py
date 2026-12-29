"""The stored side of the Edits Queue's Loose Tracks rows (0939): counts, pages, decisions and the writer's list.

Every read is keyed by the active library and reads one of the table's two indexes: the queue's
(library, section, artist and title, track) or the writer's (library, track). Nothing reads the library's tracks.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row

from music_app.services import edits_queue_states as states
from music_app.services.edits_queue_states import QueueFilter
from music_app.services.musicbrainz_corrections_postgres import _WRITES_AUTOMATIC_SQL, leaving_hour_sql
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.musicbrainz_loose_track_edits import KIND, album_written
from music_app.services.postgres_connections import leased_connection

_CHANGES = "library.local_track_musicbrainz_corrections"
# A row's state as the queue shows it. A written change reads "applied" like one shown only: its Undo is the same
# button, and the writer puts the old value back.
_STATE_SQL = """case when changes.decision = 'undone' then 'undone'
                     when changes.written_at is not null or changes.state = 'certain' then 'applied'
                     when changes.decision = 'approved' then 'approved'
                     else 'pending' end"""
# A change's stored state (0961) is its row's own column, kept by the database: the state as the albums' changes store
# theirs, or, once the refresh has marked the row as having left the queue (leaves_at '-infinity'), its state's section
# for those still to be written. So a filtered read takes its rows by index, and never meets the ones that left.
_IN_QUEUE = f"""(changes.leaves_at > %(now)s or left(changes.stored_state, {len(states.LEFT_PREFIX)}) = '{states.LEFT_PREFIX}'
         or changes.stored_state = any(%(states_left)s::text[]))"""
# Whether the queue lists a change: of a filter's states (``loose_states``: QueueFilter.stored), in the queue or left it
# and still to be written; without a filter, every state's in the queue.
_LISTED_NOW = f"""(case when %(loose_states)s::text[] is null then changes.leaves_at > %(now)s
              else changes.stored_state = any(%(loose_states)s::text[]) and {_IN_QUEUE} end)"""
_NO_FILTER = {"loose_states": None, "states_left": []}


def filtered_page_sql(order: tuple[str, ...], after: str, *, section: bool) -> str:
    """A filtered page's tracks: the next ones of each wanted state by that state's own index, then the first of them
    all. ``order``: the page's order before the track, columns of ``changes``; ``after``: its place condition."""
    columns = ("changes.library_id", *order, "changes.track_id")
    places = [str(place) for place in range(1, len(columns) + 1)]
    return f"""
      select found.* from active_library
      cross join unnest(%(loose_states)s::text[]) as wanted(state)
      cross join lateral (
        select {", ".join(columns)}
        from {_CHANGES} changes
        where changes.library_id = active_library.library_id and changes.stored_state = wanted.state
          {"and changes.queue_section = %(section)s" if section else ""} and {_IN_QUEUE} and {after}
        group by {", ".join(columns)}
        order by {", ".join(columns[1:])}
        limit %(limit)s
      ) found
      group by {", ".join(places)}
      order by {", ".join(places[1:])}
      limit %(limit)s"""


# What Write to files writes: an approved change, and a certain one where the library writes automatic changes.
_WRITTEN_NOW = f"(changes.pending_write = 'approved' or (changes.pending_write = 'auto' and {_WRITES_AUTOMATIC_SQL}))"
_COUNTS_SQL = _active_library_cte() + f"""
    select changes.queue_section as section,
           count(distinct changes.track_id) filter (where changes.leaves_at > %(now)s) as tracks,
           count(*) filter (where changes.leaves_at > %(now)s) as rows,
           -- Also those that left the queue: the writer's list holds them.
           count(*) filter (where {_WRITTEN_NOW}) as due
    from active_library
    join {_CHANGES} changes on changes.library_id = active_library.library_id
    where changes.leaves_at > %(now)s or changes.pending_write in ('approved', 'auto')
    group by changes.queue_section
"""
# The page's tracks first, in the order of the queue's index; then each one's changes of the section by its key.
_PAGE_AFTER = """(%(after_title)s::text is null
               or (changes.sort_title, changes.track_id) > (%(after_title)s, %(after_track)s))"""
_PAGE_TRACKS = f"""
      select changes.library_id, changes.sort_title, changes.track_id
      from active_library
      join {_CHANGES} changes on changes.library_id = active_library.library_id
      where changes.queue_section = %(section)s and changes.leaves_at > %(now)s and {_PAGE_AFTER}
      group by changes.library_id, changes.sort_title, changes.track_id
      order by changes.sort_title, changes.track_id
      limit %(limit)s"""


def _page_sql(tracks: str) -> str:
    return _active_library_cte() + f"""
    , page as materialized (
{tracks}
    )
    select page.library_id, page.track_id, page.sort_title, matches.compared_title, matches.compared_artist,
           matches.compared_album, matches.observed_at as asked_at, listed.changes
    from page
    join library.local_track_musicbrainz_matches matches
      on matches.library_id = page.library_id and matches.track_id = page.track_id
    cross join lateral (
      select jsonb_agg(jsonb_build_object(
               'field', changes.field, 'current_value', changes.current_value,
               'proposed_value', changes.proposed_value, 'certain', changes.state = 'certain',
               'found_by', changes.found_by, 'state', {_STATE_SQL})) as changes
      from {_CHANGES} changes
      where changes.library_id = page.library_id and changes.track_id = page.track_id
        and changes.queue_section = %(section)s and {_LISTED_NOW}
    ) listed
    order by page.sort_title, page.track_id
"""


_PAGE_SQL = _page_sql(_PAGE_TRACKS)
_FILTERED_PAGE_SQL = _page_sql(filtered_page_sql(("changes.sort_title",), _PAGE_AFTER, section=True))
_LEAVES = leaving_hour_sql("%(now)s::timestamptz")
# The decision's effect on a row in one of the states it may decide: an approval or its withdrawal leaves the row
# where it is; an Undo ends it (it leaves with the applied rows) and, of a written change, owes the file its old value.
_DECIDE = f"""update {_CHANGES} changes
    set decision = %(decision)s, decided_at = %(now)s, decided_by_account_id = %(account_id)s,
        leaves_at = case when %(decision)s = 'undone' then {_LEAVES} else changes.leaves_at end
"""
# The picked rows are a page at most, computed once and each joined by the table's key.
_DECIDE_PICKED_SQL = _active_library_cte() + f""",
    picked as materialized (
      select * from unnest(%(track_ids)s::bigint[], %(fields)s::text[], %(current_values)s::text[],
                           %(proposed_values)s::text[])
        as named(track_id, field, current_value, proposed_value)
    )
    {_DECIDE}
    from active_library, picked
    where changes.library_id = active_library.library_id and changes.track_id = picked.track_id
      and changes.field = picked.field
      and changes.current_value = picked.current_value and changes.proposed_value = picked.proposed_value
      and changes.leaves_at > %(now)s and {_STATE_SQL} = any(%(from_states)s::text[])
    returning changes.track_id
"""
# Redo of the picked ones: a certain change is applied again and one that waited is approved, whenever it had left the
# queue. Where the old value is already back in the file, the write starts anew; where it is still owed, it no longer is.
_REDO_PICKED_SQL = _active_library_cte() + f""",
    picked as materialized (
      select * from unnest(%(track_ids)s::bigint[], %(fields)s::text[], %(current_values)s::text[],
                           %(proposed_values)s::text[])
        as named(track_id, field, current_value, proposed_value)
    )
    update {_CHANGES} changes
    set decision = case when changes.state = 'review' then 'approved' end, decided_at = %(now)s,
        decided_by_account_id = %(account_id)s,
        written_at = case when changes.put_back_at is null then changes.written_at end, put_back_at = null,
        leaves_at = case when changes.state = 'certain' or (changes.written_at is not null and changes.put_back_at is null)
                         then {_LEAVES} else 'infinity' end
    from active_library, picked
    where changes.library_id = active_library.library_id and changes.track_id = picked.track_id
      and changes.field = picked.field and changes.current_value = picked.current_value
      and changes.proposed_value = picked.proposed_value and {_STATE_SQL} = any(%(from_states)s::text[])
    returning changes.track_id
"""
# Whether a selection's run (rests) decides a change: with rests, one that follows the loose tracks' place.
_IN_RESTS_SQL = f"""(%(rests)s::jsonb is null or exists (
          select 1 from jsonb_to_recordset(%(rests)s::jsonb)
            as rest(section text, kind text, after_title text, after_track bigint)
          where rest.kind = '{KIND}' and rest.section = changes.queue_section
            and (changes.sort_title, changes.track_id) > (rest.after_title, rest.after_track)))"""
# Their next tracks after ``after``, by the table's key: what they list is decided where its state allows
# and the track was not asked again after ``started_at``, nor, of a selection's rest, decided after it.
DECIDE_NEXT_TRACKS_SQL = f"""
    with page as materialized (
      select changes.track_id from {_CHANGES} changes
      where changes.library_id = %(library_id)s and changes.track_id > %(after)s
        and changes.queue_section = any(%(sections)s::text[]) and {_LISTED_NOW}
        and (%(kinds)s::text[] is null or '{KIND}' = any(%(kinds)s::text[]))
        and {_IN_RESTS_SQL}
      group by changes.track_id
      order by changes.track_id
      limit %(limit)s
    ), listed as materialized (
      select own.track_id, own.field, own.state = any(%(from_states)s::text[]) and own.on_page as decidable
      from page
      cross join lateral (
        select changes.track_id, changes.field, {_STATE_SQL} as state, coalesce((
                 select matches.observed_at <= %(started_at)s from library.local_track_musicbrainz_matches matches
                 where matches.library_id = changes.library_id and matches.track_id = changes.track_id), false)
                 and (%(rests)s::jsonb is null or changes.decided_at is null
                      or changes.decided_at <= %(started_at)s) as on_page
        from {_CHANGES} changes
        where changes.library_id = %(library_id)s and changes.track_id = page.track_id
          and changes.queue_section = any(%(sections)s::text[]) and {_LISTED_NOW}
          and {_IN_RESTS_SQL} offset 0
      ) own
    ), decided as (
      {_DECIDE}
      from listed
      where listed.decidable and changes.library_id = %(library_id)s and changes.track_id = listed.track_id
        and changes.field = listed.field
      returning changes.track_id
    )
    select (select max(track_id) from page) as last_track_id, (select count(*) from page) as tracks,
           (select count(*) from decided) as decided
"""
# The album and artist of every song of the folders the picked changes, as they are stored, are of (0952).
_FOLDER_CHANGES_SQL = _active_library_cte() + f""",
    folders as materialized (
      select distinct matches.library_id, matches.untagged_folder_id
      from active_library
      join unnest(%(track_ids)s::bigint[], %(fields)s::text[], %(current_values)s::text[], %(proposed_values)s::text[])
        as named(track_id, field, current_value, proposed_value) on true
      join {_CHANGES} changes
        on changes.library_id = active_library.library_id and changes.track_id = named.track_id
       and changes.field = named.field and changes.current_value = named.current_value
       and changes.proposed_value = named.proposed_value
      join library.local_track_musicbrainz_matches matches
        on matches.library_id = changes.library_id and matches.track_id = changes.track_id
      where matches.untagged_folder_id is not null
    )
    select changes.track_id, changes.field, changes.current_value, changes.proposed_value
    from folders
    join library.local_track_musicbrainz_matches matches on matches.untagged_folder_id = folders.untagged_folder_id
    join {_CHANGES} changes on changes.library_id = matches.library_id and changes.track_id = matches.track_id
    where changes.field in ('album', 'artist')
"""
_CLEAR_SQL = _active_library_cte() + f"""
    update {_CHANGES} changes set leaves_at = %(now)s
    from active_library
    where changes.library_id = active_library.library_id and changes.queue_section = 'applied'
      and changes.leaves_at > %(now)s
    returning changes.track_id
"""
# The tracks the writer owes a tag, each with all it is owed and its live file, by track; a page at a time.
_DUE_SQL = _active_library_cte() + f"""
    , owed as materialized (
      select changes.library_id, changes.track_id, jsonb_agg(jsonb_build_object(
               'field', changes.field, 'current_value', changes.current_value,
               'proposed_value', changes.proposed_value,
               'put_back', changes.pending_write = 'put_back')) as changes
      from active_library
      join {_CHANGES} changes on changes.library_id = active_library.library_id
      where changes.pending_write is not null and changes.track_id > %(after)s
        and (changes.pending_write = 'put_back' or (not %(put_backs_only)s and {_WRITTEN_NOW}))
        and (%(track_ids)s::bigint[] is null or changes.track_id = any(%(track_ids)s::bigint[]) and exists (
              select 1 from unnest(%(track_ids)s::bigint[], %(fields)s::text[]) as picked(track_id, field)
              where picked.track_id = changes.track_id and picked.field = changes.field))
      group by changes.library_id, changes.track_id
      order by changes.track_id
      limit %(limit)s
    )
    select owed.library_id, owed.track_id, owed.changes, matches.compared_title, matches.compared_artist,
           matches.compared_album, file.id as file_id, file.private_path as path
    from owed
    join library.local_track_musicbrainz_matches matches
      on matches.library_id = owed.library_id and matches.track_id = owed.track_id
    left join lateral (
      select files.id, files.private_path from library.local_track_files files
      where files.track_id = owed.track_id and files.scan_cache_stale is false
      order by files.id limit 1
    ) file on true
    order by owed.track_id
"""
# An old value put back while its change was redone: the file no longer has the new one, so its write is owed again.
_REDONE_MEANWHILE = "(done.put_back and changes.decision is distinct from 'undone' and changes.written_at is not null)"
_WRITTEN_SQL = f"""
    update {_CHANGES} changes
    set written_at = case when {_REDONE_MEANWHILE} then null when done.put_back then changes.written_at else %(now)s end,
        write_failed_at = null,
        put_back_at = case when done.put_back and not {_REDONE_MEANWHILE} then %(now)s else changes.put_back_at end,
        leaves_at = case when {_REDONE_MEANWHILE} and changes.state = 'review' then 'infinity' else {_LEAVES} end
    from unnest(%(fields)s::text[], %(proposed_values)s::text[], %(put_backs)s::boolean[])
      as done(field, proposed_value, put_back)
    where changes.library_id = %(library_id)s and changes.track_id = %(track_id)s and changes.field = done.field
      and (changes.pending_write is not null and (changes.pending_write = 'put_back') = done.put_back
           or {_REDONE_MEANWHILE})
      and changes.proposed_value = done.proposed_value
"""
# A file that could not be saved: the changes it is still owed.
_FAILED_SQL = f"""
    update {_CHANGES} changes set write_failed_at = %(now)s
    where changes.library_id = %(library_id)s and changes.track_id = %(track_id)s and changes.pending_write is not null
      and changes.field = any(%(fields)s::text[])
"""
# With the file's stored scan entry, which every scan and save reads: while its album tag equals it, the file stays
# loose. A song of a folder that is one release as a whole (0952) is no loose track: it goes with its album.
_KEPT_LOOSE = "'{scan_cache,file_entry,kept_loose_album}'"
_KEEP_LOOSE_SQL = f"""
    update library.local_track_files set metadata = jsonb_set(metadata, {_KEPT_LOOSE}, to_jsonb(%(album)s::text))
    where id = %(file_id)s and jsonb_typeof(metadata #> '{{scan_cache,file_entry}}') = 'object'
      and not exists (select 1 from library.local_track_musicbrainz_matches matches
                      join library.untagged_folder_matches folders on folders.id = matches.untagged_folder_id
                      where matches.library_id = %(library_id)s and matches.track_id = %(track_id)s
                        and folders.applies)
"""
_KEEP_LOOSE_NO_MORE_SQL = f"""
    update library.local_track_files set metadata = metadata #- {_KEPT_LOOSE}
    where id = %(file_id)s and metadata #> {_KEPT_LOOSE} is not null
"""


def loose_filter(queue_filter: QueueFilter) -> dict[str, object]:
    """The filter's parameters with the loose changes' own (``loose_states``)."""
    return {**queue_filter.params, "loose_states": queue_filter.stored()}


class LooseTrackEdits:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._may_write = config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        with self._connect(self._database_url) as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                return [dict(row) for row in cursor.execute(sql, params).fetchall()]

    def counts(self, *, now: datetime) -> tuple[dict[str, tuple[int, int]], int]:
        """How many loose tracks and changes each section lists, and how many changes Write to files writes now."""
        counted = self._rows(_COUNTS_SQL, {"now": now, "may_write": self._may_write})
        return ({str(row["section"]): (int(row["tracks"]), int(row["rows"])) for row in counted if row["tracks"]},
                sum(int(row["due"]) for row in counted))

    def page(self, *, section: str, after: tuple[str, int] | None, limit: int, now: datetime,
             queue_filter: QueueFilter | None = None) -> tuple[list[dict[str, object]], bool]:
        """The section's next tracks in artist and title order after ``after`` (sort title, track), at most
        ``limit``, each with its ``changes`` of the section, and whether more follow; of ``queue_filter`` alone."""
        rows = self._rows(_PAGE_SQL if queue_filter is None else _FILTERED_PAGE_SQL, {
                                      "section": section, "now": now, "limit": int(limit) + 1,
                                      "after_title": after[0] if after else None,
                                      **(_NO_FILTER if queue_filter is None else loose_filter(queue_filter)),
                                      "after_track": int(after[1]) if after else 0})
        return rows[:int(limit)], len(rows) > int(limit)

    def decide(self, *, decision: str | None, from_states: tuple[str, ...], picked: list[Mapping[str, object]],
               actor_account_id: int | None, now: datetime) -> int:
        """Record ``decision`` ("approved", "undone", "redo" to take an undone one back, or None to withdraw an
        approval) for the picked changes in one of ``from_states``; how many were decided. The album or artist of one
        song of an untagged folder is decided for all its songs: they are one release or none."""
        picked = self._with_their_folders(picked)
        return len(self._rows(_REDO_PICKED_SQL if decision == "redo" else _DECIDE_PICKED_SQL, {
            "decision": decision, "from_states": list(from_states), "account_id": actor_account_id, "now": now,
            "track_ids": [int(row["track_id"]) for row in picked],
            "fields": [str(row["field"]) for row in picked],
            "current_values": [str(row["current_value"]) for row in picked],
            "proposed_values": [str(row["proposed_value"]) for row in picked]}))

    def _with_their_folders(self, picked: list[Mapping[str, object]]) -> list[Mapping[str, object]]:
        named = [row for row in picked if row["field"] in ("album", "artist")]
        rows = self._rows(_FOLDER_CHANGES_SQL, {
            "track_ids": [int(row["track_id"]) for row in named],
            "current_values": [str(row["current_value"]) for row in named],
            "proposed_values": [str(row["proposed_value"]) for row in named],
            "fields": [str(row["field"]) for row in named]}) if named else []
        return list({(int(row["track_id"]), row["field"]): row for row in (*picked, *rows)}.values())

    def clear_applied(self, *, now: datetime) -> int:
        """Clear applied: every applied, written or undone change leaves the queue. A put-back still owed is made."""
        return len(self._rows(_CLEAR_SQL, {"now": now}))

    def due(self, *, after: int = 0, limit: int, picked: list[Mapping[str, object]] | None = None,
            put_backs_only: bool = False) -> list[dict[str, object]]:
        """The next tracks whose file is owed a tag, after track ``after``, each with its ``changes`` (a write, or an
        undone write's old value: ``put_back``; the latter alone with ``put_backs_only``); of the ``picked`` changes
        alone when given. ``path`` is None for a track with no live file."""
        return self._rows(_DUE_SQL, {
            "after": int(after), "limit": int(limit), "may_write": self._may_write,
            "track_ids": None if picked is None else [int(row["track_id"]) for row in picked],
            "fields": None if picked is None else [str(row["field"]) for row in picked],
            "put_backs_only": bool(put_backs_only)})

    def keep_loose(self, due: Mapping[str, object]) -> None:
        """Before an album is written into the track's file: the file stays a loose track while its tag says so."""
        if (album := album_written(due, put_back=False)) is not None:
            with self._connect(self._database_url) as connection:
                connection.execute(_KEEP_LOOSE_SQL, {
                    "file_id": int(due["file_id"]), "album": album, "library_id": int(due["library_id"]),
                    "track_id": int(due["track_id"])})

    def failed(self, due: Mapping[str, object], *, now: datetime) -> None:
        """The file was left as it was: its changes say so until a write saves them."""
        with self._connect(self._database_url) as connection:
            connection.execute(_FAILED_SQL, {
                "library_id": int(due["library_id"]), "track_id": int(due["track_id"]), "now": now,
                "fields": [change["field"] for change in due["changes"]]})

    def written(self, due: Mapping[str, object], *, now: datetime) -> None:
        """The file has the tags it was owed: one keyed update of the changes as they were listed."""
        changes = due["changes"]
        with self._connect(self._database_url) as connection:
            connection.execute(_WRITTEN_SQL, {
                "library_id": int(due["library_id"]), "track_id": int(due["track_id"]), "now": now,
                "fields": [change["field"] for change in changes],
                "proposed_values": [change["proposed_value"] for change in changes],
                "put_backs": [bool(change["put_back"]) for change in changes]})
            if album_written(due, put_back=True) is not None:
                connection.execute(_KEEP_LOOSE_NO_MORE_SQL, {"file_id": int(due["file_id"])})
