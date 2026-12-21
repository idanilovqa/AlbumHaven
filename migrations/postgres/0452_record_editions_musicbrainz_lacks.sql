-- depends on: 0438_version_discogs_lookup_searches.sql
-- MusicBrainz Delivery 2 (G8), the per-album Discogs lookup:
-- 1. A release decision missing some of the files' tracks, or listing tracks the files lack, is asked of
--    Discogs too ('musicbrainz_tracks_missing'), and so is each album of an artist neither MusicBrainz nor the
--    Discogs artist fallback found ('no_artist_found'). The check keeps 0419's reasons and adds these two.
-- 2. Each answer records what MusicBrainz lacks (``mb_needs_update``): an edition Discogs lists whole that
--    MusicBrainz has no release for, or one only missing some tracks ('discogs_edition'); or, with no Discogs
--    release, the edition only the files hold of an album MusicBrainz knows ('files_edition'). It is written by
--    each lookup as it answers; existing answers keep none until asked again.
alter table library.local_album_discogs_lookups
  drop constraint if exists local_album_discogs_lookups_reason_check;
alter table library.local_album_discogs_lookups
  add constraint local_album_discogs_lookups_reason_check
  check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure', 'musicbrainz_unresolved',
                    'musicbrainz_tracklist_malformed', 'order_differs', 'discogs_artist_only',
                    'musicbrainz_tracks_missing', 'no_artist_found'));

alter table library.local_album_discogs_lookups
  add column if not exists mb_needs_update text
    check (mb_needs_update is null or mb_needs_update in ('discogs_edition', 'files_edition'));

-- Once, for the artists neither MusicBrainz nor the Discogs fallback found: one queued lookup job per such artist
-- with an album that has files and no release the fallback kept, unless the owner chose that album's release.
-- Insert-only and idempotent: an artist with an active lookup job keeps it. From now on the fallback's own
-- answer queues the artist. The job reads each album's reason when it runs; nothing is inferred here.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct discogs.library_id, discogs.local_artist_id, 'artist', 'album_discogs_lookup',
       'no_artist_found_backfill', 'queued', now(), now(), now()
from library.local_artist_discogs_identities discogs
join library.local_artist_musicbrainz_matches matches
  on matches.library_id = discogs.library_id and matches.local_artist_id = discogs.local_artist_id
 and matches.state = 'not_found'
join library.local_albums albums
  on albums.library_id = discogs.library_id and albums.artist_id = discogs.local_artist_id
where discogs.state = 'not_found'
  and exists (select 1 from library.local_tracks tracks
              where tracks.library_id = albums.library_id and tracks.album_id = albums.id)
  and not exists (select 1 from library.local_album_discogs_releases kept
                  where kept.library_id = albums.library_id and kept.album_key = albums.album_key)
  and not exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                    and decision.decision_source = 'manual')
on conflict do nothing;
