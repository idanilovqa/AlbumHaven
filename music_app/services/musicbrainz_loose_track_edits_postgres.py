"""The stored side of the Edits Queue's Loose Tracks rows (0761): counts, pages, decisions and the writer's list.

Every read is keyed by the active library and reads one of the table's two partial indexes: the queue's
(library, section, artist and title, track) or the writer's (library, track). Nothing reads the library's tracks.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row

from music_app.services.musicbrainz_corrections_postgres import _WRITES_AUTOMATIC_SQL, leaving_hour_sql
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.postgres_connections import leased_connection

# A row's state as the queue shows it. A written title reads "applied" like one shown only: its Undo is the same
# button, and the writer puts the old title back.
_STATE_SQL = """case when matches.decision = 'undone' then 'undone'
                     when matches.written_at is not null or matches.state = 'certain' then 'applied'
                     when matches.decision = 'approved' then 'approved'
                     else 'pending' end"""
_LISTED = "matches.queue_section is not null and matches.leaves_at > %(now)s"
# What Write to files writes: an approved title, and a certain one where the library writes automatic changes.
_WRITTEN_NOW = f"(matches.pending_write = 'approved' or (matches.pending_write = 'auto' and {_WRITES_AUTOMATIC_SQL}))"
_COUNTS_SQL = _active_library_cte() + f"""
    select matches.queue_section as section, count(*) as tracks,
           count(*) filter (where {_WRITTEN_NOW}) as due
    from active_library
    join library.local_track_musicbrainz_matches matches on matches.library_id = active_library.library_id
    where {_LISTED}
    group by matches.queue_section
"""
_PAGE_SQL = _active_library_cte() + f"""
    select matches.library_id, matches.track_id, matches.compared_title, matches.compared_artist,
           matches.compared_album, matches.proposed_title, matches.sort_title, matches.state = 'certain' as certain,
           {_STATE_SQL} as state
    from active_library
    join library.local_track_musicbrainz_matches matches on matches.library_id = active_library.library_id
    where matches.queue_section = %(section)s and matches.leaves_at > %(now)s
      and (%(after_title)s::text is null or (matches.sort_title, matches.track_id) > (%(after_title)s, %(after_track)s))
    order by matches.sort_title, matches.track_id
    limit %(limit)s
"""
_LEAVES = leaving_hour_sql("%(now)s::timestamptz")
# The decision's effect on a row in one of the states it may decide: an approval or its withdrawal leaves the row
# where it is; an Undo ends it (it leaves with the applied rows) and, of a written title, owes the file its old one.
_DECIDE = f"""update library.local_track_musicbrainz_matches matches
    set decision = %(decision)s, decided_at = %(now)s, decided_by_account_id = %(account_id)s,
        leaves_at = case when %(decision)s = 'undone' then {_LEAVES} else matches.leaves_at end
"""
# The picked rows are a page at most, computed once and each joined by the table's key.
_DECIDE_PICKED_SQL = _active_library_cte() + f""",
    picked as materialized (
      select * from unnest(%(track_ids)s::bigint[], %(current_values)s::text[], %(proposed_values)s::text[])
        as named(track_id, current_value, proposed_value)
    )
    {_DECIDE}
    from active_library, picked
    where matches.library_id = active_library.library_id and matches.track_id = picked.track_id
      and matches.compared_title = picked.current_value and matches.proposed_title = picked.proposed_value
      and {_LISTED} and {_STATE_SQL} = any(%(from_states)s::text[])
    returning matches.track_id
"""
_DECIDE_SECTION_SQL = _active_library_cte() + f"""
    {_DECIDE}
    from active_library
    where matches.library_id = active_library.library_id and matches.queue_section = %(section)s
      and matches.leaves_at > %(now)s and {_STATE_SQL} = any(%(from_states)s::text[])
    returning matches.track_id
"""
_CLEAR_SQL = _active_library_cte() + """
    update library.local_track_musicbrainz_matches matches set leaves_at = %(now)s
    from active_library
    where matches.library_id = active_library.library_id and matches.queue_section = 'applied'
      and matches.leaves_at > %(now)s
    returning matches.track_id
"""
# The tracks the writer owes a title, each with its live file, by track; a page at a time.
_DUE_SQL = _active_library_cte() + f"""
    select matches.library_id, matches.track_id, matches.compared_title, matches.compared_artist,
           matches.compared_album, matches.proposed_title, matches.pending_write = 'put_back' as put_back,
           file.private_path as path
    from active_library
    join library.local_track_musicbrainz_matches matches on matches.library_id = active_library.library_id
    left join lateral (
      select files.private_path from library.local_track_files files
      where files.track_id = matches.track_id and files.scan_cache_stale is false
      order by files.id limit 1
    ) file on true
    where matches.pending_write is not null and matches.track_id > %(after)s
      and (matches.pending_write = 'put_back' or (not %(put_backs_only)s and {_WRITTEN_NOW}))
      and (%(track_ids)s::bigint[] is null or matches.track_id = any(%(track_ids)s::bigint[]))
    order by matches.track_id
    limit %(limit)s
"""
_WRITTEN_SQL = f"""
    update library.local_track_musicbrainz_matches matches
    set written_at = case when %(put_back)s then matches.written_at else %(now)s end,
        put_back_at = case when %(put_back)s then %(now)s else matches.put_back_at end,
        leaves_at = {_LEAVES}
    where matches.library_id = %(library_id)s and matches.track_id = %(track_id)s
      and matches.pending_write is not null and (matches.pending_write = 'put_back') = %(put_back)s
      and matches.proposed_title = %(proposed_title)s
"""


class LooseTrackEdits:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection
        self._may_write = config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        with self._connect(self._database_url) as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                return [dict(row) for row in cursor.execute(sql, params).fetchall()]

    def counts(self, *, now: datetime) -> tuple[dict[str, int], int]:
        """How many loose tracks each section lists, and how many Write to files writes now."""
        counted = self._rows(_COUNTS_SQL, {"now": now, "may_write": self._may_write})
        return ({str(row["section"]): int(row["tracks"]) for row in counted},
                sum(int(row["due"]) for row in counted))

    def page(self, *, section: str, after: tuple[str, int] | None, limit: int,
             now: datetime) -> tuple[list[dict[str, object]], bool]:
        """The section's next tracks in artist and title order after ``after`` (sort title, track), at most
        ``limit``, and whether more follow."""
        rows = self._rows(_PAGE_SQL, {"section": section, "now": now, "limit": int(limit) + 1,
                                      "after_title": after[0] if after else None,
                                      "after_track": int(after[1]) if after else 0})
        return rows[:int(limit)], len(rows) > int(limit)

    def decide(self, *, decision: str | None, from_states: tuple[str, ...], section: str | None,
               picked: list[Mapping[str, object]] | None, actor_account_id: int | None, now: datetime) -> int:
        """Record ``decision`` ("approved", "undone", or None to withdraw an approval) for the picked tracks, each
        named by its change, or for every track of ``section``, in one of ``from_states``; how many were decided."""
        params = {"decision": decision, "from_states": list(from_states), "account_id": actor_account_id, "now": now}
        if picked is None:
            return len(self._rows(_DECIDE_SECTION_SQL, {**params, "section": section}))
        if not picked:
            return 0
        return len(self._rows(_DECIDE_PICKED_SQL, {
            **params, "track_ids": [int(row["track_id"]) for row in picked],
            "current_values": [str(row["current_value"]) for row in picked],
            "proposed_values": [str(row["proposed_value"]) for row in picked]}))

    def clear_applied(self, *, now: datetime) -> int:
        """Clear applied: every applied, written or undone title leaves the queue. A put-back still owed is made."""
        return len(self._rows(_CLEAR_SQL, {"now": now}))

    def due(self, *, after: int = 0, limit: int, track_ids: list[int] | None = None,
            put_backs_only: bool = False) -> list[dict[str, object]]:
        """The next tracks whose file is owed a title (a write, or an undone write's old title; the latter alone
        with ``put_backs_only``), after track ``after``; of ``track_ids`` alone when given. ``path`` is None for a
        track with no live file."""
        return self._rows(_DUE_SQL, {"after": int(after), "limit": int(limit), "may_write": self._may_write,
                                     "track_ids": track_ids, "put_backs_only": bool(put_backs_only)})

    def written(self, due: Mapping[str, object], *, now: datetime) -> None:
        """The file has the title it was owed: one keyed update of the row as it was listed."""
        with self._connect(self._database_url) as connection:
            connection.execute(_WRITTEN_SQL, {
                "library_id": int(due["library_id"]), "track_id": int(due["track_id"]),
                "put_back": bool(due.get("put_back")), "proposed_title": str(due["proposed_title"]), "now": now})
