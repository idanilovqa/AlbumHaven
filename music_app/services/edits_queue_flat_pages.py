"""A page of the Edits Queue's Flat view, read by the stored order (0950): whole albums and loose tracks by artist,
album title and key, both sections together. The page never sorts by a shown name.

The next page starts after the last album's stored place. An album renamed meanwhile into the part already read would
be on no page: a page also brings those moved since the page before it, which the cursor remembers. One that moved
down is met again further on; the reader keeps the one it has.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from music_app.services.edits_queue_states import STORED_SQL, QueueFilter, in_queue_sql
from music_app.services.musicbrainz_corrections_postgres import (
    MusicBrainzCorrectionsPostgresRepository, _active_library_cte, _kind_albums, _page_album, _page_statement,
    _row_mapping)
from music_app.services.musicbrainz_loose_track_edits import KEY_PREFIX, KIND, queue_item
from music_app.services.musicbrainz_loose_track_edits_postgres import (
    _CHANGES, _LISTED_NOW, _NO_FILTER, _STATE_SQL, filtered_page_sql, loose_filter)

SECTIONS = ("review", "applied")
# A place: the stored artist, title and key. The start of the list stands before every one of them.
Place = tuple[str, str, str]
_START: Place = ("", "", "")
_PLACE = 'groups.flat_artist, groups.flat_title, groups.album_key collate "C"'
_LISTED = """groups.library_id = (select library_id from active_library)
          and groups.section in ('applied', 'review') and groups.leaves_at > %(now)s"""
# The next albums by the order's index, each once with its changes in both sections; and with them, by the index of
# moved groups, the albums moved since the cursor's to a place it has passed, the oldest move first. A page that brings
# all of them remembers the newest move: an album moved to a place still ahead comes there, once.
def _albums_sql(next_albums: str, listed: str) -> str:
    return _active_library_cte() + f"""
    , newest as (
      select groups.flat_moved_at, groups.album_key from library.local_album_musicbrainz_correction_groups groups
      where groups.library_id = (select library_id from active_library) and groups.flat_moved_at is not null
      order by groups.flat_moved_at desc, groups.album_key collate "C" desc limit 1
    ), next as ({next_albums}
    ), moved as (
      select groups.flat_moved_at, groups.album_key collate "C" as album_key
      from library.local_album_musicbrainz_correction_groups groups
      where {listed} and (groups.flat_moved_at, groups.album_key collate "C")
                          > (%(moved_at)s::timestamptz, %(moved_key)s)
        and ({_PLACE}) <= (%(after_artist)s, %(after_title)s, %(after_key)s)
      group by 1, 2 order by 1, 2 limit %(limit)s
    )
    select 'next' as origin, next.flat_artist, next.flat_title, next.album_key, next.row_count,
           null::timestamptz as moved_at from next
    union all
    select 'moved', null, null, moved.album_key, 0, moved.flat_moved_at from moved
    union all
    select 'newest', null, null, newest.album_key, 0, newest.flat_moved_at from newest;
"""


_ALBUMS_SQL = _albums_sql(f"""
      select groups.flat_artist, groups.flat_title, groups.album_key collate "C" as album_key,
             sum(groups.row_count)::integer as row_count
      from library.local_album_musicbrainz_correction_groups groups
      where {_LISTED} and ({_PLACE}) > (%(after_artist)s, %(after_title)s, %(after_key)s)
      group by {_PLACE} order by {_PLACE} limit %(limit)s""", _LISTED)
# The same of a filtered queue: the next albums of each wanted state and kind by 0961's index, of the kinds there are,
# then every album once with its changes in all of them.
_FILTERED = f"""groups.library_id = (select library_id from active_library) and {STORED_SQL}
          and {in_queue_sql("groups")}"""
_FILTERED_ALBUMS_SQL = _albums_sql(f"""
      select found.flat_artist, found.flat_title, found.album_key, sum(found.row_count)::integer as row_count
      from (
        select distinct counts.section, counts.grouping from library.musicbrainz_correction_state_counts counts
        where counts.library_id = (select library_id from active_library) and counts.section = any(%(stored)s::text[])
          and (%(state_kinds)s::text[] is null or counts.grouping = any(%(state_kinds)s::text[]))
      ) wanted
      cross join lateral (
        select groups.flat_artist, groups.flat_title, groups.album_key collate "C" as album_key,
               sum(groups.row_count) as row_count
        from library.local_album_musicbrainz_correction_groups groups
        where {_FILTERED} and groups.section = wanted.section and groups.grouping = wanted.grouping
          and ({_PLACE}) > (%(after_artist)s, %(after_title)s, %(after_key)s)
        group by {_PLACE} order by {_PLACE} limit %(limit)s
      ) found
      group by 1, 2, 3 order by 1, 2, 3 limit %(limit)s""", f"""{_FILTERED}
          and groups.section = any(%(stored)s::text[])
          and (%(state_kinds)s::text[] is null or groups.grouping = any(%(state_kinds)s::text[]))""")
# The next loose tracks by their own index of the same order, each with its changes in both sections.
_LOOSE_KEY = f"""('{KEY_PREFIX}' || changes.track_id::text) collate "C\""""
_LOOSE_ORDER = ("changes.flat_artist", "changes.flat_title", _LOOSE_KEY)
_LOOSE_AFTER = f"({', '.join(_LOOSE_ORDER)}) > (%(after_artist)s, %(after_title)s, %(after_key)s)"
_LOOSE_TRACKS = f"""
      select changes.library_id, changes.flat_artist, changes.flat_title, {_LOOSE_KEY}, changes.track_id
      from active_library
      join {_CHANGES} changes on changes.library_id = active_library.library_id
      where changes.leaves_at > %(now)s and {_LOOSE_AFTER}
      group by changes.library_id, {', '.join(_LOOSE_ORDER)}, changes.track_id
      order by {', '.join(_LOOSE_ORDER)}
      limit %(limit)s"""


def _loose_sql(tracks: str) -> str:
    return _active_library_cte() + f"""
    , page as materialized ({tracks}
    )
    select page.track_id, page.flat_artist, page.flat_title, listed.queue_section as section, matches.compared_title,
           matches.compared_artist, matches.compared_album, matches.observed_at as asked_at, listed.changes
    from page
    join library.local_track_musicbrainz_matches matches
      on matches.library_id = page.library_id and matches.track_id = page.track_id
    cross join lateral (
      select changes.queue_section, jsonb_agg(jsonb_build_object(
               'field', changes.field, 'current_value', changes.current_value,
               'proposed_value', changes.proposed_value, 'certain', changes.state = 'certain',
               'found_by', changes.found_by, 'state', {_STATE_SQL})) as changes
      from {_CHANGES} changes
      where changes.library_id = page.library_id and changes.track_id = page.track_id and {_LISTED_NOW}
      group by changes.queue_section
    ) listed;
"""


_LOOSE_SQL = _loose_sql(_LOOSE_TRACKS)
_FILTERED_LOOSE_SQL = _loose_sql(filtered_page_sql(_LOOSE_ORDER, _LOOSE_AFTER, section=False))
_THROUGH_SQL = _active_library_cte() + f"""
    select 1 from library.local_album_musicbrainz_correction_groups groups
    where {_LISTED} and groups.album_key = %(through)s and ({_PLACE}) > (%(artist)s, %(title)s, %(key)s) limit 1;
"""


class EditsQueueFlatPages(MusicBrainzCorrectionsPostgresRepository):
    """The queue's repository with the Flat view's pages."""

    def page(self, *, after: Mapping[str, object] | None, limit: int, rows: int, now: datetime,
             through: str | None = None, queue_filter: QueueFilter | None = None) -> dict[str, object]:
        """At most ``limit`` albums and loose tracks after the cursor ``after`` ({"place", "moved_at", "moved_key"}),
        ending at about ``rows`` changes, the moved ones before them; each entry one section's changes. ``next`` is
        the cursor of the next page, None at the end. Read through an album, ``reached`` once no later page holds it.
        With ``queue_filter``, only its changes."""
        place: Place = tuple(after["place"]) if after else _START
        params = {"after_artist": place[0], "after_title": place[1], "after_key": place[2], "now": now,
                  "moved_at": after["moved_at"] if after else None, "moved_key": after["moved_key"] if after else "",
                  "limit": int(limit) + 1, **(_NO_FILTER if queue_filter is None else loose_filter(queue_filter))}
        kinds = None if queue_filter is None else queue_filter.kinds
        statement, wanted = _page_statement(queue_filter)
        with self._connect_for_page(self._database_url) as connection:
            read = [_row_mapping(row) for row in connection.execute(
                _ALBUMS_SQL if queue_filter is None else _FILTERED_ALBUMS_SQL, params).fetchall()]
            loose = [_row_mapping(row) for row in connection.execute(
                _LOOSE_SQL if queue_filter is None else _FILTERED_LOOSE_SQL, params).fetchall()] \
                if kinds is None or KIND in kinds else []
            following = {_place(row, row["album_key"]): row["row_count"] for row in read if row["origin"] == "next"}
            tracks: dict[Place, list[Mapping[str, object]]] = {}
            for row in loose:
                tracks.setdefault(_place(row, f"{KEY_PREFIX}{row['track_id']}"), []).append(row)
            # Each stream is in this order and holds one more than a page, so the first ``limit`` of both are exact.
            ordered = sorted([*following, *tracks])
            kept, counted = [], 0
            for entry in ordered[:limit]:
                if counted >= rows:
                    break
                kept.append(entry)
                counted += following[entry] if entry in following else sum(len(row["changes"]) for row in tracks[entry])
            moved = [row for row in read if row["origin"] == "moved"]
            brought = [str(row["album_key"]) for row in moved[:limit]]
            keys = sorted({*brought, *(entry[2] for entry in kept if entry in following)})
            stored: dict[str, list[dict[str, object]]] = {}
            for row in map(_row_mapping, connection.execute(statement, {
                    "sections": list(SECTIONS), "kinds": None if kinds is None else list(kinds), "patterns": None,
                    "now": now, "album_keys": keys, **wanted}).fetchall() if keys else ()):
                stored[str(row["album_key"])] = [_page_album(album, "") for album in _kind_albums(row)]
            self._add_move_homes(connection, [album for listed in stored.values() for album in listed])
            last = kept[-1] if kept else place
            more = len(kept) < len(ordered) or len(moved) > limit
            passed = moved[limit - 1:limit] if len(moved) > limit else [row for row in read if row["origin"] == "newest"]
            reached = not (through and more and connection.execute(_THROUGH_SQL, {
                "through": through, "artist": last[0], "title": last[1], "key": last[2], "now": now}).fetchall())
        entries = [album for key in dict.fromkeys(brought) for album in stored.get(key, ())]
        for entry in kept:
            if entry in tracks:
                entries += [{**queue_item(row), "section": row["section"]} for row in tracks[entry]]
            elif entry[2] not in brought:
                entries += stored.get(entry[2], ())
        # Before any album ever moved, every move is a new one. The newest may leave the queue: the cursor never goes back.
        moved_at, moved_key = max([(after["moved_at"], str(after["moved_key"])) if after else (_NEVER, ""),
                                   *((row["moved_at"], str(row["album_key"])) for row in passed)])
        cursor = {"place": last, "moved_at": moved_at, "moved_key": moved_key}
        return {"albums": entries, "next": cursor if more else None, "reached": reached}


_NEVER = datetime.fromisoformat("1970-01-01T00:00:00+00:00")


def _place(row: Mapping[str, object], key: object) -> Place:
    return str(row["flat_artist"]), str(row["flat_title"]), str(key)
