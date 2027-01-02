-- depends on: 0498_count_only_an_artists_own_lookup_as_pending.sql
-- The refresh of one artist's attention row (0369, 0498) locks and updates that row by its primary key
-- (library_id, local_artist_id). Its statements are planned once per session; planned while the table is small
-- they read it whole, and that plan stays when the table has grown: one moved album part then read every artist's
-- row (1,602 rows for one album). Scans stay available where no index applies: this only makes the planner prefer
-- the keyed paths inside this function, as it does on a large table (as 0323 does for the gallery patch).
--
-- No backfill: the migration changes no rows. Rollback:
--   alter function library.refresh_musicbrainz_artist_attention(bigint, bigint) reset enable_seqscan;
-- A later create or replace of this function must keep this setting in its own definition.

alter function library.refresh_musicbrainz_artist_attention(bigint, bigint)
  set enable_seqscan = off;
