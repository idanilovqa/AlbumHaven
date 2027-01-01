-- depends on: 0600_create_local_album_types.sql
-- A user's choice of a type and a source's answer for the same album take turns.
--
-- The refresh of 0600 locks an album's type before it reads the album's facts. The save of a choice read the
-- type without that lock: it could find the album unknown while a source was giving it a type, and then store
-- the choice over a type it never saw. The save now takes the same lock, through this function, since only the
-- refresh may write types. It answers the albums whose type may still be chosen: an album a source typed while
-- the save waited is left out, and the save is refused.
create or replace function library.lock_choosable_album_types(selected bigint[])
returns setof bigint language sql security definer set search_path = pg_catalog as $$
  select album_id from library.local_album_types
  where album_id = any(selected) and (album_type = 'unknown' or source = 'user')
  order by album_id
  for update;
$$;
revoke all on function library.lock_choosable_album_types(bigint[]) from public;

do $$
declare role_name text;
begin
  foreach role_name in array array['album_haven_app', 'album_haven_migrator'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      execute format('grant execute on function library.lock_choosable_album_types(bigint[]) to %I', role_name);
    end if;
  end loop;
end $$;
