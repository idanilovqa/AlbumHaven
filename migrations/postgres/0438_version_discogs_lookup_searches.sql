-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 2 (matcher 12), the per-album Discogs lookup:
-- 1. Each answer keeps the version of the search that gave it (``search_version``; 2 adds a free-text search
--    after the fielded ones). A not-found answer of an earlier search is asked again once, when its artist's
--    lookup next runs; a found one is not. Existing answers are version 1.
-- 2. An album MusicBrainz decided only to a release group now compares its found Discogs release in Edits
--    Queue (a release group has no tracks to compare). Those albums are marked once for the corrections
--    refresh; it compares only marked albums.
alter table library.local_album_discogs_lookups
  add column if not exists search_version smallint not null default 1 check (search_version > 0);

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release_group'
  and (exists (select 1 from library.local_album_discogs_releases fallback
               where fallback.library_id = decision.library_id and fallback.album_key = decision.album_key)
       or exists (select 1 from library.local_album_discogs_lookups lookup
                  where lookup.library_id = decision.library_id and lookup.album_key = decision.album_key
                    and lookup.state = 'found'));
