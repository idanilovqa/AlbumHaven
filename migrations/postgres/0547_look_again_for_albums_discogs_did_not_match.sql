-- depends on: 0544_compare_albums_again_by_discogs_scorer_4.sql
-- MusicBrainz Delivery 4, once, for scorer version 6 (karaoke copies of an album's own songs are not counted; an album
-- Discogs has under another title is found by its songs and lengths): every album an older check did not match is
-- looked for again. Its artist, or the album itself without one, gets one queued edition check; an active job is kept.
-- Its answer and label stand until the new check replaces them. Insert only, and nothing is inferred here. Only rows
-- of the edition answers are read, each joined to its album by key.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end, 'discogs_album_editions',
       'discogs_scorer_6', 'queued', now(), now(), now()
from library.local_album_discogs_editions stored
join library.local_albums albums
  on albums.library_id = stored.library_id and albums.album_key = stored.album_key
where stored.scorer_version < 6 and stored.state <> 'matched'
on conflict do nothing;
