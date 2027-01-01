-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- depends on: 0447_add_musicbrainz_corrected_track_number.sql
-- MusicBrainz Delivery 5: a track's section and English name are worked out from its corrected title and place, which
-- count as soon as the correction is in the Edits Queue. A correction made, changed or undone therefore marks its album
-- as a new tag does; the enrichment worker folds the marks per album. A corrected title
-- may also tell which recording a file is, unless the correction came from the release being compared.
-- Additive; rollback: drop the trigger.

drop trigger if exists track_identity_track_corrected on library.local_tracks;
create trigger track_identity_track_corrected
  after update of corrected_title, corrected_track_number on library.local_tracks
  for each row when ((old.corrected_title, old.corrected_track_number)
    is distinct from (new.corrected_title, new.corrected_track_number))
  execute function library.mark_track_identity_album();

-- Albums already worked out from tags that a correction replaces. An album still waiting reads the correction anyway.
insert into library.track_identity_marks (album_id)
select queue.album_id from library.track_identity_albums queue
where queue.checked_at is not null and queue.due_at is null
  and exists (select 1 from library.local_tracks tracks where tracks.album_id = queue.album_id
              and (tracks.corrected_title is not null or tracks.corrected_track_number is not null));
