-- 0916_note_estimated_review_ratings.sql
-- depends on: 0915_score_reviews_and_keep_a_want_list.sql
--
-- New Releases (owner, 2026-12-29): a review that prints no rating gets a word or two of its own text as a verdict,
-- chosen by Claude, with an estimated score (score_by 'claude').
--
-- integration.release_reviews.estimate_checked_at: when Claude was asked about the review, whatever it found.
--
-- Rollback: drop the index and the column.

alter table integration.release_reviews add column if not exists estimate_checked_at timestamptz;
create index if not exists release_reviews_unestimated_idx
  on integration.release_reviews (posted desc, id desc)
  where estimate_checked_at is null and verdict = '' and score is null;
