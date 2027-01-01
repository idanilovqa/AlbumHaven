-- depends on: 0714_look_again_at_covers_of_researched_albums.sql
-- MusicBrainz Delivery 9: whether an answer that calls a cover wrong also shows it plainly (is_clearly_wrong), so that the
-- cover may be replaced without a person. An answer stored before says no: another cover is only suggested for it.
-- Additive only. Rollback: drop the column.
alter table library.album_cover_verdicts add column if not exists clearly_wrong boolean not null default false;
