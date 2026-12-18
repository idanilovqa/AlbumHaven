"""The genres the Gallery header shows for an artist MusicBrainz lacks: the most common genres and
styles of the Discogs releases matched to the artist's albums (the artist fallback's, else a per-album
lookup's), stored on its Discogs identity. Kept current by the jobs that store either: one update keyed by
the job's own artist, over that artist's albums only."""
from __future__ import annotations

# How many genres the header and the Artist info panel can show.
SHOWN_GENRES = 3

_REFRESH = f"""
    with job as (
      select jobs.library_id,
             coalesce(jobs.local_artist_id,
                      (select albums.artist_id from library.local_albums albums where albums.id = jobs.local_album_id))
               as local_artist_id
      from ops.metadata_enrichment_jobs jobs where jobs.id = %(job_id)s
    )
    update library.local_artist_discogs_identities identity
    set genres = array(
          select shown.name
          from library.local_albums album
          join integration.discogs_releases release on release.id = coalesce(
            (select fallback.discogs_release_id from library.local_album_discogs_releases fallback
             where fallback.library_id = album.library_id and fallback.album_key = album.album_key),
            (select lookup.discogs_release_id from library.local_album_discogs_lookups lookup
             where lookup.library_id = album.library_id and lookup.album_key = album.album_key
               and lookup.state = 'found'))
          cross join unnest(release.genres || release.styles) as shown(name)
          where album.library_id = job.library_id and album.artist_id = job.local_artist_id
            and btrim(shown.name) <> ''
          group by shown.name
          order by count(distinct album.id) desc, shown.name
          limit {SHOWN_GENRES})
    from job
    where identity.library_id = job.library_id and identity.local_artist_id = job.local_artist_id
"""


def refresh_artist_discogs_genres(connection, *, job_id: int) -> None:
    """Store the Discogs genres of the artist the job (artist or album) belongs to."""
    connection.execute(_REFRESH, {"job_id": int(job_id)})
