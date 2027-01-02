-- depends on: 0271_create_musicbrainz_tag_exceptions.sql
-- An unlink (0271) means that no match is picked for the album by itself. When the songs of an unlinked album go to
-- several albums, each of them keeps the no, but only to that one release: any other release is matched as usual.
-- Additive only, no backfill: every stored unlink keeps its meaning.
-- Rollback: delete the rows with only_this_release, then drop the column.
alter table library.local_album_release_unlinks
  add column if not exists only_this_release boolean not null default false;

comment on column library.local_album_release_unlinks.only_this_release is
  'True: only the unlinked release is never picked for the album. False: no release is, until the user picks one.';
