-- depends on: 0701_queue_existing_cover_checks.sql
-- MusicBrainz Delivery 9: an album whose cover the check doubts, or finds wrong, lists "Cover may be wrong" in the
-- Problematic Files index. Its state marks the album through the journal the index drains (0188), in the writer's own
-- transaction; a change of anything else marks nothing. The albums it may list now are marked once.
create or replace function library.mark_doubtful_cover_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_problematic_album_dirty(albums.library_id, albums.id)
  from library.local_albums albums where albums.id = new.album_id;
  return null;
end $$;
revoke all on function library.mark_doubtful_cover_album() from public;

drop trigger if exists album_cover_states_problematic on library.album_cover_states;
create trigger album_cover_states_problematic
  after update of state, reason on library.album_cover_states
  for each row when ((old.state = 'not_sure') is distinct from (new.state = 'not_sure')
                     or new.state = 'not_sure' and old.reason is distinct from new.reason)
  execute function library.mark_doubtful_cover_album();

do $$
declare selected record;
begin
  for selected in
    select albums.library_id, albums.id
    from library.album_cover_states states join library.local_albums albums on albums.id = states.album_id
    where states.state = 'not_sure'
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
