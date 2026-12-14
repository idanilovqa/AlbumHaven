-- depends on: 0390_mark_musicbrainz_corrections_for_untagged_discs.sql
-- MusicBrainz Delivery 2, S4. Data only: inserts refresh marks, changes no row.
--
-- Comparison rules version 6 reads a tag as a placeholder by the matcher's own definition
-- (filename_evidence.is_placeholder): "[unknown]", "Unknown Album", "Audio Track 3" and the like now
-- take the release's value automatically instead of waiting for approval. Compared albums whose
-- title, album artist, or any track title or track artist may be such a placeholder are marked once,
-- so the background refresh compares them under the new rules. The test is looser than the
-- definition: marking an album that turns out to have none only repeats an unchanged comparison.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
left join library.local_artists album_artists on album_artists.id = albums.artist_id
where decision.state in ('release', 'release_group')
  and (albums.title ~* '^\s*\[?\s*(unknown|untitled)'
       or album_artists.name ~* '^\s*\[?\s*unknown'
       or exists (select 1 from library.local_tracks tracks
                  left join library.local_artists track_artists on track_artists.id = tracks.artist_id
                  where tracks.album_id = albums.id
                    and (tracks.title ~* '^\s*(unknown|audio\s*track)'
                         or track_artists.name ~* '^\s*\[?\s*unknown')));
