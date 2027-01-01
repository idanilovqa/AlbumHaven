-- depends on: 0294_mark_loose_groups_for_problematic_index.sql
-- depends on: 0537_label_albums_discogs_lacks.sql
-- depends on: 0545_read_an_albums_discogs_genres.sql
-- MusicBrainz Delivery 4: the closest Discogs edition of an album is shown only when its songs support it, and its
-- genres are read only then.
--
-- 1. The rule over an edition's stored reasons, as edition_songs and songs_support say it in Python; a test holds the
--    two equal. The view asks it only of an edition that holds part of the files.
-- 2. 0545's view, with the same columns: a closest edition nobody may see gives no row.
-- 3. Once: the albums whose stored Problematic Files item has a closest edition without its counts, and whose reasons
--    support it, are marked for the normal incremental refresh, which shows that edition again. Only rows of the edition
--    answers are read, each joined to its album by key and to its item by 0188's index. Nothing is computed for an item
--    here, no answer is changed and Discogs is not asked.
create or replace function library.discogs_edition_songs_support(reasons jsonb)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(counted.agreeing > 0 and counted.agreeing * 100 >= counted.files * 60
                  and counted.agreeing >= least(2, counted.files), false)
  from (
    select coalesce((told.tracks #>> '{songs,files}')::integer, held.files) as files,
           case when told.tracks #> '{songs,files}' is not null then (told.tracks #>> '{songs,agreeing}')::integer
                -- Stored before the counts were: how many files it holds, and on how many of them the lengths agree.
                when told.lengths ->> 'agrees' = 'true' then held.songs
                when told.lengths ->> 'agrees' = 'false'
                  then substring(told.lengths ->> 'text' from '^Lengths agree on ([0-9]+) of ')::integer
                -- Without lengths only an edition of as many songs, in their order, counts.
                when held.songs = held.files and not told.differs then held.songs end as agreeing
    from (
      select (select reason.value from jsonb_array_elements(reasons) reason(value)
              where reason.value ->> 'key' = 'tracks' limit 1) as tracks,
             (select reason.value from jsonb_array_elements(reasons) reason(value)
              where reason.value ->> 'key' = 'lengths' limit 1) as lengths,
             exists (select 1 from jsonb_array_elements(reasons) reason(value)
                     where reason.value ->> 'key' in ('missing', 'order')) as differs
    ) told
    cross join lateral (
      select coalesce(substring(told.tracks ->> 'text' from '^All ([0-9]+) tracks agree$'),
                      substring(told.tracks ->> 'text' from '^([0-9]+) of your [0-9]+ tracks? are on it$'),
                      case when told.tracks ->> 'text' = 'Its track agrees' then '1' end)::integer as songs,
             coalesce(substring(told.tracks ->> 'text' from '^All ([0-9]+) tracks agree$'),
                      substring(told.tracks ->> 'text' from '^[0-9]+ of your ([0-9]+) tracks? are on it$'),
                      case when told.tracks ->> 'text' = 'Its track agrees' then '1' end)::integer as files
    ) held
  ) counted
$$;
revoke all on function library.discogs_edition_songs_support(jsonb) from public;

-- Whoever reads the view calls the function.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant execute on function library.discogs_edition_songs_support(jsonb) to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.discogs_edition_songs_support(jsonb) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant execute on function library.discogs_edition_songs_support(jsonb) to album_haven_migrator;
  end if;
end $$;

-- The release is chosen as in 0545. An edition that holds every file while others are still compared (state 'partial',
-- another fit) stays: it is shown.
create or replace view library.local_album_discogs_genres as
select albums.library_id, albums.id as album_id, albums.album_key, releases.id as discogs_release_id,
       releases.genres, releases.styles, chosen.certain, releases.refreshed_at as read_at
from library.local_albums albums
cross join lateral (
  select coalesce(
           (select fallback.discogs_release_id from library.local_album_discogs_releases fallback
            where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key),
           (select lookup.discogs_release_id from library.local_album_discogs_lookups lookup
            where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
              and lookup.state = 'found')) as release_id
) found
left join library.local_album_discogs_editions editions
  on found.release_id is null and editions.library_id = albums.library_id and editions.album_key = albums.album_key
 and (editions.state = 'matched' or (editions.state = 'partial' and (
        editions.fit <> 'partial' or library.discogs_edition_songs_support(editions.reasons))))
cross join lateral (
  select coalesce(found.release_id, editions.discogs_release_id) as release_id,
         found.release_id is not null or editions.state = 'matched' as certain
) chosen
join integration.discogs_releases releases on releases.id = chosen.release_id;

do $$
declare selected record;
begin
  for selected in
    select distinct albums.library_id, albums.id
    from library.local_album_discogs_editions editions
    join library.local_albums albums
      on albums.library_id = editions.library_id and albums.album_key = editions.album_key
    join library.problematic_index_items items
      on items.library_id = albums.library_id and items.album_id = albums.id
    where editions.discogs_lacks = 'edition' and editions.state = 'partial'
      and jsonb_typeof(items.item #> '{discogs_lacks,closest}') = 'object'
      and items.item #> '{discogs_lacks,closest,songs}' is null
      and library.discogs_edition_songs_support(editions.reasons)
    order by 1, 2
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
