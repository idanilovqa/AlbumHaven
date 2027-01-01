-- depends on: 0530_create_album_discogs_editions.sql
-- MusicBrainz Delivery 4: one stable read of an album's Discogs genres and styles, for features that must not depend
-- on how the album's Discogs release is found. A view over stored rows only: nothing is written, copied or inferred.
--
-- One row per album that has a Discogs release, none for an album without one. The release is the one Album Details
-- shows, in its order: the artist fallback's, else a per-album lookup's found one, else the edition that certainly
-- holds the files; ``certain`` is true for all of these. Only when none exists, the closest edition (it holds part of
-- the files) gives its values with ``certain`` false. Values are the release's own, as Discogs lists them, not its
-- master's. ``read_at`` is when that release was last read from Discogs.
--
-- Each album is three primary-key reads and one of the release: a page of albums joins it by
-- (library_id, album_id) or (library_id, album_key); it is never read without one of those keys.
create or replace view library.local_album_discogs_genres as
select albums.library_id, albums.id as album_id, albums.album_key, releases.id as discogs_release_id,
       releases.genres, releases.styles, chosen.certain, releases.refreshed_at as read_at
from library.local_albums albums
cross join lateral (
  select coalesce(
           (select fallback.discogs_release_id from library.local_album_discogs_releases fallback
            where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key),
           (select lookup.discogs_release_id from library.local_album_discogs_lookups lookup
            where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
              and lookup.state = 'found')) as release_id
) found
left join library.local_album_discogs_editions editions
  on found.release_id is null and editions.library_id = albums.library_id and editions.album_key = albums.album_key
 and editions.state in ('matched', 'partial')
cross join lateral (
  select coalesce(found.release_id, editions.discogs_release_id) as release_id,
         found.release_id is not null or editions.state = 'matched' as certain
) chosen
join integration.discogs_releases releases on releases.id = chosen.release_id;

revoke all on table library.local_album_discogs_genres from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.local_album_discogs_genres to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select on table library.local_album_discogs_genres to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select on table library.local_album_discogs_genres to album_haven_migrator;
  end if;
end $$;
