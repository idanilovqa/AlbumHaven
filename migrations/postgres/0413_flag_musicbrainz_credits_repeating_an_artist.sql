-- depends on: 0399_store_musicbrainz_collaborations.sql
-- MusicBrainz Delivery 2 (owner, 2026-12-15). A release credit that names one artist twice ("A > A",
-- the same artist on both parts) is malformed source data: every credit reader takes it collapsed, and the
-- corrections refresh flags its album "MBID: Remote info update needed" with its own reason. The same check also
-- allows a suite's parts numbered bare ("(1)", "(2)"). 0410, 0413 and 0415 may apply in any order, so each sets
-- the same ten reasons (owner, 2026-12-15: every reason keeps its own row). Besides the
-- reason, insert-only refresh marks: each album whose decided release has such a credit, on the release or
-- on a track, is compared again (0407 marks only albums that already have an artist row). No flag or
-- stored row is written here.

alter table library.musicbrainz_contribution_flags
  drop constraint if exists musicbrainz_contribution_flags_reason_check;
alter table library.musicbrainz_contribution_flags
  add constraint musicbrainz_contribution_flags_reason_check
  check (reason in ('missing_from_musicbrainz', 'owner_marked', 'musicbrainz_credit_differs',
                    'musicbrainz_tracklist_malformed', 'musicbrainz_track_length_missing',
                    'musicbrainz_lengths_differ', 'musicbrainz_incomplete', 'musicbrainz_no_matching_edition',
                    'credit_repeats_artist', 'part_number_style'));

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
join library.local_album_musicbrainz_releases decision
  on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
where exists (
    select 1 from jsonb_array_elements(releases.artist_credit) part
    where part ->> 'artist_mbid' is not null
    group by lower(part ->> 'artist_mbid') having count(*) > 1)
  or exists (
    select 1
    from jsonb_array_elements(releases.media) with ordinality medium(value, position),
         jsonb_array_elements(coalesce(medium.value -> 'tracks', '[]'::jsonb)) with ordinality track(value, position),
         jsonb_array_elements(coalesce(track.value -> 'artist_credit', '[]'::jsonb)) part
    where part ->> 'artist_mbid' is not null
    group by medium.position, track.position, lower(part ->> 'artist_mbid') having count(*) > 1);

-- A named part ("Part 2") is never turned into MusicBrainz's bare "(2)" (owner, 2026-12-15): the albums with
-- such a stored title row are compared again, and the refresh withdraws it.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where exists (
  select 1 from library.local_album_musicbrainz_correction_rows correction
  where correction.library_id = albums.library_id and correction.album_key = albums.album_key
    and correction.field = 'title' and correction.proposed_value ~ '\(\d{1,3}\)\s*$'
    and correction.current_value ~* '\m(part|pt)\M');

-- And each album whose decided release numbers a suite's parts bare: two or more tracks of a medium sharing a
-- title before "(1)", "(2)"…, numbered from 1. The refresh flags it.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
join library.local_album_musicbrainz_releases decision
  on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
where exists (
  select 1
  from jsonb_array_elements(releases.media) with ordinality medium(value, position),
       jsonb_array_elements(coalesce(medium.value -> 'tracks', '[]'::jsonb)) track
  where track ->> 'title' ~ '\S\s*\(\d{1,3}\)\s*$'
  group by medium.position, lower(regexp_replace(track ->> 'title', '\s*\(\d{1,3}\)\s*$', ''))
  having count(*) > 1 and bool_or(track ->> 'title' ~ '\(1\)\s*$'));
