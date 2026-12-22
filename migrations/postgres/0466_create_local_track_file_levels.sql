-- depends on: 0364_create_local_track_decoded_lengths.sql
-- Additive. An album held as one file is cut in the real gaps between its songs: the file is decoded once in the
-- background into its loudness, one byte per CUE frame (1/75 s), so finding the cuts never decodes on a request.
-- This row keeps those levels for the file's size and modification time and the way they were measured
-- (analyzer_version); a changed file is measured again. It holds no user choice. Rollback leaves the table unused.
create table if not exists library.local_track_file_levels (
  track_file_id bigint primary key references library.local_track_files(id) on delete cascade,
  file_size_bytes bigint not null,
  modified_at_ns bigint not null,
  analyzer_version text not null,
  frame_count integer not null,
  levels bytea not null,
  measured_at timestamptz not null default now(),
  constraint local_track_file_levels_frames_check check (frame_count > 0 and octet_length(levels) = frame_count)
);

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.local_track_file_levels to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_track_file_levels to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_track_file_levels to album_haven_migrator;
  end if;
end $$;
