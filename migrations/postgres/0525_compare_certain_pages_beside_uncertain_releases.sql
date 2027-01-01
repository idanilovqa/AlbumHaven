-- depends on: 0417_mark_less_than_certain_musicbrainz_decisions.sql
-- depends on: 0512_correct_tags_from_web_pages.sql
-- MusicBrainz Delivery 3: a web page that is certain corrects an album whose MusicBrainz or Discogs release is not. How sure a
-- MusicBrainz decision is, and whether the library owner made it, now choose the source, so a change to either alone marks its
-- album for a new comparison, as 0260's trigger does for the release itself. The albums that already have such a page are marked
-- once. No stored match, page or tag is changed.
-- Rollback: drop the trigger; the marks are used up by the next refresh.
drop trigger if exists musicbrainz_correction_decision_certainty_update on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_decision_certainty_update
  after update of certainty_tier, decision_source on library.local_album_musicbrainz_releases
  for each row when ((old.certainty_tier, old.decision_source) is distinct from (new.certainty_tier, new.decision_source))
  execute function library.mark_musicbrainz_correction_album();

insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct albums.id
from library.web_release_pages pages
join library.local_albums albums on albums.library_id = pages.library_id and albums.album_key = pages.album_key
where pages.file_pairs is not null and pages.rejected_at is null and pages.pairs_wait is false and pages.decided_by <> 'app';
