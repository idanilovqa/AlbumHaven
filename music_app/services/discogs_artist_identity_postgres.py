"""PostgreSQL authority for an artist's Discogs identity by its MusicBrainz link or its albums (0420).

Every statement names one artist: nothing here reads the whole library."""
from __future__ import annotations

import json
from datetime import datetime

from music_app.services.discogs_artist_genres_postgres import refresh_artist_discogs_genres
from music_app.services.discogs_artist_identity import VARIOUS_ARTISTS
from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_artist
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _bounded_text,
    _positive_id,
    _transaction,
)
from music_app.services.musicbrainz_release_identity_postgres import EnrichmentJobQueue

JOB_KIND = "discogs_artist_identity"

# The artist's evidence: its matched MusicBrainz artist's Discogs link, and every Discogs artist the
# releases matched to its albums credit (the artist fallback's, the album lookups' and, since Delivery 4, the
# editions certainly the album). ``scope`` names one artist.
_EVIDENCE = f"""
    , link as (
      select remote.discogs_artist_id from scope
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = scope.library_id and matches.local_artist_id = scope.local_artist_id
       and matches.state = 'matched'
      join integration.musicbrainz_artists remote on remote.mbid = matches.artist_mbid
      where remote.discogs_artist_id is not null
    ), credited as (
      select (credit.value ->> 'id')::bigint as discogs_artist_id, credit.value ->> 'name' as name, albums.id as album_id
      from scope
      join library.local_albums albums on albums.library_id = scope.library_id and albums.artist_id = scope.local_artist_id
      join (select library_id, album_key, discogs_release_id from library.local_album_discogs_lookups where state = 'found'
            union
            select library_id, album_key, discogs_release_id from library.local_album_discogs_releases
            union
            select library_id, album_key, discogs_release_id from library.local_album_discogs_editions
            where state = 'matched') found
        on found.library_id = albums.library_id and found.album_key = albums.album_key
      join integration.discogs_releases releases on releases.id = found.discogs_release_id
      cross join lateral jsonb_array_elements(releases.artists) credit
      where credit.value ->> 'id' ~ '^[1-9][0-9]{{0,17}}$'
    )
"""


class DiscogsArtistIdentityPostgresRepository(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def enqueue(self, *, local_artist_id: int, reason: str, observed_at: datetime) -> int:
        """Queue the artist when it has evidence: a MusicBrainz link or a matched Discogs release."""
        params = {"local_artist_id": _positive_id(local_artist_id), "reason": _bounded_text(reason, 128, required=True),
                  "observed_at": _aware_utc(observed_at), "job_kind": JOB_KIND}
        sql = _active_library_cte() + """
            , scope as (
              select active_library.library_id, artists.id as local_artist_id from active_library
              join library.local_artists artists
                on artists.library_id = active_library.library_id and artists.id = %(local_artist_id)s
            )""" + _EVIDENCE + """
            , inserted as (
              insert into ops.metadata_enrichment_jobs (
                library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at,
                created_at, updated_at)
              select scope.library_id, scope.local_artist_id, 'artist', %(job_kind)s, %(reason)s, 'queued',
                     %(observed_at)s, %(observed_at)s, %(observed_at)s
              from scope
              where exists (select 1 from link) or exists (select 1 from credited)
              on conflict do nothing
              returning 1
            )
            select count(*)::integer as enqueued from inserted;
        """
        return int(self._one(sql, params).get("enqueued") or 0)

    def load_context(self, *, job_id: int, worker_id: str) -> dict[str, object] | None:
        """The leased artist's evidence, its stored identity, and which candidates Discogs records exist for."""
        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                  "job_kind": JOB_KIND, "various": VARIOUS_ARTISTS}
        sql = _active_library_cte() + """
            , scope as (
              select jobs.library_id, jobs.local_artist_id from ops.metadata_enrichment_jobs jobs
              join active_library on active_library.library_id = jobs.library_id
              where jobs.id = %(job_id)s and jobs.job_kind = %(job_kind)s and jobs.state = 'leased'
                and jobs.lease_owner = %(worker_id)s
            )""" + _EVIDENCE + """
            select (select name from library.local_artists where id = scope.local_artist_id) as local_name,
                   (select discogs_artist_id from link) as musicbrainz_link,
                   coalesce((select array_agg(discogs_artist_id order by discogs_artist_id) from credited), '{}')
                     as credited,
                   (select jsonb_agg(jsonb_build_object('id', named.discogs_artist_id, 'name', named.name,
                                                        'albums', named.albums) order by named.discogs_artist_id)
                    from (select discogs_artist_id, min(name) as name, count(distinct album_id) as albums
                          from credited group by discogs_artist_id) named) as credited_names,
                   -- A record whose profile (before 0428), or members and bands (before 0530), were never read is
                   -- read again once.
                   array(select known.id from integration.discogs_artists known
                         where known.profile_read_at is not null and known.relationships_read_at is not null
                           and known.id in (select discogs_artist_id from link
                                            union select discogs_artist_id from credited
                                            union select identity.discogs_artist_id
                                            from library.local_artist_discogs_identities identity
                                            where identity.library_id = scope.library_id
                                              and identity.local_artist_id = scope.local_artist_id
                                              and identity.state = 'found')) as known_ids,
                   (select to_jsonb(current) from (
                      select identity.discogs_artist_id, identity.source, identity.certainty_tier,
                             identity.uncertain_evidence, identity.conflicting_discogs_artist_id
                      from library.local_artist_discogs_identities identity
                      where identity.library_id = scope.library_id and identity.local_artist_id = scope.local_artist_id
                        and identity.state = 'found') current) as current
            from scope;
        """
        context = self._one(sql, params) or None
        for column in ("current", "credited_names"):
            if context and isinstance(context.get(column), str):
                context[column] = json.loads(context[column])
        return context

    def store(self, *, job_id: int, worker_id: str, row: dict[str, object] | None,
              artist: dict[str, object] | None, observed_at: datetime) -> None:
        """The leased artist's identity row when it changed, with the Discogs artist record it refers to when
        fetched, and the artist's Discogs genres for the Gallery header."""
        observed = _aware_utc(observed_at)
        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                  "job_kind": JOB_KIND, "observed_at": observed}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                if artist:
                    upsert_discogs_artist(connection, artist, observed)
                if row:
                    self._store_identity(connection, params, row)
                refresh_artist_discogs_genres(connection, job_id=params["job_id"])

    @staticmethod
    def _store_identity(connection, params: dict[str, object], row: dict[str, object]) -> None:
        params = {**params, "discogs_artist_id": int(row["discogs_artist_id"]), "source": row["source"],
                  "certainty_tier": row.get("certainty_tier"), "uncertain_evidence": row.get("uncertain_evidence"),
                  "conflicting": row.get("conflicting_discogs_artist_id")}
        connection.execute(_active_library_cte() + """
            insert into library.local_artist_discogs_identities (
              library_id, local_artist_id, state, discogs_artist_id, source, certainty_tier,
              uncertain_evidence, conflicting_discogs_artist_id, observed_at, created_at, updated_at)
            select jobs.library_id, jobs.local_artist_id, 'found', %(discogs_artist_id)s, %(source)s,
                   %(certainty_tier)s, %(uncertain_evidence)s::text[], %(conflicting)s,
                   %(observed_at)s, %(observed_at)s, %(observed_at)s
            from ops.metadata_enrichment_jobs jobs
            join active_library on active_library.library_id = jobs.library_id
            where jobs.id = %(job_id)s and jobs.job_kind = %(job_kind)s and jobs.state = 'leased'
              and jobs.lease_owner = %(worker_id)s
            on conflict (library_id, local_artist_id) do update
            set state = 'found', discogs_artist_id = excluded.discogs_artist_id, source = excluded.source,
                certainty_tier = excluded.certainty_tier, uncertain_evidence = excluded.uncertain_evidence,
                conflicting_discogs_artist_id = excluded.conflicting_discogs_artist_id,
                observed_at = excluded.observed_at, updated_at = excluded.updated_at
        """, params)
