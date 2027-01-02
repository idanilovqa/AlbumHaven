-- depends on: 0411_store_musicbrainz_release_group_tags.sql
-- An album's genres and tags are its release group's, and people keep voting on them. The matching worker asks for a
-- group again once its last look-up is 30 days old, the oldest first, a small batch at a time while it is idle: this
-- index gives it those groups without reading the others.
--
-- refreshed_at is when MusicBrainz was last asked for the group: a group it no longer has, or no album uses, keeps
-- its values and takes the new time as well, so it never holds the others back.
--
-- Rollback: drop index integration.musicbrainz_release_groups_refreshed_at_idx;

create index if not exists musicbrainz_release_groups_refreshed_at_idx
  on integration.musicbrainz_release_groups (refreshed_at, mbid);
