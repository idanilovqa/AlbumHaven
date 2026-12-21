-- depends on: 0438_version_discogs_lookup_searches.sql
-- MusicBrainz Delivery 2 (G8), the per-album Discogs lookup:
-- 1. A release decision missing some of the files' tracks, or listing tracks the files lack, is asked of
--    Discogs too ('musicbrainz_tracks_missing'). The check keeps 0419's reasons and adds this one.
-- 2. Each answer records what MusicBrainz lacks (``mb_needs_update``): an edition Discogs lists whole that
--    MusicBrainz has no release for, or one only missing some tracks ('discogs_edition'); or, with no Discogs
--    release, the edition only the files hold of an album MusicBrainz knows ('files_edition'). It is written by
--    each lookup as it answers; existing answers keep none until asked again. Nothing is backfilled.
alter table library.local_album_discogs_lookups
  drop constraint if exists local_album_discogs_lookups_reason_check;
alter table library.local_album_discogs_lookups
  add constraint local_album_discogs_lookups_reason_check
  check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure', 'musicbrainz_unresolved',
                    'musicbrainz_tracklist_malformed', 'order_differs', 'discogs_artist_only',
                    'musicbrainz_tracks_missing'));

alter table library.local_album_discogs_lookups
  add column if not exists mb_needs_update text
    check (mb_needs_update is null or mb_needs_update in ('discogs_edition', 'files_edition'));
