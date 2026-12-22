-- Additive: the parts a tag album's folders separate into (MusicBrainz Delivery 2, album separation).
-- One row per folder of an album that separates into two or more parts; an album that stays one album has
-- no rows. part_index numbers the parts from 0 in order of their first folder (path order). Rows are written
-- only by album_separation_postgres.refresh_album_separation_parts, for the albums a scan, watcher, save or
-- the one-time backfill hands it, decided from those albums' tracks alone. No rows are written at migration
-- time and nothing is inferred from existing data. Rollback leaves the table unused.
create table if not exists library.album_separation_parts (
  library_id bigint not null,
  album_key text not null,
  -- The folder as "<library_root_id>/<physical folder key>" (album_local_membership.physical_album_folder_sql).
  folder text not null,
  part_index integer not null,
  part_count integer not null,
  decided_by text not null,
  updated_at timestamptz not null default now(),
  primary key (library_id, album_key, folder),
  constraint album_separation_parts_album_fkey foreign key (library_id, album_key)
    references library.local_albums (library_id, album_key) on update cascade on delete cascade,
  constraint album_separation_parts_index_check check (part_count >= 2 and part_index >= 0 and part_index < part_count),
  constraint album_separation_parts_folder_check check (btrim(folder) <> ''),
  constraint album_separation_parts_decided_by_check check (decided_by in ('folder_rule', 'musicbrainz'))
);

comment on table library.album_separation_parts is
  'The parts a tag album''s folders separate into; decided from tracks, never from stored user choices.';

revoke all on table library.album_separation_parts from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.album_separation_parts to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.album_separation_parts to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.album_separation_parts to album_haven_migrator;
  end if;
end $$;
