-- Two things main's checks ask of every table, which the foobar2000 and saved-list tables lacked.

-- Retiring a track checks every table that references it, once per row: without an index led by track_id the
-- waiting write-backs are read whole each time.
create index if not exists foobar_write_back_track_idx
  on integration.foobar_write_back (track_id) where track_id is not null;

-- The app deletes from these tables. 0750 and 0752 already grant it, through statements built at run time; named
-- here so that the grant can be read from the migrations.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant delete on integration.foobar_sources, integration.foobar_records, integration.foobar_track_plays, app.saved_lists, app.saved_list_items, app.playlist_imports to album_haven_app;
  end if;
end
$$;
