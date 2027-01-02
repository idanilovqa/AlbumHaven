-- depends on: 0706_name_other_release_in_cover_pairs.sql
-- MusicBrainz Delivery 9: the wording an answer about another edition's picture was given under. "Another cover" from an
-- older wording is asked again before it adds a cover; every other answer stays. Null: asked by the look at the album's own
-- cover, which has a question of its own. Additive only.

alter table library.album_cover_pair_verdicts
  add column if not exists question_version smallint check (question_version > 0);
