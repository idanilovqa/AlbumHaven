-- 0922_remember_judged_cover_choices.sql
-- depends on: 0919_remember_met_albums_and_artists.sql
--
-- An album without a cover: which albums of a looser search Claude was shown (owner, 2027-01-01), so the same list is
-- not paid for again at the album's next lookup. Empty: none was judged yet.
--
-- Rollback: drop the column.

alter table integration.release_catalog
  add column if not exists cover_choices_judged text not null default '';
