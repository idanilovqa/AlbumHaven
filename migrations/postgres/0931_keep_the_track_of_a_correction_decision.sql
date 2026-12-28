-- depends on: 0198_add_musicbrainz_correction_rows_and_decisions.sql
-- MusicBrainz Delivery 2: a decision on a song's title or artist follows its track, and an Undo speaks for its place.
--
-- 1. Decisions name a song by its disc and track number. Once the track is numbered anew, an Undo no longer met its
--    change, which was applied again. A decision now keeps the track it was made for, and the album's next comparison
--    moves it to that track's place. The comparison stores that track with the change (song_track_id), and a decision
--    copies it. No row is changed here: a change or a decision stored before is given its track when its album is next
--    compared, and only where exactly one track at its place holds the very value it was made on; every other one
--    stays as it is. No foreign key: the decision of a deleted track stays at its place.
--    A change's own local_track_id is another thing: the one track it is written to and shown on, where several share
--    its place.
-- 2. A row that proposes another value where the user undid one waits for approval and is not shown before it.
-- 3. A decision's clearing from the Edits Queue moves with it: taken out at the old place, put in at the new one. The
--    app could only add and change clearings (0459, by the schema's default rights); it may now delete them too.
--
-- Rollback: drop the three columns and revoke the delete.

alter table library.local_album_musicbrainz_correction_decisions
  add column if not exists local_track_id bigint;
alter table library.local_album_musicbrainz_correction_rows
  add column if not exists after_undo boolean not null default false,
  add column if not exists song_track_id bigint;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant delete on table library.local_album_musicbrainz_correction_clears to album_haven_app;
  end if;
end
$privileges$;
