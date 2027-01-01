-- depends on: 0703_create_edition_covers.sql
-- MusicBrainz Delivery 9: of two pictures one may be the cover of another release, such as a new recording of the album.
-- That answer is final and adds no cover. Additive only: it widens the allowed answers.

alter table library.album_cover_pair_verdicts drop constraint if exists album_cover_pair_verdicts_verdict_check;
alter table library.album_cover_pair_verdicts add constraint album_cover_pair_verdicts_verdict_check
  check (verdict in ('two_covers', 'one_cover', 'other_release', 'not_sure'));
