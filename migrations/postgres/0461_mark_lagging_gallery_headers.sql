-- depends on: 0374_page_gallery_artist_tree.sql
-- 0461_mark_lagging_gallery_headers.sql
-- /status asks whether a published artist tree lags the gallery generation: whether a membership header of the
-- running builder has a source_generation below the library's generation. It used to read every header of the
-- library to find out, and nothing removed the headers of an earlier builder version, so that read grew with each
-- builder bump. The answer is now one row read by key:
--
-- library.gallery_header_generations holds, per library and builder version, the lowest source_generation among
-- that version's headers. /status reads the running builder's row (library_id, builder_version) and compares it
-- with the generation on the state row it already reads; a version with no header has no row.
--
-- Row triggers on the headers keep it current. Every insert, delete, or source_generation or builder_version
-- update re-reads the lowest generation of the written header's version through
-- gallery_membership_header_generation_idx (library_id, builder_version): the version's headers, at most one per
-- gallery scope, never per album or artist. The index leaves source_generation out, so a publication that moves a
-- header's generation stays a HOT update and the key checks of the rows it writes find one header version. It then
-- writes or removes that version's row. A header of
-- another version never touches the running builder's row. Every header writer (patch_gallery_membership)
-- already holds the library's gallery_projection_state row FOR UPDATE, so writers of one library are serialized
-- and the triggers take no new lock; they lock the row themselves anyway, in a statement before the read, so a
-- writer that did not hold it still reads the headers committed before it.
--
-- The headers of builder versions other than the running one are removed by the running builder: its full seed of
-- a scope calls library.retire_other_gallery_builders, which deletes the library's headers of every other version,
-- with their entries, artists and tree blocks (on delete cascade). This migration removes the headers earlier bumps left once: a
-- library keeps the version of its most recently published header (the highest source_generation, a later bump
-- seeding at a generation at least as high); a version tied with it stays until the next seed. It then writes
-- every remaining version's row. No other row changes.
-- Rollback:
--   drop trigger gallery_membership_headers_mark_written on library.gallery_membership_headers;
--   drop trigger gallery_membership_headers_mark_updated on library.gallery_membership_headers;
--   drop trigger gallery_membership_headers_mark_deleted on library.gallery_membership_headers;
--   drop function library.mark_gallery_header_written();
--   drop function library.retire_other_gallery_builders(bigint, text);
--   drop function library.mark_gallery_header_generation(bigint, text);
--   drop table library.gallery_header_generations;
--   drop index library.gallery_membership_header_generation_idx;
create table if not exists library.gallery_header_generations (
  library_id bigint not null references library.gallery_projection_state(library_id) on delete cascade,
  builder_version text not null,
  lowest_generation bigint not null check (lowest_generation >= 0),
  primary key (library_id, builder_version)
);
-- The running builder's full seed of a scope retires the library's headers of every other version (their rows
-- cascade). The app writes headers only through security definer functions, so this is one too.
create or replace function library.retire_other_gallery_builders(target_library_id bigint, running_version text)
returns bigint language plpgsql security definer set search_path = pg_catalog as $$
declare
  retired bigint;
begin
  perform 1 from library.gallery_projection_state where library_id = target_library_id for update;
  delete from library.gallery_membership_headers
  where library_id = target_library_id and builder_version <> running_version;
  get diagnostics retired = row_count;
  return retired;
end $$;
revoke all on function library.retire_other_gallery_builders(bigint, text) from public;

do $grant$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    revoke all on library.gallery_header_generations from album_haven_app;
    grant select on library.gallery_header_generations to album_haven_app;
    grant execute on function library.retire_other_gallery_builders(bigint, text) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    revoke all on library.gallery_header_generations from album_haven_readonly;
    grant select on library.gallery_header_generations to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on library.gallery_header_generations to album_haven_migrator;
    grant execute on function library.retire_other_gallery_builders(bigint, text) to album_haven_migrator;
  end if;
end $grant$;

create index if not exists gallery_membership_header_generation_idx on library.gallery_membership_headers
  (library_id, builder_version);

create or replace function library.mark_gallery_header_generation(target_library_id bigint, target_version text)
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  lowest bigint;
begin
  perform 1 from library.gallery_projection_state where library_id = target_library_id for update;
  if not found then return; end if;
  select min(header.source_generation) into lowest from library.gallery_membership_headers header
  where header.library_id = target_library_id and header.builder_version = target_version;
  if lowest is null then
    delete from library.gallery_header_generations
    where library_id = target_library_id and builder_version = target_version;
  else
    insert into library.gallery_header_generations (library_id, builder_version, lowest_generation)
    values (target_library_id, target_version, lowest)
    on conflict (library_id, builder_version) do update set lowest_generation = excluded.lowest_generation
    where library.gallery_header_generations.lowest_generation is distinct from excluded.lowest_generation;
  end if;
end $$;
revoke all on function library.mark_gallery_header_generation(bigint, text) from public;

create or replace function library.mark_gallery_header_written()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  -- Other columns change on every publication; only a header's generation, version or library moves a row.
  if tg_op = 'UPDATE' and new.source_generation is not distinct from old.source_generation
     and new.builder_version is not distinct from old.builder_version
     and new.library_id is not distinct from old.library_id then
    return null;
  end if;
  if tg_op in ('UPDATE', 'DELETE') then
    perform library.mark_gallery_header_generation(old.library_id, old.builder_version);
  end if;
  if tg_op in ('INSERT', 'UPDATE')
     and (tg_op = 'INSERT' or new.builder_version is distinct from old.builder_version
          or new.library_id is distinct from old.library_id) then
    perform library.mark_gallery_header_generation(new.library_id, new.builder_version);
  end if;
  return null;
end $$;
revoke all on function library.mark_gallery_header_written() from public;

drop trigger if exists gallery_membership_headers_mark_written on library.gallery_membership_headers;
create trigger gallery_membership_headers_mark_written after insert on library.gallery_membership_headers
  for each row execute function library.mark_gallery_header_written();
drop trigger if exists gallery_membership_headers_mark_updated on library.gallery_membership_headers;
-- No column list and no WHEN clause: a trigger that names a column pins its type (the isolated test baseline
-- resets planner statistics by altering each column to its own type).
create trigger gallery_membership_headers_mark_updated after update on library.gallery_membership_headers
  for each row execute function library.mark_gallery_header_written();
drop trigger if exists gallery_membership_headers_mark_deleted on library.gallery_membership_headers;
create trigger gallery_membership_headers_mark_deleted after delete on library.gallery_membership_headers
  for each row execute function library.mark_gallery_header_written();

-- One-time: remove the headers earlier bumps left, then write each remaining version's row.
delete from library.gallery_membership_headers stale
using (
  select library_id, max(source_generation) as latest
  from library.gallery_membership_headers group by library_id
) published
where stale.library_id = published.library_id
  and stale.builder_version not in (
    select header.builder_version from library.gallery_membership_headers header
    where header.library_id = published.library_id and header.source_generation = published.latest);

insert into library.gallery_header_generations (library_id, builder_version, lowest_generation)
select header.library_id, header.builder_version, min(header.source_generation)
from library.gallery_membership_headers header
join library.gallery_projection_state state on state.library_id = header.library_id
group by header.library_id, header.builder_version
on conflict (library_id, builder_version) do update set lowest_generation = excluded.lowest_generation;
