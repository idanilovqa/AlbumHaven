-- depends on: 0943_store_the_order_of_series_albums.sql
-- A series or list names an album, not an edition of it, so of a release group's local editions it shows one: the
-- nearest to the group's original release (music_app/services/series_editions.py). A series that names a release shows
-- that release's album.
--
-- 1. integration.musicbrainz_release_group_originals: each browsed group's original release and its track list. The
--    matcher writes it from the browse it makes anyway; a group listed twice that has none is asked for once by the
--    idle step of the worker (read_due_originals). A group MusicBrainz no longer has keeps an empty list.
-- 2. library.series_hidden_editions: the editions a series does not show, each with the one shown in its place. The
--    Series tree's evaluator writes it beside series_tree_albums, which holds the shown edition alone; the album page
--    and the search by a series' name leave a hidden edition out. Derived output only.
-- 3. The evaluator reads a marked album together with its group's other local editions, so one mark is enough for all
--    of them. Two changes mark no album yet, and do now: the shown edition is deleted, and a group's original becomes
--    known or changes.
-- 4. The albums listed twice so far are marked once, to be read by key in the background. They are found among the
--    stored memberships: two editions of one group have the same place in a series, so only the albums that share a
--    place are looked up. No row, decision or file is changed here.
-- Rollback: drop the two triggers and their functions, recreate the view of 0193, drop both tables and mark every
-- album of series_hidden_editions first, so that both editions are listed again.

-- jsonb-bound: per release group, one release's tracks: [[disc, position, title, length_ms]]; audio tracks only.
create table if not exists integration.musicbrainz_release_group_originals (
  release_group_mbid uuid primary key,
  release_mbid uuid,
  tracks jsonb not null default '[]'::jsonb check (jsonb_typeof(tracks) = 'array'),
  read_at timestamptz not null
);
comment on table integration.musicbrainz_release_group_originals is
  'Each MusicBrainz release group''s original release and its track list, to tell which local edition is nearest to it.';

create table if not exists library.series_hidden_editions (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null references library.local_albums(id) on delete cascade,
  series_mbid uuid not null,
  release_group_mbid uuid not null,
  -- No foreign key: the trigger below reads the row after the shown album is gone.
  shown_album_id bigint not null,
  primary key (library_id, album_id, series_mbid)
);
create index if not exists series_hidden_editions_shown_idx
  on library.series_hidden_editions (library_id, shown_album_id);
create index if not exists series_hidden_editions_group_idx
  on library.series_hidden_editions (release_group_mbid);
comment on table library.series_hidden_editions is
  'Local editions a MusicBrainz series does not show, and the one shown in their place; derived output only.';

-- An edition whose shown one left the series takes its place at the next evaluation.
create or replace function library.mark_series_editions_behind()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.series_tree_dirty_albums (library_id, album_id)
  select distinct hidden.library_id, hidden.album_id
  from changed_rows gone
  join library.series_hidden_editions hidden
    on hidden.library_id = gone.library_id and hidden.shown_album_id = gone.album_id
   and hidden.series_mbid = gone.series_mbid
  -- A deleted library takes its albums and marks with it.
  join library.libraries on libraries.id = hidden.library_id
  order by 1, 2
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid;
  return null;
end $$;
revoke all on function library.mark_series_editions_behind() from public;
drop trigger if exists series_tree_albums_editions_behind on library.series_tree_albums;
create trigger series_tree_albums_editions_behind after delete on library.series_tree_albums
  referencing old table as changed_rows for each statement execute function library.mark_series_editions_behind();

-- Only a group with a hidden edition has a choice to make again.
create or replace function library.mark_series_editions_of_original()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.series_tree_dirty_albums (library_id, album_id)
  select distinct hidden.library_id, hidden.album_id
  from library.series_hidden_editions hidden
  where hidden.release_group_mbid = new.release_group_mbid
  order by 1, 2
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid;
  return null;
end $$;
revoke all on function library.mark_series_editions_of_original() from public;
drop trigger if exists release_group_original_read on integration.musicbrainz_release_group_originals;
create trigger release_group_original_read
  after insert on integration.musicbrainz_release_group_originals
  for each row execute function library.mark_series_editions_of_original();
drop trigger if exists release_group_original_changed on integration.musicbrainz_release_group_originals;
create trigger release_group_original_changed
  after update of tracks on integration.musicbrainz_release_group_originals
  for each row when (old.tracks is distinct from new.tracks)
  execute function library.mark_series_editions_of_original();

-- 0193's view without the hidden editions. One whose shown edition just left is no longer hidden.
create or replace view library.local_album_musicbrainz_series as
select decisions.library_id, decisions.album_key, series.mbid as series_mbid, series.name as series_name,
       series.series_type, coalesce(series.owner_kind, series.computed_kind) as series_kind,
       part.ordering_number, part.ordering_key
from library.local_album_musicbrainz_releases decisions
cross join lateral (
  select distinct on (parts.series_mbid) parts.series_mbid, parts.ordering_number, parts.ordering_key
  from (
    select 1 as level, links.series_mbid, links.ordering_number, links.ordering_key
    from integration.musicbrainz_release_group_series links
    where links.release_group_mbid = decisions.release_group_mbid
    union all
    select 2, links.series_mbid, links.ordering_number, links.ordering_key
    from integration.musicbrainz_release_series links
    where links.release_mbid = decisions.release_mbid
  ) parts
  order by parts.series_mbid, parts.level
) part
join integration.musicbrainz_series series
  on series.mbid = part.series_mbid and coalesce(series.owner_kind, series.computed_kind) <> 'hidden'
where decisions.state <> 'unresolved'
  and not exists (
    select 1
    from library.local_albums albums
    join library.series_hidden_editions hidden
      on hidden.library_id = albums.library_id and hidden.album_id = albums.id
    join library.series_tree_albums shown
      on shown.library_id = hidden.library_id and shown.album_id = hidden.shown_album_id
     and shown.series_mbid = hidden.series_mbid
    where albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      and hidden.series_mbid = part.series_mbid);

-- The albums a series lists beside another of the same place, then those of them that share a release group.
with same_place as materialized (
  select placed.library_id, placed.series_mbid, placed.album_id
  from (
    select stored.library_id, stored.series_mbid, stored.album_id,
           count(*) over (partition by stored.library_id, stored.series_mbid, stored.place_year, stored.place_number,
                                       stored.place_date) as albums
    from library.series_tree_albums stored
  ) placed
  where placed.albums > 1
), grouped as (
  select same_place.library_id, same_place.album_id,
         count(*) over (partition by same_place.library_id, same_place.series_mbid,
                                     decided.release_group_mbid) as editions
  from same_place
  -- One lookup for each album: joined as tables, the planner may read every album of the library.
  cross join lateral (
    select decisions.release_group_mbid
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decisions
      on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
    where albums.id = same_place.album_id and decisions.release_group_mbid is not null
    offset 0
  ) decided
)
insert into library.series_tree_dirty_albums (library_id, album_id)
select distinct grouped.library_id, grouped.album_id
from grouped
where grouped.editions > 1
order by 1, 2
on conflict (library_id, album_id) do nothing;

revoke all on table integration.musicbrainz_release_group_originals, library.series_hidden_editions from public;
do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table integration.musicbrainz_release_group_originals to album_haven_app;
    grant select, insert, update, delete on table library.series_hidden_editions to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table integration.musicbrainz_release_group_originals, library.series_hidden_editions
      to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table integration.musicbrainz_release_group_originals, library.series_hidden_editions
      to album_haven_migrator;
  end if;
end $privileges$;
