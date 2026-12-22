-- depends on: 0374_page_gallery_artist_tree.sql
-- 0461_mark_lagging_gallery_headers.sql
-- /status asks whether a published artist tree lags the gallery generation. It used to read every membership
-- header of the library to find one of the current builder behind the generation, and nothing removed the headers
-- of an earlier builder version, so that read grew with each builder bump. The answer now sits on the library's
-- gallery_projection_state row, which /status already reads by key:
--
-- - header_builder_version: the builder version of the last header written.
-- - header_generation: the lowest source_generation among that version's headers; null while it has none.
--
-- A header of the current builder lags exactly when header_builder_version is the running builder and
-- header_generation < generation. The generation still moves on its own (0321); only the headers keep the marker.
--
-- Row triggers on the headers keep it current: an insert or a source_generation or builder_version update takes
-- the written header's version and reads that version's lowest generation through
-- gallery_membership_header_generation_idx, one index row; a delete reads the marker's version again the same way.
-- Every header writer (patch_gallery_membership) already holds the library's state row FOR UPDATE, so writers of
-- one library are serialized and the triggers take no new lock. The triggers lock the row themselves anyway, in a
-- statement before the read, so a writer that did not hold it still reads the headers committed before it.
--
-- Publishing a header of a builder version deletes the library's headers of every other version; their entries,
-- artists and tree blocks go with them (on delete cascade). A builder bump is followed by full seeds, so the
-- first seed under the new version removes the old version's headers, and the headers stay one set per version.
-- This migration removes the headers left by earlier bumps once: a library keeps the version of its most recently
-- published header (the highest source_generation, a later bump seeding at a generation at least as high); a
-- version tied with it stays until the next seed. No other row changes.
-- Rollback:
--   drop trigger gallery_membership_headers_mark_inserted on library.gallery_membership_headers;
--   drop trigger gallery_membership_headers_mark_updated on library.gallery_membership_headers;
--   drop trigger gallery_membership_headers_mark_deleted on library.gallery_membership_headers;
--   drop function library.mark_gallery_header_inserted();
--   drop function library.mark_gallery_header_changed();
--   drop function library.mark_gallery_header_generation(bigint, text);
--   drop index library.gallery_membership_header_generation_idx;
--   alter table library.gallery_projection_state drop column header_builder_version,
--     drop column header_generation;
alter table library.gallery_projection_state
  add column if not exists header_builder_version text,
  add column if not exists header_generation bigint check (header_generation >= 0);

create index if not exists gallery_membership_header_generation_idx on library.gallery_membership_headers
  (library_id, builder_version, source_generation);

create or replace function library.mark_gallery_header_generation(target_library_id bigint, target_version text)
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform 1 from library.gallery_projection_state where library_id = target_library_id for update;
  update library.gallery_projection_state
  set header_builder_version = target_version,
    header_generation = (
      select header.source_generation from library.gallery_membership_headers header
      where header.library_id = target_library_id and header.builder_version = target_version
      order by header.source_generation limit 1)
  where library_id = target_library_id;
end $$;
revoke all on function library.mark_gallery_header_generation(bigint, text) from public;

create or replace function library.mark_gallery_header_inserted()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  delete from library.gallery_membership_headers
  where library_id = new.library_id and builder_version <> new.builder_version;
  perform library.mark_gallery_header_generation(new.library_id, new.builder_version);
  return null;
end $$;
revoke all on function library.mark_gallery_header_inserted() from public;

create or replace function library.mark_gallery_header_changed()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'UPDATE' then
    perform library.mark_gallery_header_generation(new.library_id, new.builder_version);
  else
    perform library.mark_gallery_header_generation(old.library_id, state.header_builder_version)
    from library.gallery_projection_state state
    where state.library_id = old.library_id and state.header_builder_version is not null;
  end if;
  return null;
end $$;
revoke all on function library.mark_gallery_header_changed() from public;

drop trigger if exists gallery_membership_headers_mark_inserted on library.gallery_membership_headers;
create trigger gallery_membership_headers_mark_inserted after insert on library.gallery_membership_headers
  for each row execute function library.mark_gallery_header_inserted();
drop trigger if exists gallery_membership_headers_mark_updated on library.gallery_membership_headers;
create trigger gallery_membership_headers_mark_updated
  after update of source_generation, builder_version on library.gallery_membership_headers
  for each row when (old.source_generation is distinct from new.source_generation
    or old.builder_version is distinct from new.builder_version)
  execute function library.mark_gallery_header_changed();
drop trigger if exists gallery_membership_headers_mark_deleted on library.gallery_membership_headers;
create trigger gallery_membership_headers_mark_deleted after delete on library.gallery_membership_headers
  for each row execute function library.mark_gallery_header_changed();

-- One-time: remove the headers earlier builder bumps left, then mark each library from what remains.
delete from library.gallery_membership_headers stale
using (
  select library_id, max(source_generation) as latest
  from library.gallery_membership_headers group by library_id
) published
where stale.library_id = published.library_id
  and stale.builder_version not in (
    select header.builder_version from library.gallery_membership_headers header
    where header.library_id = published.library_id and header.source_generation = published.latest);

update library.gallery_projection_state state
set header_builder_version = latest.builder_version,
  header_generation = latest.lowest
from (
  select distinct on (library_id) library_id, builder_version,
    min(source_generation) over (partition by library_id, builder_version) as lowest
  from library.gallery_membership_headers
  order by library_id, source_generation desc, builder_version desc
) latest
where state.library_id = latest.library_id;
