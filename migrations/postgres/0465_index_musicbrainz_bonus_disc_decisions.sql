-- depends on: 0440_add_musicbrainz_bonus_disc_items.sql
-- MusicBrainz Delivery 2. No stored row is changed here; one index is added.
--
-- An album's bonus discs (another local album decided as a later disc of its edition) are found by the album's
-- release group. The release-group indexes (0190, 0408, 0411) hold every decision of a group, so a compared album
-- read them all; this one holds only the bonus-disc decisions, which are few, so a refresh reads those alone.
-- Its predicate is the one the queries name (musicbrainz_corrections_postgres._bonus_decision_sql), word for word,
-- so the planner can use it; tests/py/test_musicbrainz_bonus_disc_index.py compares the two.
create index if not exists local_album_musicbrainz_releases_bonus_disc_idx
  on library.local_album_musicbrainz_releases (library_id, release_group_mbid)
  where state = 'release' and diagnostic = 'bonus_disc_of_local_album' and disc_position is not null;
