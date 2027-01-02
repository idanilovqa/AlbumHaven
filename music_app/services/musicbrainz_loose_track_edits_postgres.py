"""The stored side of the Edits Queue's Loose Tracks rows (0939): counts, pages, decisions and the writer's list.

Every read is keyed by the active library and reads one of the table's two indexes: the queue's
(library, section, state, artist and title, track) or the writer's (library, track). Nothing reads the library's tracks.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row

from music_app.services import musicbrainz_history
from music_app.services.edits_queue_both_sections import BOTH
from music_app.services.edits_queue_states import QueueFilter
from music_app.services.loose_track_states import (
    CHANGES as _CHANGES, FOLDERS_HELD_SQL, HELD_SQL, HOLD_TRACK_SQL, held_folders_sql, keys_of, listed_keys,
    many_changes_sql, with_folders_held, write_many)
from music_app.services.log_history_postgres import append_many
from music_app.services.musicbrainz_corrections_postgres import LOOSE_WRITTEN_NOW_SQL, leaving_hour_sql
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.musicbrainz_loose_track_edits import KIND, album_written
from music_app.services.musicbrainz_write_runs import LINK_CTES, WriteRun, loose_ref
from music_app.services.postgres_connections import leased_connection

# A row's state as the queue shows it. A written change reads "applied" like one shown only: its Undo is the same
# button, and the writer puts the old value back.
_STATE_SQL = """case when changes.decision = 'undone' then 'undone'
                     when changes.written_at is not null or changes.state = 'certain' then 'applied'
                     when changes.decision = 'approved' then 'approved'
                     else 'pending' end"""
# A change's stored state (0961) is its row's own key, kept by the database. Once the refresh has marked the row as
# having left the queue, the key says so: a read takes its rows by index, and never meets the ones that left.
_IN_QUEUE = """(changes.leaves_at > %(now)s or right(changes.state_key, 1) = 'l'
         or changes.state_key = any(%(loose_left)s::text[]))"""
# Why the last write left a change's tag as it was, while it is still to be written.
FAILURE_SQL = """case when changes.write_failed_at is not null and changes.pending_write is not null
                       then changes.write_failure end"""
# Whether the queue lists a change: one of ``loose_keys``, in the queue or left it and still to be written.
_LISTED_NOW = f"(changes.state_key = any(%(loose_keys)s::text[]) and {_IN_QUEUE})"


def next_tracks_sql(order: tuple[str, ...], after: str, *, section: bool) -> str:
    """A page's tracks: the next ones of each wanted key by the index that begins with it, then the first of them
    all. ``order``: the page's order before the track, columns of ``changes``; ``after``: its place condition."""
    columns = ("changes.library_id", *order, "changes.track_id")
    places = [str(place) for place in range(1, len(columns) + 1)]
    return f"""
      select found.* from active_library
      cross join unnest(%(loose_keys)s::text[]) as wanted(key)
      cross join lateral (
        select {", ".join(columns)}
        from {_CHANGES} changes
        where changes.library_id = active_library.library_id and changes.state_key = wanted.key
          {"and changes.queue_section = %(section)s" if section else ""} and {_IN_QUEUE} and {after}
        group by {", ".join(columns)}
        order by {", ".join(columns[1:])}
        limit %(limit)s
      ) found
      group by {", ".join(places)}
      order by {", ".join(places[1:])}
      limit %(limit)s"""


def match_of_sql(source: str) -> str:
    """The stored match of each of ``source``'s tracks, read by its key: a plain join may read every match of the
    library for a few tracks, as the planner guesses how many there are."""
    return f"""cross join lateral (
      select * from library.local_track_musicbrainz_matches stored
      where stored.library_id = {source}.library_id and stored.track_id = {source}.track_id offset 0
    ) matches"""


_COUNTS_SQL = _active_library_cte() + f"""
    select count(*) filter (where tracks.review > 0) as review_tracks, sum(tracks.review) as review_rows,
           count(*) filter (where tracks.applied > 0) as applied_tracks, sum(tracks.applied) as applied_rows,
           count(*) filter (where tracks.review > 0 and tracks.applied > 0) as both_tracks, sum(tracks.due) as due
    from (
      select count(*) filter (where changes.queue_section = 'review' and changes.leaves_at > %(now)s) as review,
             count(*) filter (where changes.queue_section = 'applied' and changes.leaves_at > %(now)s) as applied,
             -- Also those that left the queue: the writer's list holds them.
             count(*) filter (where {LOOSE_WRITTEN_NOW_SQL}) as due
      from active_library
      join {_CHANGES} changes on changes.library_id = active_library.library_id
      where changes.leaves_at > %(now)s or changes.pending_write in ('approved', 'auto')
      group by changes.track_id
    ) tracks
"""
# The page's tracks first, in the order of the queue's index; then each one's changes of the section by its key.
_PAGE_AFTER = """(%(after_title)s::text is null
               or (changes.sort_title, changes.track_id) > (%(after_title)s, %(after_track)s))"""


_PAGE_SQL = _active_library_cte() + f"""
    , page as materialized ({next_tracks_sql(("changes.sort_title",), _PAGE_AFTER, section=True)}
    )
    select page.library_id, page.track_id, page.sort_title, matches.compared_title, matches.compared_artist,
           matches.compared_album, matches.observed_at as asked_at, listed.changes
    from page
    {match_of_sql("page")}
    cross join lateral (
      select jsonb_agg(jsonb_build_object(
               'field', changes.field, 'current_value', changes.current_value,
               'proposed_value', changes.proposed_value, 'certain', changes.state = 'certain',
               'written', changes.written_at is not null,
               'found_by', changes.found_by, 'reason', {FAILURE_SQL}, 'state', {_STATE_SQL})) as changes
      from {_CHANGES} changes
      where changes.library_id = page.library_id and changes.track_id = page.track_id
        and changes.queue_section = %(section)s and {_LISTED_NOW}
    ) listed
    order by page.sort_title, page.track_id
"""
_LEAVES = leaving_hour_sql("%(now)s::timestamptz")
# The decision's effect on a row in one of the states it may decide: an approval or its withdrawal leaves the row
# where it is; an Undo ends it (it leaves with the applied rows) and, of a written change, owes the file its old value.
_DECIDE = f"""
        decision = %(decision)s, decided_at = %(now)s, decided_by_account_id = %(account_id)s,
        leaves_at = case when %(decision)s = 'undone' then {_LEAVES} else changes.leaves_at end
"""
# The picked rows are a page at most, computed once and each joined by the table's key; a single one is named itself.
_PICKED_SQL = _active_library_cte() + """,
    picked as materialized (
      select * from unnest(%(track_ids)s::bigint[], %(fields)s::text[], %(current_values)s::text[],
                           %(proposed_values)s::text[])
        as named(track_id, field, current_value, proposed_value)
    )"""
# The picked changes with the untagged folder of each one's song, read by its key, however many the planner expects.
_PICKED_WITH_FOLDER = """(
        select picked.field, matches.untagged_folder_id from picked join active_library on true
        cross join lateral (
          select stored.untagged_folder_id from library.local_track_musicbrainz_matches stored
          where stored.library_id = active_library.library_id and stored.track_id = picked.track_id offset 0) matches)"""
_IS_CHANGE_SQL = f"""changes.library_id = active_library.library_id and changes.track_id = {{track_id}}
      and changes.field = {{field}}
      and changes.current_value = {{current_value}} and changes.proposed_value = {{proposed_value}}
      and {_STATE_SQL} = any(%(from_states)s::text[])"""
_IS_PICKED_SQL = _IS_CHANGE_SQL.format(**{name: f"picked.{name}" for name in ("track_id", "field", "current_value",
                                                                             "proposed_value")})
_IS_THE_ONE_SQL = _IS_CHANGE_SQL.format(track_id="(%(track_ids)s::bigint[])[1]", **{
    name: f"(%({name}s)s::text[])[1]" for name in ("field", "current_value", "proposed_value")})


def _picked_writes(sets: str, *, only: str = "true") -> tuple[str, str, str]:
    """The update that ``sets`` the picked changes which meet ``only``: of one, of many for write_many, and of those with
    songs of an untagged folder, for with_folders_held. Each tells how many were ``written``."""
    return (f"""{_active_library_cte()}, written as (
      update {_CHANGES} changes set {sets}
      from active_library where {_IS_THE_ONE_SQL} and {only}
      returning 1
    )
    select count(*) as written from written
""", many_changes_sql(_PICKED_SQL, sets=sets, source="active_library, picked", where=f"{_IS_PICKED_SQL} and {only}"),
            many_changes_sql(_PICKED_SQL + held_folders_sql(_PICKED_WITH_FOLDER), sets=sets, source="active_library, picked",
                             where=f"{FOLDERS_HELD_SQL} and {_IS_PICKED_SQL} and {only}",
                             result="select count(*) as written, (select id from busy) as busy from written"))


_DECIDE_ONE_SQL, _DECIDE_PICKED_SQL, _DECIDE_FOLDERS_SQL = _picked_writes(_DECIDE, only="changes.leaves_at > %(now)s")
# The Undo of a whole write reaches its changes also once they left the queue.
_UNDO_WRITE_ONE_SQL, _UNDO_WRITE_PICKED_SQL, _UNDO_WRITE_FOLDERS_SQL = _picked_writes(
    _DECIDE, only="changes.written_at is not null")
# Redo of the picked ones: a certain change is applied again and one that waited is approved, whenever it had left the
# queue. Where the old value is already back in the file, the write starts anew; where it is still owed, it no longer is.
_REDO_ONE_SQL, _REDO_PICKED_SQL, _REDO_FOLDERS_SQL = _picked_writes(f"""
        decision = case when changes.state = 'review' then 'approved' end, decided_at = %(now)s,
        decided_by_account_id = %(account_id)s,
        written_at = case when changes.put_back_at is null then changes.written_at end, put_back_at = null,
        leaves_at = case when changes.state = 'certain' or (changes.written_at is not null and changes.put_back_at is null)
                         then {_LEAVES} else 'infinity' end""")
# The picked changes an Undo or a Redo is about to decide, each with its song as it was compared: what Log History is
# told of them. Each is read by the table's key.
_TOLD_SQL = _PICKED_SQL + f"""
    select changes.library_id, changes.track_id, changes.field, changes.current_value, changes.proposed_value,
           matches.compared_title, matches.compared_artist
    from picked join active_library on true
    join {_CHANGES} changes on {_IS_PICKED_SQL}
    left join lateral (
      select stored.compared_title, stored.compared_artist from library.local_track_musicbrainz_matches stored
      where stored.library_id = changes.library_id and stored.track_id = changes.track_id offset 0) matches on true
    where %(decision)s = 'redo' or changes.leaves_at > %(now)s
    order by changes.track_id, changes.field
"""
# Whether a selection's run (rests) decides a change: with rests, one that follows the loose tracks' place.
_IN_RESTS_SQL = f"""(%(rests)s::jsonb is null or exists (
          select 1 from jsonb_to_recordset(%(rests)s::jsonb)
            as rest(section text, kind text, after_title text, after_track bigint)
          where rest.kind = '{KIND}' and rest.section = changes.queue_section
            and (changes.sort_title, changes.track_id) > (rest.after_title, rest.after_track)))"""
# Their next tracks after ``after``, by the table's key: what they list is decided where its state allows
# and the track was not asked again after ``started_at``, nor, of a selection's rest, decided after it.
_NEXT_TRACKS_SQL = f"""
    with active_library as (select %(library_id)s::bigint as library_id), page as materialized (
      select changes.track_id from {_CHANGES} changes
      where changes.library_id = %(library_id)s and changes.track_id > %(after)s
        and changes.queue_section = any(%(sections)s::text[]) and {_LISTED_NOW}
        and (%(kinds)s::text[] is null or '{KIND}' = any(%(kinds)s::text[]))
        and {_IN_RESTS_SQL}
      group by changes.track_id
      order by changes.track_id
      limit %(limit)s
    ), listed as materialized (
      select own.track_id, own.field, own.current_value, own.proposed_value, matches.untagged_folder_id,
             own.state = any(%(from_states)s::text[]) and own.on_page
               and coalesce(matches.observed_at <= %(started_at)s, false) as decidable
      from page
      left join lateral (  -- once for all changes of a track: when it was asked, and its folder
        select stored.observed_at, stored.untagged_folder_id from library.local_track_musicbrainz_matches stored
        where stored.library_id = %(library_id)s and stored.track_id = page.track_id offset 0) matches on true
      cross join lateral (
        select changes.track_id, changes.field, changes.current_value, changes.proposed_value,
               {_STATE_SQL} as state, (%(rests)s::jsonb is null or changes.decided_at is null
                      or changes.decided_at <= %(started_at)s) as on_page
        from {_CHANGES} changes
        where changes.library_id = %(library_id)s and changes.track_id = page.track_id
          and changes.queue_section = any(%(sections)s::text[]) and {_LISTED_NOW}
          and {_IN_RESTS_SQL} offset 0
      ) own
    )"""
# One statement reads the page, takes its folders and decides. A change that meanwhile became another one is left.
_DECIDE_NEXT_TRACKS_SQL = many_changes_sql(
    _NEXT_TRACKS_SQL + held_folders_sql("(select field, untagged_folder_id from listed where decidable)"),
    sets=_DECIDE, source="listed",
    where=f"""{FOLDERS_HELD_SQL} and listed.decidable
        and changes.library_id = %(library_id)s and changes.track_id = listed.track_id
        and changes.field = listed.field and changes.current_value = listed.current_value
        and changes.proposed_value = listed.proposed_value and {_STATE_SQL} = any(%(from_states)s::text[])""",
    result="""select (select max(track_id) from page) as last_track_id, (select count(*) from page) as tracks,
           (select count(*) from written) as decided, (select id from busy) as busy""")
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
_CLEAR_SQL = many_changes_sql(_active_library_cte(), sets="leaves_at = %(now)s", source="active_library",
                              # With the applied ones, the changes undone while they waited: each by the queue's index.
                              where="""changes.library_id = active_library.library_id
      and (changes.queue_section = 'applied' or changes.queue_section = 'review' and changes.state_key like 'ru%%')
      and changes.leaves_at > %(now)s""")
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
        and (changes.pending_write = 'put_back' or (not %(put_backs_only)s and {LOOSE_WRITTEN_NOW_SQL}))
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
    {match_of_sql("owed")}
    left join lateral (
      select files.id, files.private_path from library.local_track_files files
      where files.track_id = owed.track_id and files.scan_cache_stale is false
      order by files.id limit 1
    ) file on true
    order by owed.track_id
"""
# An old value put back while its change was redone: the file no longer has the new one, so its write is owed again.
_REDONE_MEANWHILE = "(done.put_back and changes.decision is distinct from 'undone' and changes.written_at is not null)"
_WRITTEN_SQL = f"""{HOLD_TRACK_SQL}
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
      and changes.proposed_value = done.proposed_value and {HELD_SQL}
"""
# The same of a write run's track, linked to the run (0976).
_WRITTEN_IN_RUN_SQL = _WRITTEN_SQL.replace(HOLD_TRACK_SQL, f"{HOLD_TRACK_SQL}, {LINK_CTES}", 1)
# A file that could not be saved: the changes it is still owed.
_FAILED_SQL = f"""{HOLD_TRACK_SQL}
    update {_CHANGES} changes set write_failed_at = %(now)s, write_failure = %(reason)s
    where changes.library_id = %(library_id)s and changes.track_id = %(track_id)s and changes.pending_write is not null
      and changes.field = any(%(fields)s::text[]) and {HELD_SQL}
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


def loose_params(queue_filter: QueueFilter | None, section: str | None = None) -> dict[str, object]:
    """The keys of the loose changes the queue lists, of its ``section`` or of both: every one, or a filter's."""
    if queue_filter is None:
        return {"loose_keys": listed_keys(section), "loose_left": []}
    return {"loose_keys": keys_of(queue_filter.stored(section)), "loose_left": keys_of(queue_filter.left)}


def decide_next_tracks(connection: Any, params: Mapping[str, object]) -> dict[str, object]:
    """One page of a decision on everything listed: its ``last_track_id``, how many ``tracks`` and how many changes were
    ``decided``. The transaction must be open."""
    return with_folders_held(connection, _DECIDE_NEXT_TRACKS_SQL, params, in_transaction=True)


class LooseTrackEdits:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._may_write = config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        with self._connect(self._database_url) as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                return [dict(row) for row in cursor.execute(sql, params).fetchall()]

    def _write_many(self, statement: str, params: Mapping[str, object]) -> int:
        with self._connect(self._database_url) as connection:
            return int(write_many(connection, statement, params)["written"])

    def counts(self, *, now: datetime) -> tuple[dict[str, tuple[int, int]], int]:
        """How many loose tracks and changes each section lists, how many tracks stand in both, with no changes of
        their own there, and how many changes Write to files writes now."""
        counted = self._rows(_COUNTS_SQL, {"now": now, "may_write": self._may_write})[0]
        listed = {section: (int(counted[f"{section}_tracks"]), int(counted[f"{section}_rows"] or 0))
                  for section in ("review", "applied")}
        return ({section: numbers for section, numbers in {**listed, BOTH: (int(counted["both_tracks"]), 0)}.items()
                 if numbers[0]}, int(counted["due"] or 0))

    def page(self, *, section: str, after: tuple[str, int] | None, limit: int, now: datetime,
             queue_filter: QueueFilter | None = None) -> tuple[list[dict[str, object]], bool]:
        """The section's next tracks in artist and title order after ``after`` (sort title, track), at most
        ``limit``, each with its ``changes`` of the section, and whether more follow; of ``queue_filter`` alone."""
        rows = self._rows(_PAGE_SQL, {
                                      "section": section, "now": now, "limit": int(limit) + 1,
                                      "after_title": after[0] if after else None,
                                      **loose_params(queue_filter, section),
                                      "after_track": int(after[1]) if after else 0})
        return rows[:int(limit)], len(rows) > int(limit)

    def decide(self, *, decision: str | None, from_states: tuple[str, ...], picked: list[Mapping[str, object]],
               actor_account_id: int | None, now: datetime, written: bool = False) -> int:
        """Record ``decision`` ("approved", "undone", "redo" to take an undone one back, or None to withdraw an
        approval; ``written``: of written changes, also those that left the queue) for the picked changes in one of ``from_states``; how many were decided. The album or artist of one
        song of an untagged folder is decided for all its songs: they are one release or none."""
        of_folders = self._changes_of_their_folders(picked)
        picked = list({(int(row["track_id"]), row["field"]): row for row in (*picked, *of_folders)}.values())
        params = {
            "decision": decision, "from_states": list(from_states), "account_id": actor_account_id, "now": now,
            "track_ids": [int(row["track_id"]) for row in picked],
            "fields": [str(row["field"]) for row in picked],
            "current_values": [str(row["current_value"]) for row in picked],
            "proposed_values": [str(row["proposed_value"]) for row in picked]}
        one, many, with_folders = ((_REDO_ONE_SQL, _REDO_PICKED_SQL, _REDO_FOLDERS_SQL) if decision == "redo"
                                   else (_UNDO_WRITE_ONE_SQL, _UNDO_WRITE_PICKED_SQL, _UNDO_WRITE_FOLDERS_SQL) if written
                                   else (_DECIDE_ONE_SQL, _DECIDE_PICKED_SQL, _DECIDE_FOLDERS_SQL))
        with self._connect(self._database_url) as connection:
            told = []
            if decision in ("undone", "redo"):
                with connection.cursor(row_factory=dict_row) as cursor:
                    told = cursor.execute(_TOLD_SQL, params).fetchall()
            if of_folders:
                written = int(with_folders_held(connection, with_folders, params)["written"])
            elif len(picked) > 1:
                written = int(write_many(connection, many, params)["written"])
            else:
                with connection.cursor(row_factory=dict_row) as cursor:
                    written = int(cursor.execute(one, params).fetchone()["written"])
            # An Undo or a Redo is told in Log History, an entry a song: only where every change read was decided.
            if told and written == len(told):
                append_many(connection, int(told[0]["library_id"]), musicbrainz_history.loose_entries(
                    "musicbrainz_change_redone" if decision == "redo" else "musicbrainz_change_undone", told))
            return written

    def _changes_of_their_folders(self, picked: list[Mapping[str, object]]) -> list[dict[str, object]]:
        """The album and artist changes of all songs of the picked ones' untagged folders; none without a folder."""
        named = [row for row in picked if row["field"] in ("album", "artist")]
        return self._rows(_FOLDER_CHANGES_SQL, {
            "track_ids": [int(row["track_id"]) for row in named],
            "current_values": [str(row["current_value"]) for row in named],
            "proposed_values": [str(row["proposed_value"]) for row in named],
            "fields": [str(row["field"]) for row in named]}) if named else []

    def clear_applied(self, *, now: datetime) -> int:
        """Clear applied: every applied, written or undone change leaves the queue. A put-back still owed is made."""
        return self._write_many(_CLEAR_SQL, {"now": now})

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

    def failed(self, due: Mapping[str, object], *, now: datetime, reason: str) -> None:
        """The file was left as it was: its changes say so, and why, until a write saves them."""
        with self._connect(self._database_url) as connection:
            connection.execute(_FAILED_SQL, {
                "library_id": int(due["library_id"]), "track_id": int(due["track_id"]), "now": now,
                "reason": reason[:1024], "fields": [change["field"] for change in due["changes"]]})

    def written(self, due: Mapping[str, object], *, now: datetime, run: WriteRun | None = None) -> None:
        """The file has the tags it was owed: one keyed update of the changes as they were listed, linked to the
        write ``run`` that wrote new values."""
        changes = due["changes"]
        new = sum(not change["put_back"] for change in changes)
        linked = run.params(int(due["library_id"]), [run.write(
            loose_ref(due["track_id"]), changes=new, written_at=now)]) if run is not None and new else {}
        with self._connect(self._database_url) as connection:
            # The file first: it marks its folder (0952), which a decision takes before the changes.
            if album_written(due, put_back=True) is not None:
                connection.execute(_KEEP_LOOSE_NO_MORE_SQL, {"file_id": int(due["file_id"])})
            connection.execute(_WRITTEN_IN_RUN_SQL if linked else _WRITTEN_SQL, {
                **linked,
                "library_id": int(due["library_id"]), "track_id": int(due["track_id"]), "now": now,
                "fields": [change["field"] for change in changes],
                "proposed_values": [change["proposed_value"] for change in changes],
                "put_backs": [bool(change["put_back"]) for change in changes]})
