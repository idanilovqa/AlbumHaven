-- depends on: 0280_add_album_original_years.sql
-- MusicBrainz Delivery 2: a named edition ("deluxe edition", "50th anniversary") is a specific
-- edition, shown with its own year second, like a remaster or remix. Widens the kind check only;
-- rows take the kind as albums are next matched or year-repaired.
alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_edition_kind_check;
alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_edition_kind_check
  check (edition_kind is null or edition_kind in ('remaster', 'remix', 'edition'));
