-- depends on: 0600_create_local_album_types.sql
-- The trigger that refreshes album types after an update of Discogs releases matches each changed row's old form with
-- its new one. A session keeps the plan of its first call. Where that call changed one release, the plan compared each
-- old row with each new one from then on, and a new genre list updates 500 releases in one statement.
--
-- A full join is never planned that way, and both sides of an update hold the same releases. They are matched first, in
-- a step of their own, and their albums are looked up afterwards: a condition on one side would turn the full join back
-- into a plain one.
--
-- 0600's triggers of release groups and releases stay: one statement updates one release, or at most 100 groups.
--
-- Changes no rows. Rollback: create the function again as 0600 has it.
create or replace function library.refresh_album_types_by_discogs_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected bigint[];
begin
  with changed as materialized (
    select id from new_rows full join old_rows using (id)
    where (old_rows.formats, old_rows.master_id) is distinct from (new_rows.formats, new_rows.master_id)
  )
  select array_agg(albums.id) into selected
  from changed
  cross join lateral (
    select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = changed.id
    union
    select library_id, album_key from library.local_album_discogs_lookups
    where discogs_release_id = changed.id and state = 'found') found
  join library.local_albums albums on albums.library_id = found.library_id and albums.album_key = found.album_key;
  if selected is not null then
    perform library.refresh_local_album_types(selected);
  end if;
  return null;
end $$;
