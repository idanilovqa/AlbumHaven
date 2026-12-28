-- depends on: 0774_add_edits_queue_search_text.sql
-- MusicBrainz Delivery 2: the Edits Queue's Flat view reads its pages in order.
--
-- Flat lists every change by artist, then album title, as written (capitals before small letters), then the album's
-- key. Each stored group keeps the two names, the first 256 characters of each, in the "C" collation: the order is
-- the same in every database. The index holds the queue's two listed sections in that order.
--
-- The app writes the names with a group. The groups stored before this take theirs from the app's one-time fill, a
-- batch of albums at a time; its run row (0456) is its progress and its place, and Flat reads by this order only once
-- that run is complete. Columns and an index only: no row is read or changed here.

alter table library.local_album_musicbrainz_correction_groups
  add column if not exists flat_artist text collate "C",
  add column if not exists flat_title text collate "C";

create index if not exists local_album_musicbrainz_correction_groups_flat_idx
  on library.local_album_musicbrainz_correction_groups
  (library_id, flat_artist, flat_title, album_key collate "C", section, grouping, leaves_at)
  where section in ('applied', 'review');
