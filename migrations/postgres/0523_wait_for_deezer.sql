-- depends on: 0511_research_one_copy_of_an_album.sql
-- MusicBrainz Delivery 3: an album may wait for Deezer's catalogue, a free step before the paid question, when it does
-- not answer. Additive only.

alter table library.research_queue drop constraint if exists research_queue_waits_for_check;
alter table library.research_queue add constraint research_queue_waits_for_check
  check (waits_for in ('copies', 'matching', 'discogs', 'linked_pages', 'page_lists', 'deezer', 'youtube'));
