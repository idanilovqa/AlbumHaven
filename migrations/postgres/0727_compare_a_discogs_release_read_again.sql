-- depends on: 0526_ask_about_each_album_once.sql
-- depends on: 0726_look_further_for_albums_discogs_cannot_prove.sql
-- MusicBrainz Delivery 3: a Discogs release that is read anew is compared again, though it was no proof before; and an
-- album folded into another as its copy is in no group. No answer changes and nothing is asked.
-- Rollback: drop the trigger and its function made here, and restore 0506's and 0526's functions.

-- 0506's function. The page kept from the release as it was says nothing about it now; without it the release counts as not
-- compared yet (0726). A page the library owner chose or refused, or gave, stays.
create or replace function library.sort_albums_of_discogs_release_for_research()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  with found as (
    select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = new.id
    union
    select library_id, album_key from library.local_album_discogs_lookups where discogs_release_id = new.id and state = 'found')
  delete from library.web_release_pages pages using found
  where pages.library_id = found.library_id and pages.album_key = found.album_key
    and pages.url = 'https://www.discogs.com/release/' || new.id and not pages.proves_album
    and pages.origin is null and pages.chosen_at is null and pages.rejected_at is null and pages.added_by is null;
  perform library.sort_album_for_research(found.library_id, found.album_key)
  from (select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = new.id
        union
        select library_id, album_key from library.local_album_discogs_lookups
        where discogs_release_id = new.id and state = 'found') found;
  return null;
end $$;

-- 0526's function, for which an album folded into another as its copy is in no group: the other one is asked about.
create or replace function library.group_album_for_research(changed_library_id bigint, changed_album_key text, wanted smallint)
returns void language sql set search_path = pg_catalog as $$
  insert into library.album_research_states as states (library_id, album_key, research_group)
  select albums.library_id, albums.album_key, sorted.research_group
  from library.local_albums albums
  cross join lateral (select case when nullif(albums.metadata -> 'stray_duplicate_of', 'null'::jsonb) is null
      and not library.album_settled_by_owner(albums.library_id, albums.album_key)
    then case wanted when 4 then 1 when 0 then null else wanted end end as research_group) sorted
  where albums.library_id = changed_library_id and albums.album_key = changed_album_key
    and (sorted.research_group is not null or exists (
      select 1 from library.album_research_states kept
      where kept.library_id = albums.library_id and kept.album_key = albums.album_key))
  on conflict (library_id, album_key) do update set research_group = excluded.research_group
  where states.research_group is distinct from excluded.research_group
$$;

create or replace function library.sort_folded_album_for_research()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.sort_album_for_research(new.library_id, new.album_key);
  return null;
end $$;
revoke all on function library.sort_folded_album_for_research() from public;
drop trigger if exists local_albums_folded_research on library.local_albums;
create trigger local_albums_folded_research after update of metadata on library.local_albums
  for each row when ((nullif(old.metadata -> 'stray_duplicate_of', 'null'::jsonb) is null)
                     is distinct from (nullif(new.metadata -> 'stray_duplicate_of', 'null'::jsonb) is null))
  execute function library.sort_folded_album_for_research();

-- Once: the folded albums that are in a group now.
select library.sort_album_for_research(states.library_id, states.album_key)
from library.album_research_states states
join library.local_albums albums on albums.library_id = states.library_id and albums.album_key = states.album_key
where states.research_group is not null and nullif(albums.metadata -> 'stray_duplicate_of', 'null'::jsonb) is not null;
