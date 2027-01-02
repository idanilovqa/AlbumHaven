-- depends on: 0700_create_cover_judgments.sql
-- MusicBrainz Delivery 9: what the model saw on a cover is kept with its answer, so that a rule about the words on a
-- cover can be applied again later without asking again. Additive only: nullable, no default, no rewrite, no backfill;
-- answers from before this stay null. Rollback: drop the column.
-- jsonb-bound: per answer, one object of nine short values, its parsed fields:
-- {"kind", "artist_words", "artist_named", "album_words", "album_named", "additions": [..], "artwork", "release", "verdict"};
-- the two texts are cut to 300 characters, "additions" has at most five entries.
alter table library.album_cover_verdicts
  add column if not exists seen jsonb check (seen is null or jsonb_typeof(seen) = 'object'),
  -- An answer from before that rule was read again by the pass over stored doubts (cover_stored_doubts), and stands.
  -- Only an answer with "seen" or with this stamp lets the app correct a cover by itself. Nullable, no default.
  add column if not exists reread_at timestamptz;
