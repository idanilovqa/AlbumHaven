-- The artists whose songs, albums or name were edited, so the next Last.fm refresh matches their plays again.
-- Written by the edit itself (one row per artist, one statement per edit), read by changed_at. No foreign keys: the triggers also run
-- while a library or an artist is being removed, and a left-over id matches nothing.
create table if not exists integration.lastfm_changed_artists (
  library_id bigint not null,
  artist_id bigint not null,
  changed_at timestamptz not null default now(),
  primary key (library_id, artist_id)
);
create index if not exists lastfm_changed_artists_changed_at
  on integration.lastfm_changed_artists (library_id, changed_at);

-- Once per statement, however many rows it changed: one upsert of the distinct artists whose rows really changed.
-- Planned at each call (execute): a plan kept from a small library would read the albums or songs whole later.
-- A song counts under its own artist and, without one, under its album's.
create or replace function integration.lastfm_note_changed_tracks() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  execute $sql$
  insert into integration.lastfm_changed_artists (library_id, artist_id)
  select distinct changed.library_id, noted.artist_id
  from (
    select new_rows.library_id, old_rows.artist_id as old_artist_id, new_rows.artist_id,
           old_rows.album_id as old_album_id, new_rows.album_id
    from old_rows join new_rows on new_rows.id = old_rows.id
    where (old_rows.title, old_rows.artist_id, old_rows.album_id, old_rows.track_number, old_rows.duration_seconds)
      is distinct from
      (new_rows.title, new_rows.artist_id, new_rows.album_id, new_rows.track_number, new_rows.duration_seconds)
  ) changed
  cross join lateral (
    select changed.old_artist_id as artist_id
    union all select changed.artist_id
    union all select album.artist_id from library.local_albums album
              where album.id in (changed.old_album_id, changed.album_id)
  ) noted
  where noted.artist_id is not null
  on conflict (library_id, artist_id) do update set changed_at = now();
  $sql$;
  return null;
end
$$;

create or replace function integration.lastfm_note_changed_albums() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  execute $sql$
  insert into integration.lastfm_changed_artists (library_id, artist_id)
  select distinct changed.library_id, noted.artist_id
  from (
    select new_rows.id, new_rows.library_id, old_rows.artist_id as old_artist_id, new_rows.artist_id
    from old_rows join new_rows on new_rows.id = old_rows.id
    where (old_rows.title, old_rows.artist_id) is distinct from (new_rows.title, new_rows.artist_id)
  ) changed
  cross join lateral (
    select changed.old_artist_id as artist_id
    union all select changed.artist_id
    union all select track.artist_id from library.local_tracks track where track.album_id = changed.id
  ) noted
  where noted.artist_id is not null
  on conflict (library_id, artist_id) do update set changed_at = now();
  $sql$;
  return null;
end
$$;

create or replace function integration.lastfm_note_changed_artists() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  execute $sql$
  insert into integration.lastfm_changed_artists (library_id, artist_id)
  select distinct new_rows.library_id, new_rows.id
  from old_rows join new_rows on new_rows.id = old_rows.id
  where old_rows.name is distinct from new_rows.name
  on conflict (library_id, artist_id) do update set changed_at = now();
  $sql$;
  return null;
end
$$;

drop trigger if exists local_tracks_lastfm_changed on library.local_tracks;
create trigger local_tracks_lastfm_changed after update on library.local_tracks
  referencing old table as old_rows new table as new_rows
  for each statement execute function integration.lastfm_note_changed_tracks();

drop trigger if exists local_albums_lastfm_changed on library.local_albums;
create trigger local_albums_lastfm_changed after update on library.local_albums
  referencing old table as old_rows new table as new_rows
  for each statement execute function integration.lastfm_note_changed_albums();

drop trigger if exists local_artists_lastfm_changed on library.local_artists;
create trigger local_artists_lastfm_changed after update on library.local_artists
  referencing old table as old_rows new table as new_rows
  for each statement execute function integration.lastfm_note_changed_artists();

-- A Last.fm page joins the local artists matched to its MusicBrainz id: read by that id.
create index if not exists local_artist_musicbrainz_matches_mbid_idx
  on library.local_artist_musicbrainz_matches (artist_mbid) where state = 'matched';

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_changed_artists to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_changed_artists to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_changed_artists to album_haven_migrator;
  end if;
end
$$;
