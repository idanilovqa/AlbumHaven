-- depends on: 0448_add_musicbrainz_release_folder_moves.sql
-- MusicBrainz Delivery 2. No stored row is changed here; albums are only marked for the corrections refresh.
--
-- An album's files in a folder outside its own album folder (Problematic Files' "Album in multiple folders"):
-- one Edits Queue row per outside folder, kind 'album_folder', field 'folder', moving its files into the album
-- folder (or the folder the user names) on Write to files. It applies on its own only when the files wait in a
-- secondary root (New Arrivals, Hoard) and the album folder is in the main library; otherwise it waits for
-- approval. Disc and part folders of one album folder are never outside it (album_separation).
--
-- Keyed throughout: a file row added, removed or moved already marks its album (0448's triggers), and the
-- comparison reads the album's own files' folders by its tracks.

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file', 'bonus_disc_of_album',
    'suite_part', 'artist_rename', 'release_folder', 'album_folder'));

-- The albums the new row can apply to now: a decided album with files in more than one folder. One pass over the
-- decided albums' file rows, once.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select spread.album_id
from (
  select tracks.album_id
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  join library.local_tracks tracks on tracks.album_id = albums.id
  join library.local_track_files files on files.track_id = tracks.id
  group by tracks.album_id
  having count(distinct library.local_file_folder_key(files.private_path)) > 1
) spread;
