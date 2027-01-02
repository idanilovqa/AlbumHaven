-- depends on: 0939_correct_loose_track_tags.sql
-- MusicBrainz Delivery 2: the Edits Queue's Flat view reads its pages in order.
--
-- Flat lists every change by artist, then album title, as written (capitals before small letters), then the album's
-- key. Each stored group keeps the two names, the first 256 characters of each, in the "C" collation: the order is
-- the same in every database. The index holds the queue's two listed sections in that order. A loose track's changes
-- keep its artist and its album in the same way, under its queue key.
--
-- flat_moved_at: when a stored group's names last changed. Flat reads its pages from the top; an album renamed into
-- the part already read is found by it, through an index of the moved groups alone.
--
-- The app writes the names with a group. The groups stored before this take theirs from the app's one-time fill, a
-- batch at a time; its run row (0456) is its progress and its place, and Flat reads by this order only once
-- that run is complete. Columns and an index only: no row is read or changed here.

alter table library.local_album_musicbrainz_correction_groups
  add column if not exists flat_artist text collate "C",
  add column if not exists flat_title text collate "C",
  add column if not exists flat_moved_at timestamptz;
alter table library.local_track_musicbrainz_corrections
  add column if not exists flat_artist text collate "C",
  add column if not exists flat_title text collate "C";

create index if not exists local_album_musicbrainz_correction_groups_flat_idx
  on library.local_album_musicbrainz_correction_groups
  (library_id, flat_artist, flat_title, album_key collate "C", section, grouping, leaves_at)
  where section in ('applied', 'review');
create index if not exists local_album_musicbrainz_correction_groups_flat_moved_idx
  on library.local_album_musicbrainz_correction_groups (library_id, flat_moved_at, album_key collate "C")
  where flat_moved_at is not null;
create index if not exists local_track_musicbrainz_corrections_flat_idx
  on library.local_track_musicbrainz_corrections
  (library_id, flat_artist, flat_title, (('loose-track:' || track_id::text) collate "C"), track_id, leaves_at);
-- What the fill has left of the loose tracks: empty once it is complete.
create index if not exists local_track_musicbrainz_corrections_flat_unfilled_idx
  on library.local_track_musicbrainz_corrections (library_id, track_id)
  where flat_artist is null;
