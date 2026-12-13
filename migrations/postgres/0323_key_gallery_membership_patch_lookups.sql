-- 0323_key_gallery_membership_patch_lookups.sql
-- depends on: 0186_keep_tag_saves_scoped.sql
-- Engineering change (2026-12-02): a gallery membership patch reads its header and its affected albums' entries by key
-- (library_id, scope_key, album_key), whatever the tables' statistics. A batched journal replay updates every
-- header once per batch, so autovacuum re-analyzes the small header table at moments no caller controls; with
-- fresh statistics the planner chose sequential scans for those keyed lookups (one save read the 8-row header
-- table 150 rows deep instead of 40). Scans stay available where no index applies: this only makes the planner
-- prefer the keyed paths inside this function, as it does on a large table.
--
-- No backfill: the migration changes no rows. Rollback:
--   alter function library.patch_gallery_membership(bigint,text,bigint,bigint,text,text,jsonb,text[],jsonb)
--     reset enable_seqscan;
-- A later create or replace of this function must keep this setting in its own definition.

alter function library.patch_gallery_membership(bigint,text,bigint,bigint,text,text,jsonb,text[],jsonb)
  set enable_seqscan = off;
