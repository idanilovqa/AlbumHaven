-- depends on: 0539_store_bonus_tracks_of_other_discogs_editions.sql
-- MusicBrainz Delivery 4: the original year of an album only Discogs has is its master's, never that of the release it
-- matched, which can be a reissue. One row per master asked for; a null year: Discogs has none, and is not asked
-- again. Additive; nothing is backfilled: the edition check reads a master when it next compares the album.
create table if not exists integration.discogs_masters (
  id bigint primary key check (id > 0),
  original_year smallint check (original_year between 1000 and 9999),
  read_at timestamptz not null
);
revoke all on table integration.discogs_masters from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.discogs_masters to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table integration.discogs_masters to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update on table integration.discogs_masters to album_haven_migrator;
  end if;
end;
$$;

-- The albums a master's year is proposed for are found by its releases.
create index if not exists discogs_releases_master_id_idx
  on integration.discogs_releases (master_id) where master_id is not null;

create or replace function library.mark_discogs_master_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from (select fallback.library_id, fallback.album_key
        from integration.discogs_releases releases
        join library.local_album_discogs_releases fallback on fallback.discogs_release_id = releases.id
        where releases.master_id = new.id
        union
        select lookup.library_id, lookup.album_key
        from integration.discogs_releases releases
        join library.local_album_discogs_lookups lookup
          on lookup.discogs_release_id = releases.id and lookup.state = 'found'
        where releases.master_id = new.id) linked
  join library.local_albums albums
    on albums.library_id = linked.library_id and albums.album_key = linked.album_key;
  return null;
end;
$$;
revoke all on function library.mark_discogs_master_albums() from public;
drop trigger if exists discogs_correction_master_insert on integration.discogs_masters;
create trigger discogs_correction_master_insert after insert on integration.discogs_masters
  for each row when (new.original_year is not null) execute function library.mark_discogs_master_albums();
drop trigger if exists discogs_correction_master_update on integration.discogs_masters;
create trigger discogs_correction_master_update after update on integration.discogs_masters
  for each row when (old.original_year is distinct from new.original_year)
  execute function library.mark_discogs_master_albums();

-- The year in the tags is now compared for an album with a Discogs release (0404's function, 0512's version of it).
drop trigger if exists discogs_correction_album_year_update on library.local_albums;
create trigger discogs_correction_album_year_update after update of release_year on library.local_albums
  for each row when (old.release_year is distinct from new.release_year)
  execute function library.mark_discogs_correction_album();
