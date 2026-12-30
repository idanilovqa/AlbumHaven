"""PostgreSQL authority for who of a band is on which of its albums (Delivery 7, 0625).

A release's performer credits come with the track identity reader's own read of it (Delivery 6): no request of
ours. Each queued album is worked out from stored facts only: a handful of keyed reads, one write of what changed.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from music_app.services.album_lineup import discogs_lineup, member_roles, presences
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_release_credits import release_credits
from music_app.services.musicbrainz_artist_family import GUEST_ATTRIBUTES
from music_app.services.musicbrainz_client import name_match_key
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _connect, _row_mapping, _transaction

_LOGGER = logging.getLogger(__name__)
JOB_KIND = "album_member_presence"
# Albums worked out per step of the worker: a first fill of a whole library must not take a step per album.
ALBUMS_PER_STEP = 50
# Members read per band, past members included. A larger band's later ones get no answer.
MAX_BAND_MEMBERS = 500
# The fill's progress is a count over what still waits: read now and then, not after every step.
PROGRESS_EVERY_SECONDS = 15.0
# An album that could not be worked out is tried again behind the others this often, then left until its
# evidence changes again.
MAX_ATTEMPTS = 3


def store_release_performers(connection, *, release: str, performers: Sequence[str], lineup_credits: int,
                             taken_roles: Sequence[str], now: datetime) -> None:
    """Replace who performs on one release, inside the transaction that stores the release's recordings."""
    params = {"release": release, "lineup_credits": lineup_credits, "now": now, "artists": list(performers),
              "taken_roles": list(taken_roles)}
    connection.execute("delete from integration.musicbrainz_release_performers"
                       " where release_mbid = %(release)s::uuid", params)
    # The read's row last: its trigger queues the albums of this release, which then find the performers.
    connection.execute("""
        with performers as (
          insert into integration.musicbrainz_release_performers (release_mbid, artist_mbid)
          select %(release)s::uuid, artist from unnest(%(artists)s::uuid[]) as found(artist)
        )
        insert into integration.musicbrainz_release_performer_reads
          (release_mbid, read_at, lineup_credits, taken_roles)
        values (%(release)s::uuid, %(now)s, %(lineup_credits)s, %(taken_roles)s::text[])
        on conflict (release_mbid) do update set read_at = excluded.read_at, lineup_credits = excluded.lineup_credits,
          taken_roles = excluded.taken_roles
    """, params)


class AlbumMemberPresence:
    """Keeps library.album_member_presence: some queued albums per call. One worker lane at a time."""

    def __init__(self, config, *, connect: Callable[[str], Any] | None = None,
                 progress: Callable[[Mapping[str, object]], None] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect
        self._progress = progress
        # Until a look says otherwise: the one-time fill of 0625 may still be running.
        self._fill_open = True
        self._progress_due = 0.0

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        result = self._keep_some()
        # Never at once after an idle step: a lane that found the queue's lock taken is idle on every step.
        if self._fill_open and time.monotonic() >= self._progress_due:
            self._progress_due = time.monotonic() + PROGRESS_EVERY_SECONDS
            self._report()
        return result

    def _report(self) -> None:
        """The one-time fill's progress, for the Library status line; closes the fill once none of its albums waits."""
        try:
            with self._connect(self._database_url) as connection:
                with _transaction(connection):
                    row = connection.execute(_FILL_PROGRESS).fetchone()
        except Exception as error:  # noqa: BLE001 - a status line must not stop the worker
            _LOGGER.warning("The album lineup fill's progress was not read: %s", type(error).__name__)
            return
        found = _row_mapping(row) if row is not None else None
        self._fill_open = bool(found) and int(found["waiting"]) > 0
        if self._progress is not None:
            self._progress({
                "album_lineup_fill_in_progress": self._fill_open,
                "album_lineup_fill_checked": int(found["total"]) - int(found["waiting"]) if self._fill_open else 0,
                "album_lineup_fill_total": int(found["total"]) if self._fill_open else 0})

    def _keep_some(self) -> dict[str, object]:
        kept = 0
        try:
            with self._connect(self._database_url) as connection:
                with _transaction(connection):
                    # A change committed after this statement keeps its own row: the album is worked out again.
                    albums = [_row_mapping(row) for row in connection.execute(
                        _CLAIM_ALBUMS, {"limit": ALBUMS_PER_STEP}).fetchall()]
                    bands: dict[str, dict] = {}
                    failed = []
                    for album in albums:
                        try:
                            # Its own savepoint: one album that cannot be worked out costs the others nothing.
                            with _transaction(connection):
                                keep_album(connection, library_id=album["library_id"],
                                           album_key=album["album_key"], bands=bands)
                            kept += 1
                        except Exception as error:  # noqa: BLE001 - the album waits behind the others
                            _LOGGER.warning("The lineup of album %s of library %s was not worked out: %s",
                                            album["album_key"], album["library_id"], type(error).__name__)
                            failed.append(album)
                    again = [album for album in failed if int(album["attempts"]) + 1 < MAX_ATTEMPTS]
                    for album in failed:
                        if album not in again:
                            _LOGGER.error("The lineup of album %s of library %s is left as it was after %s attempts",
                                          album["album_key"], album["library_id"], MAX_ATTEMPTS)
                    if again:
                        connection.execute(_QUEUE_AGAIN, {
                            "libraries": [album["library_id"] for album in again],
                            "albums": [album["album_key"] for album in again],
                            "attempts": [int(album["attempts"]) + 1 for album in again]})
        except Exception as error:  # noqa: BLE001 - it leads the worker's steps, and must not stop them all
            _LOGGER.warning("The lineups of some albums were not worked out: %s", type(error).__name__)
            return {"processed": False, "state": "idle"}
        # Only failures: the other steps of the worker go on, and these albums are tried again behind the rest.
        return {"processed": bool(kept), "state": "succeeded" if kept else "idle", "job_kind": JOB_KIND}


# What the one-time fill still has waiting: the queue rows the migration itself wrote, by the queue's key.
_FILL_PROGRESS = _active_library_cte() + """
    , fill as (
      select fill.library_id, fill.total, fill.last_queue_id from library.album_member_presence_fill fill
      join active_library on active_library.library_id = fill.library_id
      where fill.completed_at is null
    ), counted as (
      select fill.library_id, fill.total, (
        select count(*) from library.album_member_presence_queue queued
        where queued.id <= fill.last_queue_id and queued.library_id = fill.library_id) as waiting
      from fill
    ), closed as (
      update library.album_member_presence_fill done set completed_at = now()
      from counted where done.library_id = counted.library_id and counted.waiting = 0
    )
    select total, waiting from counted
"""

# The queue's head by its key, then every row of those albums: no pass over the whole queue.
_CLAIM_ALBUMS = """
    with lane as materialized (
      select pg_try_advisory_xact_lock(hashtext('album-haven:album-member-presence')) as free
    ), head as materialized (
      select id, library_id, album_key, attempts from library.album_member_presence_queue
      where (select free from lane) order by id limit %(limit)s
    ), next as (
      -- A change made since an attempt failed is new evidence: the album's attempts start again. Every row of the
      -- album counts, also one behind the head.
      select head.library_id, head.album_key, min(head.id) as first, (
        select min(queued.attempts) from library.album_member_presence_queue queued
        where queued.library_id = head.library_id and queued.album_key = head.album_key) as attempts
      from head group by head.library_id, head.album_key
    ), taken as (
      delete from library.album_member_presence_queue queued using next
      where queued.library_id = next.library_id and queued.album_key = next.album_key
    )
    select library_id, album_key, attempts from next order by first
"""

_QUEUE_AGAIN = """
    insert into library.album_member_presence_queue (library_id, album_key, attempts)
    select library_id, album_key, attempts
    from unnest(%(libraries)s::bigint[], %(albums)s::text[], %(attempts)s::smallint[])
      as failed(library_id, album_key, attempts)
"""


def keep_album(connection, *, library_id: int, album_key: str, bands: dict[str, dict] | None = None) -> None:
    """Work one album out and write what changed. ``bands``: the members already read in this step, by band."""
    params: dict[str, object] = {"library_id": library_id, "album_key": album_key}
    album = connection.execute(_ALBUM, params).fetchone()
    album = _row_mapping(album) if album is not None else None
    members: dict[str, dict[str, object]] = {}
    if album and album["band"]:
        bands = {} if bands is None else bands
        if album["band"] not in bands:
            bands[album["band"]] = _members(connection, album["band"])
        members = bands[album["band"]]
    answers: dict[str, tuple[str, str]] = {}
    if members:
        musicbrainz = None
        if album["lineup_credits"]:
            musicbrainz = {"roles": set(album["taken_roles"]), "ids": {
                str(_row_mapping(row)["artist_mbid"]) for row in connection.execute(
                    "select artist_mbid::text as artist_mbid from integration.musicbrainz_release_performers"
                    " where release_mbid = %(release)s::uuid", {"release": album["release_mbid"]}).fetchall()}}

        def discogs():
            release = connection.execute(_DISCOGS_RELEASE, params).fetchone()
            if release is None:
                return None
            release = _row_mapping(release)
            return discogs_lineup(release_credits(release), tracks=len(release["tracks"] or []))

        def web_names():
            return {name_match_key(str(person.get("name") or ""))
                    for row in connection.execute(_WEB_LINEUPS, params).fetchall()
                    for person in _row_mapping(row)["lineup"] if isinstance(person, Mapping)} or None

        answers = presences(members, musicbrainz=musicbrainz, discogs=discogs, web_names=web_names,
                            year=album["year"])
    connection.execute(_STORE, {**params, "members": list(answers),
                                "states": [state for state, _source in answers.values()],
                                "sources": [source for _state, source in answers.values()]})


def _members(connection, band: object) -> dict[str, dict[str, object]]:
    """The band's members by their current MusicBrainz id: ``{"mbids", "discogs_ids", "names", "roles",
    "spans"}``, with the ids and names of every other name of the same person and their one-of-a-band roles."""
    rows = [_row_mapping(row) for row in connection.execute(
        _MEMBERS, {"band": str(band), "guest": sorted(GUEST_ATTRIBUTES), "limit": MAX_BAND_MEMBERS}).fetchall()]
    members = {str(row["person"]): {"mbids": {str(row["person"])}, "discogs_ids": set(), "names": set(),
                                    "roles": member_roles([attribute for given in row["attributes"] for attribute in given]),
                                    "spans": row["spans"]}
               for row in rows}
    if not members:
        return {}
    # A band may have two keyboard players at once: the role is one member's own only when one member has it.
    if sum("keyboards" in member["roles"] for member in members.values()) > 1:
        for member in members.values():
            member["roles"].discard("keyboards")
    for row in map(_row_mapping, connection.execute(_SAME_PERSON, {"persons": list(members)}).fetchall()):
        member = members[str(row["person"])]
        member["mbids"].add(str(row["mbid"]))
        member["names"].update(name_match_key(name) for name in (row["name"], row["native_name"]) if name)
        if row["discogs_artist_id"]:
            member["discogs_ids"].add(int(row["discogs_artist_id"]))
    return members


# The album's band is its artist's MusicBrainz artist, or its own when the name is shared by several artists.
# MusicBrainz's original year wins over the files' year.
_ALBUM = """
    select coalesce(left(groups.first_release_date, 4)::integer, albums.release_year) as year,
           reads.release_mbid::text as release_mbid, coalesce(reads.lineup_credits, 0) as lineup_credits,
           coalesce(reads.taken_roles, '{}'::text[]) as taken_roles,
           coalesce(remote.merged_into, identities.artist_mbid, matches.artist_mbid)::text as band
    from library.local_albums albums
    left join library.local_album_musicbrainz_releases decided
      on decided.library_id = albums.library_id and decided.album_key = albums.album_key
    left join integration.musicbrainz_release_groups groups on groups.mbid = decided.release_group_mbid
    left join integration.musicbrainz_release_performer_reads reads
      on reads.release_mbid = decided.release_mbid and decided.state = 'release'
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
     and matches.state = 'matched'
    left join integration.musicbrainz_family_artists remote
      on remote.mbid = coalesce(identities.artist_mbid, matches.artist_mbid)
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""

# A membership is on the band's page (backward) or on the member's (forward); a guest's is none.
_MEMBERS = """
    select coalesce(person.merged_into, person.mbid)::text as person,
           jsonb_agg(jsonb_build_object('begin_date', stored.begin_date, 'end_date', stored.end_date,
                                        'ended', stored.ended)) as spans,
           jsonb_agg(to_jsonb(stored.attributes)) as attributes
    from integration.musicbrainz_artist_relationships stored
    join integration.musicbrainz_family_artists person
      on person.mbid = case when stored.forward then stored.artist_mbid else stored.related_mbid end
    where stored.relationship_type = 'member of band'
      and not exists (select 1 from unnest(stored.attributes) as given(attribute)
                      where lower(given.attribute) = any(%(guest)s::text[]))
      and ((stored.artist_mbid = %(band)s::uuid and not stored.forward)
           or (stored.related_mbid = %(band)s::uuid and stored.forward))
    group by 1 order by 1 limit %(limit)s
"""

# Each member under every id of theirs: their own, the ids merged into it, and their other names ("is person",
# kept on either page).
_SAME_PERSON = """
    with own as (
      select person::uuid as person, person::uuid as mbid from unnest(%(persons)s::text[]) as given(person)
    ), other_names as (
      select own.person, case when stored.artist_mbid = own.mbid then stored.related_mbid else stored.artist_mbid end
             as mbid
      from own join integration.musicbrainz_artist_relationships stored
        on stored.relationship_type = 'is person' and own.mbid in (stored.artist_mbid, stored.related_mbid)
    ), every as (
      select person, mbid from own union select person, mbid from other_names
    )
    select every.person::text as person, artist.mbid::text as mbid, artist.name, artist.native_name,
           artist.discogs_artist_id
    from every join integration.musicbrainz_family_artists artist
      on artist.mbid = every.mbid or artist.merged_into = every.mbid
"""

# The album's Discogs release with its stored credits (0405): its matched edition, else the release its artist's or
# its own Discogs lookup found. Keyed reads; a release stored before credits were kept says nothing.
_DISCOGS_RELEASE = """
    select releases.extraartists, releases.tracks
    from library.local_albums albums
    join integration.discogs_releases releases on releases.id = coalesce(
      (select edition.discogs_release_id from library.local_album_discogs_editions edition
       where edition.library_id = albums.library_id and edition.album_key = albums.album_key
         and edition.state = 'matched'),
      """ + discogs_release_id_sql("albums") + """)
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s and releases.details_version >= 1
"""

# Only a page whose track list is proven to be this album's speaks for its lineup.
_WEB_LINEUPS = """
    select lineup from library.web_release_pages
    where library_id = %(library_id)s and album_key = %(album_key)s and proves_album
      and jsonb_array_length(lineup) > 0
"""

_STORE = """
    with wanted as (
      select found.artist_mbid, found.state, found.source
      from unnest(%(members)s::uuid[], %(states)s::text[], %(sources)s::text[]) as found(artist_mbid, state, source)
      where exists (select 1 from library.local_albums albums
                    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s)
    ), removed as (
      delete from library.album_member_presence stored
      where stored.library_id = %(library_id)s and stored.album_key = %(album_key)s
        and not exists (select 1 from wanted where wanted.artist_mbid = stored.artist_mbid)
    )
    insert into library.album_member_presence (library_id, album_key, artist_mbid, state, source)
    select %(library_id)s, %(album_key)s, wanted.artist_mbid, wanted.state, wanted.source from wanted
    on conflict (library_id, album_key, artist_mbid) do update set state = excluded.state, source = excluded.source
    where (album_member_presence.state, album_member_presence.source) is distinct from (excluded.state, excluded.source)
"""
