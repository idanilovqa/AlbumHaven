-- depends on: 0413_flag_musicbrainz_credits_repeating_an_artist.sql
-- MusicBrainz Delivery 2, batch 5 (owner, 2026-12-15). No stored row is changed here.
--
-- A suite's parts numbered bare in the tags ("Titania (1)", "Titania (2)": two or more tracks sharing a title,
-- numbered from 1) are proposed as named parts, "Titania: Part 1", kind 'part_number', waiting for approval.
-- Each compared album with such tracks is marked, so the background refresh proposes them.
--
-- Each track takes the number and name (disc subtitle) of the release disc it pairs with; an album holding a
-- multi-disc release's tracks on one level is renumbered per disc, kind 'disc_track_number', applied
-- automatically (owner, 2026-12-15). Every album decided to a multi-disc release, or to one disc, is marked.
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
    'original_year', 'track_order', 'part_number', 'disc_track_number')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'disc_subtitle'));

-- A track-order move of one of the album's own tracks the edition lacks (owner, 2026-12-16): its order keeps it
-- after the whole edition, and the Edits Queue shows it as an extra. Stored per row, so a deliberate gap in a
-- partial album never reads as one. The matcher's proposal carries it to the compared row.
alter table library.local_album_musicbrainz_proposals add column if not exists extra boolean not null default false;
alter table library.local_album_musicbrainz_correction_rows add column if not exists extra boolean not null default false;

-- A track's disc name is compared: a change to it marks its album (it lives in the track's metadata).
drop trigger if exists musicbrainz_correction_track_disc_name_update on library.local_tracks;
create trigger musicbrainz_correction_track_disc_name_update
  after update of metadata on library.local_tracks
  for each row when (old.metadata ->> 'disc_subtitle' is distinct from new.metadata ->> 'disc_subtitle')
  execute function library.mark_musicbrainz_correction_album();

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

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
join library.local_album_musicbrainz_releases decision
  on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
where decision.disc_position is not null or jsonb_array_length(releases.media) > 1;

-- Credit links (owner, 2026-12-15): a card credited to several artists links each one to its gallery,
-- found by its matched MusicBrainz artist, one keyed read per page of cards.
create index if not exists local_artist_musicbrainz_matches_artist_idx
  on library.local_artist_musicbrainz_matches (library_id, artist_mbid)
  where state = 'matched';
