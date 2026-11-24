-- depends on: 0198_add_musicbrainz_correction_rows_and_decisions.sql, 0260_bound_musicbrainz_correction_reads.sql
-- MusicBrainz Delivery 2, S4. Additive only.
--
-- 1. Confident corrections apply with no approval: a leading "The" in an artist name, a placeholder
--    filled from a certain match, and the matcher's own kinds (a title from a numbered sequence, a
--    disc of a split release, a bonus disc of the edition). Disc and track numbers become fields.
-- 2. A correction removed from the queue is remembered as its own decision.
-- 3. Every change is now shown at once, a waiting one too. Albums with a change waiting for approval
--    are marked once, so the background refresh compares them under the new rules (version 3) and
--    stores what they show. No other album is marked; a rules version alone compares nothing.

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number'));

alter table library.local_album_musicbrainz_correction_decisions
  drop constraint if exists local_album_musicbrainz_correction_decisions_decision_check,
  add constraint local_album_musicbrainz_correction_decisions_decision_check
    check (decision in ('undone', 'skipped', 'approved', 'removed'));

-- One pass over the stored review rows, not over the library.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct albums.id
from library.local_album_musicbrainz_correction_rows correction
join library.local_albums albums
  on albums.library_id = correction.library_id and albums.album_key = correction.album_key
where correction.mode = 'review';
