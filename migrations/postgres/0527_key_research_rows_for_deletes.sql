-- depends on: 0526_ask_about_each_album_once.sql
-- MusicBrainz Delivery 3: keys that the database itself reads. Additive only, no row changes.
--
-- Deleting or re-keying an album or an artist cascades to its research rows by (library_id, album_key) or
-- (library_id, local_artist_id) alone. The indexes of 0500 hold those columns only where subject_kind says so, which a
-- cascade does not name, so each deleted album read both tables whole.
create index if not exists research_queue_album_key_idx on library.research_queue (library_id, album_key)
  where album_key is not null;
create index if not exists research_queue_artist_key_idx on library.research_queue (library_id, local_artist_id)
  where local_artist_id is not null;
create index if not exists research_answers_album_key_idx on library.research_answers (library_id, album_key)
  where album_key is not null;
create index if not exists research_answers_artist_key_idx on library.research_answers (library_id, local_artist_id)
  where local_artist_id is not null;
-- An account that is deleted is looked for among the pages it chose.
create index if not exists web_release_pages_chosen_by_idx on library.web_release_pages (chosen_by_account_id)
  where chosen_by_account_id is not null;

-- A copied track list is kept by its page's address, which may be 2,048 letters of any script: with the album's key that
-- is more than one index row holds, and the list was paid for before it is kept. The key is the address's digest now.
alter table library.album_page_copies drop constraint if exists album_page_copies_pkey;
create unique index if not exists album_page_copies_page_idx on library.album_page_copies (library_id, album_key, md5(url));
