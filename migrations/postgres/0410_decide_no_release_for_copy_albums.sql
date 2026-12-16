-- depends on: 0403_queue_albums_without_an_artist.sql
-- MusicBrainz Delivery 2: an album whose files are all copies of another local album's tracks
-- (library.local_albums.metadata -> 'stray_duplicate_of') decides no release of its own and says
-- so ('duplicate'). Its artist's album-release job (an album job when it has no artist) runs again
-- when the copy mark appears or goes away. Only automatic decisions are requeued, insert-only and
-- never over an active job; no decision, match or album row changes here. Albums with stored
-- sub-sections are requeued once too ('track_sections'). A tracklist MusicBrainz lists a heading in
-- is its own diagnostic, Discogs reason and contribution-flag reason. An edition of the release
-- group's original year now comes first among equally fitting ones: a release decided in another
-- year than its group's first release is requeued once ('original_year_edition'), and so is one
-- decided on a pseudo-release, which now gives way to the release it translates ('pseudo_release').
alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_diagnostic_check;

alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_diagnostic_check check (
    diagnostic is null
    or diagnostic in ('no_title_match', 'tracks_differ', 'title_only', 'budget_exhausted', 'artist_differs',
                      'duplicate', 'musicbrainz_tracklist_malformed')
  );

-- A release whose MusicBrainz tracklist lists a heading as a track ('musicbrainz_tracklist_malformed'):
-- Discogs is asked for the album, and MusicBrainz is flagged "Remote info update needed" for it.
-- A MusicBrainz medium title is that CD's name, never a sub-section (owner): each titled medium of
-- a release on several media, by position, the first included. Albums whose stored sections came
-- from medium titles are requeued by the 'track_sections' insert below; every other automatic
-- decision on a release with a named medium once more ('disc_names'), and stores them here. A
-- flat folder (one disc or none) decided to a whole release on several discs now stores each
-- track's release disc for Edits Queue: requeued once ('flat_multi_disc'). The edition choice
-- compares every edition of the group, so each automatic group-only decision is requeued once
-- ('release_group_editions'). LOCAL EXTRAS now count each song once and pair titles in more forms,
-- and an unclear pairing keeps its certain pairs: each automatic decision holding a set of songs
-- found nowhere or left waiting is requeued once ('leftovers'). File names are read per file now:
-- each album with file-name evidence whose decision is not manual is requeued once
-- ('filename_evidence'). Every release decision stores each pair (track_pairing, with its length
-- difference and whether a joined track is merged or split) and the release tracks no file holds
-- (unpaired_release_positions), not only a reordered album's: each automatic release decision is
-- requeued once ('track_pairing').
-- jsonb-bound: per album decision, one entry per medium of its release: [{"position", "name"}].
alter table library.local_album_musicbrainz_releases
  add column if not exists disc_names jsonb not null default '[]'::jsonb
    check (jsonb_typeof(disc_names) = 'array');

-- jsonb-bound: per album decision, one entry per release track with no local file:
-- [{"release_disc", "release_position"}]. track_pairing holds every pair of any release decision:
-- [{"disc_number", "track_number", "release_disc", "release_position", "length_delta_s", "joined"}].
-- An entry of unpaired_release_positions that also names "disc_number" and "track_number" is the
-- file left at that release track's slot: the track, unconfirmed (another title or length).
alter table library.local_album_musicbrainz_releases
  add column if not exists unpaired_release_positions jsonb not null default '[]'::jsonb
    check (jsonb_typeof(unpaired_release_positions) = 'array'),
  -- Why a reordered album's files differ, where it is not simply another order: the files are
  -- numbered by title, or their title tags are crossed while the audio is in order.
  add column if not exists track_order_cause text
    check (track_order_cause is null or track_order_cause in ('alphabetical_order', 'titles_on_wrong_files')),
  -- The files lack some of the release's tracks and hold others it lacks, and no edition of the
  -- group fits better: the release is the best fit, kept, and flagged ('musicbrainz_no_matching_edition').
  add column if not exists no_matching_edition boolean not null default false,
  drop constraint if exists local_album_musicbrainz_releases_track_order_check,
  add constraint local_album_musicbrainz_releases_track_order_check check (
    (match_quality is null or state = 'release')
    and track_order_differs = coalesce(match_quality in ('reordered', 'ambiguous'), false)
    and (track_order_cause is null or match_quality = 'reordered')
    and (not no_matching_edition or state = 'release'));

-- One album flag per reason (shared with the copy-folder change): each writer clears only its own.
drop index if exists library.musicbrainz_contribution_flags_album_idx;
create unique index if not exists musicbrainz_contribution_flags_album_reason_idx
  on library.musicbrainz_contribution_flags (library_id, album_key, source, reason) where target_kind = 'album';

alter table library.local_album_discogs_lookups
  drop constraint if exists local_album_discogs_lookups_reason_check;
alter table library.local_album_discogs_lookups
  add constraint local_album_discogs_lookups_reason_check
  check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure', 'musicbrainz_unresolved',
                    'musicbrainz_tracklist_malformed', 'order_differs'));

-- An album whose files follow no MusicBrainz edition's order ('order_differs') is compared with its
-- Discogs master's versions: order_release_id is the Discogs release whose order the files follow
-- (the MusicBrainz release stays the album's), order_checked that the comparison was made.
alter table library.local_album_discogs_lookups
  add column if not exists order_release_id bigint,
  add column if not exists order_checked boolean not null default false,
  drop constraint if exists local_album_discogs_lookups_order_check,
  add constraint local_album_discogs_lookups_order_check
    check (order_release_id is null or state = 'found' and order_checked);

alter table library.musicbrainz_contribution_flags
  drop constraint if exists musicbrainz_contribution_flags_reason_check;
alter table library.musicbrainz_contribution_flags
  add constraint musicbrainz_contribution_flags_reason_check
  -- The same list as the other flag writers' migrations (0413, 0415), so whichever applies last keeps all.
  check (reason in ('missing_from_musicbrainz', 'owner_marked', 'musicbrainz_credit_differs',
                    'musicbrainz_tracklist_malformed', 'musicbrainz_track_length_missing',
                    'musicbrainz_lengths_differ', 'musicbrainz_incomplete', 'musicbrainz_no_matching_edition',
                    'credit_repeats_artist', 'part_number_style'));

-- One album's job, when the album has an automatic decision to revisit.
create or replace function library.queue_musicbrainz_copy_album(album library.local_albums)
returns void language sql security definer set search_path = pg_catalog as $$
  insert into ops.metadata_enrichment_jobs (
    library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
    created_at, updated_at)
  select album.library_id, album.artist_id, case when album.artist_id is null then album.id end,
         case when album.artist_id is null then 'album' else 'artist' end,
         'musicbrainz_album_releases', 'copy_album', 'queued', now(), now(), now()
  where exists (select 1 from library.local_album_musicbrainz_releases decision
                where decision.library_id = album.library_id and decision.album_key = album.album_key
                  and decision.decision_source = 'automatic')
  on conflict do nothing;
$$;
revoke all on function library.queue_musicbrainz_copy_album(library.local_albums) from public;

create or replace function library.queue_musicbrainz_copy_album_change()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.queue_musicbrainz_copy_album(new);
  return null;
end;
$$;
revoke all on function library.queue_musicbrainz_copy_album_change() from public;

drop trigger if exists musicbrainz_copy_album_change on library.local_albums;
create trigger musicbrainz_copy_album_change
  after update of metadata on library.local_albums
  for each row when (nullif(old.metadata -> 'stray_duplicate_of', 'null'::jsonb)
                     is distinct from nullif(new.metadata -> 'stray_duplicate_of', 'null'::jsonb))
  execute function library.queue_musicbrainz_copy_album_change();

-- One-time requeue of today's copies whose automatic decision predates the rule.
select library.queue_musicbrainz_copy_album(albums)
from library.local_albums albums
join library.local_album_musicbrainz_releases decision
  on decision.library_id = albums.library_id and decision.album_key = albums.album_key
where nullif(albums.metadata -> 'stray_duplicate_of', 'null'::jsonb) is not null
  and decision.diagnostic is distinct from 'duplicate'
order by albums.library_id, albums.id;

-- One-time requeue of albums with stored sub-sections: the heading a disc opens with was dropped
-- before every heading became a section. Manual choices are left alone.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'track_sections', 'queued', now(), now(), now()
from library.local_albums albums
left join library.local_album_musicbrainz_releases decision
  on decision.library_id = albums.library_id and decision.album_key = albums.album_key
left join library.local_album_discogs_releases discogs
  on discogs.library_id = albums.library_id and discogs.album_key = albums.album_key
where (jsonb_array_length(coalesce(decision.track_sections, '[]')) > 0
       or jsonb_array_length(coalesce(discogs.track_sections, '[]')) > 0)
  and decision.decision_source is distinct from 'manual'
on conflict do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'original_year_edition', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
join integration.musicbrainz_release_groups release_groups on release_groups.mbid = decision.release_group_mbid
where decision.state = 'release' and decision.decision_source = 'automatic'
  and left(releases.release_date, 4) <> left(release_groups.first_release_date, 4)
on conflict do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'pseudo_release', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
where decision.state = 'release' and decision.decision_source = 'automatic'
  and releases.status = 'Pseudo-Release'
on conflict do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'disc_names', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
where decision.state = 'release' and decision.decision_source = 'automatic'
  and jsonb_array_length(releases.media) > 1
  and exists (select 1 from jsonb_array_elements(releases.media) medium
              where coalesce(medium->>'title', '') <> ''
                and medium->>'title' !~* '^\s*(cd|dis[ck])\s*(\d+|[ivx]+)\y')
on conflict do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'flat_multi_disc', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
where decision.state = 'release' and decision.decision_source = 'automatic'
  and decision.disc_position is null and jsonb_array_length(releases.media) > 1
  and (select count(distinct nullif(tracks.disc_number, 0)) from library.local_tracks tracks
       where tracks.library_id = albums.library_id and tracks.album_id = albums.id) <= 1
on conflict do nothing;


insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'release_group_editions', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release_group' and decision.decision_source = 'automatic'
on conflict do nothing;


insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'leftovers', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release' and decision.decision_source = 'automatic'
  and exists (select 1 from library.local_album_musicbrainz_leftovers leftovers
              where leftovers.library_id = decision.library_id and leftovers.album_key = decision.album_key
                and leftovers.outcome in ('none', 'waiting'))
on conflict do nothing;


insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'filename_evidence', 'queued', now(), now(), now()
from library.local_album_filename_evidence evidence
join library.local_albums albums
  on albums.library_id = evidence.library_id and albums.album_key = evidence.album_key
left join library.local_album_musicbrainz_releases decision
  on decision.library_id = albums.library_id and decision.album_key = albums.album_key
where evidence.subject_kind = 'album' and decision.decision_source is distinct from 'manual'
on conflict do nothing;


insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end,
       'musicbrainz_album_releases', 'track_pairing', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release' and decision.decision_source = 'automatic'
on conflict do nothing;
