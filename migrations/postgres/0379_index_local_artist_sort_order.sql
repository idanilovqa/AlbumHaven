-- 0379_index_local_artist_sort_order.sql
-- Additive only. The first start after a deploy serves its first page before the gallery projection is published
-- (FTC-GALLERY-STARTUP-008P): the first artists in sort order and a few of their albums. That read sorted every
-- artist of the library by an unindexed expression to keep six (audit 2026-12-09 H4). This index holds the
-- artists in that order, so the read walks it and stops at the sixth artist with a visible album. Its expressions
-- are the read's ORDER BY verbatim (library_browse_postgres._FIRST_START_ARTIST_ORDER; test_postgres_migrations
-- keeps the two equal).
--
-- Changes no rows. A large database may prebuild the same index name concurrently, in autocommit, before
-- applying this migration. Rollback: drop the index; the first-start preview then sorts every artist again.

create index if not exists local_artists_first_start_order_idx
on library.local_artists (
  library_id,
  regexp_replace(translate(lower(coalesce(nullif(sort_name, ''), name)), U&'\2018\2019', U&'\0027\0027'), '^[[:punct:][:space:]]+', ''),
  coalesce(nullif(sort_name, ''), name),
  regexp_replace(translate(lower(name), U&'\2018\2019', U&'\0027\0027'), '^[[:punct:][:space:]]+', ''),
  name
);
