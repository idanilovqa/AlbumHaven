-- depends on: 0620_create_musicbrainz_artist_family.sql
-- depends on: 0530_create_album_discogs_editions.sql
-- depends on: 0357_mark_albums_on_artist_family_link_changes.sql
-- The duplicate check for copies under related album artists follows the Artist Family the Gallery shows: links
-- made by hand, MusicBrainz relationships and what Discogs adds, no longer links guessed from folders.
--
-- The enrichment worker keeps the derived links between artists of the library in
-- library.local_artist_family_links_current, as source musicbrainz_family or discogs_family, one artist at a time.
-- library.artist_family_link_queue says for whom: triggers add each artist whose family a change can alter, by key.
-- The two functions of 0356 and 0357 are unchanged but for the folder links they now leave out.
create table if not exists library.artist_family_link_queue (
  -- One row per change, never updated: a change made while the worker works the artist out adds its own.
  id bigint generated always as identity primary key,
  library_id bigint not null,
  local_artist_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id()
);
create index if not exists artist_family_link_queue_artist_idx
  on library.artist_family_link_queue (library_id, local_artist_id);

create or replace function library.queue_artist_family_links(selected_library_id bigint, artist_ids bigint[])
returns void language sql set search_path = pg_catalog as $$
  insert into library.artist_family_link_queue (library_id, local_artist_id)
  select distinct selected_library_id, changed.id from unnest(artist_ids) as changed(id)
  where changed.id is not null and not exists (
    select 1 from library.artist_family_link_queue queued
    where queued.library_id = selected_library_id and queued.local_artist_id = changed.id
      and queued.marked_xid = pg_current_xact_id());
$$;

-- The given MusicBrainz artists under every id MusicBrainz merged into theirs, or theirs into.
create or replace function library.musicbrainz_family_ids(mbids uuid[])
returns uuid[] language sql stable set search_path = pg_catalog as $$
  with current_ids as (
    select coalesce(stored.merged_into, given.mbid) as mbid from unnest(mbids) as given(mbid)
    left join integration.musicbrainz_family_artists stored on stored.mbid = given.mbid
    where given.mbid is not null
  )
  select coalesce(array_agg(found.mbid), '{}'::uuid[]) from (
    select mbid from current_ids
    union select mbid from unnest(mbids) as given(mbid) where mbid is not null
    union select merged.mbid from current_ids
      join integration.musicbrainz_family_artists merged on merged.merged_into = current_ids.mbid
  ) found;
$$;

-- The artists of the library whose family can name one of the given MusicBrainz artists: itself, whose page names
-- it, and whose page names someone (a member) whose page names it. Three lookups by related_mbid's index.
create or replace function library.queue_musicbrainz_family_links(mbids uuid[])
returns void language plpgsql set search_path = pg_catalog as $$
declare
  reached uuid[] := library.musicbrainz_family_ids(mbids);
  selected record;
begin
  if reached = '{}' then
    return;
  end if;
  for step in 1..2 loop
    reached := library.musicbrainz_family_ids(array(
      select unnest(reached) union
      select stored.artist_mbid from integration.musicbrainz_artist_relationships stored
      where stored.related_mbid = any(reached)));
  end loop;
  for selected in
    select matches.library_id, array_agg(matches.local_artist_id) as artist_ids
    from library.libraries libraries
    join library.local_artist_musicbrainz_matches matches on matches.library_id = libraries.id
    where matches.artist_mbid = any(reached) and matches.state = 'matched'
    group by matches.library_id
  loop
    perform library.queue_artist_family_links(selected.library_id, selected.artist_ids);
  end loop;
end;
$$;

-- The same for Discogs: itself, and whom its page or their page relates to it.
create or replace function library.queue_discogs_family_links(discogs_ids bigint[])
returns void language plpgsql set search_path = pg_catalog as $$
declare
  selected record;
begin
  for selected in
    select identities.library_id, array_agg(identities.local_artist_id) as artist_ids
    from library.libraries libraries
    join library.local_artist_discogs_identities identities on identities.library_id = libraries.id
    where identities.state = 'found' and identities.discogs_artist_id = any(array(
      select unnest(discogs_ids)
      union select stored.related_discogs_artist_id from integration.discogs_artist_relationships stored
        where stored.discogs_artist_id = any(discogs_ids)
      union select stored.discogs_artist_id from integration.discogs_artist_relationships stored
        where stored.related_discogs_artist_id = any(discogs_ids)
      -- Discogs lists an alias on both pages.
      union select (alias.value ->> 'id')::bigint from integration.discogs_artists artist
        cross join lateral jsonb_array_elements(artist.aliases) as alias(value)
        where artist.id = any(discogs_ids) and alias.value ->> 'id' ~ '^[1-9][0-9]{0,17}$'))
    group by identities.library_id
  loop
    perform library.queue_artist_family_links(selected.library_id, selected.artist_ids);
  end loop;
end;
$$;

create or replace function library.artist_family_link_source_changed()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_artist_musicbrainz_matches' then
    if TG_OP = 'UPDATE' and (old.state, old.artist_mbid) is not distinct from (new.state, new.artist_mbid) then
      return null;
    elsif TG_OP = 'INSERT' and new.state = 'pending' then
      return null;  -- Has no family yet, as before.
    end if;
    if TG_OP <> 'INSERT' then
      perform library.queue_artist_family_links(old.library_id, array[old.local_artist_id]);
      perform library.queue_musicbrainz_family_links(array[old.artist_mbid]);
    end if;
    if TG_OP <> 'DELETE' then
      perform library.queue_artist_family_links(new.library_id, array[new.local_artist_id]);
      perform library.queue_musicbrainz_family_links(array[new.artist_mbid]);
    end if;
  elsif TG_TABLE_NAME = 'musicbrainz_family_artists' then
    perform library.queue_musicbrainz_family_links(array[new.mbid]);
  elsif TG_TABLE_NAME = 'local_artist_discogs_identities' then
    -- A check that confirms the same identity writes the same values again.
    if TG_OP = 'UPDATE' and (old.state, old.discogs_artist_id, old.certainty_tier)
        is not distinct from (new.state, new.discogs_artist_id, new.certainty_tier) then
      return null;
    end if;
    if TG_OP <> 'INSERT' then
      perform library.queue_artist_family_links(old.library_id, array[old.local_artist_id]);
      perform library.queue_discogs_family_links(array[old.discogs_artist_id]);
    end if;
    if TG_OP <> 'DELETE' then
      perform library.queue_artist_family_links(new.library_id, array[new.local_artist_id]);
      perform library.queue_discogs_family_links(array[new.discogs_artist_id]);
    end if;
  elsif TG_TABLE_NAME = 'discogs_artists' then
    perform library.queue_discogs_family_links(array[old.id]);
  end if;
  return null;
end;
$$;

-- What a Discogs page lists changes many rows at once: both ends of the changed ones, in one lookup.
create or replace function library.discogs_family_relationships_changed()
returns trigger language plpgsql set search_path = pg_catalog as $$
declare
  changed bigint[];
begin
  if TG_OP = 'INSERT' then
    select array_agg(distinct ends.id) into changed from new_relationships as listed
      cross join lateral (values (listed.discogs_artist_id), (listed.related_discogs_artist_id)) as ends(id);
  elsif TG_OP = 'DELETE' then
    select array_agg(distinct ends.id) into changed from old_relationships as listed
      cross join lateral (values (listed.discogs_artist_id), (listed.related_discogs_artist_id)) as ends(id);
  else
    select array_agg(distinct ends.id) into changed from new_relationships as listed
      join old_relationships as before using (discogs_artist_id, kind, related_discogs_artist_id)
      cross join lateral (values (listed.discogs_artist_id), (listed.related_discogs_artist_id)) as ends(id)
      where before.active is distinct from listed.active;
  end if;
  if changed is not null then
    perform library.queue_discogs_family_links(changed);
  end if;
  return null;
end;
$$;

revoke all on function library.queue_artist_family_links(bigint, bigint[]), library.musicbrainz_family_ids(uuid[]),
  library.queue_musicbrainz_family_links(uuid[]), library.queue_discogs_family_links(bigint[]),
  library.artist_family_link_source_changed(), library.discogs_family_relationships_changed() from public;

drop trigger if exists artist_family_links_match on library.local_artist_musicbrainz_matches;
create trigger artist_family_links_match
  after insert or delete or update of state, artist_mbid on library.local_artist_musicbrainz_matches
  for each row execute function library.artist_family_link_source_changed();
-- A page read again may name others; what it is called or which Discogs artist it is may have changed too.
drop trigger if exists artist_family_links_page on integration.musicbrainz_family_artists;
create trigger artist_family_links_page
  after insert or update of read_at, merged_into on integration.musicbrainz_family_artists
  for each row when (new.read_at is not null or new.merged_into is not null)
  execute function library.artist_family_link_source_changed();
drop trigger if exists artist_family_links_discogs on library.local_artist_discogs_identities;
create trigger artist_family_links_discogs
  after insert or delete or update of state, discogs_artist_id, certainty_tier
  on library.local_artist_discogs_identities
  for each row execute function library.artist_family_link_source_changed();
drop trigger if exists artist_family_links_discogs_aliases on integration.discogs_artists;
create trigger artist_family_links_discogs_aliases
  after update of aliases on integration.discogs_artists
  for each row when (old.aliases is distinct from new.aliases)
  execute function library.artist_family_link_source_changed();
drop trigger if exists artist_family_links_discogs_insert on integration.discogs_artist_relationships;
create trigger artist_family_links_discogs_insert
  after insert on integration.discogs_artist_relationships referencing new table as new_relationships
  for each statement execute function library.discogs_family_relationships_changed();
drop trigger if exists artist_family_links_discogs_update on integration.discogs_artist_relationships;
create trigger artist_family_links_discogs_update
  after update on integration.discogs_artist_relationships
  referencing old table as old_relationships new table as new_relationships
  for each statement execute function library.discogs_family_relationships_changed();
drop trigger if exists artist_family_links_discogs_delete on integration.discogs_artist_relationships;
create trigger artist_family_links_discogs_delete
  after delete on integration.discogs_artist_relationships referencing old table as old_relationships
  for each statement execute function library.discogs_family_relationships_changed();

create or replace function library.retire_confirmed_duplicate_copy_files(
  expected_library_id bigint, selected_generations jsonb, survivor_generations jsonb
) returns setof bigint
language plpgsql
security definer
set search_path = pg_catalog, library
as $$
begin
  if jsonb_typeof(selected_generations) is distinct from 'array'
     or jsonb_typeof(survivor_generations) is distinct from 'array' then
    return;
  end if;
  if jsonb_array_length(selected_generations) = 0
     or jsonb_array_length(survivor_generations) = 0 then
    return;
  end if;
  perform pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'));
  return query
  with expected as materialized (
    select source.selected, generation.*
    from (values (true, selected_generations), (false, survivor_generations))
      as source(selected, generations)
    cross join lateral jsonb_to_recordset(source.generations) generation(
      id bigint, track_id bigint, library_root_id bigint, file_size_bytes bigint,
      modified_at timestamptz, last_seen_at timestamptz)
  ), matched as materialized (
    select files.id, expected.selected, albums.artist_id,
           coalesce(library.duplicate_identity_text(
             coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name, '')), '') as release_artist,
           coalesce(library.duplicate_identity_text(albums.title), '') as release_title,
           coalesce(library.duplicate_identity_text(files.metadata #>> '{scan_cache,file_entry,artist}'), '')
             as track_artist
    from expected
    join library.local_track_files files
      on files.id = expected.id and files.track_id = expected.track_id
     and files.library_root_id = expected.library_root_id
     and files.file_size_bytes = expected.file_size_bytes
     and files.modified_at = expected.modified_at and files.last_seen_at = expected.last_seen_at
     and files.scan_cache_stale is false
     and files.metadata #>> '{scan_cache,source}' = 'runtime_scan_cache'
    join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = expected_library_id
    join library.local_albums albums on albums.id = tracks.album_id and albums.library_id = expected_library_id
    join library.library_roots roots on roots.id = files.library_root_id
      and roots.library_id = expected_library_id and roots.is_active
    join library.libraries libraries on libraries.id = expected_library_id
      and libraries.name = 'Local Library' and libraries.library_kind = 'local'
    join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
      and owners.owner_key = 'local-bootstrap-owner'
    left join library.local_artists artists on artists.id = albums.artist_id and artists.library_id = expected_library_id
    order by files.id
    for update of files, tracks, albums, roots
  ), release_artists as materialized (
    select release_artist,
           case when count(distinct track_artist) = 1 then min(track_artist) end as track_artist,
           array_agg(distinct artist_id) filter (where artist_id is not null) as artist_ids
    from matched
    group by release_artist
  ), family_links as materialized (
    select links.artist_id, links.related_artist_id
    from library.local_artist_family_links_current links
    where links.artist_id in (select artist_id from matched)
      and links.source_family not in ('folder_derived_runtime', 'folder_derived_current_v11')
    union all
    select links.artist_id, links.related_artist_id
    from library.local_artist_family_links links
    where links.artist_id in (select artist_id from matched)
      and links.source_family not in ('folder_derived_runtime', 'folder_derived_current_v11')
  ), validated as (
    select count(*) = jsonb_array_length(selected_generations) + jsonb_array_length(survivor_generations)
       and count(distinct id) = count(*)
       and count(distinct release_title) = 1
       and bool_and(release_artist <> '' and release_title <> '')
       and not exists (
         select 1
         from release_artists left_side
         join release_artists right_side on left_side.release_artist < right_side.release_artist
         where left_side.track_artist is distinct from right_side.release_artist
           and right_side.track_artist is distinct from left_side.release_artist
           and not exists (
             select 1 from family_links
             where (family_links.artist_id = any(left_side.artist_ids)
                    and family_links.related_artist_id = any(right_side.artist_ids))
                or (family_links.artist_id = any(right_side.artist_ids)
                    and family_links.related_artist_id = any(left_side.artist_ids))
           )
       ) as ready
    from matched
  )
  delete from library.local_track_files files
  using matched, validated
  where validated.ready and matched.selected and files.id = matched.id
  returning files.id;
end;
$$;

create or replace function library.capture_artist_family_link_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'UPDATE' and (old.library_id, old.artist_id, old.related_artist_id, old.source_family)
    is not distinct from (new.library_id, new.artist_id, new.related_artist_id, new.source_family) then
    return null;
  end if;
  -- One keyed statement per side of the change: both artists' albums by artist id, each title folded once, and
  -- only the titles both artists hold are marked.
  if tg_op <> 'INSERT' and old.source_family not in ('folder_derived_runtime', 'folder_derived_current_v11') then
    perform library.mark_problematic_album_dirty(old.library_id, titled.id)
    from (
      select albums.id, min(albums.artist_id) over same_title <> max(albums.artist_id) over same_title as shared
      from library.local_albums albums
      where albums.artist_id = any(array[old.artist_id, old.related_artist_id]) and albums.library_id = old.library_id
      window same_title as (partition by library.duplicate_identity_text(albums.title))
    ) titled
    where titled.shared;
  end if;
  if tg_op <> 'DELETE' and new.source_family not in ('folder_derived_runtime', 'folder_derived_current_v11') then
    perform library.mark_problematic_album_dirty(new.library_id, titled.id)
    from (
      select albums.id, min(albums.artist_id) over same_title <> max(albums.artist_id) over same_title as shared
      from library.local_albums albums
      where albums.artist_id = any(array[new.artist_id, new.related_artist_id]) and albums.library_id = new.library_id
      window same_title as (partition by library.duplicate_identity_text(albums.title))
    ) titled
    where titled.shared;
  end if;
  return null;
end $$;

-- The one-time part. Albums the folder links joined are checked again: the titles both linked artists hold.
insert into library.problematic_index_dirty_albums (library_id, album_id)
select distinct owned.library_id, both_sides.album_id
from library.local_artist_family_links_current links
join library.local_albums owned on owned.artist_id = links.artist_id and owned.library_id = links.library_id
join library.local_albums twin on twin.artist_id = links.related_artist_id and twin.library_id = links.library_id
  and library.duplicate_identity_text(twin.title) = library.duplicate_identity_text(owned.title)
cross join lateral (values (owned.id), (twin.id)) as both_sides(album_id)
where links.source_family = 'folder_derived_current_v11'
on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid;

-- Artists whose family is known already wait for the worker; every later one is queued when its page is read.
insert into library.artist_family_link_queue (library_id, local_artist_id)
select matches.library_id, matches.local_artist_id
from library.local_artist_musicbrainz_matches matches
join integration.musicbrainz_family_artists artist on artist.mbid = matches.artist_mbid
where matches.state = 'matched' and (artist.read_at is not null or artist.merged_into is not null)
union
select identities.library_id, identities.local_artist_id
from library.local_artist_discogs_identities identities
where identities.state = 'found' and identities.certainty_tier is null;

revoke all on table library.artist_family_link_queue from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.artist_family_link_queue to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, delete on table library.artist_family_link_queue to album_haven_app;
    grant execute on function library.queue_artist_family_links(bigint, bigint[]),
      library.musicbrainz_family_ids(uuid[]), library.queue_musicbrainz_family_links(uuid[]),
      library.queue_discogs_family_links(bigint[]) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, delete on table library.artist_family_link_queue to album_haven_migrator;
    grant execute on function library.queue_artist_family_links(bigint, bigint[]),
      library.musicbrainz_family_ids(uuid[]), library.queue_musicbrainz_family_links(uuid[]),
      library.queue_discogs_family_links(bigint[]) to album_haven_migrator;
  end if;
end $$;
