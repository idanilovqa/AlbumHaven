"""Reads and writes of what the library could contribute to MusicBrainz (Delivery 8, migrations 0650 and 0655).

The database keeps ``library.musicbrainz_contribution_items`` current: the gaps, the same for everyone. This module
pages over it, reads the evidence of one item by key, and records what a user did with it in
``library.musicbrainz_contribution_work``. That work is the user's own: every read and write here names the account,
and none returns or changes another's.

After "submitted" MusicBrainz is asked again through the existing lookups, at once, then quietly every few days until
it has the information or a month has passed. A lookup can change what the library is matched to, so only the word of a
user who may start lookups (``may_look_up``) starts them; anyone else's waits for the library's own next check.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from music_app.services.album_research_postgres import release_pages, web_facts
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_artist_relationships import load_discogs_artist_relationships
from music_app.services.discogs_metadata import artist_name
from music_app.services.filename_evidence import title_missing
from music_app.services.musicbrainz_contributions import DISCOGS_KINDS, one_copy
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _row_mapping,
    _transaction,
)
from music_app.services.musicbrainz_problem_labels import ALBUM_ITEM_KEY_PREFIX, RETIRED_LABELS
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.musicbrainz_seeding import MOST_SERIES_ALBUMS
from music_app.services.postgres_connections import pooled_connection

KINDS = (
    "add_release", "add_edition", "add_artist", "tracklist", "track_lengths", "credits", "release_details",
    "release_type", "release_facts", "artist_link", "aliases", "memberships", "artist_facts", "recording_work",
    "duplicate_recordings", "series_albums", "discogs_missing", "discogs_facts")
VIEWS = ("open", "submitted", "applied")
# "new" takes a mistaken "submitted" back.
STATES = frozenset({"new", "prepared", "opened", "submitted"})
PAGE_SIZE = 50
# A kind with more than this many shows "1000+".
MOST_COUNTED = 1000
MOST_FOR_ONE = 200
_MOST_SERIES_ALBUMS = 200
# An edit MusicBrainz votes on is applied within a week, and its copy here follows: daily at first, then now and then.
_LOOKUPS = 14
_DAILY_LOOKUPS = 7
_DUE_AT_ONCE = 5

# What the asking user did with an item; none is "new".
_OWN_WORK = """left join library.musicbrainz_contribution_work work
      on work.account_id = %(account_id)s and work.item_id = items.id"""
# What the user did with an item. A suggestion stays listed until it is done or no longer true: nothing puts one
# away, and one put away before that was so (the stored state "dismissed") is listed as new.
_STATE = "coalesce(nullif(work.state, 'dismissed'), 'new')"
# The list's tabs for the asking user.
_IN_VIEW = {
    "open": f"items.is_open and {_STATE} <> 'submitted'",
    "submitted": "items.is_open and work.state = 'submitted'",
    "applied": "not items.is_open and items.is_applied and work.state in ('opened', 'submitted')",
}
_SHOWN = "items.is_open"
_ITEM = f"""items.id, items.kind, items.title, items.artist, {_STATE} as state, work.state_at,
           case {" ".join(f"when {condition} then '{view}'" for view, condition in _IN_VIEW.items())}
                else 'hidden' end as view,
           items.target_mbid::text as target_mbid, items.series_mbid::text as series_mbid,
           work.chosen_fields, items.album_id, items.local_artist_id, items.recording_mbid::text as recording_mbid,
           items.other_mbid::text as other_mbid, items.library_id, items.sort_title,
           work.returned_mbid::text as returned_mbid"""

_PAGE_SQL = _active_library_cte() + f"""
    select {_ITEM}
    from active_library join library.musicbrainz_contribution_items items on items.library_id = active_library.library_id
    {_OWN_WORK}
    where {{view}} {{kind}} {{search}} {{after}}
    order by items.sort_title, items.id limit %(limit)s;
"""
# What the search box holds, found through the trigram index of 0658 over the folded text's bytes and then tested
# against the text itself; a kind whose name the typed text is part of is found by its key.
SEARCH_FROM = 2
_SEARCH = """and (library.search_text_hex(items.search_text) like %(found_hex)s and items.search_text like %(found)s
                  or items.kind = any(%(found_kinds)s::text[]))"""
# A search's counts follow its rows: each kind's found rows, counted up to the most shown.
_FOUND_COUNTS_SQL = _active_library_cte() + f"""
    select kinds.kind, counted.count
    from active_library cross join unnest(%(kinds)s::text[]) kinds(kind)
    cross join lateral (
      select count(*)::integer as count from (
        select 1 from library.musicbrainz_contribution_items items {_OWN_WORK}
        where items.library_id = active_library.library_id and items.kind = kinds.kind and {{view}} {_SEARCH}
        limit %(most)s) few) counted
    where counted.count > 0;
"""
# How many of each kind are left to do, each counted up to the most shown.
_OPEN_COUNTS_SQL = _active_library_cte() + f"""
    select kinds.kind, counted.count
    from active_library cross join unnest(%(kinds)s::text[]) kinds(kind)
    cross join lateral (
      select count(*)::integer as count from (
        select 1 from library.musicbrainz_contribution_items items {_OWN_WORK}
        where items.library_id = active_library.library_id and items.kind = kinds.kind and {_IN_VIEW["open"]}
        limit %(most)s) few) counted
    where counted.count > 0;
"""
# The other tabs hold only what the user did, read from there.
_OWN_COUNTS_SQL = _active_library_cte() + """
    select items.kind, least(count(*), %(most)s)::integer as count
    from active_library join library.musicbrainz_contribution_work work on work.account_id = %(account_id)s
    join library.musicbrainz_contribution_items items
      on items.id = work.item_id and items.library_id = active_library.library_id
    where {view} group by items.kind;
"""
# The one-time fill while it runs: one row by its key.
_FILL_SQL = _active_library_cte() + """
    select least(fill.done, fill.total) as done, fill.total
    from active_library join library.musicbrainz_contribution_fill fill on fill.library_id = active_library.library_id
    where fill.completed_at is null;
"""
_FILL_BATCH = 200
_ONE_SQL = _active_library_cte() + f"""
    select {_ITEM}
    from active_library join library.musicbrainz_contribution_items items
      on items.library_id = active_library.library_id and items.id = %(id)s
    {_OWN_WORK}
    where {_SHOWN};
"""
# What one row of Problematic Files is about: an album with its tracks' recordings, or an artist.
_ALBUM_RECORDINGS = """
    select identity.recording_mbid from library.local_tracks tracks
    join library.local_track_identities identity on identity.track_id = tracks.id
    where tracks.album_id = albums.id and identity.recording_mbid is not null"""
_ABOUT = {
    "album_key": f"""
      select items.id from library.local_albums albums join library.musicbrainz_contribution_items items
        on items.album_id = albums.id
      where albums.library_id = active_library.library_id and albums.album_key = %(value)s
      union
      select items.id from library.local_albums albums join library.musicbrainz_contribution_items items
        on items.recording_mbid in ({_ALBUM_RECORDINGS})
      where albums.library_id = active_library.library_id and albums.album_key = %(value)s
      union
      select items.id from library.local_albums albums join library.musicbrainz_contribution_items items
        on items.other_mbid in ({_ALBUM_RECORDINGS})
      where albums.library_id = active_library.library_id and albums.album_key = %(value)s""",
    "local_artist_id": """
      select items.id from library.musicbrainz_contribution_items items
      where items.library_id = active_library.library_id and items.local_artist_id = %(value)s""",
}
_ABOUT_SQL = {name: _active_library_cte() + f"""
    select {_ITEM}
    from active_library cross join lateral ({ids}) found
    join library.musicbrainz_contribution_items items
      on items.id = found.id and items.library_id = active_library.library_id
    {_OWN_WORK}
    where {_SHOWN}
    order by array_position(%(kinds)s::text[], items.kind), items.sort_title, items.id limit %(limit)s;
""" for name, ids in _ABOUT.items()}

_ALBUM_SQL = f"""
    select albums.album_key, albums.title, albums.corrected_title, albums.corrected_album_artist, types.album_type as type,
           types.source as type_source, coalesce(chose.chosen_by = %(account_id)s, false) as type_mine,
           artists.id as artist_id, artists.name as artist_name,
           known.mbid::text as artist_mbid, known.canonical_name, decision.disc_position,
           decision.track_pairing as pairing, decision.signals,
           case when groups.mbid is not null then jsonb_build_object(
             'mbid', groups.mbid, 'title', groups.title, 'primary_type', groups.primary_type,
             'secondary_types', groups.secondary_types) end as release_group,
           case when decision.state = 'release' then jsonb_build_object(
             'mbid', releases.mbid, 'title', releases.title, 'release_date', releases.release_date,
             'country', releases.country, 'barcode', releases.barcode, 'artist_credit', releases.artist_credit,
             'media', releases.media) end as release,
           case when discogs.id is not null then jsonb_build_object(
             'id', discogs.id, 'title', discogs.title, 'release_year', discogs.release_year,
             'released', discogs.released, 'country', discogs.country, 'labels', discogs.labels,
             'formats', discogs.formats, 'barcodes', discogs.barcodes, 'artists', discogs.artists,
             'tracks', discogs.tracks) end as discogs,
           case when link.release_mbid = decision.release_mbid then link.how end as discogs_link,
           -- 0657's one test of what the release lacks and Discogs states: the list's rows rest on the same.
           case when decision.state = 'release' and discogs.id is not null then library.release_detail_values(
             releases.barcode, releases.release_date::text, releases.country, discogs.barcodes,
             coalesce(discogs.released, discogs.release_year)::text, discogs.country) end as detail_values,
           -- The edition check's closest release, where Discogs has the album and lacks this edition (0537).
           case when edition.discogs_lacks = 'edition' and not edition.search_outdated
                then edition.searched -> 'closest' ->> 'id' end as discogs_closest
    from library.local_albums albums
    left join library.local_artists artists on artists.id = albums.artist_id
    left join library.local_album_artist_identities identity
      on identity.library_id = albums.library_id and identity.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches matched
      on matched.library_id = albums.library_id and matched.local_artist_id = artists.id and matched.state = 'matched'
    left join integration.musicbrainz_artists known on known.mbid = coalesce(identity.artist_mbid, matched.artist_mbid)
    left join library.local_album_types types on types.album_id = albums.id
    left join library.local_album_type_choices chose on chose.album_id = albums.id
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join library.local_album_discogs_editions edition
      on edition.library_id = albums.library_id and edition.album_key = albums.album_key
    left join integration.discogs_releases discogs
      on discogs.id = coalesce({discogs_release_id_sql("albums")},
                               case when edition.state = 'matched' then edition.discogs_release_id end)
    left join integration.discogs_release_musicbrainz_releases link on link.discogs_release_id = discogs.id
    where albums.id = %(album_id)s;
"""
# The file's name only tells a real title from one the scanner took from it; it goes no further than ``_track``.
_TRACKS_SQL = f"""
    select tracks.title, tracks.disc_number, tracks.track_number, tracks.duration_seconds,
           case when tracks.artist_id = %(album_artist_id)s then %(album_artist)s else artists.name end as artist,
           tracks.corrected_title, tracks.corrected_artist, tracks.corrected_track_number,
           files.file_name
    from library.local_tracks tracks
    -- The album's own artist is already read: only another one's name is looked up.
    left join library.local_artists artists
      on artists.id = case when tracks.artist_id is distinct from %(album_artist_id)s then tracks.artist_id end
    left join lateral (
      select regexp_replace(private_path, '^.*[/\\\\]', '') as file_name from library.local_track_files
      where track_id = tracks.id and scan_cache_stale is false order by id limit 1) files on true
    where tracks.album_id = %(album_id)s and {COMPARED_TRACK_SQL}
    order by nullif(tracks.disc_number, 0) nulls first, tracks.track_number, tracks.title limit 2000;
"""
_ARTIST_SQL = """
    select artists.id, artists.name, known.mbid::text as mbid, known.canonical_name, known.preferred_native_name,
           known.discogs_artist_id, discogs.country,
           array(select aliases.alias_name from integration.musicbrainz_artist_aliases aliases
                 where aliases.artist_mbid = known.mbid) as aliases
    from library.local_artists artists
    left join library.local_artist_musicbrainz_matches matched
      on matched.library_id = artists.library_id and matched.local_artist_id = artists.id and matched.state = 'matched'
    left join integration.musicbrainz_artists known on known.mbid = matched.artist_mbid
    left join library.local_artist_discogs_identities identity
      on identity.library_id = artists.library_id and identity.local_artist_id = artists.id and identity.state = 'found'
    left join integration.discogs_artists discogs on discogs.id = identity.discogs_artist_id
    where artists.id = %(local_artist_id)s;
"""
_ARTIST_FACTS_SQL = """
    select id, disc_number, track_number, field, value, role, url, site from library.web_facts
    where library_id = %(library_id)s and local_artist_id = %(local_artist_id)s and musicbrainz_has_at is null
      and field <> 'note' order by field, id;
"""
# The members Discogs lists and MusicBrainz's page of the group lacks (0654), by the artist's key.
_MEMBERS_SQL = "select library.discogs_members_musicbrainz_lacks(%(library_id)s, %(local_artist_id)s) as names;"
# MusicBrainz's page of a group is read again by Delivery 7's own worker.
_READ_MEMBERS_AGAIN_SQL = """
    update integration.musicbrainz_family_artists set due_at = %(now)s where mbid = any(%(groups)s::uuid[]);
"""
_RECORDINGS_SQL = """
    select recordings.mbid::text as mbid, recordings.title, recordings.length_ms, recordings.artist_credit,
           inferred.work_mbid::text as work_mbid, works.title as work_title, inferred.basis, inferred.evidence_count,
           inferred.evidence_recording_mbid::text as evidence_recording_mbid
    from integration.musicbrainz_recordings recordings
    left join library.inferred_recording_works inferred
      on inferred.recording_mbid = recordings.mbid and inferred.library_id = %(library_id)s
    left join integration.musicbrainz_works works on works.mbid = inferred.work_mbid
    where recordings.mbid in (%(recording_mbid)s::uuid, %(other_mbid)s::uuid);
"""

# The labels Problematic Files stores for the album: its own item's by the album's index, and the item of an album
# listed by its labels alone by its key. Both are the persisted index's rows; nothing is evaluated here.
_ALBUM_LABELS_SQL = """
    select distinct reason
    from (select item from library.problematic_index_items
          where library_id = %(library_id)s and album_id = %(album_id)s
          union all
          select item from library.problematic_index_items
          where library_id = %(library_id)s and item_key = %(item_key)s) found,
         jsonb_array_elements_text(case when jsonb_typeof(found.item -> 'problem_reasons') = 'array'
                                        then found.item -> 'problem_reasons' else '[]'::jsonb end) reason
    order by reason limit 50;
"""

# The albums a series' own list has and MusicBrainz's series lacks, in the list's order.
_SERIES_SQL = """
    select release_group_mbid::text as release_group_mbid, title, artist, list_number, sources
    from library.musicbrainz_series_missing_albums
    where library_id = %(library_id)s and series_mbid = %(series_mbid)s::uuid and musicbrainz_has_at is null
    order by case when list_number ~ '^[0-9]{1,9}$' then list_number::integer end nulls last, title, release_group_mbid
    limit %(limit)s;
"""

# The item, held so that it is not closed meanwhile.
_HOLD_SQL = _active_library_cte() + """
    select items.id from active_library join library.musicbrainz_contribution_items items
      on items.library_id = active_library.library_id and items.id = %(id)s
    where items.is_open and (%(state)s = 'new' or items.kind <> all(%(discogs)s::text[]))
    for update of items;
"""
_READ_ONE_SQL = f"select {_ITEM} from library.musicbrainz_contribution_items items {_OWN_WORK} where items.id = %(id)s;"
_FORGET_WORK_SQL = """
    delete from library.musicbrainz_contribution_work where account_id = %(account_id)s and item_id = %(id)s;
"""
# The return key is of this opening of MusicBrainz's form. It outlives "I submitted it", which may be said before
# MusicBrainz's own button is pressed; what came back stays only with the user's word after it.
_SAVE_WORK_SQL = """
    insert into library.musicbrainz_contribution_work as kept (
      account_id, item_id, state, state_at, chosen_fields, return_key)
    values (%(account_id)s, %(id)s, %(state)s, %(now)s, %(fields)s::text[], %(return_key)s::uuid)
    on conflict (account_id, item_id) do update
    set state = excluded.state, state_at = excluded.state_at,
        chosen_fields = coalesce(excluded.chosen_fields, kept.chosen_fields),
        return_key = case excluded.state when 'opened' then excluded.return_key when 'submitted' then kept.return_key end,
        returned_mbid = case when excluded.state = 'submitted' and kept.state = 'submitted' then kept.returned_mbid end;
"""
# This library's copy of MusicBrainz follows about an hour behind: a submitted edit is first asked about after that.
_FIRST_ASK = timedelta(minutes=70)
_ASK_AGAIN_SQL = """
    update library.musicbrainz_contribution_items
    set lookup_wanted = true, lookup_due_at = %(due_at)s, lookup_count = 0 where id = %(id)s;
"""
_ASK_NO_MORE_SQL = """
    update library.musicbrainz_contribution_items items
    set lookup_wanted = false, lookup_due_at = null, lookup_count = 0
    where items.id = %(id)s and items.lookup_wanted and not exists (
      select 1 from library.musicbrainz_contribution_work work where work.item_id = items.id and work.state = 'submitted');
"""
# MusicBrainz sent the browser back with the release it made: the key, this user's own, is used up.
_SAVE_RETURNED_SQL = _active_library_cte() + """
    update library.musicbrainz_contribution_work work
    set state = 'submitted', state_at = %(now)s, return_key = null, returned_mbid = %(release_mbid)s::uuid
    from active_library join library.musicbrainz_contribution_items items on items.library_id = active_library.library_id
    where items.id = %(id)s and items.is_open and items.kind in ('add_release', 'add_edition')
      and work.item_id = items.id and work.account_id = %(account_id)s and work.return_key = %(return_key)s::uuid
    returning work.item_id;
"""
# The releases this library's tracks are of, with the recording: each is read from MusicBrainz again.
_FORGET_RECORDING_SQL = """
    with held as (
      select tracks.album_id, identity.release_mbid
      from library.local_track_identities identity join library.local_tracks tracks on tracks.id = identity.track_id
      where identity.library_id = %(library_id)s and identity.recording_mbid = any(%(recordings)s::uuid[])
      limit 50
    ), forgotten as (
      delete from integration.musicbrainz_release_recording_reads reads using held
      where reads.release_mbid = held.release_mbid
    )
    insert into library.track_identity_marks (album_id) select distinct album_id from held where album_id is not null;
"""
_TAKE_DUE_SQL = """
    with due as (
      select id from library.musicbrainz_contribution_items
      where lookup_due_at <= %(now)s order by lookup_due_at limit %(limit)s for update skip locked
    )
    update library.musicbrainz_contribution_items items
    set lookup_count = items.lookup_count + 1,
        lookup_due_at = case when items.lookup_count + 1 < %(most)s then %(now)s
          + case when items.lookup_count + 1 < %(daily)s then interval '1 day' else interval '3 days' end end
    from due where items.id = due.id
    returning items.library_id, items.series_mbid::text as series_mbid,
              items.recording_mbid::text as recording_mbid, items.other_mbid::text as other_mbid,
              items.local_artist_id, items.kind, items.target_mbid::text as target_mbid,
              (select albums.artist_id from library.local_albums albums where albums.id = items.album_id)
                as album_artist_id,
              case when items.kind = 'release_details' then (
                select link.discogs_release_id from integration.discogs_release_musicbrainz_releases link
                where link.release_mbid = items.target_mbid and link.how = 'tracks' limit 1) end as discogs_release_id,
              -- The albums somebody submitted; a field's key is "album:" and the release group.
              case when items.kind = 'series_albums' then array(
                select listed.release_group_mbid::text from library.musicbrainz_series_missing_albums listed
                where listed.library_id = items.library_id and listed.series_mbid = items.series_mbid
                  and listed.musicbrainz_has_at is null and exists (
                    select 1 from library.musicbrainz_contribution_work work
                    where work.item_id = items.id and work.state = 'submitted'
                      and 'album:' || listed.release_group_mbid::text = any(work.chosen_fields))
                order by listed.release_group_mbid limit %(albums)s) end as release_group_mbids;
"""
_STORE_SERIES_ALBUMS_SQL = """
    update library.musicbrainz_series_missing_albums set musicbrainz_has_at = now()
    where library_id = %(library_id)s and series_mbid = %(series_mbid)s::uuid
      and release_group_mbid = any(%(release_group_mbids)s::uuid[]) and musicbrainz_has_at is null;
"""
_STORE_DISCOGS_LINK_SQL = """
    update integration.discogs_release_musicbrainz_releases set how = 'url_relation', checked_at = now()
    where discogs_release_id = %(discogs_release_id)s and how = 'tracks' and release_mbid = any(%(release_mbids)s::uuid[]);
"""


class MusicBrainzContributionsPostgresRepository:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or pooled_connection
        self._filled = False

    def page(self, *, account_id: int, view: str, kinds: Iterable[str] = (), after: tuple[str, int] | None = None,
             search: str = "", search_kinds: Iterable[str] = ()) -> dict[str, object]:
        """One page of the user's list by title; the first one also counts the tab's kinds.

        ``search`` narrows rows and counts to the titles and artists holding it, whatever the letters' case, and to
        ``search_kinds``; text shorter than ``SEARCH_FROM`` letters narrows nothing."""
        found, found_hex = search_patterns(search)
        shown = list(kinds)
        params = {"account_id": account_id, "shown": shown, "limit": PAGE_SIZE + 1, "kinds": list(KINDS),
                  "most": MOST_COUNTED + 1, "found": found, "found_hex": found_hex, "found_kinds": list(search_kinds),
                  **dict(zip(("after_title", "after_id"), after or (None, None)))}
        sql = _PAGE_SQL.format(
            view=_IN_VIEW[view], kind="and items.kind = any(%(shown)s::text[])" if shown else "", search=_SEARCH if found else "",
            after="and (items.sort_title, items.id) > (%(after_title)s, %(after_id)s)" if after else "")
        counting = _FOUND_COUNTS_SQL.format(view=_IN_VIEW[view]) if found \
            else _OPEN_COUNTS_SQL if view == "open" else _OWN_COUNTS_SQL.format(view=_IN_VIEW[view])
        with self._connect(self._database_url) as connection:
            items = _rows(connection, sql, params)
            counts = None if after else {row["kind"]: row["count"] for row in _rows(connection, counting, params)}
            filling = None if after else next(iter(_rows(connection, _FILL_SQL, params)), None)
        more = items[PAGE_SIZE - 1] if len(items) > PAGE_SIZE else None
        return {"items": items[:PAGE_SIZE], "counts": counts, "filling": filling,
                "next": {"title": more["sort_title"], "id": more["id"]} if more else None}

    def about(self, *, account_id: int, by: str, value: object) -> list[dict[str, object]]:
        """What one album, artist or track could contribute."""
        with self._connect(self._database_url) as connection:
            return _rows(connection, _ABOUT_SQL[by], {
                "account_id": account_id, "value": value, "limit": MOST_FOR_ONE, "kinds": list(KINDS)})

    def load(self, *, account_id: int, item_id: int) -> tuple[dict[str, object], dict[str, object]] | None:
        """One item and the evidence its draft is made of, all read by key."""
        with self._connect(self._database_url) as connection:
            item = next(iter(_rows(connection, _ONE_SQL, {"account_id": account_id, "id": item_id})), None)
            return (item, load_context(connection, item, account_id)) if item else None

    def save_state(self, *, item_id: int, state: str, fields: list[str] | None, account_id: int, may_look_up: bool,
                   observed_at: datetime, return_key: str | None = None) -> dict[str, object] | None:
        """What the user did. "submitted" is the user's word; with ``may_look_up`` it queues a MusicBrainz lookup in
        the same transaction. None when the item is gone, or is a Discogs gap, which nothing is prepared for."""
        now = _aware_utc(observed_at)
        params = {"id": item_id, "state": state, "fields": fields, "account_id": account_id, "now": now,
                  "return_key": return_key, "discogs": sorted(DISCOGS_KINDS)}
        with self._connect(self._database_url) as connection, _transaction(connection):
            if not _rows(connection, _HOLD_SQL, params):
                return None
            connection.execute(_FORGET_WORK_SQL if state == "new" else _SAVE_WORK_SQL, params)
            item, = _rows(connection, _READ_ONE_SQL, params)
            # Whether albums are in a series is only read, for this page alone: no match can change.
            if state == "submitted" and (may_look_up or item["series_mbid"]):
                # Nothing is looked up at once: MusicBrainz has yet to take the edit, and this library's copy of it
                # follows behind. The row's own due time waits for that; ``take_due_lookups`` then names the artist,
                # whose check also looks at its albums, and asks again on the following days.
                connection.execute(_ASK_AGAIN_SQL, {"id": item_id, "due_at": now + _FIRST_ASK})
                if item["local_artist_id"]:
                    _read_members_again(connection, [item], now)
                elif item["recording_mbid"]:
                    _forget_recording(connection, item)
            else:
                connection.execute(_ASK_NO_MORE_SQL, params)
            return item

    def save_returned(self, *, item_id: int, return_key: str, release_mbid: str, account_id: int, may_look_up: bool,
                      observed_at: datetime) -> dict[str, object] | None:
        """The release MusicBrainz made from the form this user opened: stored, and with ``may_look_up`` asked for once
        this library's copy of MusicBrainz can hold it, as after "I submitted it". None when the key is not this
        user's unused one for the item."""
        now = _aware_utc(observed_at)
        params = {"id": item_id, "return_key": return_key, "release_mbid": release_mbid, "account_id": account_id,
                  "now": now}
        with self._connect(self._database_url) as connection, _transaction(connection):
            if not _rows(connection, _SAVE_RETURNED_SQL, params):
                return None
            item, = _rows(connection, _READ_ONE_SQL, params)
            if may_look_up:
                connection.execute(_ASK_AGAIN_SQL, {"id": item_id, "due_at": now + _FIRST_ASK})
            return item

    def fill_next(self) -> bool:
        """One batch of the one-time fill of the list (0650, started again by 0653 and 0654); False once nothing is
        left, and then without asking until the app starts again."""
        if self._filled:
            return False
        with self._connect(self._database_url) as connection, _transaction(connection):
            more = bool(_row_mapping(connection.execute("select library.fill_contributions(%(batch)s) as more;",
                                                         {"batch": _FILL_BATCH}).fetchone())["more"])
        self._filled = not more
        return more

    def take_due_lookups(self, *, now: datetime) -> dict[str, list]:
        """What MusicBrainz is to be asked about again, a few at a time: local ``artists``, and ``discogs_releases``
        whose link was missing, which no artist's check asks for, and ``series`` with the release groups submitted to
        them. A due recording is asked for by its own queue."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            due = _rows(connection, _TAKE_DUE_SQL, {"now": _aware_utc(now), "limit": _DUE_AT_ONCE, "most": _LOOKUPS,
                                                    "daily": _DAILY_LOOKUPS, "albums": MOST_SERIES_ALBUMS})
            for item in due:
                if item["recording_mbid"]:
                    _forget_recording(connection, item)
            _read_members_again(connection, due, _aware_utc(now))
        artists = {item["local_artist_id"] or item["album_artist_id"] for item in due}
        return {"artists": sorted(artists - {None}),
                "discogs_releases": sorted({item["discogs_release_id"] for item in due} - {None}),
                "series": [{"library_id": item["library_id"], "mbid": item["series_mbid"],
                            "release_groups": item["release_group_mbids"]} for item in due if item["release_group_mbids"]]}

    def store_series_albums(self, *, library_id: int, series_mbid: str, release_group_mbids: list[str]) -> None:
        """MusicBrainz now lists these release groups in the series."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute(_STORE_SERIES_ALBUMS_SQL, {
                "library_id": library_id, "series_mbid": series_mbid, "release_group_mbids": list(release_group_mbids)})

    def store_discogs_link(self, *, discogs_release_id: int, release_mbids: list[str]) -> None:
        """MusicBrainz now links these releases to the Discogs release: what was found by its tracks alone is settled."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute(_STORE_DISCOGS_LINK_SQL, {
                "discogs_release_id": discogs_release_id, "release_mbids": list(release_mbids)})


def _rows(connection: Any, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
    return [dict(_row_mapping(row)) for row in connection.execute(sql, params).fetchall()]


def _forget_recording(connection: Any, item: Mapping[str, object]) -> None:
    connection.execute(_FORGET_RECORDING_SQL, {
        "library_id": item["library_id"],
        "recordings": [mbid for mbid in (item["recording_mbid"], item["other_mbid"]) if mbid]})


def _read_members_again(connection: Any, items: list[dict[str, object]], now: datetime) -> None:
    groups = [item["target_mbid"] for item in items if item["kind"] == "memberships" and item["target_mbid"]]
    if groups:
        connection.execute(_READ_MEMBERS_AGAIN_SQL, {"groups": groups, "now": now})


def search_patterns(text: str) -> tuple[str | None, str | None]:
    """The LIKE patterns of typed text, folded as 0658 folds the rows: for the text and for its bytes in hex. Both
    are None where the text is too short to narrow anything."""
    from music_app.services.view_search import fold_search_accents

    folded = " ".join(fold_search_accents(text).split())
    if len(folded) < SEARCH_FROM:
        return None, None
    escaped = folded.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%", f"%{folded.encode().hex()}%"


def load_context(connection: Any, item: Mapping[str, object], account_id: int | None = None) -> dict[str, object]:
    """What ``musicbrainz_contributions.build_draft`` needs of one item, as the account reading it is to see it."""
    if item["series_mbid"]:
        return {"series_mbid": item["series_mbid"], "missing_albums": _rows(connection, _SERIES_SQL, {
            **item, "limit": _MOST_SERIES_ALBUMS})}
    if item["recording_mbid"]:
        found = {row["mbid"]: row for row in _rows(connection, _RECORDINGS_SQL, item)}
        recording = found[item["recording_mbid"]]
        return {"recording": recording, "twin": found.get(item["other_mbid"]),
                "inferred_work": recording if recording["work_mbid"] else None}
    if item["local_artist_id"]:
        return {"album": None, "discogs": None, **_artist_context(connection, item)}
    row = _rows(connection, _ALBUM_SQL, {**item, "account_id": account_id})[0]
    # ``tag_name`` is the name the artist's MBID was found for; a corrected credit may name others beside it.
    artist = {"id": row["artist_id"], "name": row["corrected_album_artist"] or row["artist_name"],
              "corrected": bool(row["corrected_album_artist"]), "tag_name": row["artist_name"],
              "mbid": row["artist_mbid"], "canonical_name": row["canonical_name"]} if row["artist_id"] else None
    return {
        "album": {"title": row["corrected_title"] or row["title"], "corrected": bool(row["corrected_title"]),
                  "type": row["type"], "type_source": row["type_source"], "type_mine": row["type_mine"],
                  "tracks": album_songs(connection, item, artist_id=row["artist_id"], artist_name=row["artist_name"])},
        "artist": artist, "group": row["release_group"], "release": row["release"], "discogs": row["discogs"],
        "discogs_link": row["discogs_link"], "detail_values": row["detail_values"] or {}, "discogs_closest": row["discogs_closest"],
        "disc_position": row["disc_position"], "pairing": row["pairing"],
        "signals": row["signals"],
        "discogs_artist": None,
        "facts": [fact for fact in web_facts(connection, item["library_id"], row["album_key"])
                  if fact["subject_kind"] != "artist"],
        "pages": release_pages(connection, item["library_id"], row["album_key"]),
        # An item stored under a retired label has it under its present name, as Problematic Files shows it.
        "labels": list(dict.fromkeys(RETIRED_LABELS.get(found["reason"], found["reason"]) for found in _rows(
            connection, _ALBUM_LABELS_SQL, {**item, "item_key": f"{ALBUM_ITEM_KEY_PREFIX}{row['album_key']}"})))}


def album_songs(connection: Any, item: Mapping[str, object], *, artist_id: int | None,
                artist_name: str | None) -> list[dict[str, object]]:
    """The album's songs, the only reading of them for a prepared edit: ``{disc, tag_number, number, title,
    title_corrected, artist, artist_corrected, length in milliseconds}``, one copy's, in order.

    The songs are the compared tracks (an active CUE sheet's among them) with copies folded by ``one_copy``; a file
    that holds several songs no sheet names is told by ``musicbrainz_contributions._holds_songs`` and described from
    Discogs or a page."""
    return _tracks(_rows(connection, _TRACKS_SQL, {**item, "album_artist_id": artist_id, "album_artist": artist_name}))


def _tracks(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """The files' tracks as shown: a correction counts from its place in the Edits Queue on, before it is written.
    A corrected disc has no field of its own, so numbers that would then meet on one disc stay the files'."""
    tracks = one_copy([_track(row) for row in rows])
    if len({(track["disc"] or 1, track["number"]) for track in tracks}) < len(tracks):
        tracks = [{**track, "number": track["tag_number"]} for track in tracks]
    return tracks


def _track(row: Mapping[str, object]) -> dict[str, object]:
    title = row["corrected_title"] or (None if title_missing(row["title"], row["file_name"] or "") else row["title"])
    return {"disc": row["disc_number"] or None, "tag_number": row["track_number"],
            "number": row["corrected_track_number"] or row["track_number"],
            "title": title, "title_corrected": bool(row["corrected_title"]),
            "artist": row["corrected_artist"] or row["artist"], "artist_corrected": bool(row["corrected_artist"]),
            "length": round(float(row["duration_seconds"]) * 1000) if row["duration_seconds"] else None}


def _artist_context(connection: Any, item: Mapping[str, object]) -> dict[str, object]:
    row = _rows(connection, _ARTIST_SQL, item)[0]
    discogs = load_discogs_artist_relationships(
        connection, library_id=item["library_id"], local_artist_ids=[row["id"]]).get(row["id"])
    return {"artist": row, "known_artist": row if row["mbid"] else None,
            # Discogs numbers same-named artists ("Name (2)"): the number is no part of a name MusicBrainz is told.
            "discogs_artist": {**discogs, "name": artist_name(discogs["name"]), "country": row["country"]} if discogs else None,
            "discogs_members": [artist_name(name) for name in _rows(connection, _MEMBERS_SQL, item)[0]["names"] or []]
            if item["kind"] == "memberships" else [],
            "facts": _rows(connection, _ARTIST_FACTS_SQL, item)}
