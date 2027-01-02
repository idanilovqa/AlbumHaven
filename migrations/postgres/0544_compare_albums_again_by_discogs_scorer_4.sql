-- depends on: 0537_label_albums_discogs_lacks.sql
-- MusicBrainz Delivery 4, once, for scorer version 4 (an edition holds the files in their own order; a CD and the
-- DVD beside it are two discs): every album whose stored Discogs answer is an older scorer's is compared again.
-- Its artist, or the album itself without one, gets one queued edition check; an active job is kept. A "Discogs:
-- Missing ..." label of an older scorer no longer says what Discogs lacks, so it is marked outdated, and 0537's
-- trigger marks the album for the Problematic Files index. Insert and flag only: no answer is removed, and nothing
-- is inferred here. Only rows of the edition answers are read, each joined to its album by key.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
  created_at, updated_at)
select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
       case when albums.artist_id is null then 'album' else 'artist' end, 'discogs_album_editions',
       'discogs_scorer_4', 'queued', now(), now(), now()
from library.local_album_discogs_editions stored
join library.local_albums albums
  on albums.library_id = stored.library_id and albums.album_key = stored.album_key
where stored.scorer_version < 4
on conflict do nothing;

update library.local_album_discogs_editions
set search_outdated = true
where scorer_version < 4 and discogs_lacks is not null and not search_outdated;
