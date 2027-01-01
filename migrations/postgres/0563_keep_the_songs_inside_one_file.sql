-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- depends on: 0562_follow_corrected_titles_in_track_identity.sql
-- MusicBrainz Delivery 5. Additive: one table, one index, one view, one trigger function with its triggers. No stored row is
-- changed; albums are only marked to be worked out again.
--
-- 1. The songs inside a file that holds several tracks of its album's release (an album kept as one file, or as a few
--    long files), for as long as no CUE sheet makes them tracks of their own: which release track each is, where it
--    starts in the file, and its recording. Read by the file's track, or by the recording. At most one release's
--    track list per file. The view lists every holding of a recording in a library: a track that is it, or a
--    song inside a file; version lists and inferred work links read it by recording.
-- 2. A correction of a disc number, made, changed or undone, marks its album: the album's sections follow the
--    discs its tracks are shown on. (Titles and track numbers are followed through their stored columns, 0562.)
--
-- Rollback: drop the triggers, the function, the view and the table, with the code that reads the view.

create table if not exists library.local_track_file_songs (
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  ordinal integer not null check (ordinal between 1 and 500),
  library_id bigint not null references library.libraries(id) on delete cascade,
  release_mbid uuid not null,
  release_disc integer not null,
  release_position integer not null,
  title text not null check (char_length(title) <= 2000),
  start_seconds numeric(12, 3) not null check (start_seconds >= 0),
  seconds numeric(12, 3) not null check (seconds > 0),
  recording_mbid uuid not null references integration.musicbrainz_recordings(mbid) on delete restrict,
  observed_at timestamptz not null,
  primary key (track_id, ordinal)
);
create index if not exists local_track_file_songs_recording_idx
  on library.local_track_file_songs (recording_mbid, track_id);

create or replace view library.local_recordings as
  select identity.track_id, identity.library_id, identity.recording_mbid, null::integer as song,
         null::text as song_title, null::numeric as song_seconds, null::numeric as start_seconds
  from library.local_track_identities identity
  where identity.recording_mbid is not null
  union all
  select held.track_id, held.library_id, held.recording_mbid, held.ordinal, held.title, held.seconds,
         held.start_seconds
  from library.local_track_file_songs held;

create or replace function library.mark_track_identity_album_of_correction()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_OP <> 'INSERT' then
    insert into library.track_identity_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = old.library_id and albums.album_key = old.album_key;
  end if;
  if TG_OP = 'INSERT'
     or (TG_OP = 'UPDATE' and (new.library_id, new.album_key) is distinct from (old.library_id, old.album_key)) then
    insert into library.track_identity_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = new.library_id and albums.album_key = new.album_key;
  end if;
  return null;
end;
$$;
revoke all on function library.mark_track_identity_album_of_correction() from public;

drop trigger if exists track_identity_disc_correction_insert on library.local_album_musicbrainz_correction_rows;
create trigger track_identity_disc_correction_insert
  after insert on library.local_album_musicbrainz_correction_rows
  for each row when (new.field = 'disc_number')
  execute function library.mark_track_identity_album_of_correction();
drop trigger if exists track_identity_disc_correction_update on library.local_album_musicbrainz_correction_rows;
create trigger track_identity_disc_correction_update
  after update on library.local_album_musicbrainz_correction_rows
  for each row when ((old.field = 'disc_number' or new.field = 'disc_number') and old.* is distinct from new.*)
  execute function library.mark_track_identity_album_of_correction();
drop trigger if exists track_identity_disc_correction_delete on library.local_album_musicbrainz_correction_rows;
create trigger track_identity_disc_correction_delete
  after delete on library.local_album_musicbrainz_correction_rows
  for each row when (old.field = 'disc_number')
  execute function library.mark_track_identity_album_of_correction();

-- Albums already decided as one file, or as a few long files, of a release: worked out again, now with their songs.
insert into library.track_identity_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release'
  and decision.signals && array['whole_release_in_one_file', 'release_in_several_files'];

do $$
begin
  revoke all on library.local_track_file_songs, library.local_recordings from public;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_track_file_songs, library.local_recordings to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_track_file_songs to album_haven_app;
    grant select on library.local_recordings to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_track_file_songs, library.local_recordings to album_haven_migrator;
  end if;
end $$;
