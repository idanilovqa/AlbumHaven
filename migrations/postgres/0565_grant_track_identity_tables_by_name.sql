-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- 0560 granted these tables to the app from a list held in a variable. The same privileges, written out, so that
-- they can be read (and checked) here. Nothing changes in a database that has 0560.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.musicbrainz_recordings, integration.musicbrainz_works,
      integration.musicbrainz_recording_works, integration.musicbrainz_work_relations,
      integration.musicbrainz_work_credits, integration.musicbrainz_recording_relations,
      integration.musicbrainz_release_recordings, integration.musicbrainz_release_recording_reads,
      integration.musicbrainz_recording_releases, library.local_track_identities,
      library.inferred_recording_works, library.track_identity_marks, library.track_identity_albums,
      library.track_identity_backfill to album_haven_app;
  end if;
end $$;
