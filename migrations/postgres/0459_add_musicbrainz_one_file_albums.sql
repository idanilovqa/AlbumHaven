-- depends on: 0453_add_musicbrainz_album_folder_moves.sql
-- depends on: 0448_add_musicbrainz_release_folder_moves.sql
-- MusicBrainz Delivery 2. No stored row is changed here; albums are only marked for the corrections refresh.
--
-- An album held as one file that is its whole decided release (the matcher's 'whole_release_in_one_file'): an
-- Edits Queue row writing a CUE sheet beside the file (kind 'one_file_cue', field 'cue', applied on its own), and for
-- the formats the app can cut a row splitting the file into the release's tracks (kind 'one_file_split', field
-- 'split', waiting for approval). Both are recorded file steps (kinds 'cue' and 'split').
--
-- Each CUE sheet the app writes is recorded with its exact bytes, so Undo removes only that file while unchanged,
-- and the row stays listed as written. One row per album, read and written by its key. A sheet already beside the
-- file that the app does not play is written over only through an approved row (field 'cue_replace'); its old bytes
-- are kept here, and Undo puts them back while the written sheet is unchanged.
--
-- Undo from Log History reads each write's own record by its id: the tag writes (per file and field), the file steps,
-- the written sheets, and one undone mark per write. A rename put back is a file step of its own ('undo_rename').

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file', 'bonus_disc_of_album',
    'suite_part', 'artist_rename', 'release_folder', 'album_folder', 'one_file_cue', 'one_file_split')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'disc_subtitle',
    'file', 'bonus_disc', 'folder', 'cue', 'cue_replace', 'split'));

alter table library.local_album_tag_exceptions
  drop constraint if exists local_album_tag_exceptions_field_check,
  add constraint local_album_tag_exceptions_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'file',
    'bonus_disc', 'folder', 'cue', 'cue_replace', 'split'));

alter table library.musicbrainz_file_steps
  drop constraint if exists musicbrainz_file_steps_kind_check,
  add constraint musicbrainz_file_steps_kind_check check (kind in (
    'rename', 'trash', 'move', 'relocate', 'cue', 'split', 'undo_rename'));

create table if not exists library.musicbrainz_written_cue_sheets (
  -- Names this write in its Log History entry's Undo (a sheet written again after an undo is a new id).
  id bigint generated always as identity unique,
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_key text not null,
  cue_path text not null check (char_length(cue_path) between 1 and 4096),
  audio_path text not null check (char_length(audio_path) between 1 and 4096),
  content bytea not null check (octet_length(content) between 1 and 1048576),
  content_sha256 text not null check (content_sha256 ~ '^[0-9a-f]{64}$'),
  -- The sheet it was written over, if any: put back by Undo.
  previous_content bytea check (previous_content is null or octet_length(previous_content) <= 1048576),
  -- The release's tracks it plays (title, artist, disc and track number, length): a later split cuts by them.
  -- jsonb-bound: per album's release tracklist (one release, at most 500 tracks)
  tracks jsonb not null check (jsonb_typeof(tracks) = 'array' and jsonb_array_length(tracks) <= 500),
  written_at timestamptz not null,
  primary key (library_id, album_key)
);

-- Each CUE sheet the Edits Queue wrote MusicBrainz corrections into, with the bytes it replaced: no backup file is
-- left beside the music, and an Undo puts them back while the sheet is as written. Read by its id.
create table if not exists library.musicbrainz_cue_sheet_writes (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_key text not null,
  cue_path text not null check (char_length(cue_path) between 1 and 4096),
  previous_content bytea not null check (octet_length(previous_content) between 1 and 1048576),
  content bytea not null check (octet_length(content) between 1 and 1048576),
  -- The audio files the sheet plays, whose album took its album fields, and each album field the write changed
  -- there as {field: {old, new}}: Undo puts the old values back as the write saved the new ones.
  images text[] not null default '{}' check (cardinality(images) <= 100),
  -- jsonb-bound: per CUE sheet write (its four album fields at most: album, album artist, year, genre)
  album_fields jsonb not null default '{}'::jsonb check (jsonb_typeof(album_fields) = 'object'
                                                          and octet_length(album_fields::text) <= 16384),
  written_at timestamptz not null,
  undone_at timestamptz
);
create index if not exists musicbrainz_cue_sheet_writes_album_idx
  on library.musicbrainz_cue_sheet_writes (library_id, album_key, id);

-- Each Edits Queue tag write, for Undo from Log History: per file and field, the value read from the file before the
-- write and the one read back after it. Undo puts a field back while the file still holds the written value (and asks
-- first when it does not). Read by the write's id; its fields by their primary key. Each write holds one album's files.
create table if not exists library.musicbrainz_tag_writes (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_key text not null,
  written_at timestamptz not null
);
create table if not exists library.musicbrainz_tag_write_fields (
  write_id bigint not null references library.musicbrainz_tag_writes(id) on delete cascade,
  -- The file is found again by its track: a later rename repoints the track's file row.
  track_id bigint not null,
  path text not null check (char_length(path) between 1 and 4096),
  field text not null check (field in ('album', 'album_artist', 'title', 'artist', 'year', 'track_number',
                                       'disc_number', 'total_discs', 'disc_subtitle')),
  old_value text not null check (char_length(old_value) <= 4096),
  new_value text not null check (char_length(new_value) <= 4096),
  primary key (write_id, track_id, field)
);

-- An Edits Queue write undone, from Log History or the queue, named as its entry names it ("tags:12", "steps:4,5",
-- "cue_sheet:3", "cue_tags:8"): its entry shows Undone and is never undone twice. Read by its key.
create table if not exists library.musicbrainz_undone_writes (
  library_id bigint not null references library.libraries(id) on delete cascade,
  undo_ref text not null check (undo_ref ~ '^(tags|steps|cue_sheet|cue_tags):[0-9]{1,19}(,[0-9]{1,19}){0,99}$'),
  undone_at timestamptz not null,
  undone_by_account_id bigint references app.accounts(id) on delete set null,
  primary key (library_id, undo_ref)
);

-- The Edits Queue rows each write wrote, named by its entry's reference: an undo records them undone, as the queue's
-- own Undo does, so the next comparison and the next Write to files leave the old values. Read by the reference.
create table if not exists library.musicbrainz_write_rows (
  library_id bigint not null references library.libraries(id) on delete cascade,
  undo_ref text not null check (undo_ref ~ '^(tags|steps|cue_sheet|cue_tags):[0-9]{1,19}(,[0-9]{1,19}){0,99}$'),
  album_key text not null,
  field text not null,
  disc_number integer not null,
  track_number integer not null,
  current_value text not null check (char_length(current_value) <= 4096),
  proposed_value text not null check (char_length(proposed_value) <= 4096),
  primary key (library_id, undo_ref, album_key, field, disc_number, track_number, current_value, proposed_value)
);

-- "Clear applied": an applied, written or undone row the library owner cleared from the Edits Queue, named by its
-- change as its decision is (a later, different proposal is a row of its own). Its correction, decision and file
-- steps stay for Undo and Log History; Write to files still writes a cleared row applied but not yet written.
create table if not exists library.local_album_musicbrainz_correction_clears (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_key text not null,
  field text not null,
  disc_number integer not null,
  track_number integer not null,
  current_value text not null,
  proposed_value text not null,
  cleared_at timestamptz not null,
  cleared_by_account_id bigint references app.accounts(id) on delete set null,
  primary key (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
);

-- A sheet written or removed again compares its album again (its row is written, then undone).
create or replace function library.mark_musicbrainz_written_cue_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = case when TG_OP = 'DELETE' then old.library_id else new.library_id end
    and albums.album_key = case when TG_OP = 'DELETE' then old.album_key else new.album_key end;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_written_cue_album() from public;

drop trigger if exists musicbrainz_written_cue_sheets_mark on library.musicbrainz_written_cue_sheets;
create trigger musicbrainz_written_cue_sheets_mark
  after insert or delete on library.musicbrainz_written_cue_sheets
  for each row execute function library.mark_musicbrainz_written_cue_album();

-- The albums the new rows can apply to now: one decided as a whole release in one file. One pass over the decisions
-- carrying the signal, once.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release' and 'whole_release_in_one_file' = any(decision.signals);
