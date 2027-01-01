-- depends on: 0517_decide_from_the_first_looks_evidence.sql
-- MusicBrainz Delivery 3: Problematic Files names the songs of a doubtful page as the library shows them, so a correction
-- that is queued or undone rebuilds the row of an album research left open. Additive only.

create or replace function library.mark_research_note_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  -- By 0500's index on current answers.
  if exists (select 1 from library.local_albums albums
             join library.research_answers answers on answers.library_id = albums.library_id and answers.album_key = albums.album_key
             where albums.id = new.album_id and answers.subject_kind = 'album' and answers.is_current
               and answers.verdict in ('not_sure', 'not_found', 'not_same')) then
    perform library.mark_problematic_album_dirty(new.library_id, new.album_id);
  end if;
  return null;
end $$;
revoke all on function library.mark_research_note_album() from public;

drop trigger if exists local_tracks_research_note on library.local_tracks;
create trigger local_tracks_research_note
  after update of corrected_title on library.local_tracks
  for each row when (new.album_id is not null and old.corrected_title is distinct from new.corrected_title)
  execute function library.mark_research_note_album();
