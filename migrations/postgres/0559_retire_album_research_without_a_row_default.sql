-- depends on: 0500_create_album_research.sql
-- The third argument of library.retire_album_research had a default of a table's row type. PostgreSQL 18.7 and later
-- refuse to change a table (0765) while a function's default is of its row type, so the default becomes a function of
-- its own with two arguments. Callers and results stay the same: no kept decision retires the album's answers.
-- Rollback: drop the function with two arguments and create the other one with "default null" as in 0500.
drop function library.retire_album_research(bigint, text, library.local_album_musicbrainz_releases);

create function library.retire_album_research(changed_library_id bigint, changed_album_key text,
  kept library.local_album_musicbrainz_releases)
returns void language sql set search_path = pg_catalog as $$
  update library.research_answers answers set is_current = false
  where answers.library_id = changed_library_id and answers.album_key = changed_album_key
    and answers.subject_kind = 'album' and answers.is_current
    and ((kept).decision_source is distinct from 'automatic'
         or (kept).state is distinct from answers.asked_state
         or (kept).release_mbid is distinct from answers.asked_release_mbid
         or (kept).release_group_mbid is distinct from answers.asked_release_group_mbid)
$$;

create or replace function library.retire_album_research(changed_library_id bigint, changed_album_key text)
returns void language sql set search_path = pg_catalog as $$
  select library.retire_album_research(changed_library_id, changed_album_key, null)
$$;

revoke all on function library.retire_album_research(bigint, text, library.local_album_musicbrainz_releases),
  library.retire_album_research(bigint, text) from public;
