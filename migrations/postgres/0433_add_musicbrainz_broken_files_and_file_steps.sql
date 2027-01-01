-- depends on: 0414_allow_musicbrainz_part_number_kind.sql
-- MusicBrainz Delivery 2. No stored row is changed here.
--
-- A track whose file the scan read no audio from (length 0) is proposed for deletion: kind 'broken_file', field
-- 'file', always waiting for approval. Album Details list it under LOCAL ONLY until it is removed.
--
-- A track's length becoming 0, or no longer 0, marks its album, so the background refresh proposes or drops the
-- row. Every album holding such a track and decided to a release is marked once here.

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'disc_subtitle',
    'file'));

-- The Edits Queue's Remove keeps a broken file against its track, so it is not proposed again.
alter table library.local_album_tag_exceptions
  drop constraint if exists local_album_tag_exceptions_field_check,
  add constraint local_album_tag_exceptions_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'file')),
  drop constraint if exists local_album_tag_exceptions_track_field_check,
  add constraint local_album_tag_exceptions_track_field_check
    check (field not in ('title', 'artist', 'track_number', 'file') or local_track_id is not null);

drop trigger if exists musicbrainz_correction_track_broken_update on library.local_tracks;
create trigger musicbrainz_correction_track_broken_update
  after update of duration_seconds on library.local_tracks
  for each row when ((old.duration_seconds <= 0) is distinct from (new.duration_seconds <= 0))
  execute function library.mark_musicbrainz_correction_album();

insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct tracks.album_id
from library.local_tracks tracks
join library.local_albums albums on albums.id = tracks.album_id
where tracks.duration_seconds <= 0
  and exists (select 1 from library.local_album_musicbrainz_releases decision
              where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                and decision.state = 'release');

-- The Edits Queue's file step: the files one album's write renames (a written track order) or moves to the
-- trash (a broken file), recorded before anything is written, so a crash part way is finished from the record.
-- One row per album write; a planned step waits on its tag save (request_id, the save's intent).
-- jsonb-bound: per album write, one entry per file it renames or removes
create table if not exists library.musicbrainz_file_steps (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  kind text not null check (kind in ('rename', 'trash')),
  moves jsonb not null,
  request_id uuid,
  state text not null default 'planned' check (state in ('planned', 'done', 'failed', 'cancelled')),
  reason text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists musicbrainz_file_steps_planned_idx
  on library.musicbrainz_file_steps (id) where state = 'planned';
create index if not exists musicbrainz_file_steps_album_idx
  on library.musicbrainz_file_steps (library_id, album_key, id);
