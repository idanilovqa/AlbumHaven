-- depends on: 0400_store_discogs_credits_and_lookup_reasons.sql
-- MusicBrainz Delivery 2 (owner, 2026-12-14): an album MusicBrainz has no release for, matched to a
-- Discogs release (the artist fallback's local_album_discogs_releases, or a per-album lookup's found
-- release), proposes tag fixes from that release on the Edits Queue's own path, labelled Discogs.
-- MusicBrainz wins wherever it has a release or release group for the album. Additive: two columns,
-- two indexes, refresh-mark triggers, and insert-only marks for the albums this compares.

-- Where an album's stored comparison came from. A MusicBrainz release group has no release, so
-- release_mbid alone cannot tell the sources apart.
alter table library.local_album_musicbrainz_corrections
  add column if not exists source text not null default 'musicbrainz'
    check (source in ('musicbrainz', 'discogs')),
  add column if not exists discogs_release_id bigint check (discogs_release_id is null or discogs_release_id > 0);

do $$
begin
  if not exists (select 1 from pg_constraint
                 where conname = 'local_album_musicbrainz_corrections_discogs_source_check') then
    alter table library.local_album_musicbrainz_corrections
      add constraint local_album_musicbrainz_corrections_discogs_source_check
      check ((source = 'discogs') = (discogs_release_id is not null));
  end if;
end $$;

-- A refreshed Discogs release marks its albums by key.
create index if not exists local_album_discogs_releases_release_idx
  on library.local_album_discogs_releases (discogs_release_id);
create index if not exists local_album_discogs_lookups_found_release_idx
  on library.local_album_discogs_lookups (discogs_release_id) where state = 'found';

-- Marks the albums whose Discogs comparison may have changed. Security definer, like 0260's: the
-- writers of tags and Discogs answers record marks without grants on the marks table. An album with
-- a MusicBrainz match is marked too; the refresh then compares it against MusicBrainz as before.
create or replace function library.mark_discogs_correction_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'discogs_releases' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from (select fallback.library_id, fallback.album_key from library.local_album_discogs_releases fallback
          where fallback.discogs_release_id = new.id
          union
          select lookup.library_id, lookup.album_key from library.local_album_discogs_lookups lookup
          where lookup.discogs_release_id = new.id and lookup.state = 'found') linked
    join library.local_albums albums
      on albums.library_id = linked.library_id and albums.album_key = linked.album_key;
  elsif TG_TABLE_NAME = 'local_tracks' and TG_OP = 'UPDATE' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (old.album_id, new.album_id)
      and (exists (select 1 from library.local_album_discogs_releases fallback
                   where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_lookups lookup
                      where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                        and lookup.state = 'found'));
  elsif TG_TABLE_NAME = 'local_tracks' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (select changed.album_id from discogs_changed_rows changed)
      and (exists (select 1 from library.local_album_discogs_releases fallback
                   where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_lookups lookup
                      where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                        and lookup.state = 'found'));
  elsif TG_TABLE_NAME = 'local_albums' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select new.id
    where exists (select 1 from library.local_album_discogs_releases fallback
                  where fallback.library_id = new.library_id and fallback.album_key = new.album_key)
       or exists (select 1 from library.local_album_discogs_lookups lookup
                  where lookup.library_id = new.library_id and lookup.album_key = new.album_key
                    and lookup.state = 'found');
  elsif TG_TABLE_NAME = 'local_artists' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (
        select credited.id from library.local_albums credited where credited.artist_id = new.id
        union
        select tracks.album_id from library.local_tracks tracks where tracks.artist_id = new.id)
      and (exists (select 1 from library.local_album_discogs_releases fallback
                   where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_lookups lookup
                      where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                        and lookup.state = 'found'));
  elsif TG_OP = 'DELETE' then  -- local_album_discogs_releases or _lookups: the album lost its release
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = old.library_id and albums.album_key = old.album_key;
  else
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = new.library_id and albums.album_key = new.album_key;
  end if;
  return null;
end;
$$;
revoke all on function library.mark_discogs_correction_album() from public;

drop trigger if exists discogs_correction_fallback_change on library.local_album_discogs_releases;
create trigger discogs_correction_fallback_change
  after insert or delete on library.local_album_discogs_releases
  for each row execute function library.mark_discogs_correction_album();
drop trigger if exists discogs_correction_fallback_update on library.local_album_discogs_releases;
create trigger discogs_correction_fallback_update
  after update of discogs_release_id on library.local_album_discogs_releases
  for each row when (old.discogs_release_id is distinct from new.discogs_release_id)
  execute function library.mark_discogs_correction_album();

drop trigger if exists discogs_correction_lookup_change on library.local_album_discogs_lookups;
create trigger discogs_correction_lookup_change
  after insert or delete on library.local_album_discogs_lookups
  for each row execute function library.mark_discogs_correction_album();
drop trigger if exists discogs_correction_lookup_update on library.local_album_discogs_lookups;
create trigger discogs_correction_lookup_update
  after update of state, discogs_release_id on library.local_album_discogs_lookups
  for each row when ((old.state, old.discogs_release_id) is distinct from (new.state, new.discogs_release_id))
  execute function library.mark_discogs_correction_album();

drop trigger if exists discogs_correction_release_update on integration.discogs_releases;
create trigger discogs_correction_release_update
  after update of title, tracks, artists on integration.discogs_releases
  for each row when ((old.title, old.tracks, old.artists) is distinct from (new.title, new.tracks, new.artists))
  execute function library.mark_discogs_correction_album();

-- The album's own tags, as 0260 marks them for a MusicBrainz match.
drop trigger if exists discogs_correction_track_update on library.local_tracks;
create trigger discogs_correction_track_update
  after update of title, artist_id, album_id, disc_number, track_number on library.local_tracks
  for each row when ((old.title, old.artist_id, old.album_id, old.disc_number, old.track_number)
    is distinct from (new.title, new.artist_id, new.album_id, new.disc_number, new.track_number))
  execute function library.mark_discogs_correction_album();
drop trigger if exists discogs_correction_track_insert on library.local_tracks;
create trigger discogs_correction_track_insert
  after insert on library.local_tracks
  referencing new table as discogs_changed_rows
  for each statement execute function library.mark_discogs_correction_album();
drop trigger if exists discogs_correction_track_delete on library.local_tracks;
create trigger discogs_correction_track_delete
  after delete on library.local_tracks
  referencing old table as discogs_changed_rows
  for each statement execute function library.mark_discogs_correction_album();

drop trigger if exists discogs_correction_album_update on library.local_albums;
create trigger discogs_correction_album_update
  after update of title, artist_id on library.local_albums
  for each row when ((old.title, old.artist_id) is distinct from (new.title, new.artist_id))
  execute function library.mark_discogs_correction_album();

drop trigger if exists discogs_correction_artist_update on library.local_artists;
create trigger discogs_correction_artist_update
  after update of name on library.local_artists
  for each row when (old.name is distinct from new.name)
  execute function library.mark_discogs_correction_album();

-- The albums compared from now on: one mark each, insert-only; the background refresh compares them.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where (exists (select 1 from library.local_album_discogs_releases fallback
               where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
       or exists (select 1 from library.local_album_discogs_lookups lookup
                  where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                    and lookup.state = 'found'))
  and not exists (select 1 from library.local_album_musicbrainz_releases musicbrainz
                  where musicbrainz.library_id = albums.library_id and musicbrainz.album_key = albums.album_key
                    and musicbrainz.state in ('release', 'release_group'));
