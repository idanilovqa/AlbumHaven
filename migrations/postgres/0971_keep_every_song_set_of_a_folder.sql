-- depends on: 0449_add_musicbrainz_leftovers_on_discogs_releases.sql
-- MusicBrainz Delivery 2: one folder of an album can hold several sets of songs its release lacks: a joined bonus
-- album's songs on their own edition, another joined album's, and the album's own extras. 0288's key took one set per
-- folder, and an album with two failed its whole matching job. A folder's sets are now numbered from 1.
--
-- Every stored row is its folder's only set and stays as it is, number 1. No album is marked: each reader reads all
-- sets of an album, and what a label reads (folder and outcome, 0463) does not include the number.
--
-- Rollback: delete the rows with a set_number above 1, make (library_id, album_key, folder) the primary key again and
-- drop the column. The deleted sets come back when their albums are matched again.
alter table library.local_album_musicbrainz_leftovers
  add column if not exists set_number smallint not null default 1 check (set_number > 0),
  drop constraint if exists local_album_musicbrainz_leftovers_pkey,
  add constraint local_album_musicbrainz_leftovers_pkey primary key (library_id, album_key, folder, set_number);

comment on column library.local_album_musicbrainz_leftovers.set_number is
  'Which of its folder''s song sets this is, from 1.';
