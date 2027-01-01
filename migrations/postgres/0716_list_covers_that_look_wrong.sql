-- depends on: 0713_replace_wrong_covers.sql
-- MusicBrainz Delivery 9: an album whose cover the check found wrong and did not replace, with another one suggested,
-- lists "Cover looks wrong" in the Problematic Files index; the notification panel's one entry for all of them reads its
-- count there (0368). 0709's trigger, which now also marks the album when its suggestion changes; a change of the cover
-- itself marks it already (0108, 0188). The albums that have a suggestion now are marked once.
-- Rollback: restore the trigger of 0709.
drop trigger if exists album_cover_states_problematic on library.album_cover_states;
create trigger album_cover_states_problematic
  after update of state, reason, nothing_against, suggested_over, suggested_because on library.album_cover_states
  for each row when ((old.state = 'not_sure' and not old.nothing_against) is distinct from (new.state = 'not_sure' and not new.nothing_against)
                     or new.state = 'not_sure' and not new.nothing_against and old.reason is distinct from new.reason
                     or old.suggested_over is distinct from new.suggested_over
                     or new.suggested_over is not null and old.suggested_because is distinct from new.suggested_because)
  execute function library.mark_doubtful_cover_album();

do $$
declare selected record;
begin
  for selected in
    select albums.library_id, albums.id
    from library.album_cover_states states join library.local_albums albums on albums.id = states.album_id
    where states.suggested_over is not null
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
