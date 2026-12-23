-- depends on: 0452_record_editions_musicbrainz_lacks.sql
-- MusicBrainz Delivery 2. Three new columns and one wider check; no stored row is changed and nothing is backfilled:
-- each album's next decision or lookup fills its own.
-- 1. file_runs: which file holds which release tracks, for an album of a few files that each hold several and together
--    are the whole release or disc (signal 'release_in_several_files'), in the release's order:
--    [{"local_track_id", "release_disc", "release_position", "count"}], counted as track_pairing counts them. '[]' for
--    any other album.
-- 2. track_order_cause may say 'songs_exchanged': two files of the album hold each other's song.
-- Rollback leaves the columns unused; clear 'songs_exchanged' before restoring the earlier check.
-- jsonb-bound: per album
alter table library.local_album_musicbrainz_releases
  add column if not exists file_runs jsonb not null default '[]'::jsonb
    constraint local_album_musicbrainz_releases_file_runs_check
    check (jsonb_typeof(file_runs) = 'array' and jsonb_array_length(file_runs) <= 500),
  drop constraint if exists local_album_musicbrainz_releases_track_order_cause_check,
  add constraint local_album_musicbrainz_releases_track_order_cause_check check (
    track_order_cause is null or track_order_cause in ('alphabetical_order', 'titles_on_wrong_files', 'songs_exchanged'));

-- jsonb-bound: per album
alter table library.local_album_discogs_releases
  add column if not exists file_runs jsonb not null default '[]'::jsonb
    constraint local_album_discogs_releases_file_runs_check
    check (jsonb_typeof(file_runs) = 'array' and jsonb_array_length(file_runs) <= 500);

-- jsonb-bound: per album
alter table library.local_album_discogs_lookups
  add column if not exists file_runs jsonb not null default '[]'::jsonb
    constraint local_album_discogs_lookups_file_runs_check
    check (jsonb_typeof(file_runs) = 'array' and jsonb_array_length(file_runs) <= 500);
