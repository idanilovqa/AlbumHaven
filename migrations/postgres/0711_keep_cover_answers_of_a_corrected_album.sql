-- depends on: 0710_keep_origin_of_covers_added_behind.sql
-- Which album an answer was about, however it was written: a correction of capitals, or of an edition word that moved
-- out of the title, is no new question, so the answer stays good and is not paid for again. Null for an answer stored
-- before this column: it stands for its exact wording (names_signature) as until now. Nothing stored is changed here.
-- Rollback: alter table ... drop column same_album, on both tables.
alter table library.album_cover_verdicts
  add column if not exists same_album text check (same_album ~ '^[0-9a-f]{32}$');
alter table library.album_cover_pair_verdicts
  add column if not exists same_album text check (same_album ~ '^[0-9a-f]{32}$');
