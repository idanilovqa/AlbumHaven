-- depends on: 0506_group_albums_for_research.sql
-- MusicBrainz Delivery 3: a Discogs release that was compared with the album's files and is no proof of it settles
-- nothing. The album is then one Discogs lacks (1): the other free steps look for it, and its group's question asks.

-- 0506's function. A release counts while its page was not compared yet, or proves the album; one the library owner
-- refused, or one the comparison could not take as proof, does not. All reads are by key.
create or replace function library.unmatched_research_priority(wanted_library_id bigint, wanted_album_key text)
returns smallint language sql stable set search_path = pg_catalog as $$
  select case
    when exists (
      select 1 from (
        select kept.discogs_release_id from library.local_album_discogs_releases kept
        where kept.library_id = wanted_library_id and kept.album_key = wanted_album_key
        union all
        select lookups.discogs_release_id from library.local_album_discogs_lookups lookups
        where lookups.library_id = wanted_library_id and lookups.album_key = wanted_album_key and lookups.state = 'found') found
      where not exists (select 1 from library.web_release_pages pages
                        where pages.library_id = wanted_library_id and pages.album_key = wanted_album_key
                          and pages.url = 'https://www.discogs.com/release/' || found.discogs_release_id
                          and (pages.rejected_at is not null or not pages.proves_album))) then 0
    when exists (select 1 from library.local_album_discogs_lookups lookups
                 where lookups.library_id = wanted_library_id and lookups.album_key = wanted_album_key)
      or exists (select 1 from library.local_album_discogs_releases kept
                 where kept.library_id = wanted_library_id and kept.album_key = wanted_album_key)
      or not exists (
        select 1 from library.local_albums albums
        left join library.local_artist_musicbrainz_matches matches
          on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
        where albums.library_id = wanted_library_id and albums.album_key = wanted_album_key
          and (albums.artist_id is not null or albums.metadata ->> 'album_artist' is not null)
          and matches.state is distinct from 'collaboration'
          and (matches.state is distinct from 'not_found' or matches.decision_source = 'automatic'
               or exists (select 1 from library.local_artist_discogs_identities identities
                          where identities.library_id = albums.library_id and identities.local_artist_id = albums.artist_id))
          and exists (select 1 from library.local_tracks tracks
                      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                        and (not exists (select 1 from library.local_track_files files where files.track_id = tracks.id)
                             or exists (select 1 from library.local_track_files files
                                        where files.track_id = tracks.id and files.scan_cache_stale is false)))
          and not exists (select 1 from library.local_album_release_unlinks unlinks
                          where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key)
          and not exists (select 1 from library.web_release_pages pages
                          where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                            and pages.chosen_at is not null)) then 1
    else 4 end::smallint
$$;

-- Nothing is sorted here: an album's entry moves when the research worker has compared its release and kept the page.
