-- depends on: 0394_mark_musicbrainz_corrected_values_without_rows.sql
-- MusicBrainz Delivery 2, S4. Constraints only: no row changes.
--
-- The edition's track order (owner T2, Q2): the matcher proposes, per album, the edition's track and disc
-- numbers for each local track that moves, as kind 'track_order' (0281's proposals), and the Edits Queue stores
-- them as correction rows of that kind, which always wait for approval and are decided per album.

alter table library.local_album_musicbrainz_proposals
  drop constraint if exists local_album_musicbrainz_proposals_kind_check,
  add constraint local_album_musicbrainz_proposals_kind_check check (kind is null or kind in (
    'sequence_title', 'disc_split', 'bonus_disc', 'original_year', 'track_order'));

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order'));
