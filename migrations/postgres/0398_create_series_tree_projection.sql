-- depends on: 0396_create_musicbrainz_track_order_backfill.sql
-- MusicBrainz Delivery 2, S6 (owner 2026-12-14, "Series speed"): the Series tree reads a persisted
-- projection instead of every series' albums and tracks on each open. It is derived output only:
-- rows are rebuilt from library data and never read back as user intent.
--
-- 1. series_tree_albums: one row per visible local album (not a stray copy, with an eligible
--    track) and each MusicBrainz series it belongs to through its decision, with the album's
--    category set (its root's primary category and categories; empty: uncategorized). Hidden
--    series keep their rows; the read leaves them out, so a series' kind or name needs no mark.
-- 2. series_tree_counts: albums per series and category set, kept by a trigger on (1), so the
--    tree is one read of a library's counts.
-- 3. series_tree_dirty_albums: albums whose rows may have changed. The relation journal function
--    marks them for every album, track, file, root and exception-override change, and the
--    triggers below for MusicBrainz decisions and series links. A mark is cleared only by the
--    evaluator that read it (marked_xid).
-- 4. series_tree_backfill: the one-time keyed backfill over the album decisions: cursor, progress
--    and, once completed_at is set for the current builder version, the completion marker.

create table if not exists library.series_tree_albums (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null references library.local_albums(id) on delete cascade,
  series_mbid uuid not null,
  categories text[] not null,
  primary key (library_id, album_id, series_mbid)
);
create index if not exists series_tree_albums_series_idx
  on library.series_tree_albums (library_id, series_mbid);

create table if not exists library.series_tree_counts (
  library_id bigint not null references library.libraries(id) on delete cascade,
  series_mbid uuid not null,
  categories text[] not null,
  album_count bigint not null check (album_count > 0),
  primary key (library_id, series_mbid, categories)
);

create table if not exists library.series_tree_dirty_albums (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  primary key (library_id, album_id)
);

create table if not exists library.series_tree_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  builder_version text not null,
  total_albums bigint not null check (total_albums >= 0),
  checked_albums bigint not null default 0 check (checked_albums >= 0),
  after_album_key text,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.series_tree_albums is
  'Each visible local album and the MusicBrainz series it belongs to, for the Series tree; derived output only.';
comment on table library.series_tree_counts is
  'Albums per series and category set, kept by series_tree_albums'' trigger; the Series tree reads it.';
comment on table library.series_tree_backfill is
  'The one-time Series tree backfill per builder version: cursor, progress and completion marker.';

create or replace function library.count_series_tree_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op in ('DELETE', 'UPDATE') then
    delete from library.series_tree_counts
      where library_id = old.library_id and series_mbid = old.series_mbid and categories = old.categories
        and album_count = 1;
    if not found then
      update library.series_tree_counts set album_count = album_count - 1
        where library_id = old.library_id and series_mbid = old.series_mbid and categories = old.categories;
    end if;
  end if;
  if tg_op in ('INSERT', 'UPDATE') then
    insert into library.series_tree_counts (library_id, series_mbid, categories, album_count)
      values (new.library_id, new.series_mbid, new.categories, 1)
      on conflict (library_id, series_mbid, categories)
      do update set album_count = library.series_tree_counts.album_count + 1;
  end if;
  return null;
end $$;

drop trigger if exists series_tree_albums_count on library.series_tree_albums;
create trigger series_tree_albums_count
  after insert or delete or update of series_mbid, categories on library.series_tree_albums
  for each row execute function library.count_series_tree_album();

create or replace function library.mark_series_tree_album_dirty(selected_library_id bigint, selected_album_id bigint)
returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.series_tree_dirty_albums (library_id, album_id)
  select selected_library_id, selected_album_id
  where selected_library_id is not null and selected_album_id is not null and selected_album_id <> 0
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
    where library.series_tree_dirty_albums.marked_xid is distinct from excluded.marked_xid;
$$;

-- 0188's body with the Series tree mark beside the Problematic Files one (before its early return).
create or replace function library.mark_relation_album_dirty(
  selected_library_id bigint, selected_album_id bigint, previous_key text default null
) returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_problematic_album_dirty(selected_library_id, selected_album_id);
  perform library.mark_series_tree_album_dirty(selected_library_id, selected_album_id);
  update library.local_relation_dirty_albums dirty
    set album_keys=array(select distinct key from unnest(dirty.album_keys || array[previous_key,
      (select albums.album_key from library.local_albums albums
        where albums.library_id=selected_library_id and albums.id=selected_album_id)]) key
      where key is not null)
    where dirty.library_id=selected_library_id and dirty.album_id=coalesce(selected_album_id,0)
      and dirty.first_gallery_generation is not null;
  if found then return; end if;
  insert into library.local_relation_dirty_albums
    (library_id,album_id,album_keys,first_inventory_revision,first_gallery_generation)
  -- Zero explicitly journals detached-track changes; it never represents an album.
  select libraries.id,coalesce(selected_album_id,0),
    array(select distinct key from unnest(array[previous_key,albums.album_key]) key where key is not null),
    coalesce(nullif(libraries.metadata->>'inventory_mutation_revision','')::bigint,0),
    state.generation - case when state.last_invalidation_xid=pg_current_xact_id() then 1 else 0 end
  from library.libraries
  left join library.local_albums albums on albums.library_id=libraries.id and albums.id=selected_album_id
  left join library.gallery_projection_state state on state.library_id=libraries.id
  where libraries.id=selected_library_id
  on conflict(library_id,album_id) do update set
    album_keys=array(select distinct key from unnest(library.local_relation_dirty_albums.album_keys || excluded.album_keys) key),
    first_inventory_revision=least(library.local_relation_dirty_albums.first_inventory_revision,excluded.first_inventory_revision),
    first_gallery_generation=least(library.local_relation_dirty_albums.first_gallery_generation,excluded.first_gallery_generation);
end $$;

-- An album's decision names its series (through its release group, or its certain release); a
-- series lookup replaces the links of one release group or release, which marks the albums decided
-- on it (by the decisions' release group and release indexes).
create or replace function library.capture_series_tree_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_table_name = 'local_album_musicbrainz_releases' then
    if tg_op = 'UPDATE' and (old.library_id, old.album_key, old.state, old.release_group_mbid, old.release_mbid)
      is not distinct from (new.library_id, new.album_key, new.state, new.release_group_mbid, new.release_mbid)
    then return null; end if;
    for selected in select albums.library_id, albums.id from library.local_albums albums
      where (tg_op <> 'INSERT' and albums.library_id = old.library_id and albums.album_key = old.album_key)
         or (tg_op <> 'DELETE' and albums.library_id = new.library_id and albums.album_key = new.album_key)
    loop perform library.mark_series_tree_album_dirty(selected.library_id, selected.id); end loop;
  elsif tg_table_name = 'musicbrainz_release_group_series' then
    for selected in select albums.library_id, albums.id from library.local_album_musicbrainz_releases decisions
      join library.local_albums albums on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      where (tg_op <> 'INSERT' and decisions.release_group_mbid = old.release_group_mbid)
         or (tg_op <> 'DELETE' and decisions.release_group_mbid = new.release_group_mbid)
    loop perform library.mark_series_tree_album_dirty(selected.library_id, selected.id); end loop;
  else
    for selected in select albums.library_id, albums.id from library.local_album_musicbrainz_releases decisions
      join library.local_albums albums on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      where (tg_op <> 'INSERT' and decisions.release_mbid = old.release_mbid)
         or (tg_op <> 'DELETE' and decisions.release_mbid = new.release_mbid)
    loop perform library.mark_series_tree_album_dirty(selected.library_id, selected.id); end loop;
  end if;
  return null;
end $$;

drop trigger if exists musicbrainz_releases_series_tree_dirty on library.local_album_musicbrainz_releases;
create trigger musicbrainz_releases_series_tree_dirty
  after insert or update or delete on library.local_album_musicbrainz_releases
  for each row execute function library.capture_series_tree_changes();
drop trigger if exists release_group_series_tree_dirty on integration.musicbrainz_release_group_series;
create trigger release_group_series_tree_dirty
  after insert or update or delete on integration.musicbrainz_release_group_series
  for each row execute function library.capture_series_tree_changes();
drop trigger if exists release_series_tree_dirty on integration.musicbrainz_release_series;
create trigger release_series_tree_dirty
  after insert or update or delete on integration.musicbrainz_release_series
  for each row execute function library.capture_series_tree_changes();

revoke all on table library.series_tree_albums, library.series_tree_counts, library.series_tree_dirty_albums,
  library.series_tree_backfill from public;
revoke all on function library.mark_series_tree_album_dirty(bigint, bigint) from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.series_tree_albums, library.series_tree_counts,
      library.series_tree_dirty_albums, library.series_tree_backfill to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.series_tree_albums, library.series_tree_counts,
      library.series_tree_dirty_albums, library.series_tree_backfill to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.series_tree_albums, library.series_tree_counts,
      library.series_tree_dirty_albums, library.series_tree_backfill to album_haven_migrator;
  end if;
end $privileges$;
