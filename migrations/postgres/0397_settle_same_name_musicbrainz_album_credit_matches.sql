-- depends on: 0396_create_musicbrainz_track_order_backfill.sql
-- MusicBrainz Delivery 2 (owner, 2026-12-14): an artist matched from its albums' release credits
-- under its own name (the matcher's name keys, aliases included) is matched without review, its
-- album-credit row recorded as 'auto' (kept, with the match as it was, for Undo history). A match
-- credited under another name stays 'unconfirmed' for review, as before.
alter table library.local_artist_musicbrainz_album_credit_matches
  drop constraint if exists local_artist_musicbrainz_album_credit_matches_status_check;
alter table library.local_artist_musicbrainz_album_credit_matches
  add constraint local_artist_musicbrainz_album_credit_matches_status_check
  check (status in ('unconfirmed', 'kept', 'undone', 'auto'));

-- One-time keyed backfill: each artist whose album-credit match made before this rule is still
-- unconfirmed and still its match gets one album-release job (insert-only, never over an active
-- job). The matcher compares those albums again and, after them, settles the match when its
-- MusicBrainz artist carries the local name; the queue's progress shows it. No status, match or
-- album row changes here, and nothing is inferred as the owner's choice.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select credit.library_id, credit.local_artist_id, 'artist', 'musicbrainz_album_releases',
       'album_credit_same_name', 'queued', now(), now(), now()
from library.local_artist_musicbrainz_album_credit_matches credit
join library.local_artist_musicbrainz_matches matches
  on matches.library_id = credit.library_id and matches.local_artist_id = credit.local_artist_id
where credit.status = 'unconfirmed' and matches.state = 'matched'
  and matches.decision_source = 'automatic' and matches.artist_mbid = credit.artist_mbid
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
