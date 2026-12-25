-- depends on: 0431_retire_leftover_library_rows.sql
-- Indexes only. 0431 retires an artist row at commit, and each deleted row makes PostgreSQL look into every
-- table that references it. Where no index is led by the referencing columns, that look reads the whole table,
-- once per deleted row: a save that retired one artist read one attention row per artist of the library.
-- (PostgreSQL 18 can skip-scan the wider primary key; 17 cannot.)
--
-- 1. library.musicbrainz_artist_attention (local_artist_id): cascades from library.local_artists; its primary
--    key starts with library_id.
-- 2. library.metadata_enrichment_problems (library_id, related_job_id): references ops.metadata_enrichment_jobs,
--    whose rows cascade from the artist, so each job deleted with a retired artist is looked for here.
-- 3. library.local_artist_musicbrainz_candidates (artist_mbid) and library.local_artist_musicbrainz_matches
--    (artist_mbid): reference integration.musicbrainz_artists; the column was led by no index. Nothing deletes
--    a MusicBrainz artist row today; the index keeps that delete keyed when something does.
--
-- Each table holds at most a few rows per artist, album or file of the library, so the indexes are built inside the migration
-- transaction. Changes no rows and rewrites no table. Rollback: drop the eighteen indexes.

create index if not exists musicbrainz_artist_attention_local_artist_idx
  on library.musicbrainz_artist_attention (local_artist_id);

create index if not exists metadata_enrichment_problems_related_job_idx
  on library.metadata_enrichment_problems (library_id, related_job_id);

create index if not exists local_artist_musicbrainz_candidates_artist_mbid_idx
  on library.local_artist_musicbrainz_candidates (artist_mbid);

create index if not exists local_artist_musicbrainz_matches_artist_mbid_idx
  on library.local_artist_musicbrainz_matches (artist_mbid);

-- 4. ops.metadata_enrichment_jobs (local_album_id) and (local_track_file_id): an album job goes with its album
--    and a measuring job with its file (0403, 0466), but only the active jobs were indexed by either column, so
--    each deleted album or file read every finished job. Only jobs of that kind hold the column.
create index if not exists metadata_enrichment_jobs_album_idx
  on ops.metadata_enrichment_jobs (local_album_id) where local_album_id is not null;

create index if not exists metadata_enrichment_jobs_track_file_idx
  on ops.metadata_enrichment_jobs (local_track_file_id) where local_track_file_id is not null;

-- 5. The other references of this delivery's tables to an artist, album or track row, to a job that goes with
--    one, or to a MusicBrainz artist row, that no index led. Each is looked up once per deleted row.
create index if not exists local_artist_musicbrainz_renames_local_artist_idx
  on library.local_artist_musicbrainz_renames (local_artist_id);

create index if not exists musicbrainz_contribution_flags_local_artist_idx
  on library.musicbrainz_contribution_flags (library_id, local_artist_id);

create index if not exists musicbrainz_contribution_flags_album_key_idx
  on library.musicbrainz_contribution_flags (library_id, album_key);

create index if not exists musicbrainz_lookup_requests_local_artist_idx
  on ops.musicbrainz_lookup_requests (library_id, local_artist_id);

create index if not exists musicbrainz_lookup_requests_album_key_idx
  on ops.musicbrainz_lookup_requests (library_id, album_key);

create index if not exists musicbrainz_lookup_requests_job_idx
  on ops.musicbrainz_lookup_requests (job_id);

create index if not exists local_album_filename_evidence_album_key_idx
  on library.local_album_filename_evidence (library_id, album_key);

create index if not exists series_tree_albums_album_idx
  on library.series_tree_albums (album_id);

create index if not exists local_album_musicbrainz_correction_rows_local_track_idx
  on library.local_album_musicbrainz_correction_rows (local_track_id);

create index if not exists local_track_file_moves_track_idx
  on library.local_track_file_moves (track_id);

create index if not exists local_album_musicbrainz_releases_artist_mbid_idx
  on library.local_album_musicbrainz_releases (artist_mbid);

create index if not exists local_album_release_suggestions_artist_mbid_idx
  on library.local_album_release_suggestions (artist_mbid);
