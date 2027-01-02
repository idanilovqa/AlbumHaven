-- depends on: 0538_wait_for_one_copy_of_an_album.sql
-- MusicBrainz Delivery 4: a file the album's Discogs edition lacks that another edition of the album holds is a bonus
-- track from that edition, and the album is still its own edition. Additive; a stored answer says nothing of it until
-- it is made again.
alter table library.local_album_discogs_editions
  -- jsonb-bound: per album, the other editions holding its own leftover files (at most its track count), each with
  -- those files: [{"id", "title", "year", "tracks": [{"id": local track id, "title"}]}]. Null: none.
  add column if not exists bonus jsonb check (bonus is null or jsonb_typeof(bonus) = 'array');
