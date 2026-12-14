-- depends on: 0043_create_local_track_waveform_peaks.sql
-- Additive (owner rule, 2026-12-08): raw audio is never streamed, so a file whose header gives no
-- length is decoded once at its first play to count its samples. This row keeps that count for the
-- file's size and modification time; a changed file is measured again. It holds no user choice.
-- Rollback leaves the table unused.
create table if not exists library.local_track_decoded_lengths (
  track_file_id bigint primary key references library.local_track_files(id) on delete cascade,
  file_size_bytes bigint not null,
  modified_at_ns bigint not null,
  sample_rate integer not null,
  frame_count bigint not null,
  measured_at timestamptz not null default now(),
  constraint local_track_decoded_lengths_counts_check check (sample_rate > 0 and frame_count >= 0)
);

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.local_track_decoded_lengths to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_track_decoded_lengths to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_track_decoded_lengths to album_haven_migrator;
  end if;
end $$;
