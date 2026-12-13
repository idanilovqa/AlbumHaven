-- depends on: 0190_create_musicbrainz_release_identity.sql
-- An album of an artist without a MusicBrainz identity is searched by its title, with the
-- artist's name and then without. A release found that way is accepted only when its credit
-- names the local artist ("Various Artists" and "Unknown Artist" name no artist); when only other
-- artists' releases have the title and tracks, the album stays unresolved and says so
-- ('artist_differs'). No rows change at migration time.
alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_diagnostic_check;

alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_diagnostic_check check (
    diagnostic is null
    or diagnostic in ('no_title_match', 'tracks_differ', 'title_only', 'budget_exhausted', 'artist_differs')
  );
