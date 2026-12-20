-- depends on: 0410_decide_no_release_for_copy_albums.sql
-- An artist MusicBrainz did not find but the Discogs artist fallback identified has each album the
-- fallback kept no release for asked of Discogs ('discogs_artist_only', owner-approved 2026-12-16). The
-- check keeps 0401's and 0410's reasons and adds this one; it must apply after 0410, as its number does.
alter table library.local_album_discogs_lookups
  drop constraint if exists local_album_discogs_lookups_reason_check;
alter table library.local_album_discogs_lookups
  add constraint local_album_discogs_lookups_reason_check
  check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure', 'musicbrainz_unresolved',
                    'musicbrainz_tracklist_malformed', 'order_differs', 'discogs_artist_only'));

-- Once, for the artists the fallback already identified: one queued lookup job per such artist with an
-- album that has files and no release the fallback kept, unless the owner chose that album's release.
-- Insert-only and idempotent: an artist with an active lookup job keeps it. From now on the fallback's
-- own answer queues the artist. The job reads each album's reason when it runs; nothing is inferred here.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct discogs.library_id, discogs.local_artist_id, 'artist', 'album_discogs_lookup',
       'discogs_artist_only_backfill', 'queued', now(), now(), now()
from library.local_artist_discogs_identities discogs
join library.local_artist_musicbrainz_matches matches
  on matches.library_id = discogs.library_id and matches.local_artist_id = discogs.local_artist_id
 and matches.state = 'not_found'
join library.local_albums albums
  on albums.library_id = discogs.library_id and albums.artist_id = discogs.local_artist_id
where discogs.state = 'found'
  and exists (select 1 from library.local_tracks tracks
              where tracks.library_id = albums.library_id and tracks.album_id = albums.id)
  and not exists (select 1 from library.local_album_discogs_releases kept
                  where kept.library_id = albums.library_id and kept.album_key = albums.album_key)
  and not exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                    and decision.decision_source = 'manual')
on conflict do nothing;
