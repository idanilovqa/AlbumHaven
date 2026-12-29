-- depends on: 0479_name_the_songs_each_file_of_an_album_holds.sql
-- MusicBrainz Delivery 2: an album whose files stand in its release's order ('order_exact') may say that some
-- of its titles stand on each other's songs ('titles_on_wrong_files'). 0410 allowed a cause with 'reordered' only,
-- so such an album could not be stored. Its other conditions are repeated unchanged; no other cause is allowed with
-- 'order_exact', and none with 'ambiguous'.
--
-- No row is changed. The check reads the table once under an ACCESS EXCLUSIVE lock, held until the migration ends.
-- Rollback: set track_order_cause to null where match_quality = 'order_exact', then add 0410's check again.
alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_track_order_check,
  add constraint local_album_musicbrainz_releases_track_order_check check (
    (match_quality is null or state = 'release')
    and track_order_differs = coalesce(match_quality in ('reordered', 'ambiguous'), false)
    and (track_order_cause is null or match_quality = 'reordered'
         or match_quality = 'order_exact' and track_order_cause = 'titles_on_wrong_files')
    and (not no_matching_edition or state = 'release'));
