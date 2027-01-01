-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- MusicBrainz Delivery 8: a submitted recording contribution has its releases' recordings read from MusicBrainz
-- again, by deleting the mark that they were read (integration.musicbrainz_release_recording_reads). 0560 gave the
-- app no DELETE on that table.

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant delete on table integration.musicbrainz_release_recording_reads to album_haven_app;
  end if;
end $$;
