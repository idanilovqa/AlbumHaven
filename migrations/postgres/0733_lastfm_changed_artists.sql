-- The artists whose songs, albums or name were edited, so the next Last.fm refresh matches their plays again.
-- Written by the edit itself (one row per artist), read by changed_at. No foreign keys: the triggers also run
-- while a library or an artist is being removed, and a left-over id matches nothing.
create table if not exists integration.lastfm_changed_artists (
  library_id bigint not null,
  artist_id bigint not null,
  changed_at timestamptz not null default now(),
  primary key (library_id, artist_id)
);
create index if not exists lastfm_changed_artists_changed_at
  on integration.lastfm_changed_artists (library_id, changed_at);

create or replace function integration.lastfm_note_artists(noted_library_id bigint, artist_ids bigint[])
returns void language sql security definer set search_path = pg_catalog, pg_temp as $$
  insert into integration.lastfm_changed_artists (library_id, artist_id)
  select distinct noted_library_id, artist_id from unnest(artist_ids) as noted(artist_id) where artist_id is not null
  on conflict (library_id, artist_id) do update set changed_at = now();
$$;

-- A song counts under its own artist and, without one, under its album's.
create or replace function integration.lastfm_note_changed_track() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  perform integration.lastfm_note_artists(new.library_id, array[old.artist_id, new.artist_id] || array(
    select album.artist_id from library.local_albums album where album.id in (old.album_id, new.album_id)));
  return null;
end
$$;

create or replace function integration.lastfm_note_changed_album() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  perform integration.lastfm_note_artists(new.library_id, array[old.artist_id, new.artist_id] || array(
    select track.artist_id from library.local_tracks track where track.album_id = new.id));
  return null;
end
$$;

create or replace function integration.lastfm_note_changed_artist() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  perform integration.lastfm_note_artists(new.library_id, array[new.id]);
  return null;
end
$$;

drop trigger if exists local_tracks_lastfm_changed on library.local_tracks;
create trigger local_tracks_lastfm_changed
  after update of title, artist_id, album_id, track_number, duration_seconds on library.local_tracks
  for each row when ((old.title, old.artist_id, old.album_id, old.track_number, old.duration_seconds)
    is distinct from (new.title, new.artist_id, new.album_id, new.track_number, new.duration_seconds))
  execute function integration.lastfm_note_changed_track();

drop trigger if exists local_albums_lastfm_changed on library.local_albums;
create trigger local_albums_lastfm_changed
  after update of title, artist_id on library.local_albums
  for each row when ((old.title, old.artist_id) is distinct from (new.title, new.artist_id))
  execute function integration.lastfm_note_changed_album();

drop trigger if exists local_artists_lastfm_changed on library.local_artists;
create trigger local_artists_lastfm_changed
  after update of name on library.local_artists
  for each row when (old.name is distinct from new.name)
  execute function integration.lastfm_note_changed_artist();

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
