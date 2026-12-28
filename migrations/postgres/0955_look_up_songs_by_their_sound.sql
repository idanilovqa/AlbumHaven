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
-- An album's is an Edits Queue row of kind 'sound_release', field 'release', whose value is the release group's id. The
-- trigger on the look-ups marks the album for its comparison when its suggestion comes, changes or goes; the one on the
-- decisions notes its approval on the look-up, where the lane finds it.
-- Rollback: drop the trigger on the decisions, the three tables, the two trigger functions, the index and the column, delete the rows, decisions and
-- exceptions of field 'release', and put back the constraints of 0488 with 'edition' (0760).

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
  -- When its suggestion was approved in the Edits Queue; null again once it is saved, undone or another one.
  approved_at timestamptz,
  due_at timestamptz not null,
  leased_until timestamptz,
  created_at timestamptz not null default now(),
  finished_at timestamptz,
  check (num_nonnulls(track_id, album_key) = 1),
  check (approved_at is null or result = 'suggested'),
  check (release_group_mbid is null or album_key is not null and result = 'suggested'),
  unique (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create unique index if not exists sound_lookups_track_idx on library.sound_lookups (track_id) where track_id is not null;
create index if not exists sound_lookups_due_idx on library.sound_lookups (library_id, due_at, id);
create index if not exists sound_lookups_suggested_idx on library.sound_lookups (library_id, album_key)
  where album_key is not null and result = 'suggested';

-- The approved ones alone: while no approval waits, asking for the next one reads no row.
create index if not exists sound_lookups_approved_idx on library.sound_lookups (library_id, approved_at, id)
  where approved_at is not null;

create or replace function library.mark_sound_lookup_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed library.sound_lookups;
begin
  if TG_OP = 'DELETE' then changed := old; else changed := new; end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = changed.library_id and albums.album_key = changed.album_key;
  return null;
end;
$$;

drop trigger if exists sound_lookup_suggestion_change on library.sound_lookups;
create trigger sound_lookup_suggestion_change
  after update on library.sound_lookups
  for each row when (new.album_key is not null and 'suggested' in (old.result, new.result)
                     and (old.result, old.release_group_mbid) is distinct from (new.result, new.release_group_mbid))
  execute function library.mark_sound_lookup_album();
drop trigger if exists sound_lookup_suggestion_delete on library.sound_lookups;
create trigger sound_lookup_suggestion_delete
  after delete on library.sound_lookups
  for each row when (old.album_key is not null and old.result = 'suggested')
  execute function library.mark_sound_lookup_album();

create or replace function library.note_sound_release_decision()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  decided library.local_album_musicbrainz_correction_decisions;
begin
  if TG_OP = 'DELETE' then decided := old; else decided := new; end if;
  update library.sound_lookups
  set approved_at = case when TG_OP <> 'DELETE' and decided.decision = 'approved' then decided.decided_at end
  where library_id = decided.library_id and album_key = decided.album_key and result = 'suggested'
    and release_group_mbid::text = decided.proposed_value;
  return null;
end;
$$;

-- Every other decision pays the comparison of its field alone.
drop trigger if exists sound_release_decided on library.local_album_musicbrainz_correction_decisions;
create trigger sound_release_decided
  after insert or update of decision on library.local_album_musicbrainz_correction_decisions
  for each row when (new.field = 'release')
  execute function library.note_sound_release_decision();
-- An approval taken back is a deleted decision.
drop trigger if exists sound_release_decision_deleted on library.local_album_musicbrainz_correction_decisions;
create trigger sound_release_decision_deleted
  after delete on library.local_album_musicbrainz_correction_decisions
  for each row when (old.field = 'release')
  execute function library.note_sound_release_decision();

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

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file', 'bonus_disc_of_album',
    'suite_part', 'artist_rename', 'release_folder', 'album_folder', 'one_file_cue', 'one_file_split',
    'files_convert', 'sound_release')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'disc_subtitle',
    'file', 'bonus_disc', 'folder', 'cue', 'cue_replace', 'split', 'convert', 'edition', 'release'));

alter table library.local_album_tag_exceptions
  drop constraint if exists local_album_tag_exceptions_field_check,
  add constraint local_album_tag_exceptions_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'file',
    'bonus_disc', 'folder', 'cue', 'cue_replace', 'split', 'convert', 'edition', 'release'));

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
