-- depends on: 0413_flag_musicbrainz_credits_repeating_an_artist.sql
-- MusicBrainz Delivery 2, batch 5 (owner, 2026-12-15). No stored row is changed here.
--
-- A suite's parts numbered bare in the tags ("Titania (1)", "Titania (2)": two or more tracks sharing a title,
-- numbered from 1) are proposed as named parts, "Titania: Part 1", kind 'part_number', waiting for approval.
-- Each compared album with such tracks is marked, so the background refresh proposes them.
--
-- A release whose tracklist is malformed is compared from the album's Discogs release instead; MBID Info says
-- so with the decision signal 'musicbrainz_tracklist_malformed'. A change of a decision's signals now marks its
-- album, as 0260's decision trigger does for its compared columns; an unchanged rewrite marks nothing.

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number'));

drop trigger if exists musicbrainz_correction_decision_signals_update on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_decision_signals_update
  after update of signals on library.local_album_musicbrainz_releases
  for each row when (old.signals is distinct from new.signals)
  execute function library.mark_musicbrainz_correction_album();

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where exists (select 1 from library.local_album_musicbrainz_releases decision
              where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                and decision.state = 'release')
  and exists (
    select 1 from library.local_tracks tracks
    where tracks.album_id = albums.id and tracks.title ~ '\S\s*\(\d{1,3}\)\s*$'
    group by tracks.disc_number, lower(regexp_replace(tracks.title, '\s*\(\d{1,3}\)\s*$', ''))
    having count(*) > 1 and bool_or(tracks.title ~ '\(1\)\s*$'));
