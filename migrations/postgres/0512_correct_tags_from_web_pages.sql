-- depends on: 0511_research_one_copy_of_an_album.sql
-- MusicBrainz Delivery 3: an album Claude decided on by a web page proposes tag fixes from that page, on the path 0404
-- made for a Discogs release. MusicBrainz and Discogs win wherever they have a release. Additive only.

-- jsonb-bound: per web page, at most 1000 files of one album and its copies, each {local_track_id, disc, number, artist}:
-- the track of the page's list a file is. Null on a page our own comparison alone judged.
alter table library.web_release_pages add column if not exists file_pairs jsonb
  check (file_pairs is null or jsonb_typeof(file_pairs) = 'array' and jsonb_array_length(file_pairs) <= 1000);
-- The model that decided it is the album, with whose word it stands; 'app' for a longer edition our own comparison paired.
alter table library.web_release_pages add column if not exists decided_by text
  check (char_length(decided_by) between 1 and 128 and (decided_by is null) = (file_pairs is null));
-- The answer was in doubt somewhere: nothing of it is applied before the library owner approves.
alter table library.web_release_pages add column if not exists pairs_wait boolean not null default false;
create index if not exists web_release_pages_pairs_idx on library.web_release_pages (library_id, album_key)
  where file_pairs is not null;

alter table library.local_album_musicbrainz_corrections
  add column if not exists web_page_url text check (web_page_url is null or web_page_url ~ '^https://');
alter table library.local_album_musicbrainz_corrections drop constraint if exists local_album_musicbrainz_corrections_source_check;
alter table library.local_album_musicbrainz_corrections add constraint local_album_musicbrainz_corrections_source_check
  check (source in ('musicbrainz', 'discogs', 'web'));
alter table library.local_album_musicbrainz_corrections drop constraint if exists local_album_musicbrainz_corrections_web_source_check;
alter table library.local_album_musicbrainz_corrections add constraint local_album_musicbrainz_corrections_web_source_check
  check ((source = 'web') = (web_page_url is not null));

-- A page and the choices about it mark their album.
create or replace function library.mark_web_correction_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare page library.web_release_pages;
begin
  if TG_OP = 'DELETE' then page := old; else page := new; end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = page.library_id and albums.album_key = page.album_key;
  return null;
end $$;
revoke all on function library.mark_web_correction_album() from public;
drop trigger if exists web_correction_page_insert on library.web_release_pages;
create trigger web_correction_page_insert after insert on library.web_release_pages
  for each row when (new.file_pairs is not null or new.chosen_at is not null)
  execute function library.mark_web_correction_album();
drop trigger if exists web_correction_page_delete on library.web_release_pages;
create trigger web_correction_page_delete after delete on library.web_release_pages
  for each row when (old.file_pairs is not null or old.chosen_at is not null)
  execute function library.mark_web_correction_album();
drop trigger if exists web_correction_page_update on library.web_release_pages;
create trigger web_correction_page_update after update on library.web_release_pages
  for each row when ((old.file_pairs, old.pairs_wait, old.title, old.artist, old.tracks, old.file_count, old.rejected_at is null, old.chosen_at is null)
                     is distinct from (new.file_pairs, new.pairs_wait, new.title, new.artist, new.tracks, new.file_count, new.rejected_at is null, new.chosen_at is null)
                     and (old.file_pairs is not null or new.file_pairs is not null
                          or (old.chosen_at is null) <> (new.chosen_at is null)))
  execute function library.mark_web_correction_album();

-- 0404's function, whose triggers follow an album's tags: an album with such a page is compared by them too.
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
                        and lookup.state = 'found')
           or exists (select 1 from library.web_release_pages pages
                      where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                        and pages.file_pairs is not null));
  elsif TG_TABLE_NAME = 'local_tracks' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.id in (select changed.album_id from discogs_changed_rows changed)
      and (exists (select 1 from library.local_album_discogs_releases fallback
                   where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_lookups lookup
                      where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                        and lookup.state = 'found')
           or exists (select 1 from library.web_release_pages pages
                      where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                        and pages.file_pairs is not null));
  elsif TG_TABLE_NAME = 'local_albums' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select new.id
    where exists (select 1 from library.local_album_discogs_releases fallback
                  where fallback.library_id = new.library_id and fallback.album_key = new.album_key)
       or exists (select 1 from library.local_album_discogs_lookups lookup
                  where lookup.library_id = new.library_id and lookup.album_key = new.album_key
                    and lookup.state = 'found')
       or exists (select 1 from library.web_release_pages pages
                  where pages.library_id = new.library_id and pages.album_key = new.album_key
                    and pages.file_pairs is not null);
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
                        and lookup.state = 'found')
           or exists (select 1 from library.web_release_pages pages
                      where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                        and pages.file_pairs is not null));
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
