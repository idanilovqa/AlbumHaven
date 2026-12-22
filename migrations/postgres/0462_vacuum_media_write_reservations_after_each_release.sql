-- 0462_vacuum_media_write_reservations_after_each_release.sql
-- depends on: 0359_create_media_write_reservations.sql
-- A whole-root catch-up reserves one row holding every file's keys (326,000 at 163,000 files). Released, that
-- row is one dead tuple carrying all those GIN entries, and every later reservation's overlap scan rechecks
-- them against the heap. Autovacuum counts dead rows (default 50 + 20% of rows), so a root whose catch-up
-- keeps failing left the table unvacuumed for ~50 retries; measured at 163,000 files, an acquire took
-- 335-760 s instead of 23-32 s.
-- Autovacuum vacuums a table once its dead rows exceed threshold + scale_factor * rows, so with both at 0 one
-- dead row is enough, and autovacuum visits the table at its next naptime (1 minute by default). A failed
-- root is retried every 15 minutes (library_watch_supervisor.CATCH_UP_SECONDS), well above that, so each retry
-- normally finds the previous attempt's entries vacuumed. Normal saves keep the table to a few small rows, so
-- these visits are short; vacuum takes no lock that conflicts with inserts, updates, deletes or reads, so it
-- never holds up an acquire.
--
-- Settings only; no rows change. Dead entries already present are removed by autovacuum's next visit.
-- Rollback:
--   alter table library.media_write_reservations
--     reset (autovacuum_vacuum_threshold, autovacuum_vacuum_scale_factor);

alter table library.media_write_reservations
  set (autovacuum_vacuum_threshold = 0, autovacuum_vacuum_scale_factor = 0);
