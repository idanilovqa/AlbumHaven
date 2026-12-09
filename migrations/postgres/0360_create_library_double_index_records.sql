-- 0360_create_library_double_index_records.sql
-- depends on: 0358_add_local_track_file_identity.sql
--
-- Stored file identity, step 4 (owner-approved design 2026-12-08, section 6): the library prevents indexing one
-- file twice, and records what it prevented, so Library Settings and Problematic Files can say why something is
-- absent. Nothing here deletes, moves or re-roots an existing row: rows indexed twice before this change stay as
-- they are and are reported (rows sharing an identity, read through local_track_files_identity_idx).
--
-- * library_root_overlaps: a configured root that is another root's folder, or nests in it, under another path
--   (a mapped drive and its UNC share, a link). Found by statting the configured root folders after an update and
--   after each settings save. The later root is neither scanned nor watched until the roots are fixed.
-- * prevented_file_aliases: a new or changed file whose identity already belongs to a row under another path; the
--   scan kept the existing row and created no second one.
--
-- Each table is keyed by what it describes, written one row per change, and cleared per root or path when the
-- condition is gone. Rollback: drop the two triggers, their functions and the two tables.

create table if not exists library.library_root_overlaps (
  library_id bigint not null references library.libraries(id) on delete cascade,
  root_id text not null,
  root_path text not null,
  overlaps_root_id text not null,
  overlaps_root_path text not null,
  detected_at timestamptz not null default now(),
  primary key (library_id, root_id)
);

create table if not exists library.prevented_file_aliases (
  library_id bigint not null references library.libraries(id) on delete cascade,
  alias_path text not null,
  track_file_id bigint not null references library.local_track_files(id) on delete cascade,
  file_volume_id bigint not null,
  file_object_id numeric(39, 0) not null,
  detected_at timestamptz not null default now(),
  primary key (library_id, alias_path)
);

create index if not exists prevented_file_aliases_track_file_idx
  on library.prevented_file_aliases (track_file_id);

revoke all on library.library_root_overlaps, library.prevented_file_aliases
  from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete
      on library.library_root_overlaps, library.prevented_file_aliases
      to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select
      on library.library_root_overlaps, library.prevented_file_aliases
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges
      on library.library_root_overlaps, library.prevented_file_aliases
      to album_haven_migrator;
  end if;
end $$;

-- Problematic Files lists "Same file found under another path" (BUILDER_VERSION 6). Its journal marks are the
-- index's input: an identity change on a file that shares, or shared, an identity with another row marks both
-- albums, and so does a withheld alias recorded or cleared. Identity-only updates fire no older file trigger
-- (0321 compares the indexed columns), so this one owns them. Keyed probes of local_track_files_identity_idx.
create or replace function library.mark_file_identity_alias_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_problematic_album_dirty(tracks.library_id, tracks.album_id)
  from (
    with changed as (
      select n.id, n.track_id, o.file_volume_id as old_volume, o.file_object_id as old_object,
             n.file_volume_id as new_volume, n.file_object_id as new_object
      from new_files n join old_files o on o.id = n.id
      where (n.file_volume_id, n.file_object_id) is distinct from (o.file_volume_id, o.file_object_id)
    ),
    shared as (
      select changed.id as changed_id, changed.track_id as changed_track_id, others.track_id
      from changed
      join library.local_track_files others
        on others.file_volume_id = changed.new_volume and others.file_object_id = changed.new_object
      where others.id <> changed.id
      union all
      select changed.id, changed.track_id, others.track_id
      from changed
      join library.local_track_files others
        on others.file_volume_id = changed.old_volume and others.file_object_id = changed.old_object
      where others.id <> changed.id
    )
    select track_id from shared
    union
    select changed_track_id from shared
  ) marked
  join library.local_tracks tracks on tracks.id = marked.track_id;
  return null;
end $$;

drop trigger if exists local_track_files_identity_alias_dirty on library.local_track_files;
create trigger local_track_files_identity_alias_dirty after update on library.local_track_files
  referencing old table as old_files new table as new_files
  for each statement execute function library.mark_file_identity_alias_albums();

create or replace function library.mark_prevented_alias_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_problematic_album_dirty(tracks.library_id, tracks.album_id)
  from library.local_track_files files
  join library.local_tracks tracks on tracks.id = files.track_id
  where files.id in (
    case when tg_op <> 'DELETE' then new.track_file_id end,
    case when tg_op <> 'INSERT' then old.track_file_id end
  );
  return null;
end $$;

drop trigger if exists prevented_file_aliases_dirty on library.prevented_file_aliases;
create trigger prevented_file_aliases_dirty after insert or update or delete on library.prevented_file_aliases
  for each row execute function library.mark_prevented_alias_album();

revoke all on function library.mark_file_identity_alias_albums(), library.mark_prevented_alias_album() from public;
