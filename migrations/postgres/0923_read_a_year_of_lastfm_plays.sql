-- 0923_read_a_year_of_lastfm_plays.sql
-- depends on: 0914_add_recent_lastfm_plays.sql
--
-- Home's Recent offers the last six months and year, but only the last 30 days were read from Last.fm (owner,
-- 2027-01-01). read_from: how far back an account's plays are kept; null while its older plays were never asked for.
-- The worker reads them once, newest first, and goes on from here after a stop.
--
-- Rollback: drop the column.

alter table integration.recent_lastfm_reads add column if not exists read_from bigint;
