-- depends on: 0198_add_musicbrainz_correction_rows_and_decisions.sql
-- MusicBrainz Delivery 2. No stored row is changed and nothing is backfilled; four nullable columns are added.
-- An album in one file is approved alone, from the dialog that shows its plan (musicbrainz_corrections.py,
-- decide_rows). Its approval keeps that plan, so what is written is what the dialog showed:
--   split_format    the format a converted file's parts are made in ('flac' or 'mp3'); null for an MP3 cut as it is
--                   and for a CUE sheet;
--   approved_starts each song's start in CUE frames (1/75 s), from 0, rising; null: worked out from the release's
--                   track lengths when it is written;
--   file_size_bytes, file_mtime_ns  the file the plan was made for. When the file differs at write time nothing is
--                   written and the row waits for approval again.
-- Unapproving deletes the decision, and its plan with it. Rising order is checked by the service, which writes it.
alter table library.local_album_musicbrainz_correction_decisions
  add column if not exists split_format text check (split_format in ('flac', 'mp3')),
  -- array-bound: per album's release tracklist (one release, at most 500 tracks)
  add column if not exists approved_starts integer[] check (
    approved_starts is null or (cardinality(approved_starts) between 1 and 500 and approved_starts[1] = 0)),
  add column if not exists file_size_bytes bigint check (file_size_bytes >= 0),
  add column if not exists file_mtime_ns bigint;

alter table library.local_album_musicbrainz_correction_decisions
  drop constraint if exists local_album_musicbrainz_correction_decisions_plan_file_check,
  add constraint local_album_musicbrainz_correction_decisions_plan_file_check check (
    (file_size_bytes is null) = (file_mtime_ns is null)
    and (approved_starts is null or file_size_bytes is not null));
