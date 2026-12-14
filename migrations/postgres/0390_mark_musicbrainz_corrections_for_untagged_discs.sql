-- depends on: 0286_mark_musicbrainz_corrections_for_proposable_values.sql
-- MusicBrainz Delivery 2, S4. Data only: inserts refresh marks, changes no row.
--
-- Comparison rules version 5 addresses a track with no disc tag as disc 0 when another track of its
-- album carries one (tracklist_sections.untagged_disc), so an untagged second disc is compared with
-- its own medium instead of sharing disc 1's positions. Compared albums with both tagged and untagged
-- tracks are marked once, so the background refresh compares them under the new rules. An album with
-- no disc tags keeps disc 1 and is not marked.
--
-- An album with an undone change now stays in Problematic Files as Data Correction Needed while it
-- still differs. Albums with an undone decision (or a skipped one, which now reads as undone) are
-- marked too, so the refresh stores their Problematic Files row. One pass over the compared albums'
-- tracks and over the decisions.

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state in ('release', 'release_group')
  and ((exists (select 1 from library.local_tracks tracks
                where tracks.album_id = albums.id and coalesce(tracks.disc_number, 0) > 0)
        and exists (select 1 from library.local_tracks tracks
                    where tracks.album_id = albums.id and coalesce(tracks.disc_number, 0) = 0))
       or exists (select 1 from library.local_album_musicbrainz_correction_decisions undone
                  where undone.library_id = albums.library_id and undone.album_key = albums.album_key
                    and undone.decision in ('undone', 'skipped')));
