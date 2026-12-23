-- 0381_index_ordered_cover_sources.sql
--
-- Whole-library reads audit 2026-12-09, owner decision 2026-12-15 (option C). Before a cover replace or delete
-- touches an image, the app checks that no album's saved cover selection uses it, by path or by file identity
-- (a hard link or a symbolic link reaches the same file). That check read every album with a saved selection.
-- This table holds each such album's local sources, so the check reads only the albums whose sources match the
-- files it touches.
--
-- * One row per album and stored source path: every path its saved selection names, and its primary cover_path.
--   A row trigger on library.local_albums keeps the rows in step with each album's selection, album by album.
-- * path_key: library.local_path_key(source_path), how the database compares paths.
-- * file_volume_id / file_object_id: the file's identity (as 0358 stores a track file's), recorded by the app's
--   background pass. Null means the file is missing, its volume keeps no file IDs, or it is not recorded yet.
-- * library.ordered_cover_source_waits: the sources whose identity is not recorded yet, one row each, added with
--   the source and removed by the pass. It is its own small table so the check reads only those rows.
-- * A selection with a local source the app cannot place (not an absolute path, or one with "..") gets a row with
--   an empty source_path; the check always reads those albums and applies its folder rule to them.
--
-- Rows record what each album's saved selection already says; nothing is inferred and no selection is changed.
-- The migration fills the rows of existing selections with no identity; the background pass records their identities
-- with its visible progress, and until it has, the check reads those albums (it never skips one).
--
-- Rollback: drop both triggers, both functions and both tables.

create table if not exists library.ordered_cover_sources (
  album_id bigint not null references library.local_albums(id) on delete cascade,
  source_path text not null,
  path_key text not null,
  file_volume_id bigint,
  file_object_id numeric(39, 0),
  primary key (album_id, source_path),
  constraint ordered_cover_sources_identity_pair
    check ((file_volume_id is null) = (file_object_id is null)
           and (file_object_id is null or file_object_id > 0))
);

create table if not exists library.ordered_cover_source_waits (
  album_id bigint not null,
  source_path text not null,
  primary key (album_id, source_path),
  foreign key (album_id, source_path) references library.ordered_cover_sources (album_id, source_path)
    on delete cascade
);

create index if not exists ordered_cover_sources_path_key_idx
  on library.ordered_cover_sources (path_key);
create index if not exists ordered_cover_sources_identity_idx
  on library.ordered_cover_sources (file_volume_id, file_object_id)
  where file_object_id is not null;

-- The source paths an album's selection names: its local items' paths and its primary cover_path; empty without
-- a saved selection. An item path the app cannot place becomes ''.
create or replace function library.ordered_cover_source_paths(cover_path text, metadata jsonb)
returns text[]
language sql
immutable
parallel safe
set search_path = pg_catalog
as $$
  select coalesce(array_agg(distinct case
           when source ~ '^(/|[A-Za-z]:[\\/]|[\\/][\\/])' and source !~ '(^|[\\/])\.\.([\\/]|$)' then source
           else '' end), '{}'::text[])
  from (
    select item ->> 'path' as source
    from jsonb_array_elements(case when jsonb_typeof(metadata -> 'selected_covers') = 'array'
                                   then metadata -> 'selected_covers' else '[]'::jsonb end) as items(item)
    where jsonb_typeof(item) = 'object' and item ? 'path'
    union all
    select cover_path
  ) as sources
  where jsonb_typeof(metadata) = 'object'
    and jsonb_typeof(metadata -> 'selected_covers') = 'array'
    and nullif(btrim(source), '') is not null;
$$;

create or replace function library.sync_ordered_cover_sources()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
declare
  wanted text[] := library.ordered_cover_source_paths(new.cover_path, new.metadata);
begin
  -- Kept rows keep their recorded identity; a new or renamed path waits for the background pass.
  delete from library.ordered_cover_sources sources
  where sources.album_id = new.id and not (sources.source_path = any(wanted));
  with added as (
    insert into library.ordered_cover_sources (album_id, source_path, path_key)
    select new.id, source, library.local_path_key(source)
    from unnest(wanted) as wanted_sources(source)
    on conflict (album_id, source_path) do nothing
    returning album_id, source_path
  )
  insert into library.ordered_cover_source_waits (album_id, source_path)
  select album_id, source_path from added;
  return null;
end;
$$;

drop trigger if exists local_albums_ordered_cover_sources_insert on library.local_albums;
create trigger local_albums_ordered_cover_sources_insert after insert on library.local_albums
  for each row when (new.metadata ? 'selected_covers')
  execute function library.sync_ordered_cover_sources();

drop trigger if exists local_albums_ordered_cover_sources_update on library.local_albums;
create trigger local_albums_ordered_cover_sources_update after update of cover_path, metadata on library.local_albums
  for each row when (old.cover_path is distinct from new.cover_path
                     or old.metadata -> 'selected_covers' is distinct from new.metadata -> 'selected_covers')
  execute function library.sync_ordered_cover_sources();

-- The rows of the selections saved before this migration, with no identity yet: all wait for the pass.
with added as (
  insert into library.ordered_cover_sources (album_id, source_path, path_key)
  select album.id, source, library.local_path_key(source)
  from library.local_albums album
  cross join lateral unnest(library.ordered_cover_source_paths(album.cover_path, album.metadata)) as sources(source)
  where jsonb_typeof(album.metadata) = 'object' and album.metadata ? 'selected_covers'
  on conflict (album_id, source_path) do nothing
  returning album_id, source_path
)
insert into library.ordered_cover_source_waits (album_id, source_path)
select album_id, source_path from added;

-- Statistics now only for sources the pass added; empty tables are left unanalysed, as fresh ones are.
do $$
begin
  if exists (select 1 from library.ordered_cover_sources) then
    analyze library.ordered_cover_sources;
    analyze library.ordered_cover_source_waits;
  end if;
end
$$;

revoke all on library.ordered_cover_sources from public;
revoke all on library.ordered_cover_source_waits from public;
revoke all on function library.ordered_cover_source_paths(text, jsonb) from public;
revoke all on function library.sync_ordered_cover_sources() from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.ordered_cover_sources to album_haven_app;
    grant select, insert, delete on library.ordered_cover_source_waits to album_haven_app;
    grant execute on function library.ordered_cover_source_paths(text, jsonb) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.ordered_cover_sources to album_haven_readonly;
    grant select on library.ordered_cover_source_waits to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.ordered_cover_sources to album_haven_migrator;
    grant all privileges on library.ordered_cover_source_waits to album_haven_migrator;
  end if;
end $$;
