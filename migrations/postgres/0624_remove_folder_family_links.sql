-- depends on: 0623_follow_artist_family_in_duplicate_check.sql
-- No Artist Family is guessed from folders any more, and since 0623 nothing reads the links an older version
-- guessed: they go, by their exact sources. Links made by hand and links from MusicBrainz or Discogs stay.
delete from library.local_artist_family_links
  where source_family in ('folder_derived_runtime', 'folder_derived_current_v11');
delete from library.local_artist_family_links_current
  where source_family in ('folder_derived_runtime', 'folder_derived_current_v11');
