-- Additive: opaque names for a library's track files, so playback and pages need no file path.
-- A reference names one track file of one library and never changes while the file keeps its path;
-- a moved or renamed file is a new file with a new reference. Rollback leaves the table unused.
create table if not exists library.track_references (
  reference text primary key
    default rtrim(translate(encode(uuid_send(gen_random_uuid()), 'base64'), '+/', '-_'), '='),
  library_id bigint not null references library.libraries(id) on delete cascade,
  private_path text not null,
  first_seen_at timestamptz not null default now(),
  constraint track_references_reference_check check (reference ~ '^[A-Za-z0-9_-]{22}$'),
  constraint track_references_private_path_check check (btrim(private_path) <> '')
);

create unique index if not exists track_references_library_path_idx
  on library.track_references (library_id, private_path);

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    -- Schema default privileges grant table-wide UPDATE and DELETE; a reference is never rewritten.
    revoke update, delete, truncate on library.track_references from album_haven_app;
    grant select, insert on library.track_references to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.track_references to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.track_references to album_haven_migrator;
  end if;
end $$;
