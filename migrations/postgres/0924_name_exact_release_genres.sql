-- 0924_name_exact_release_genres.sql
-- depends on: 0919_remember_met_albums_and_artists.sql
--
-- The exact genres MusicBrainz or Discogs give an album of the release catalogue (owner, 2027-01-01): a card and Album
-- Details name these. Null: never asked; empty: nobody knows. `filter_genres` are the filters of New Releases the album is
-- found under, every one its genres belong to (progressive metal: Prog and Metal); null: only its main `genre`.
-- The albums already looked up are due once more for them; the worker asks a few at a time.
--
-- Rollback: drop both columns.

alter table integration.release_catalog add column if not exists genre_names text[],
  add column if not exists filter_genres text[];

update integration.release_catalog set lookup_due_at = now()
where genre_names is null and lookup_due_at is null and hidden_reason in ('', 'page')
  and (release_mbid is not null or discogs_release_id is not null);
