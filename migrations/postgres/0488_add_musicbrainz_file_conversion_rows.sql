-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 2. No stored row is changed here.
--
-- An album whose songs are files of their own in a rare lossless format (WavPack, Monkey's Audio, TTA, DSD Stream
-- File) gets one Edits Queue row suggesting their conversion to the library's chosen format (kind 'files_convert',
-- field 'convert', waiting for approval). Its row can be removed like any other, so the field joins the tag
-- exceptions too. Each converted file is recorded as a file step of the existing kind 'split' (one file into one new
-- file), so the step kinds stay as they are.
--
-- Safe to run again: each constraint is dropped if it exists and added with the full list.
--
-- Rollback: delete the rows of kind 'files_convert' and the exceptions and decisions of field 'convert', then put
-- back the constraints of 0459.

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file', 'bonus_disc_of_album',
    'suite_part', 'artist_rename', 'release_folder', 'album_folder', 'one_file_cue', 'one_file_split',
    'files_convert')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'disc_subtitle',
    'file', 'bonus_disc', 'folder', 'cue', 'cue_replace', 'split', 'convert'));

alter table library.local_album_tag_exceptions
  drop constraint if exists local_album_tag_exceptions_field_check,
  add constraint local_album_tag_exceptions_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'file',
    'bonus_disc', 'folder', 'cue', 'cue_replace', 'split', 'convert'));
