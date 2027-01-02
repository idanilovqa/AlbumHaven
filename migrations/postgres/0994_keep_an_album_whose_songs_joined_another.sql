-- Additive: the songs of an album that all joined an album which already held songs of its own.
--
-- When a rename puts every song of an album onto another album's name, the album's row is kept, empty, with
-- what a person decided about it (rating, chosen cover, picked release and its Undo), for as long as one of
-- those songs is still on the album they joined. Renamed back, the songs find their album as it was, and the
-- other album was never given anything of it. One row per song, read by the album it waits for and by the album
-- its song joined; a song's row goes with the song, an album's rows with either album.
--
-- A song that leaves an album which keeps other songs is no foreign song where it goes. Only where it came from
-- is kept then (origin_only): renamed back, it is its album's own again, and no row is kept for it.
--
-- An album kept so holds no song, and no list of albums may show it. That fact is stored for the lists, which
-- read no song: one row per album kept without songs (local_albums_without_songs), written where the album is
-- kept and deleted by the gallery publication of an album that holds songs again.
--
-- The row is kept and read by empty_local_album_retirement. No stored row changes here: albums emptied before
-- this migration were retired then and stay so.
--
-- Rollback: drop both tables. Rows kept empty by it are then retired by the next change that names them.
create table if not exists library.local_album_song_returns (
  library_id bigint not null,
  album_key text not null,
  joined_album_key text not null,
  local_track_id bigint not null references library.local_tracks(id) on delete cascade,
  created_at timestamptz not null default now(),
  origin_only boolean not null default false,
  primary key (library_id, album_key, local_track_id),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  foreign key (library_id, joined_album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create index if not exists local_album_song_returns_joined_idx
  on library.local_album_song_returns (library_id, joined_album_key);
create index if not exists local_album_song_returns_track_idx
  on library.local_album_song_returns (local_track_id);
comment on table library.local_album_song_returns is
  'Songs that left an album for one that already held songs; while one is still there, their album''s row is kept.';

create table if not exists library.local_albums_without_songs (
  library_id bigint not null,
  album_key text not null,
  created_at timestamptz not null default now(),
  primary key (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
comment on table library.local_albums_without_songs is
  'Albums kept without songs for songs that joined another album; no list of albums shows one.';

revoke all on table library.local_album_song_returns, library.local_albums_without_songs from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.local_album_song_returns, library.local_albums_without_songs
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.local_album_song_returns,
      library.local_albums_without_songs to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.local_album_song_returns,
      library.local_albums_without_songs to album_haven_migrator;
  end if;
end $$;
