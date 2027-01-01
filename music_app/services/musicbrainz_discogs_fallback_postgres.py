"""PostgreSQL authority for the Discogs fallback (MusicBrainz Delivery 2, S3).

One job per local artist MusicBrainz did not find (job kind ``discogs_fallback``). Its
outcome stores the Discogs artist and the albums Discogs certainly has, flags what
MusicBrainz lacks for contribution, and queues the artist's MusicBrainz match again when
Discogs led to a MusicBrainz artist: the matcher reads those artists as hints.
"""
from __future__ import annotations

import json
from datetime import datetime

from music_app.services.album_one_copy_postgres import keep_one_copy
from music_app.services.discogs_artist_genres_postgres import refresh_artist_discogs_genres
from music_app.services.discogs_artist_relationships import store_discogs_relationships
from music_app.services.musicbrainz_enrichment_postgres import (
    _JOB_KIND as ARTIST_JOB_KIND,
    _active_library_cte,
    _aware_utc,
    _bounded_text,
    _positive_id,
    _row_mapping,
    _transaction,
)
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL, EnrichmentJobQueue

JOB_KIND = "discogs_fallback"

_LEASED_JOB = """
    join ops.metadata_enrichment_jobs jobs
      on jobs.library_id = active_library.library_id and jobs.id = %(job_id)s
     and jobs.job_kind = %(job_kind)s and jobs.state = 'leased' and jobs.lease_owner = %(worker_id)s
    join library.local_artists artists on artists.library_id = jobs.library_id and artists.id = jobs.local_artist_id
    join library.local_albums albums on albums.library_id = artists.library_id and albums.artist_id = artists.id
    join lateral (
      select json_agg(json_build_object('id', tracks.id, 'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
                                        'disc_number', coalesce(nullif(tracks.disc_number, 0), 1),
                                        'track_number', tracks.track_number)
                      order by coalesce(nullif(tracks.disc_number, 0), 1), tracks.track_number, tracks.title)
               as tracks
      from library.local_tracks tracks
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
        and """ + COMPARED_TRACK_SQL + """
      having count(*) > 0
    ) album_tracks on true
"""


class DiscogsFallbackPostgresRepository(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def enqueue(self, *, reason: str, observed_at: datetime, local_artist_id: int | None = None) -> int:
        """Artists MusicBrainz did not find, with albums, that Discogs has not answered for in
        the last 30 days: every such artist gets the Discogs fallback."""
        params = {"reason": _bounded_text(reason, 128, required=True), "observed_at": _aware_utc(observed_at),
                  "job_kind": JOB_KIND,
                  "local_artist_id": _positive_id(local_artist_id) if local_artist_id is not None else None}
        sql = _active_library_cte() + """
            , eligible as (
              select matches.library_id, matches.local_artist_id
              from active_library
              join library.local_artist_musicbrainz_matches matches
                on matches.library_id = active_library.library_id and matches.state = 'not_found'
              left join library.local_artist_discogs_identities discogs
                on discogs.library_id = matches.library_id and discogs.local_artist_id = matches.local_artist_id
              where (%(local_artist_id)s::bigint is null or matches.local_artist_id = %(local_artist_id)s::bigint)
                and (discogs.local_artist_id is null or discogs.observed_at < %(observed_at)s - interval '30 days')
                -- An artist whose fallback used up its retries rests a week before the next try.
                and not exists (
                  select 1 from ops.metadata_enrichment_jobs recent
                  where recent.library_id = matches.library_id and recent.local_artist_id = matches.local_artist_id
                    and recent.job_kind = %(job_kind)s and recent.state = 'exhausted'
                    and recent.updated_at > %(observed_at)s - interval '7 days')
                and exists (select 1 from library.local_albums albums
                            join library.local_tracks tracks
                              on tracks.library_id = albums.library_id and tracks.album_id = albums.id
                            where albums.library_id = matches.library_id and albums.artist_id = matches.local_artist_id)
            ), inserted as (
              insert into ops.metadata_enrichment_jobs (
                library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at,
                created_at, updated_at)
              select library_id, local_artist_id, 'artist', %(job_kind)s, %(reason)s, 'queued',
                     %(observed_at)s, %(observed_at)s, %(observed_at)s
              from eligible
              on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
              do nothing
              returning 1
            )
            select count(*)::integer as enqueued from inserted;
        """
        return int(self._one(sql, params).get("enqueued") or 0)

    def load_context(self, *, job_id: int, worker_id: str) -> dict[str, object] | None:
        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                  "job_kind": JOB_KIND}
        sql = _active_library_cte() + f"""
            select artists.id as local_artist_id, artists.name as local_name,
                   json_agg(json_build_object('id', albums.id, 'title', albums.title, 'year', albums.release_year,
                                              'tracks', album_tracks.tracks) order by albums.title, albums.id) as albums
            from active_library
            {_LEASED_JOB}
            group by artists.id, artists.name;
        """
        with self._connect(self._database_url) as connection:
            context = _row_mapping(connection.execute(sql, params).fetchone())
            if isinstance(context.get("albums"), str):
                context["albums"] = json.loads(context["albums"])
            keep_one_copy(connection, params["job_id"], context.get("albums") or [], self._config)
        return context or None

    def stale_releases(self, *, job_id: int, worker_id: str, observed_at: datetime) -> list[dict[str, object]]:
        """The leased artist's albums whose Discogs release was found before it was kept whole, or
        without its pairing (0405), while the artist's Discogs answer is current: each is fetched
        again by its id. An answer older than 30 days gets the whole fallback instead."""
        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                  "job_kind": JOB_KIND, "observed_at": _aware_utc(observed_at),
                  "details_version": RELEASE_DETAILS_VERSION}
        sql = _active_library_cte() + f"""
            select albums.id, albums.title, albums.release_year as year, artists.name as local_name,
                   stored.discogs_release_id as known_release_id, album_tracks.tracks
            from active_library
            {_LEASED_JOB}
            join library.local_artist_discogs_identities answer
              on answer.library_id = jobs.library_id and answer.local_artist_id = jobs.local_artist_id
             and answer.observed_at >= %(observed_at)s - interval '30 days'
            join library.local_album_discogs_releases stored
              on stored.library_id = albums.library_id and stored.album_key = albums.album_key
            join integration.discogs_releases releases on releases.id = stored.discogs_release_id
            where stored.match_quality is null or releases.details_version < %(details_version)s
            order by albums.id;
        """
        with self._connect(self._database_url) as connection:
            albums = [_row_mapping(row) for row in connection.execute(sql, params).fetchall()]
            for album in albums:
                if isinstance(album.get("tracks"), str):
                    album["tracks"] = json.loads(album["tracks"])
            keep_one_copy(connection, params["job_id"], albums, self._config)
        return albums

    def refresh_release(self, *, job_id: int, worker_id: str, album: dict[str, object], found: dict[str, object],
                        observed_at: datetime) -> None:
        """A stale album's release, fetched again: stored whole, with how its tracks pair."""
        observed = _aware_utc(observed_at)
        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                  "job_kind": JOB_KIND, "album_id": _positive_id(album["id"]), "observed_at": observed,
                  "discogs_release_id": int(found["discogs_release_id"]), **_pairing_params(found)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                upsert_discogs_release(connection, found, observed)
                connection.execute(_REFRESH, params)

    def record(self, *, job_id: int, worker_id: str, outcome: dict[str, object], observed_at: datetime) -> bool:
        """Store the outcome; True when the artist's MusicBrainz match was queued again."""
        observed = _aware_utc(observed_at)
        artist = outcome.get("discogs_artist") or None
        found = outcome.get("classification") == "found" and artist
        albums = outcome.get("albums") or []
        params = {
            "job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
            "job_kind": JOB_KIND, "artist_job_kind": ARTIST_JOB_KIND, "observed_at": observed,
            "state": "found" if found else "not_found",
            "discogs_artist_id": int(artist["id"]) if found else None,
            "hints": json.dumps([_hint(hint) for hint in outcome.get("musicbrainz_hints") or []]),
            "evidence_summary": _bounded_text(outcome.get("evidence_summary"), 1024) or None,
            "name_on_discogs": True if found else outcome.get("name_on_discogs"),
            "remote_info_needed": bool(outcome.get("remote_info_needed", True)),
            "albums": json.dumps([{"local_album_id": album.get("local_album_id"),
                                   "discogs_release_id": int(album["discogs_release_id"]),
                                   "discogs_master_id": album.get("discogs_master_id"),
                                   "signals": list(album.get("signals") or []),
                                   "track_sections": album.get("track_sections") or [],
                                   "disc_position": album.get("disc_position"),
                                   "match_quality": album.get("match_quality"),
                                   "file_runs": album.get("file_runs") or [],
                                   "track_pairing": album.get("track_pairing") or []} for album in albums]),
        }
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                if found:
                    upsert_discogs_artist(connection, artist, observed)
                for album in albums:
                    upsert_discogs_release(connection, album, observed)
                row = connection.execute(_RECORD, params).fetchone()
                refresh_artist_discogs_genres(connection, job_id=params["job_id"])
        return bool(_row_mapping(row).get("requeued"))


# A release row written with everything the release request returns (0405); older rows are 0. 2: a suite's
# index entry lists its sub-tracks (matcher 12), so each stored release is fetched again once.
RELEASE_DETAILS_VERSION = 2


def upsert_discogs_artist(connection, artist: dict[str, object], observed: datetime) -> None:
    """Store a Discogs artist's record: its name, real name, name variations, aliases, the country its
    profile states, and its members and bands."""
    connection.execute(_UPSERT_ARTIST, {
        "id": int(artist["id"]), "name": _bounded_text(artist.get("name"), 512) or "[unknown]",
        "real_name": _bounded_text(artist.get("real_name"), 512) or None,
        "name_variations": [str(name)[:512] for name in artist.get("name_variations") or []][:50],
        "aliases": json.dumps([{"id": alias["id"], "name": str(alias["name"])[:512]}
                               for alias in artist.get("aliases") or []][:50]),
        "country": _bounded_text(artist.get("country"), 2) or None, "observed_at": observed})
    # A record without them was not read from the artist's own page: what is stored stays.
    if "members" in artist and "groups" in artist:
        store_discogs_relationships(connection, artist, observed)


def upsert_discogs_release(connection, album: dict[str, object], observed: datetime) -> None:
    """Store the whole Discogs release a certain album names: tracks, credits, label, date."""
    connection.execute(_UPSERT_RELEASE, {
        "id": int(album["discogs_release_id"]), "master_id": album.get("discogs_master_id"),
        "title": _bounded_text(album.get("discogs_title") or album.get("local_title"), 1024) or "[untitled]",
        "release_year": _year(album.get("discogs_year")), "barcodes": list(album.get("barcodes") or [])[:20],
        "tracks": json.dumps(album.get("tracks") or []), "artists": json.dumps(album.get("artists") or []),
        "extraartists": json.dumps(album.get("extraartists") or []),
        "genres": list(album.get("genres") or []), "styles": list(album.get("styles") or []),
        "labels": json.dumps(album.get("labels") or []), "country": _bounded_text(album.get("country"), 128) or None,
        "formats": json.dumps(album.get("formats") or []), "released": album.get("released"),
        "images": None if album.get("images") is None else json.dumps(album["images"]),
        "details_version": RELEASE_DETAILS_VERSION, "observed_at": observed})


def _pairing_params(album: dict[str, object]) -> dict[str, object]:
    return {"disc_position": album.get("disc_position"), "signals": list(album.get("signals") or []),
            "match_quality": album.get("match_quality"), "track_pairing": json.dumps(album.get("track_pairing") or []),
            "file_runs": json.dumps(album.get("file_runs") or []),
            "track_sections": json.dumps(album.get("track_sections") or [])}


def _year(value: object) -> str | None:
    text = str(value or "").strip()
    return text if len(text) == 4 and text.isdigit() and text != "0000" else None


def _hint(hint: dict[str, object]) -> dict[str, object]:
    return {key: hint.get(key) for key in ("artist_mbid", "via", "barcode", "release_mbid", "name") if hint.get(key)}


_UPSERT_ARTIST = """
    insert into integration.discogs_artists (id, name, real_name, name_variations, aliases, country, profile_read_at,
                                             refreshed_at, created_at, updated_at)
    values (%(id)s, %(name)s, %(real_name)s, %(name_variations)s::text[], %(aliases)s::jsonb, %(country)s,
            %(observed_at)s, %(observed_at)s, %(observed_at)s, %(observed_at)s)
    on conflict (id) do update
    set name = excluded.name, real_name = excluded.real_name, name_variations = excluded.name_variations,
        aliases = excluded.aliases, country = excluded.country, profile_read_at = excluded.profile_read_at,
        refreshed_at = excluded.refreshed_at, updated_at = excluded.updated_at;
"""

_UPSERT_RELEASE = """
    insert into integration.discogs_releases (id, master_id, title, release_year, barcodes, tracks, artists,
                                              extraartists, genres, styles, labels, country, formats, released,
                                              images, details_version, genre_pill_names, refreshed_at,
                                              created_at, updated_at)
    values (%(id)s, %(master_id)s, %(title)s, %(release_year)s, %(barcodes)s::text[], %(tracks)s::jsonb,
            %(artists)s::jsonb, %(extraartists)s::jsonb, %(genres)s::text[], %(styles)s::text[], %(labels)s::jsonb,
            %(country)s, %(formats)s::jsonb, %(released)s, %(images)s::jsonb, %(details_version)s,
            -- The names a card shows for the release (0966), mapped here once and read by key.
            integration.discogs_genre_pill_names(%(genres)s::text[], %(styles)s::text[]),
            %(observed_at)s, %(observed_at)s, %(observed_at)s)
    on conflict (id) do update
    set master_id = excluded.master_id, title = excluded.title, release_year = excluded.release_year,
        barcodes = excluded.barcodes, tracks = excluded.tracks, artists = excluded.artists,
        extraartists = excluded.extraartists, genres = excluded.genres, styles = excluded.styles,
        labels = excluded.labels, country = excluded.country, formats = excluded.formats,
        released = excluded.released, images = coalesce(excluded.images, integration.discogs_releases.images),
        details_version = excluded.details_version,
        genre_pill_names = excluded.genre_pill_names,
        refreshed_at = excluded.refreshed_at, updated_at = excluded.updated_at;
"""

# Everything for the leased job's own artist only.
_RECORD = _active_library_cte() + """
    , job as (
      select jobs.library_id, jobs.local_artist_id from ops.metadata_enrichment_jobs jobs
      join active_library on active_library.library_id = jobs.library_id
      where jobs.id = %(job_id)s and jobs.job_kind = %(job_kind)s and jobs.state = 'leased'
        and jobs.lease_owner = %(worker_id)s
    ), identity as (
      insert into library.local_artist_discogs_identities (
        library_id, local_artist_id, state, discogs_artist_id, musicbrainz_hints, evidence_summary, source,
        name_on_discogs, observed_at, created_at, updated_at)
      select job.library_id, job.local_artist_id, %(state)s, %(discogs_artist_id)s, %(hints)s::jsonb,
             %(evidence_summary)s, 'discogs_fallback', %(name_on_discogs)s,
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from job
      on conflict (library_id, local_artist_id) do update
      set state = excluded.state, discogs_artist_id = excluded.discogs_artist_id,
          musicbrainz_hints = excluded.musicbrainz_hints, evidence_summary = excluded.evidence_summary,
          source = excluded.source, name_on_discogs = excluded.name_on_discogs,
          certainty_tier = null, uncertain_evidence = null,
          conflicting_discogs_artist_id = null, observed_at = excluded.observed_at, updated_at = excluded.updated_at
      -- An identity another path stored (0420) is never replaced by the fallback's answer.
      where library.local_artist_discogs_identities.source is not distinct from 'discogs_fallback'
         or library.local_artist_discogs_identities.state = 'not_found'
      returning 1
    ), artist_albums as (
      select albums.library_id, albums.album_key, albums.id from job
      join library.local_albums albums on albums.library_id = job.library_id and albums.artist_id = job.local_artist_id
    ), removed_albums as (
      delete from library.local_album_discogs_releases stored using artist_albums
      where stored.library_id = artist_albums.library_id and stored.album_key = artist_albums.album_key
        -- A match found again is updated below: deleted and inserted it would look like another one to 0700's triggers.
        and artist_albums.id not in (select (row ->> 'local_album_id')::bigint from jsonb_array_elements(%(albums)s::jsonb) listed(row))
      returning 1
    ), incoming as (
      select artist_albums.library_id, artist_albums.album_key, rows.*
      from (select count(*) from removed_albums) settled
      cross join jsonb_to_recordset(%(albums)s::jsonb)
        as rows(local_album_id bigint, discogs_release_id bigint, discogs_master_id bigint, signals text[],
                track_sections jsonb, disc_position integer, match_quality text, track_pairing jsonb,
                file_runs jsonb)
      join artist_albums on artist_albums.id = rows.local_album_id
    ), stored_albums as (
      insert into library.local_album_discogs_releases (
        library_id, album_key, discogs_release_id, discogs_master_id, signals, track_sections, disc_position,
        match_quality, track_pairing, file_runs, observed_at, created_at, updated_at)
      select library_id, album_key, discogs_release_id, discogs_master_id, coalesce(signals, '{}'::text[]),
             coalesce(track_sections, '[]'::jsonb), disc_position, match_quality, coalesce(track_pairing, '[]'::jsonb),
             coalesce(file_runs, '[]'::jsonb),
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from incoming
      on conflict (library_id, album_key) do update
      set discogs_release_id = excluded.discogs_release_id, discogs_master_id = excluded.discogs_master_id,
          signals = excluded.signals, track_sections = excluded.track_sections,
          disc_position = excluded.disc_position, match_quality = excluded.match_quality,
          track_pairing = excluded.track_pairing, file_runs = excluded.file_runs, observed_at = excluded.observed_at,
          updated_at = excluded.updated_at
      returning 1
    ), cleared_flag as (
      delete from library.musicbrainz_contribution_flags flags using job
      where flags.library_id = job.library_id and flags.local_artist_id = job.local_artist_id
        and flags.target_kind = 'artist' and flags.source = 'automatic'
        and flags.reason = 'missing_from_musicbrainz' and not %(remote_info_needed)s
      returning 1
    ), raised_flag as (
      -- "MBID: Remote info update needed": an artist MusicBrainz still lacks.
      insert into library.musicbrainz_contribution_flags (
        library_id, target_kind, local_artist_id, source, reason, created_at, updated_at)
      select job.library_id, 'artist', job.local_artist_id, 'automatic', 'missing_from_musicbrainz',
             %(observed_at)s, %(observed_at)s
      from job where %(remote_info_needed)s
      on conflict (library_id, local_artist_id, source, reason) where target_kind = 'artist' do nothing
      returning 1
    ), requeued as (
      -- Discogs led to MusicBrainz artists: match this artist again with them as hints.
      insert into ops.metadata_enrichment_jobs (
        library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
      select job.library_id, job.local_artist_id, 'artist', %(artist_job_kind)s, 'discogs_hint', 'queued',
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from job where jsonb_array_length(%(hints)s::jsonb) > 0
      on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
      do nothing
      returning 1
    )
    select (select count(*) from identity) as identity, (select count(*) from stored_albums) as albums,
           (select count(*) from cleared_flag) + (select count(*) from raised_flag) as flags,
           exists (select 1 from requeued) as requeued;
"""

# One album of the leased artist, still naming the release it was found with.
_REFRESH = _active_library_cte() + """
    update library.local_album_discogs_releases stored
    set disc_position = %(disc_position)s, signals = %(signals)s::text[], match_quality = %(match_quality)s,
        track_pairing = %(track_pairing)s::jsonb, file_runs = %(file_runs)s::jsonb, track_sections = %(track_sections)s::jsonb,
        updated_at = %(observed_at)s
    from active_library
    join ops.metadata_enrichment_jobs jobs
      on jobs.library_id = active_library.library_id and jobs.id = %(job_id)s
     and jobs.job_kind = %(job_kind)s and jobs.state = 'leased' and jobs.lease_owner = %(worker_id)s
    join library.local_albums albums
      on albums.library_id = jobs.library_id and albums.artist_id = jobs.local_artist_id and albums.id = %(album_id)s
    where stored.library_id = albums.library_id and stored.album_key = albums.album_key
      and stored.discogs_release_id = %(discogs_release_id)s;
"""
