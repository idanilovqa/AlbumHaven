-- depends on: 0718_keep_main_covers_of_albums.sql
-- MusicBrainz Delivery 9: a cover the first model calls wrong, but not clearly, is looked at once more by the stronger one.
-- Additive only. Rollback: drop the column.
-- 'could_agree': the first answer alone shows the front of another release. 'agrees': so does the second, and it is one that
-- may be replaced without a person. 'differs': the second does not. Null: no second look was for a cover called wrong.
alter table library.album_cover_verdicts
  add column if not exists second_look text check (second_look in ('could_agree', 'agrees', 'differs'));
