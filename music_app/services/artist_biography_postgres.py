"""PostgreSQL authority for artists' biographies (Delivery 7, 0621): the worker's queue and the panel's one read."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.artist_family_cards import find_gallery_artist
from music_app.services.musicbrainz_artist_family_postgres import (
    CLAIM_FOR,
    UNWANTED_PER_STEP,
    failure_rest,
    library_has_artist_sql,
)
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _connect,
    _row_mapping,
    _transaction,
)
from music_app.services.postgres_connections import pooled_connection

_TEXT = ("body", "source", "title", "url", "language", "license", "license_url")


class ArtistBiographyPostgresRepository:
    def __init__(self, config, *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for MusicBrainz enrichment.")
        self._connect = connect or _connect

    def claim_due(self, *, now: datetime, discogs: bool) -> dict[str, object] | None:
        """The next artist to look up, with the links it has; ``discogs`` False leaves those only Discogs knows. One
        that left the library is taken off the list, keeping its text; after ``UNWANTED_PER_STEP`` of those in a
        row the answer is an empty mapping: more may wait."""
        params = {"now": _aware_utc(now), "until": _aware_utc(now) + CLAIM_FOR,
                  "kinds": ["musicbrainz", "discogs"] if discogs else ["musicbrainz"]}
        with self._connect(self._database_url) as connection:
            for _unwanted in range(UNWANTED_PER_STEP):
                with _transaction(connection):
                    row = connection.execute(_CLAIM, params).fetchone()
                if row is None:
                    return None
                claimed = dict(_row_mapping(row))
                if claimed.pop("wanted"):
                    return claimed
        return {}

    def store(self, *, subject: Mapping[str, object], found: Mapping[str, object] | bool | None,
              observed_at: datetime, due_at: datetime, waits: bool = False) -> None:
        """The text (a mapping), none found (False: a stored one is removed), or no answer (None: a stored one
        stays and the artist rests for as long as it has failed in a row; ``due_at`` is not used). ``waits``: no
        answer because Wikipedia has none and Discogs rests or has no key: a text from Wikipedia is removed, one
        from Discogs stays; due again at ``due_at``, no failure."""
        params = {**{key: subject[key] for key in ("subject_kind", "subject_id")},
                  "observed_at": _aware_utc(observed_at), "due_at": _aware_utc(due_at),
                  **{key: found[key] if found else None for key in _TEXT}}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                if found is not None:
                    connection.execute(_STORE, params)
                    return
                if waits:
                    connection.execute(
                        "update integration.artist_biographies set due_at = %(due_at)s, checked_at = %(observed_at)s,"
                        " failure_count = 0, "
                        + ", ".join(f"{column} = case when source = 'wikipedia' then null else {column} end"
                                    for column in (*_TEXT, "read_at"))
                        + " where subject_kind = %(subject_kind)s and subject_id = %(subject_id)s", params)
                    return
                row = connection.execute(
                    "select failure_count from integration.artist_biographies where subject_kind = %(subject_kind)s"
                    " and subject_id = %(subject_id)s for update", params).fetchone()
                if row is not None:
                    failures = int(_row_mapping(row)["failure_count"]) + 1
                    connection.execute(
                        "update integration.artist_biographies set failure_count = %(failures)s,"
                        " due_at = %(due_at)s where subject_kind = %(subject_kind)s and subject_id = %(subject_id)s",
                        {**params, "failures": failures, "due_at": _aware_utc(observed_at) + failure_rest(failures)})


def read_artist_biography(config: Mapping[str, object], artist: str, *, connect=None) -> dict[str, object] | None:
    """One gallery artist's stored biography with its source, or None. Keyed reads only, no provider."""
    from music_app.services.library_browse_postgres import load_keyed_alias_maps

    with (connect or pooled_connection)(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
        names = load_keyed_alias_maps(connection)
        if names.get("include_names"):
            names["include_names"]([artist])
        found = find_gallery_artist(connection, artist, names["canonical_to_aliases"].get(artist) or ())
        if found is None:
            return None
        row = connection.execute(_READ, {"mbid": found["mbid"], "local_artist_id": found["local_artist_id"],
                                         "library_id": found["library_id"]}).fetchone()
    if row is None:
        return None
    stored = _row_mapping(row)
    return {"text": stored["body"], **{key: stored[key] for key in _TEXT if key != "body"},
            "read_at": stored["read_at"].isoformat()}


_CLAIM = _active_library_cte() + """
    , next as (
      select subject_kind, subject_id from integration.artist_biographies
      where due_at <= %(now)s and subject_kind = any(%(kinds)s::text[])
      order by due_at, subject_kind, subject_id limit 1 for update skip locked
    ), judged as (
      select next.subject_kind, next.subject_id, artist.wikipedia_urls, artist.wikidata_item, artist.country_code,
             case next.subject_kind when 'discogs' then next.subject_id::bigint
               else coalesce(artist.discogs_artist_id, known.discogs_artist_id) end as discogs_artist_id,
             case next.subject_kind when 'discogs' then exists (
               select 1 from library.local_artist_discogs_identities identities
               join active_library on active_library.library_id = identities.library_id
               where identities.discogs_artist_id = next.subject_id::bigint and identities.state = 'found'
                 and identities.certainty_tier is null
                 -- An artist MusicBrainz knows has its text under that id: this one would be read by nobody.
                 and not exists (
                   select 1 from library.local_artist_musicbrainz_matches matches
                   where matches.library_id = identities.library_id
                     and matches.local_artist_id = identities.local_artist_id
                     and matches.state in ('matched', 'per_album')))
             else """ + library_has_artist_sql("artist.mbid") + """
               or exists (select 1 from integration.musicbrainz_family_artists merged
                          where merged.merged_into = artist.mbid and """ + library_has_artist_sql("merged.mbid") + """)
             end as wanted
      from next
      left join integration.musicbrainz_family_artists artist
        -- A Discogs number is no uuid: "case", as "and" may cast it first.
        on artist.mbid = case next.subject_kind when 'musicbrainz' then next.subject_id::uuid end
      -- MusicBrainz has no Discogs link, but the library's own evidence names the Discogs artist for certain.
      left join lateral (
        select identities.discogs_artist_id
        from library.local_artist_musicbrainz_matches matches
        join active_library on active_library.library_id = matches.library_id
        join library.local_artist_discogs_identities identities
          on identities.library_id = matches.library_id and identities.local_artist_id = matches.local_artist_id
        where matches.artist_mbid = artist.mbid and matches.state = 'matched'
          and identities.state = 'found' and identities.certainty_tier is null
        order by identities.local_artist_id limit 1
      ) known on true
    )
    update integration.artist_biographies stored
    set due_at = case when judged.wanted then %(until)s end
    from judged where stored.subject_kind = judged.subject_kind and stored.subject_id = judged.subject_id
    returning judged.*
"""

_STORE = """
    update integration.artist_biographies
    set body = %(body)s, source = %(source)s, title = %(title)s, url = %(url)s, language = %(language)s,
        license = %(license)s, license_url = %(license_url)s,
        read_at = case when %(body)s::text is not null then %(observed_at)s::timestamptz end,
        checked_at = %(observed_at)s, due_at = %(due_at)s, failure_count = 0
    where subject_kind = %(subject_kind)s and subject_id = %(subject_id)s
"""

_READ = """
    select body, source, title, url, language, license, license_url, read_at
    from integration.artist_biographies
    where body is not null and (
      (subject_kind = 'musicbrainz' and subject_id = %(mbid)s::text)
      or (%(mbid)s::text is null and subject_kind = 'discogs' and subject_id = (
        select discogs_artist_id::text from library.local_artist_discogs_identities
        where library_id = %(library_id)s and local_artist_id = %(local_artist_id)s and state = 'found'
          and certainty_tier is null)))
"""
