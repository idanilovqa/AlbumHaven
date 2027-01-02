-- depends on: 0447_add_musicbrainz_corrected_track_number.sql
-- MusicBrainz Delivery 2. No stored row is changed here; albums are only marked for the corrections refresh.
--
-- A track of a release found in another album's folder: an album decided on a release whose track's file sits in a
-- folder where other files outnumber the album's own (the folder's stored audio count, 0362) gets one Edits Queue
-- row for that track, field 'folder', kind 'release_folder', always waiting for approval. The user names the
-- folder that will hold the release's own album folder; Write to files moves the file there.
--
-- Keyed throughout:
-- * A file's folder key is library.local_file_folder_key (album_local_membership.physical_album_folder_sql's key),
--   indexed on the file rows, so a folder's files are read by key.
-- * A folder's stored count changing marks the decided albums with a file in that folder; a file row added,
--   removed or given another path marks its album.
-- * The folder a user named for a track is one row per (library, album, track).
-- * A moved file's old path is one row per (library, old path key) naming its track, read when a page loaded
--   before the move asks to play it. Rows expire after 30 days.

create or replace function library.local_file_folder_key(path_value text)
returns text
language sql
immutable
parallel safe
as $$
  select regexp_replace(case when library.local_path_style(path_value) = 'windows'
      then replace(library.local_path_key(path_value), chr(92), '/')
      else library.local_path_key(path_value) end, '/[^/]*$', '');
$$;

create index if not exists local_track_files_folder_key_idx
  on library.local_track_files (library.local_file_folder_key(private_path));

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file', 'bonus_disc_of_album',
    'suite_part', 'artist_rename', 'release_folder')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'disc_subtitle',
    'file', 'bonus_disc', 'folder'));

alter table library.local_album_tag_exceptions
  drop constraint if exists local_album_tag_exceptions_field_check,
  add constraint local_album_tag_exceptions_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'file',
    'bonus_disc', 'folder'));

-- The folder a user named for a found track: the folder to hold the album folder, and the album folder's name
-- (built by the app until the user changes it).
create table if not exists library.local_album_musicbrainz_move_targets (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_key text not null,
  local_track_id bigint not null references library.local_tracks(id) on delete cascade,
  parent_path text not null check (char_length(parent_path) between 1 and 4096),
  folder_name text not null check (char_length(folder_name) between 1 and 255),
  folder_name_custom boolean not null default false,
  saved_by_account_id bigint,
  saved_at timestamptz not null,
  primary key (library_id, album_key, local_track_id)
);
create index if not exists local_album_musicbrainz_move_targets_track_idx
  on library.local_album_musicbrainz_move_targets (local_track_id);

-- A moved file's old path: a page loaded before the move plays the track from its new file.
create table if not exists library.local_track_file_moves (
  library_id bigint not null references library.libraries(id) on delete cascade,
  old_path_key text not null,
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  moved_at timestamptz not null,
  expires_at timestamptz not null,
  primary key (library_id, old_path_key)
);
create index if not exists local_track_file_moves_expires_idx
  on library.local_track_file_moves (expires_at);

-- A found track's move into its album folder is a recorded file step of its own.
alter table library.musicbrainz_file_steps
  drop constraint if exists musicbrainz_file_steps_kind_check,
  add constraint musicbrainz_file_steps_kind_check check (kind in ('rename', 'trash', 'move', 'relocate'));

create or replace function library.mark_musicbrainz_folder_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_folder_file_counts' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select distinct tracks.album_id
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.local_albums albums on albums.id = tracks.album_id
    where library.local_file_folder_key(files.private_path) in (
            case when TG_OP <> 'INSERT' then old.folder_key end, case when TG_OP <> 'DELETE' then new.folder_key end)
      and albums.library_id = case when TG_OP = 'DELETE' then old.library_id else new.library_id end
      and exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  else  -- local_track_files, one statement's rows (a scan writes many at once)
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select distinct tracks.album_id
    from library.local_tracks tracks
    join library.local_albums albums on albums.id = tracks.album_id
    where tracks.id in (select changed.track_id from folder_changed_files changed)
      and exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  end if;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_folder_albums() from public;

create or replace function library.mark_musicbrainz_folder_file_update()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select distinct tracks.album_id
  from library.local_tracks tracks
  join library.local_albums albums on albums.id = tracks.album_id
  where tracks.id in (old.track_id, new.track_id)
    and exists (select 1 from library.local_album_musicbrainz_releases decision
                where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_folder_file_update() from public;

drop trigger if exists musicbrainz_folder_count_change on library.local_folder_file_counts;
create trigger musicbrainz_folder_count_change
  after insert or delete on library.local_folder_file_counts
  for each row execute function library.mark_musicbrainz_folder_albums();
drop trigger if exists musicbrainz_folder_count_update on library.local_folder_file_counts;
create trigger musicbrainz_folder_count_update
  after update of audio_file_count on library.local_folder_file_counts
  for each row when (old.audio_file_count is distinct from new.audio_file_count)
  execute function library.mark_musicbrainz_folder_albums();

-- A file row added, removed or given another path or track marks its album (its folder may differ); a scan's
-- unchanged upserts mark nothing.
drop trigger if exists musicbrainz_folder_file_insert on library.local_track_files;
create trigger musicbrainz_folder_file_insert
  after insert on library.local_track_files
  referencing new table as folder_changed_files
  for each statement execute function library.mark_musicbrainz_folder_albums();
drop trigger if exists musicbrainz_folder_file_delete on library.local_track_files;
create trigger musicbrainz_folder_file_delete
  after delete on library.local_track_files
  referencing old table as folder_changed_files
  for each statement execute function library.mark_musicbrainz_folder_albums();
drop trigger if exists musicbrainz_folder_file_update on library.local_track_files;
create trigger musicbrainz_folder_file_update
  after update of private_path, track_id on library.local_track_files
  for each row when ((old.private_path, old.track_id) is distinct from (new.private_path, new.track_id))
  execute function library.mark_musicbrainz_folder_file_update();

-- The albums the new row can apply to now: a decided album with a file in a folder whose stored count exceeds
-- twice the album's own files there.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct own.album_id
from (
  select tracks.album_id, albums.library_id, library.local_file_folder_key(files.private_path) as folder_key,
         count(*) as files
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  join library.local_tracks tracks on tracks.album_id = albums.id
  join library.local_track_files files on files.track_id = tracks.id
  group by tracks.album_id, albums.library_id, library.local_file_folder_key(files.private_path)
) own
join library.local_folder_file_counts counts on counts.library_id = own.library_id and counts.folder_key = own.folder_key
where counts.audio_file_count > 2 * own.files;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_album_musicbrainz_move_targets to album_haven_app;
    grant select, insert, update, delete on library.local_track_file_moves to album_haven_app;
    grant execute on function library.local_file_folder_key(text) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_album_musicbrainz_move_targets to album_haven_readonly;
    grant select on library.local_track_file_moves to album_haven_readonly;
    grant execute on function library.local_file_folder_key(text) to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_album_musicbrainz_move_targets to album_haven_migrator;
    grant all privileges on library.local_track_file_moves to album_haven_migrator;
  end if;
end $$;
