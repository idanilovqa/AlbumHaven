-- depends on: 0086_create_root_gallery_projection.sql, 0109_add_incremental_gallery_membership.sql
-- 0416_count_gallery_publications.sql
-- FTC-GALLERY-STARTUP-005Q (owner, 2026-12-16, "All recs"): a root artist tree asked for a scope that is not yet
-- published answers pending, and the page used to ask again every second for a minute and then give up. It now
-- waits for the scope to be published, through the status poll it already runs: /status reports this counter,
-- the pending answer carries the value it was read at, and the tree asks once more only when the counter moves.
--
-- library.gallery_projection_state.publication_revision counts the statements that publish membership headers.
-- Publishing a scope inserts its header (patch_gallery_membership's full seed, startup, a scan or a rebuild); a
-- keyed patch, a catch-up or an edit's invalidation only updates headers or the generation, so it never moves the
-- counter, and the generation (artist_tree_revision) keeps its own meaning. The counter only rises: unlike a count
-- of headers, it never returns to a value a waiting tree already saw.
--
-- The trigger runs once per INSERT statement over its transition table, one keyed update per library, whatever the
-- number of headers the statement inserts. patch_gallery_membership is unchanged: its full seed already holds the
-- library's gallery_projection_state row FOR UPDATE when it inserts the header, so the trigger takes no new lock.
-- No rows change but the counter's default. Rollback:
--   drop trigger gallery_membership_headers_publication on library.gallery_membership_headers;
--   drop function library.count_gallery_publications();
--   alter table library.gallery_projection_state drop column publication_revision;
alter table library.gallery_projection_state
  add column if not exists publication_revision bigint not null default 0 check (publication_revision >= 0);

create or replace function library.count_gallery_publications()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  update library.gallery_projection_state state
  set publication_revision = state.publication_revision + 1
  where state.library_id in (select published.library_id from gallery_published_headers published);
  return null;
end $$;
revoke all on function library.count_gallery_publications() from public;

drop trigger if exists gallery_membership_headers_publication on library.gallery_membership_headers;
create trigger gallery_membership_headers_publication after insert on library.gallery_membership_headers
  referencing new table as gallery_published_headers
  for each statement execute function library.count_gallery_publications();
