-- depends on: 0194_create_musicbrainz_lookup_queue.sql
-- An album keeps its row when its title or artist is edited, and its key changes. Every other table that names an
-- album by its key follows the new key; a MusicBrainz lookup request did not (0194), so an album that was ever
-- looked up, or unlinked (which looks it up again), could not be renamed: the whole save was refused.
-- The request now follows its album. Changes no rows.
--
-- Rollback: the same constraint without "on update cascade".
alter table ops.musicbrainz_lookup_requests
  drop constraint if exists musicbrainz_lookup_requests_library_id_album_key_fkey,
  add constraint musicbrainz_lookup_requests_library_id_album_key_fkey
    foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade;
