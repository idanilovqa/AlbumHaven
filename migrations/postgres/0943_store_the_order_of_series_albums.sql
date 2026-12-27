-- depends on: 0398_create_series_tree_projection.sql
-- MusicBrainz Delivery 2: a series' gallery opens by pages. Its order, by year and then by the number in the series,
-- came from the release dates, series numbers and titles of every album of the series, so one page read them all. Now
-- each stored membership (series_tree_albums) carries its place in that order, and a page reads its own rows from
-- one index.
--
-- The place is that of the gallery so far: the year of the release group's first release (else the matched release's,
-- else the album's own), the series number, the full date, the title, the album key. A missing year or number comes
-- last: '~' sorts after every digit in the C collation. The title and key are cut so that an index row fits its page;
-- the album's id tells apart what is equal so far.
--
-- The evaluator that writes a membership writes its place. An album's own changes, its songs, its decision and its
-- series links mark it already (0398); a corrected release date now does too. The rows stored so far are filled by
-- the projection's own backfill (series_tree_projection.BUILDER_VERSION 2), in its batches and with its progress.
-- Until its turn comes such a row stands at the end of its series: served_at says that a library's stored rows may
-- be shown while a newer builder version works through them.
--
-- series_tree_revisions counts the changes of each series' albums and places, once per statement, so that a later
-- page of a gallery opened before a change starts again instead of skipping or repeating an album.
-- Rollback: drop the two release date triggers and mark_series_tree_release_dates, the three revision triggers and
-- count_series_tree_change, series_tree_revisions, series_tree_album_place, the five place_ columns (their index goes
-- with them) and series_tree_backfill.served_at, and recreate series_tree_albums_series_idx (0398).

create or replace function library.series_tree_album_place(p_album_id bigint, p_series_mbid uuid)
returns table (place_year text, place_number integer, place_date text, place_title text, place_key text)
language sql stable set search_path = pg_catalog as $$
  select coalesce(left(dated.value, 4), '~'),
         -- A series named by the release group and by the release has the release group's number.
         coalesce(case when group_links.series_mbid is not null then group_links.ordering_key
                       else release_links.ordering_key end, 2147483647),
         coalesce(dated.value, '~'), left(albums.title, 250), left(albums.album_key, 250)
  from library.local_albums albums
  left join library.local_album_musicbrainz_releases decisions
    on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
  left join integration.musicbrainz_release_groups release_groups on release_groups.mbid = decisions.release_group_mbid
  left join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
  left join integration.musicbrainz_release_group_series group_links
    on group_links.release_group_mbid = decisions.release_group_mbid and group_links.series_mbid = p_series_mbid
  left join integration.musicbrainz_release_series release_links
    on release_links.release_mbid = decisions.release_mbid and release_links.series_mbid = p_series_mbid
  cross join lateral (
    select coalesce(release_groups.first_release_date, releases.release_date, albums.release_year::text) as value
  ) dated
  where albums.id = p_album_id
$$;

alter table library.series_tree_albums
  add column if not exists place_year text collate "C" not null default '~',
  add column if not exists place_number integer not null default 2147483647,
  add column if not exists place_date text collate "C" not null default '~',
  add column if not exists place_title text not null default '',
  add column if not exists place_key text not null default '';

alter table library.series_tree_backfill add column if not exists served_at timestamptz;
-- A finished backfill's rows are complete; only their places are missing.
update library.series_tree_backfill set served_at = completed_at where completed_at is not null;

create index if not exists series_tree_albums_place_idx
  on library.series_tree_albums
  (library_id, series_mbid, place_year, place_number, place_date, place_title, place_key, album_id);
-- The new index begins with its columns.
drop index if exists library.series_tree_albums_series_idx;

-- A corrected date moves the albums decided on the release group or release: only those a series holds are marked.
create or replace function library.mark_series_tree_release_dates()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_table_name = 'musicbrainz_release_groups' then
    for selected in
      select distinct stored.library_id, stored.album_id
      from library.local_album_musicbrainz_releases decisions
      join library.local_albums albums
        on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      join library.series_tree_albums stored
        on stored.library_id = albums.library_id and stored.album_id = albums.id
      where decisions.release_group_mbid = new.mbid
    loop perform library.mark_series_tree_album_dirty(selected.library_id, selected.album_id); end loop;
  else
    for selected in
      select distinct stored.library_id, stored.album_id
      from library.local_album_musicbrainz_releases decisions
      join library.local_albums albums
        on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      join library.series_tree_albums stored
        on stored.library_id = albums.library_id and stored.album_id = albums.id
      where decisions.release_mbid = new.mbid
    loop perform library.mark_series_tree_album_dirty(selected.library_id, selected.album_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.mark_series_tree_release_dates() from public;

drop trigger if exists release_group_dates_series_tree_dirty on integration.musicbrainz_release_groups;
create trigger release_group_dates_series_tree_dirty
  after update of first_release_date on integration.musicbrainz_release_groups
  for each row when (old.first_release_date is distinct from new.first_release_date)
  execute function library.mark_series_tree_release_dates();
drop trigger if exists release_dates_series_tree_dirty on integration.musicbrainz_releases;
create trigger release_dates_series_tree_dirty
  after update of release_date on integration.musicbrainz_releases
  for each row when (old.release_date is distinct from new.release_date)
  execute function library.mark_series_tree_release_dates();

create table if not exists library.series_tree_revisions (
  library_id bigint not null references library.libraries(id) on delete cascade,
  series_mbid uuid not null,
  revision bigint not null default 1,
  primary key (library_id, series_mbid)
);
comment on table library.series_tree_revisions is
  'How often each series'' albums or their order changed, for the pages of its gallery; derived output only.';
insert into library.series_tree_revisions (library_id, series_mbid)
select distinct library_id, series_mbid from library.series_tree_counts
on conflict do nothing;

create or replace function library.count_series_tree_change()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'DELETE' then
    -- Its row is there since the album came; a deleted library takes both.
    update library.series_tree_revisions revisions set revision = revisions.revision + 1
    from (select distinct library_id, series_mbid from changed_rows) changed
    where revisions.library_id = changed.library_id and revisions.series_mbid = changed.series_mbid;
  else
    insert into library.series_tree_revisions (library_id, series_mbid)
    select distinct library_id, series_mbid from changed_rows order by library_id, series_mbid
    on conflict (library_id, series_mbid) do update set revision = library.series_tree_revisions.revision + 1;
  end if;
  return null;
end $$;
revoke all on function library.count_series_tree_change() from public;

-- The evaluator writes only a row that changed (categories or place), so every written row is a change.
drop trigger if exists series_tree_albums_inserted on library.series_tree_albums;
create trigger series_tree_albums_inserted after insert on library.series_tree_albums
  referencing new table as changed_rows for each statement execute function library.count_series_tree_change();
drop trigger if exists series_tree_albums_updated on library.series_tree_albums;
create trigger series_tree_albums_updated after update on library.series_tree_albums
  referencing new table as changed_rows for each statement execute function library.count_series_tree_change();
drop trigger if exists series_tree_albums_deleted on library.series_tree_albums;
create trigger series_tree_albums_deleted after delete on library.series_tree_albums
  referencing old table as changed_rows for each statement execute function library.count_series_tree_change();

revoke all on table library.series_tree_revisions from public;
do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.series_tree_revisions to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.series_tree_revisions to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.series_tree_revisions to album_haven_migrator;
  end if;
end $privileges$;
