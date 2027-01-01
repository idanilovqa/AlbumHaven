"""PostgreSQL authority for the MusicBrainz pages Artist Family is made of (Delivery 7, 0620).

An artist of the library is read once it is matched, a band's qualifying members after it, and each again 90 days
after its last answer. A failed read rests an hour, then twice as long after each further failure, at most a month.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from music_app.services.artist_family_cards import derived_family_links
from music_app.services.artist_family_links import DERIVED_SOURCES
from music_app.services.musicbrainz_artist_family import MAX_MEMBERS, family_members, is_group
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _connect,
    _row_mapping,
    _transaction,
)

_LOGGER = logging.getLogger(__name__)
# While one worker lane reads an artist, no other takes it; a worker that stopped gives it back after this.
CLAIM_FOR = timedelta(minutes=15)
# Artists the library no longer has any use for that one step takes off the list before it gives way.
UNWANTED_PER_STEP = 25
LINKS_JOB_KIND = "artist_family_links"
# A member's Discogs page read this long ago still names the member's bands.
DISCOGS_PAGE_FRESH_FOR = timedelta(days=90)
FIRST_FAILURE_REST = timedelta(hours=1)
LONGEST_FAILURE_REST = timedelta(days=30)


def failure_rest(failure_count: int) -> timedelta:
    return min(FIRST_FAILURE_REST * (2 ** min(max(0, failure_count - 1), 20)), LONGEST_FAILURE_REST)


def library_has_artist_sql(mbid: str) -> str:
    """Whether an artist of the library, or an album of a shared name, is this MusicBrainz artist (an SQL
    expression); needs ``active_library``. ``mbid`` may be an id MusicBrainz has since merged away."""
    return f"""(exists (
          select 1 from library.local_artist_musicbrainz_matches matches
          join active_library on active_library.library_id = matches.library_id
          where matches.artist_mbid = {mbid} and matches.state = 'matched')
        or exists (
          select 1 from library.local_album_artist_identities identities
          join active_library on active_library.library_id = identities.library_id
          where identities.artist_mbid = {mbid}))"""


class ArtistFamilyLinks:
    """Keeps the links MusicBrainz and Discogs give between artists of the library (0623), which the duplicate check
    reads: one queued artist per call, from stored facts only. Asks for the Discogs pages of the artist's members
    (0634), which another step reads. One worker lane at a time."""

    def __init__(self, config, *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        claimed: dict[str, object] = {}
        try:
            return self._keep_next(claimed)
        except Exception as error:  # noqa: BLE001 - it leads the worker's steps, and must not stop them all
            _LOGGER.warning("The family links of an artist were not worked out: %s", type(error).__name__)
            if claimed:
                self._move_to_the_end(claimed)
            return {"processed": False, "state": "idle"}

    def _move_to_the_end(self, queued: Mapping[str, object]) -> None:
        """An artist that cannot be worked out waits behind the others instead of holding them all up."""
        try:
            with self._connect(self._database_url) as connection:
                with _transaction(connection):
                    connection.execute(_MOVE_TO_THE_END, queued)
        except Exception as error:  # noqa: BLE001 - the queue row is still there; the next step tries again
            _LOGGER.warning("A queued artist stays where it is: %s", type(error).__name__)

    def _keep_next(self, claimed: dict[str, object]) -> dict[str, object]:
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                # A change committed after this statement keeps its own row, so the artist is worked out again.
                row = connection.execute(_CLAIM_LINKS).fetchone()
                if row is None:
                    return {"processed": False, "state": "idle"}
                queued = _row_mapping(row)
                claimed.update(queued)
                linked, people = derived_family_links(connection, library_id=queued["library_id"],
                                                      local_artist_id=queued["local_artist_id"])
                connection.execute(_STORE_LINKS, {
                    **queued, "derived": list(DERIVED_SOURCES.values()), "related": list(linked),
                    "sources": [DERIVED_SOURCES[source] for source in linked.values()]})
                if people:
                    connection.execute(_WANT_DISCOGS_PAGES, {"people": people, "fresh": DISCOGS_PAGE_FRESH_FOR})
        return {"processed": True, "state": "succeeded", "job_kind": LINKS_JOB_KIND}


# The Discogs pages of the family's members nobody has read, or not for long (0634). A page asked for already keeps
# its turn; one the library's own artist has is read with its identity.
_WANT_DISCOGS_PAGES = """
    insert into integration.discogs_family_people (discogs_artist_id, due_at)
    select wanted.id, now() from unnest(%(people)s::bigint[]) as wanted(id)
    where not exists (
        select 1 from integration.discogs_artists known
        where known.id = wanted.id and known.relationships_read_at > now() - %(fresh)s)
    order by wanted.id
    on conflict (discogs_artist_id) do update set due_at = excluded.due_at
    where discogs_family_people.due_at is null and discogs_family_people.read_at <= now() - %(fresh)s
"""

_CLAIM_LINKS = """
    with lane as materialized (
      select pg_try_advisory_xact_lock(hashtext('album-haven:artist-family-links')) as free
    ), next as (
      select library_id, local_artist_id from library.artist_family_link_queue
      where (select free from lane) order by id limit 1
    ), taken as (
      delete from library.artist_family_link_queue queued using next
      where queued.library_id = next.library_id and queued.local_artist_id = next.local_artist_id
    )
    select library_id, local_artist_id from next
"""

_MOVE_TO_THE_END = """
    with again as (
      insert into library.artist_family_link_queue (library_id, local_artist_id)
      values (%(library_id)s, %(local_artist_id)s) returning id
    )
    delete from library.artist_family_link_queue queued using again
    where queued.library_id = %(library_id)s and queued.local_artist_id = %(local_artist_id)s and queued.id < again.id
"""

# Only what changed is written: the duplicate check looks again at the albums of a link that comes or goes (0357).
_STORE_LINKS = """
    with wanted as (
      select related.id, related.source from unnest(%(related)s::bigint[], %(sources)s::text[]) as related(id, source)
      join library.local_artists present on present.id = related.id and present.library_id = %(library_id)s
      where exists (select 1 from library.local_artists own where own.id = %(local_artist_id)s)
    ), removed as (
      delete from library.local_artist_family_links_current links
      where links.artist_id = %(local_artist_id)s and links.source_family = any(%(derived)s::text[])
        and not exists (select 1 from wanted
                        where wanted.id = links.related_artist_id and wanted.source = links.source_family)
    )
    insert into library.local_artist_family_links_current (library_id, artist_id, related_artist_id, source_family)
    select %(library_id)s, %(local_artist_id)s, wanted.id, wanted.source from wanted
    on conflict do nothing
"""


class ArtistFamilyPostgresRepository:
    def __init__(self, config, *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for MusicBrainz enrichment.")
        self._connect = connect or _connect

    def claim_due(self, *, now: datetime) -> str | None:
        """The artist that waits longest. One the library no longer has any use for is taken off the list instead,
        keeping its facts; after ``UNWANTED_PER_STEP`` of those in a row the answer is "": more may wait."""
        params = {"now": _aware_utc(now), "until": _aware_utc(now) + CLAIM_FOR}
        with self._connect(self._database_url) as connection:
            for _unwanted in range(UNWANTED_PER_STEP):
                with _transaction(connection):
                    row = connection.execute(_CLAIM, params).fetchone()
                if row is None:
                    return None
                claimed = _row_mapping(row)
                if claimed["wanted"]:
                    return str(claimed["mbid"])
        return ""

    def store_page(self, *, requested: str, page: Mapping[str, object], observed_at: datetime,
                   due_at: datetime) -> None:
        """Replace what one artist's page says. A library band's qualifying members become due when never read."""
        observed = _aware_utc(observed_at)
        relationships = [{**{key: item[key] for key in ("type", "forward", "begin_date", "end_date", "ended",
                                                        "attributes")},
                          "related_mbid": item["related"]["mbid"], "position": position}
                         for position, item in enumerate(page["relationships"], start=1)]
        band = {**page, "relationships": relationships}
        members = [member["mbid"] for member in family_members(band)][:MAX_MEMBERS] if is_group(band) else []
        related = {item["related"]["mbid"]: item["related"] for item in page["relationships"]}
        params = {
            **{key: page[key] for key in ("mbid", "name", "native_name", "disambiguation", "artist_kind",
                                          "country_code", "begin_date", "end_date", "ended", "discogs_artist_id",
                                          "wikipedia_urls", "wikidata_item", "complete")},
            "requested": requested, "observed_at": observed, "due_at": _aware_utc(due_at), "members": members,
            "touched": sorted({page["mbid"], requested, *related}),
            "related": json.dumps([related[mbid] for mbid in sorted(related)]),
            "relationships": json.dumps(relationships)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                # One page at a time: a band's page and its member's each write the other's row, and two lanes
                # doing so at once would wait for each other for ever.
                connection.execute("select pg_advisory_xact_lock(hashtext('album-haven:artist-family-page'))")
                # In one order, as one statement of the match trigger of 0620 writes them: fewer chances that the
                # two wait for each other.
                connection.execute("select 1 from integration.musicbrainz_family_artists"
                                   " where mbid = any(%(touched)s::uuid[]) order by mbid for update", params)
                connection.execute(_STORE_PAGE, params)
                if requested != page["mbid"]:
                    connection.execute(
                        "update integration.musicbrainz_family_artists set merged_into = %(mbid)s::uuid,"
                        " read_at = %(observed_at)s, due_at = %(due_at)s, failure_count = 0"
                        " where mbid = %(requested)s::uuid", params)
                    # Whoever was merged into the requested one earlier is this artist too.
                    connection.execute(
                        "update integration.musicbrainz_family_artists set merged_into = %(mbid)s::uuid"
                        " where merged_into = %(requested)s::uuid", params)
                connection.execute(_STORE_RELATED, params)
                # A merged artist's own rows go too: its page is the one it was merged into.
                connection.execute("delete from integration.musicbrainz_artist_relationships"
                                   " where artist_mbid in (%(mbid)s::uuid, %(requested)s::uuid)", params)
                connection.execute(_STORE_RELATIONSHIPS, params)
                wanted = _row_mapping(connection.execute(
                    _active_library_cte() + "select " + library_has_artist_sql("%(mbid)s::uuid") + " or "
                    + library_has_artist_sql("%(requested)s::uuid") + " as wanted", params).fetchone())["wanted"]
                if wanted:
                    connection.execute(_WANT_MEMBERS, params)
                    connection.execute(_WANT_BIOGRAPHY, params)

    def store_missing(self, *, mbid: str, observed_at: datetime, due_at: datetime) -> None:
        """MusicBrainz has no such artist (any more): asked again later, what is stored stays. One never read has
        nothing more than is shown."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(
                    "update integration.musicbrainz_family_artists set read_at = coalesce(read_at, %(observed_at)s),"
                    " complete = complete or read_at is null, due_at = %(due_at)s, failure_count = 0"
                    " where mbid = %(mbid)s::uuid",
                    {"mbid": mbid, "observed_at": _aware_utc(observed_at), "due_at": _aware_utc(due_at)})

    def store_failure(self, *, mbid: str, observed_at: datetime) -> None:
        params = {"mbid": mbid}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute("select failure_count from integration.musicbrainz_family_artists"
                                         " where mbid = %(mbid)s::uuid for update", params).fetchone()
                if row is not None:
                    failures = int(_row_mapping(row)["failure_count"]) + 1
                    connection.execute(
                        "update integration.musicbrainz_family_artists set failure_count = %(failures)s,"
                        " due_at = %(due_at)s where mbid = %(mbid)s::uuid",
                        {**params, "failures": failures, "due_at": _aware_utc(observed_at) + failure_rest(failures)})


_CLAIM = _active_library_cte() + """
    , next as (
      select mbid from integration.musicbrainz_family_artists
      where due_at <= %(now)s order by due_at, mbid limit 1 for update skip locked
    ), judged as (
      select next.mbid, """ + library_has_artist_sql("next.mbid") + """
        -- A member of a library band: that band's page names it. The library may know the band by an id
        -- MusicBrainz has since merged into the page's.
        or exists (select 1 from integration.musicbrainz_artist_relationships relationships
                   join integration.musicbrainz_family_artists band
                     on band.mbid = relationships.artist_mbid or band.merged_into = relationships.artist_mbid
                   where relationships.related_mbid = next.mbid
                     and """ + library_has_artist_sql("band.mbid") + """) as wanted
      from next
    )
    update integration.musicbrainz_family_artists stored
    set due_at = case when judged.wanted then %(until)s end
    from judged where stored.mbid = judged.mbid
    returning stored.mbid::text as mbid, judged.wanted
"""

_STORE_PAGE = """
    insert into integration.musicbrainz_family_artists (
      mbid, name, native_name, disambiguation, artist_kind, country_code, begin_date, end_date, ended,
      discogs_artist_id, wikipedia_urls, wikidata_item, read_at, complete, due_at)
    values (%(mbid)s::uuid, %(name)s, %(native_name)s, %(disambiguation)s, %(artist_kind)s, %(country_code)s,
            %(begin_date)s, %(end_date)s, %(ended)s, %(discogs_artist_id)s, %(wikipedia_urls)s::text[],
            %(wikidata_item)s, %(observed_at)s, %(complete)s, %(due_at)s)
    on conflict (mbid) do update
    set name = excluded.name, native_name = excluded.native_name, disambiguation = excluded.disambiguation,
        artist_kind = excluded.artist_kind, country_code = excluded.country_code, begin_date = excluded.begin_date,
        end_date = excluded.end_date, ended = excluded.ended, discogs_artist_id = excluded.discogs_artist_id,
        wikipedia_urls = excluded.wikipedia_urls, wikidata_item = excluded.wikidata_item, merged_into = null,
        read_at = excluded.read_at, complete = excluded.complete, due_at = excluded.due_at, failure_count = 0
"""

# An artist whose own page was read keeps what that page says of it.
_STORE_RELATED = """
    insert into integration.musicbrainz_family_artists (mbid, name, native_name, disambiguation, artist_kind)
    select mbid, name, native_name, disambiguation, artist_kind
    from jsonb_to_recordset(%(related)s::jsonb) as related(
      mbid uuid, name text, native_name text, disambiguation text, artist_kind text)
    on conflict (mbid) do update
    set name = excluded.name, native_name = coalesce(excluded.native_name, musicbrainz_family_artists.native_name),
        disambiguation = excluded.disambiguation, artist_kind = excluded.artist_kind
    where musicbrainz_family_artists.read_at is null
"""

_STORE_RELATIONSHIPS = """
    insert into integration.musicbrainz_artist_relationships (
      artist_mbid, position, related_mbid, relationship_type, forward, begin_date, end_date, ended, attributes)
    select %(mbid)s::uuid, position, related_mbid, type, forward, begin_date, end_date, ended,
           array(select jsonb_array_elements_text(attributes))
    from jsonb_to_recordset(%(relationships)s::jsonb) as listed(
      position smallint, related_mbid uuid, type text, forward boolean, begin_date text, end_date text,
      ended boolean, attributes jsonb)
"""

_WANT_MEMBERS = """
    update integration.musicbrainz_family_artists set due_at = %(observed_at)s
    where mbid = any(%(members)s::uuid[]) and due_at is null
"""

_WANT_BIOGRAPHY = """
    insert into integration.artist_biographies (subject_kind, subject_id, due_at)
    values ('musicbrainz', %(mbid)s, %(observed_at)s)
    on conflict (subject_kind, subject_id) do update set due_at = excluded.due_at
    where artist_biographies.due_at is null
"""
