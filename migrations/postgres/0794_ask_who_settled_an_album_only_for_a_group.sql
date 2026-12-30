-- depends on: 0727_compare_a_discogs_release_read_again.sql
-- MusicBrainz Delivery 3: an album that belongs in no research group is taken out without looking up whether its owner
-- settled it, which read the page that had just been chosen. Every album's group stays what it was.
-- Rollback: restore 0727's function.

create or replace function library.group_album_for_research(changed_library_id bigint, changed_album_key text, wanted smallint)
returns void language sql set search_path = pg_catalog as $$
  insert into library.album_research_states as states (library_id, album_key, research_group)
  select albums.library_id, albums.album_key, sorted.research_group
  from library.local_albums albums
  cross join lateral (select case when coalesce(wanted, 0) = 0 then null
    when nullif(albums.metadata -> 'stray_duplicate_of', 'null'::jsonb) is null
      and not library.album_settled_by_owner(albums.library_id, albums.album_key)
    then case wanted when 4 then 1 else wanted end end as research_group) sorted
  where albums.library_id = changed_library_id and albums.album_key = changed_album_key
    and (sorted.research_group is not null or exists (
      select 1 from library.album_research_states kept
      where kept.library_id = albums.library_id and kept.album_key = albums.album_key))
  on conflict (library_id, album_key) do update set research_group = excluded.research_group
  where states.research_group is distinct from excluded.research_group
$$;
