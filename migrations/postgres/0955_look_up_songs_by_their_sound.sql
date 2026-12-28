-- depends on: 0950_store_the_flat_order_of_the_edits_queue.sql
-- MusicBrainz Delivery 2: a song nothing certain was found for by its names and length is looked up by its sound
-- (AcoustID, sound_lookups.py). What is found is a suggestion for approval; nothing here changes a match or a file.
--
-- library.sound_lookups: one row per loose track, or per album, that was once without a certain match: when it is due,
-- and what its songs are together. No trigger marks it, so a save, a scan and a matching run pay nothing: while idle the
-- lane reads the stored matches on from its cursor (library.sound_lookup_cursors), a batch at a time, the loose
-- tracks by 0939's index and the albums by the index below, which holds the albums without a certain match alone.
-- library.track_sounds: one row per song asked: its fingerprint, for the file as it was, and the recordings named.
-- A loose track's suggestion is a row of library.local_track_musicbrainz_corrections marked found_by 'sound'.
-- Rollback: drop the three tables, the index and the column.

create table if not exists library.track_sounds (
  library_id bigint not null references library.libraries(id) on delete cascade,
  track_id bigint primary key references library.local_tracks(id) on delete cascade,
  -- The file the fingerprint is of, and the song's place in it (a CUE sheet's song, else 0 and its whole length).
  file_size_bytes bigint not null,
  modified_at_ns bigint not null,
  start_seconds numeric(12, 3) not null default 0,
  seconds numeric(12, 3) not null,
  -- Null where the song is too short for one or its file holds no readable sound.
  fingerprint text check (char_length(fingerprint) between 1 and 16384),
  -- 'waiting': the fingerprint is there, the service has not answered yet.
  answer text not null check (answer in ('waiting', 'named', 'unknown', 'too_short', 'not_readable', 'rejected')),
  -- jsonb-bound: per track. The recordings named, the best score first, ten at most.
  recordings jsonb not null default '[]'::jsonb check (
    jsonb_typeof(recordings) = 'array' and jsonb_array_length(recordings) <= 10),
  asked_at timestamptz not null,
  check ((answer = 'named') = (recordings <> '[]'::jsonb))
);

create table if not exists library.sound_lookups (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  track_id bigint references library.local_tracks(id) on delete cascade,
  album_key text,
  result text not null default 'waiting' check (
    result in ('waiting', 'suggested', 'several_songs', 'several_releases', 'not_found', 'nothing_new')),
  -- Of an album: the release group its songs are on, and how many of its songs were asked and are on it.
  release_group_mbid uuid,
  release_group_title text check (char_length(release_group_title) between 1 and 1024),
  songs integer check (songs >= 0),
  asked integer check (asked between 0 and songs),
  agreeing integer check (agreeing between 0 and asked),
  due_at timestamptz not null,
  leased_until timestamptz,
  created_at timestamptz not null default now(),
  finished_at timestamptz,
  check (num_nonnulls(track_id, album_key) = 1),
  check (release_group_mbid is null or album_key is not null and result = 'suggested'),
  unique (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create unique index if not exists sound_lookups_track_idx on library.sound_lookups (track_id) where track_id is not null;
create index if not exists sound_lookups_due_idx on library.sound_lookups (library_id, due_at, id);

create table if not exists library.sound_lookup_cursors (
  library_id bigint not null references library.libraries(id) on delete cascade,
  kind text not null check (kind in ('track', 'album')),
  -- The loose tracks: the last match read, by when it was observed. The albums: the last key read.
  observed_at timestamptz,
  track_id bigint,
  album_key text,
  -- When the albums were last read to their end.
  passed_at timestamptz,
  primary key (library_id, kind)
);

create index if not exists local_album_musicbrainz_releases_not_certain_idx
  on library.local_album_musicbrainz_releases (library_id, album_key)
  where decision_source = 'automatic' and (state = 'unresolved' or certainty_tier is not null);

alter table library.local_track_musicbrainz_corrections
  add column if not exists found_by text not null default 'names' check (found_by in ('names', 'sound'));

comment on table library.track_sounds is 'How a song without a certain match sounds, and which recordings that is.';
comment on table library.sound_lookups is 'The loose tracks and albums looked up by sound, and what was found: suggestions only.';

revoke all on table library.track_sounds, library.sound_lookups, library.sound_lookup_cursors from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete
      on library.track_sounds, library.sound_lookups, library.sound_lookup_cursors to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.track_sounds, library.sound_lookups, library.sound_lookup_cursors to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges
      on library.track_sounds, library.sound_lookups, library.sound_lookup_cursors to album_haven_migrator;
  end if;
end $$;
