-- What a song's file sounds like (a Chromaprint fingerprint of its first two minutes), so copies of one recording are
-- told from another take of the same title. Only for songs whose title repeats under one artist: the matcher asks for
-- them, a background job makes them. A row belongs to the file as stored with this size and time; another size or time
-- asks for it anew. Additive only. Rollback:
--   drop trigger if exists local_track_files_fingerprint_changed on library.local_track_files;
--   drop function if exists integration.lastfm_note_changed_file();
--   drop table if exists integration.lastfm_track_fingerprints;

-- due_at: when to work it out (null: done). fingerprint: null until then, empty when the file holds too little sound.
create table if not exists integration.lastfm_track_fingerprints (
  track_file_id bigint primary key references library.local_track_files(id) on delete cascade,
  version smallint not null,
  file_size_bytes bigint,
  modified_at timestamptz,
  fingerprint bytea,
  attempts integer not null default 0,
  last_error text,
  due_at timestamptz default now(),
  updated_at timestamptz not null default now()
);

-- The work: the longest waiting first.
create index if not exists lastfm_track_fingerprints_due_idx
  on integration.lastfm_track_fingerprints (due_at, track_file_id)
  where due_at is not null;

-- One row by key, only when a file's size or time really changed, and nothing for a file without a fingerprint row.
create or replace function integration.lastfm_note_changed_file() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  update integration.lastfm_track_fingerprints set due_at = now(), attempts = 0
  where track_file_id = new.id;
  return null;
end
$$;

drop trigger if exists local_track_files_fingerprint_changed on library.local_track_files;
create trigger local_track_files_fingerprint_changed after update on library.local_track_files
  for each row when ((old.file_size_bytes, old.modified_at) is distinct from (new.file_size_bytes, new.modified_at))
  execute function integration.lastfm_note_changed_file();

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_track_fingerprints to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_track_fingerprints to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_track_fingerprints to album_haven_migrator;
  end if;
end
$$;
