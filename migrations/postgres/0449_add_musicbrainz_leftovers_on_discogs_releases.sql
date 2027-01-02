-- depends on: 0437_add_musicbrainz_other_edition_leftovers.sql
-- MusicBrainz Delivery 2 (matcher 12): a set of an album's songs that no MusicBrainz release holds, found on
-- the album's stored Discogs release (an edition MusicBrainz lacks), is a set of its own, "other_release",
-- with that release's id. The matcher reads the stored release from the album's Discogs match (0405); it
-- never searches Discogs for it. Additive: existing rows keep their outcome and a null id.
alter table library.local_album_musicbrainz_leftovers
  add column if not exists discogs_release_id bigint check (discogs_release_id is null or discogs_release_id > 0);

alter table library.local_album_musicbrainz_leftovers
  drop constraint if exists local_album_musicbrainz_leftovers_outcome_check;
alter table library.local_album_musicbrainz_leftovers
  add constraint local_album_musicbrainz_leftovers_outcome_check
    check (outcome in ('edition_disc', 'own_release', 'other_edition', 'other_release', 'none', 'waiting'));
alter table library.local_album_musicbrainz_leftovers
  drop constraint if exists local_album_musicbrainz_leftovers_discogs_release_check;
alter table library.local_album_musicbrainz_leftovers
  add constraint local_album_musicbrainz_leftovers_discogs_release_check
    check ((outcome = 'other_release') = (discogs_release_id is not null));
