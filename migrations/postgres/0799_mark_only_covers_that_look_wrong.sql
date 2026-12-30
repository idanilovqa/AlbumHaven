-- depends on: 0716_list_covers_that_look_wrong.sql
-- The one label the cover check gives in Problematic Files is "Cover looks wrong", and it reads the suggested cover
-- alone (suggested_over, suggested_because). 0716's trigger also marked an album whenever its cover became one the
-- check is not sure of, or stopped being one, or got another reason for it: no label reads that, and a library with
-- many albums that have no folder of their own had each of them evaluated again for nothing. Now only a change of the
-- suggestion marks the album; a change of the cover itself marks it as before (0108, 0188). Changes no rows.
-- Rollback: create the trigger again as 0716 has it.
drop trigger if exists album_cover_states_problematic on library.album_cover_states;
create trigger album_cover_states_problematic
  after update of suggested_over, suggested_because on library.album_cover_states
  for each row when (old.suggested_over is distinct from new.suggested_over
                     or new.suggested_over is not null and old.suggested_because is distinct from new.suggested_because)
  execute function library.mark_doubtful_cover_album();
