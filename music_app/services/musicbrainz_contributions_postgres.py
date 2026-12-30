"""Reads and writes of what the library could contribute to MusicBrainz (Delivery 8, migration 0650).

The database keeps ``library.musicbrainz_contribution_items`` current. This module pages over it, reads the evidence of
one item by key, and records what the user did with it. After "submitted" MusicBrainz is asked again through the
existing lookups: at once, then quietly every few days until it has the information or a month has passed.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.album_research_postgres import release_pages, web_facts
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_artist_relationships import load_discogs_artist_relationships
from music_app.services.discogs_metadata import artist_name
from music_app.services.filename_evidence import title_missing
from music_app.services.musicbrainz_contributions import DISCOGS_KINDS, one_copy
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _aware_utc, _row_mapping, _transaction
from music_app.services.musicbrainz_lookup_queue_postgres import start_album_lookup, start_artist_lookup
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.postgres_connections import pooled_connection

KINDS = (
    "add_release", "add_edition", "add_artist", "tracklist", "track_lengths", "credits", "release_details",
    "release_type", "release_facts", "artist_link", "aliases", "memberships", "artist_facts", "recording_work",
    "duplicate_recordings", "discogs_missing", "discogs_facts")
VIEWS = ("open", "submitted", "applied", "dismissed")
# "new" takes a dismissal or a mistaken "submitted" back.
STATES = frozenset({"new", "prepared", "opened", "submitted", "dismissed"})
PAGE_SIZE = 50
# A kind with more than this many shows "1000+".
MOST_COUNTED = 1000
MOST_FOR_ONE = 200
# An edit MusicBrainz votes on is applied within a week, and its copy here follows: daily at first, then now and then.
_LOOKUPS = 14
_DAILY_LOOKUPS = 7
_DUE_AT_ONCE = 5

_ITEM = """items.id, items.kind, items.title, items.artist, items.state, items.state_at, items.view, items.target_mbid::text as target_mbid,
           items.chosen_fields, items.album_id, items.local_artist_id, items.recording_mbid::text as recording_mbid,
           items.other_mbid::text as other_mbid, items.library_id, items.sort_title,
           items.returned_mbid::text as returned_mbid"""

_PAGE_SQL = _active_library_cte() + f"""
    select {_ITEM}
    from active_library join library.musicbrainz_contribution_items items on items.library_id = active_library.library_id
    where items.view = %(view)s {{kind}} {{after}}
    order by items.sort_title, items.id limit %(limit)s;
"""
_COUNTS_SQL = _active_library_cte() + """
    select kinds.kind, counted.count
    from active_library cross join unnest(%(kinds)s::text[]) kinds(kind)
    cross join lateral (
      select count(*)::integer as count from (
        select 1 from library.musicbrainz_contribution_items items
        where items.library_id = active_library.library_id and items.view = %(view)s and items.kind = kinds.kind
        limit %(most)s) few) counted
    where counted.count > 0;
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
      on items.library_id = active_library.library_id and items.id = %(id)s and items.view in ('open', 'submitted');
"""
# What one page is about: an album with its tracks' recordings, one track's recording, or an artist.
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
    "track_id": """
      select items.id from library.local_track_identities identity join library.musicbrainz_contribution_items items
        on items.recording_mbid = identity.recording_mbid
      where identity.track_id = %(value)s and identity.library_id = active_library.library_id
      union
      select items.id from library.local_track_identities identity join library.musicbrainz_contribution_items items
        on items.other_mbid = identity.recording_mbid
      where identity.track_id = %(value)s and identity.library_id = active_library.library_id""",
    "local_artist_id": """
      select items.id from library.musicbrainz_contribution_items items
      where items.library_id = active_library.library_id and items.local_artist_id = %(value)s""",
    "artist_key": """
      select items.id from library.local_artists artists join library.musicbrainz_contribution_items items
        on items.library_id = artists.library_id and items.local_artist_id = artists.id
      where artists.library_id = active_library.library_id and artists.artist_key = %(value)s""",
}
_ABOUT_SQL = {name: _active_library_cte() + f"""
    select {_ITEM}
    from active_library cross join lateral ({ids}) found
    join library.musicbrainz_contribution_items items
      on items.id = found.id and items.library_id = active_library.library_id
    where items.view in ('open', 'submitted')
    order by array_position(%(kinds)s::text[], items.kind), items.sort_title, items.id limit %(limit)s;
""" for name, ids in _ABOUT.items()}

_ALBUM_SQL = f"""
    select albums.album_key, albums.title, albums.corrected_title, albums.corrected_album_artist, types.album_type as type,
           types.source as type_source, artists.id as artist_id, artists.name as artist_name,
           known.mbid::text as artist_mbid, known.canonical_name, decision.disc_position,
           decision.track_pairing as pairing, decision.signals,
           case when groups.mbid is not null then jsonb_build_object(
             'mbid', groups.mbid, 'title', groups.title, 'primary_type', groups.primary_type) end as release_group,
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
    select tracks.title, tracks.disc_number, tracks.track_number, tracks.duration_seconds, artists.name as artist,
           tracks.corrected_title, tracks.corrected_artist, tracks.corrected_track_number,
           files.file_name
    from library.local_tracks tracks
    left join library.local_artists artists on artists.id = tracks.artist_id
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

_SAVE_STATE_SQL = _active_library_cte() + f"""
    update library.musicbrainz_contribution_items items
    set state = %(state)s, state_at = case when %(state)s <> 'new' then %(now)s end,
        state_by = case when %(state)s <> 'new' then %(account_id)s end,
        chosen_fields = case when %(state)s = 'new' then null else coalesce(%(fields)s::text[], items.chosen_fields) end,
        lookup_due_at = case when %(state)s = 'submitted' then %(now)s + interval '1 day' end, lookup_count = 0,
        -- The key of this opening of MusicBrainz's form. It outlives "I submitted it", which may be said before
        -- MusicBrainz's own button is pressed; what came back stays only with the user's word after it.
        return_key = case %(state)s when 'opened' then %(return_key)s::uuid when 'submitted' then items.return_key end,
        returned_mbid = case when %(state)s = 'submitted' and items.state = 'submitted' then items.returned_mbid end
    from active_library
    where items.library_id = active_library.library_id and items.id = %(id)s and items.is_open
      and (%(state)s in ('new', 'dismissed') or items.kind <> all(%(discogs)s::text[]))
    returning {_ITEM};
"""
# MusicBrainz sent the browser back with the release it made: the key is used up, and this library's copy of
# MusicBrainz, which follows about an hour behind, is asked again after that.
_SAVE_RETURNED_SQL = _active_library_cte() + f"""
    update library.musicbrainz_contribution_items items
    set state = 'submitted', state_at = %(now)s, state_by = %(account_id)s, return_key = null,
        returned_mbid = %(release_mbid)s::uuid, lookup_due_at = %(now)s + interval '70 minutes', lookup_count = 0
    from active_library
    where items.library_id = active_library.library_id and items.id = %(id)s and items.is_open
      and items.return_key = %(return_key)s::uuid and items.kind in ('add_release', 'add_edition')
    returning {_ITEM};
"""
_ALBUM_KEY_SQL = "select album_key from library.local_albums where id = %(album_id)s;"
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
    returning items.library_id, items.recording_mbid::text as recording_mbid, items.other_mbid::text as other_mbid,
              items.local_artist_id, items.kind, items.target_mbid::text as target_mbid,
              (select albums.artist_id from library.local_albums albums where albums.id = items.album_id)
                as album_artist_id,
              case when items.kind = 'release_details' then (
                select link.discogs_release_id from integration.discogs_release_musicbrainz_releases link
                where link.release_mbid = items.target_mbid and link.how = 'tracks' limit 1) end as discogs_release_id;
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

    def page(self, *, view: str, kind: str | None = None, after: tuple[str, int] | None = None) -> dict[str, object]:
        """One page of the list by title; the first one also counts the tab's kinds."""
        params = {"view": view, "kind": kind, "limit": PAGE_SIZE + 1, "kinds": list(KINDS), "most": MOST_COUNTED + 1,
                  **dict(zip(("after_title", "after_id"), after or (None, None)))}
        sql = _PAGE_SQL.format(
            kind="and items.kind = %(kind)s" if kind else "",
            after="and (items.sort_title, items.id) > (%(after_title)s, %(after_id)s)" if after else "")
        with self._connect(self._database_url) as connection:
            items = _rows(connection, sql, params)
            counts = None if after else {row["kind"]: row["count"] for row in _rows(connection, _COUNTS_SQL, params)}
            filling = None if after else next(iter(_rows(connection, _FILL_SQL, params)), None)
        more = items[PAGE_SIZE - 1] if len(items) > PAGE_SIZE else None
        return {"items": items[:PAGE_SIZE], "counts": counts, "filling": filling,
                "next": {"title": more["sort_title"], "id": more["id"]} if more else None}

    def about(self, *, by: str, value: object) -> list[dict[str, object]]:
        """What one album, artist or track could contribute."""
        with self._connect(self._database_url) as connection:
            return _rows(connection, _ABOUT_SQL[by], {"value": value, "limit": MOST_FOR_ONE, "kinds": list(KINDS)})

    def load(self, *, item_id: int) -> tuple[dict[str, object], dict[str, object]] | None:
        """One item and the evidence its draft is made of, all read by key."""
        with self._connect(self._database_url) as connection:
            item = next(iter(_rows(connection, _ONE_SQL, {"id": item_id})), None)
            return (item, load_context(connection, item)) if item else None

    def save_state(self, *, item_id: int, state: str, fields: list[str] | None, account_id: int,
                   observed_at: datetime, return_key: str | None = None) -> dict[str, object] | None:
        """What the user did. "submitted" is the user's word; it queues a MusicBrainz lookup in the same transaction.
        None when the item is gone, or is a Discogs gap, which is only ever dismissed."""
        now = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection, _transaction(connection):
            item = next(iter(_rows(connection, _SAVE_STATE_SQL, {
                "id": item_id, "state": state, "fields": fields, "account_id": account_id, "now": now,
                "return_key": return_key, "discogs": sorted(DISCOGS_KINDS)})), None)
            if item and state == "submitted":
                if item["album_id"]:
                    key = _row_mapping(connection.execute(_ALBUM_KEY_SQL, item).fetchone())["album_key"]
                    start_album_lookup(connection, album_key=key, actor_account_id=account_id, observed_at=now)
                elif item["local_artist_id"]:
                    start_artist_lookup(connection, local_artist_id=item["local_artist_id"],
                                        actor_account_id=account_id, observed_at=now)
                    _read_members_again(connection, [item], now)
                else:
                    _forget_recording(connection, item)
            return item

    def save_returned(self, *, item_id: int, return_key: str, release_mbid: str, account_id: int,
                      observed_at: datetime) -> dict[str, object] | None:
        """The release MusicBrainz made from the opened form: stored, and the album looked up at once, in one
        transaction. None when the key is not this item's unused one."""
        now = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection, _transaction(connection):
            item = next(iter(_rows(connection, _SAVE_RETURNED_SQL, {
                "id": item_id, "return_key": return_key, "release_mbid": release_mbid, "account_id": account_id,
                "now": now})), None)
            if item:
                key = _row_mapping(connection.execute(_ALBUM_KEY_SQL, item).fetchone())["album_key"]
                start_album_lookup(connection, album_key=key, actor_account_id=account_id, observed_at=now)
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

    def take_due_lookups(self, *, now: datetime) -> dict[str, list[int]]:
        """What MusicBrainz is to be asked about again, a few at a time: local ``artists``, and ``discogs_releases``
        whose link was missing, which no artist's check asks for. A due recording is asked for by its own queue."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            due = _rows(connection, _TAKE_DUE_SQL, {"now": _aware_utc(now), "limit": _DUE_AT_ONCE, "most": _LOOKUPS,
                                                    "daily": _DAILY_LOOKUPS})
            for item in due:
                if item["recording_mbid"]:
                    _forget_recording(connection, item)
            _read_members_again(connection, due, _aware_utc(now))
        artists = {item["local_artist_id"] or item["album_artist_id"] for item in due}
        return {"artists": sorted(artists - {None}),
                "discogs_releases": sorted({item["discogs_release_id"] for item in due} - {None})}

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


def load_context(connection: Any, item: Mapping[str, object]) -> dict[str, object]:
    """What ``musicbrainz_contributions.build_draft`` needs of one item."""
    if item["recording_mbid"]:
        found = {row["mbid"]: row for row in _rows(connection, _RECORDINGS_SQL, item)}
        recording = found[item["recording_mbid"]]
        return {"recording": recording, "twin": found.get(item["other_mbid"]),
                "inferred_work": recording if recording["work_mbid"] else None}
    if item["local_artist_id"]:
        return {"album": None, "discogs": None, **_artist_context(connection, item)}
    row = _rows(connection, _ALBUM_SQL, item)[0]
    # ``tag_name`` is the name the artist's MBID was found for; a corrected credit may name others beside it.
    artist = {"id": row["artist_id"], "name": row["corrected_album_artist"] or row["artist_name"],
              "corrected": bool(row["corrected_album_artist"]), "tag_name": row["artist_name"],
              "mbid": row["artist_mbid"], "canonical_name": row["canonical_name"]} if row["artist_id"] else None
    return {
        "album": {"title": row["corrected_title"] or row["title"], "corrected": bool(row["corrected_title"]),
                  "type": row["type"], "type_source": row["type_source"],
                  "tracks": album_songs(connection, item)},
        "artist": artist, "group": row["release_group"], "release": row["release"], "discogs": row["discogs"],
        "discogs_link": row["discogs_link"], "discogs_closest": row["discogs_closest"],
        "disc_position": row["disc_position"], "pairing": row["pairing"],
        "signals": row["signals"],
        "discogs_artist": None,
        "facts": [fact for fact in web_facts(connection, item["library_id"], row["album_key"])
                  if fact["subject_kind"] != "artist"],
        "pages": release_pages(connection, item["library_id"], row["album_key"])}


def album_songs(connection: Any, item: Mapping[str, object]) -> list[dict[str, object]]:
    """The album's songs, the only reading of them for a prepared edit: ``{disc, tag_number, number, title,
    title_corrected, artist, artist_corrected, length in milliseconds}``, one copy's, in order.

    The songs are the compared tracks (an active CUE sheet's among them) with copies folded by ``one_copy``; a file
    that holds several songs no sheet names is told by ``musicbrainz_contributions._holds_songs`` and described from
    Discogs or a page."""
    return _tracks(_rows(connection, _TRACKS_SQL, item))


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
