-- depends on: 0438_version_discogs_lookup_searches.sql
-- MusicBrainz Delivery 2. An index only; no row is changed. The enrichment worker asks again each album Discogs was not
-- found to have by an earlier search (search_version), a few keyed rows at a time, while its queue is empty. Rollback:
-- drop the index; the sweep then reads the table's not-found rows without it.
create index if not exists local_album_discogs_lookups_outdated_idx
  on library.local_album_discogs_lookups (library_id, search_version, album_key)
  where state = 'not_found';
