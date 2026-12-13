-- depends on: 0278_add_automatic_musicbrainz_correction_kinds.sql
-- MusicBrainz Delivery 2, S4. Additive only, and no backfill.
--
-- An album's original year: the matcher proposes the release group's first-release year in place
-- of the tag year (or a missing one), as an album-level 'year' row of kind 'original_year', which
-- applies automatically. The album keeps its tag year; the shown corrected year is stored beside
-- it, as corrected_title is, and display reads it per album.

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year'));

-- Null while no year is shown.
alter table library.local_albums
  add column if not exists corrected_release_year integer;

-- The original year depends on the release group alone: an album matched only to its group stores
-- its year row, and its stored summary has no release.
alter table library.local_album_musicbrainz_corrections alter column release_mbid drop not null;
