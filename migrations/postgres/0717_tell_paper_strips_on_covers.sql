-- depends on: 0715_tell_clearly_wrong_covers.sql
-- MusicBrainz Delivery 9: a paper strip over a cover's artwork, as Japanese releases have one (an obi). Such a cover stays a
-- right one, and a picture of the same artwork without the strip goes before it.
-- Additive only. Rollback: drop the columns.
-- What an answer said. Null: it is from before the question named a strip.
alter table library.album_cover_verdicts add column if not exists paper_strip boolean;
alter table library.album_cover_pair_verdicts
  add column if not exists paper_strip text check (paper_strip in ('first', 'second', 'both', 'neither'));
-- Seen by laying the picture over one of the same artwork without a strip, which asks nobody.
alter table library.album_cover_pictures add column if not exists paper_strip boolean not null default false;
-- The shown cover (shown_cover_key) that has a strip, stays, and has suggested_candidate_id suggested in its place. It is
-- no wrong cover, so nothing lists it and no notification tells of it: Cover Look Up marks the other one.
alter table library.album_cover_states add column if not exists clean_suggested_over text;
