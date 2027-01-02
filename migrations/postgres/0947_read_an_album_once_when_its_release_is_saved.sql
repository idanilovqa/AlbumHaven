-- depends on: 0398_create_series_tree_projection.sql
-- depends on: 0455_compare_richer_discogs_titles.sql
-- depends on: 0495_mark_series_only_for_albums_that_can_have_one.sql
-- depends on: 0770_skip_separation_queries_that_queue_nothing.sql
-- depends on: 0933_look_for_other_editions_once_per_statement_of_new_albums.sql
-- depends on: 0945_let_separation_marks_never_wait.sql
-- A release and an artist saved for one album read that album once for each trigger, and some rows many times over.
-- The albums marked for each reader are the same; only how often they are read changes.
--
-- 1. capture_relation_album_statement (0495) marked an album once for each side of a changed row and for each song of
--    a statement. Now once.
-- 2. A waiting separation family is found by one mark of each album. Since 0945 an album has a mark for each
--    transaction that changed it, and all of them were read.
-- 3. An album's artist identity finds its family by the album key it holds, not by reading the album three times first.
-- 4. A new release decision marks its album for the comparison, the series tree and Problematic Files from one read of
--    the album. 0933's search for another edition at a new decision is gone: it could only mark the album for the
--    comparison, which every new decision does already.
--
-- Rollback: re-run 0495's capture_relation_album_statement and 0945's wake_album_separation_families; point the three
-- local_album_artist_identities_separation_due triggers at capture_album_separation_changes; restore 0260's
-- musicbrainz_correction_decision_change, 0398's musicbrainz_releases_series_tree_dirty, 0434's
-- local_album_musicbrainz_releases_problematic_insert and 0933's local_album_releases_other_edition_added; then drop
-- local_album_releases_added and the three new functions.

create or replace function library.capture_relation_album_statement()
returns trigger language plpgsql security definer set search_path = pg_catalog
-- The one stored table read here, a file's track, is found by key (see library.mark_relation_album_dirty).
set enable_seqscan = off as $$
declare
  library_ids bigint[]; album_ids bigint[]; keys text[]; track_ids bigint[]; position integer;
begin
  if tg_table_name = 'local_albums' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(id), array_agg(album_key) into library_ids, album_ids, keys
      from relation_new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(id), array_agg(album_key) into library_ids, album_ids, keys
      from relation_old_rows;
    else
      select array_agg(side.library_id), array_agg(side.id), array_agg(side.album_key) into library_ids, album_ids, keys
      from relation_old_rows o join relation_new_rows n using (id),
        lateral (values (o.library_id, o.id, o.album_key), (n.library_id, n.id, n.album_key)) side(library_id, id, album_key)
      where (o.artist_id, o.album_key, o.title, o.release_year, o.cover_path, o.metadata)
        is distinct from (n.artist_id, n.album_key, n.title, n.release_year, n.cover_path, n.metadata);
    end if;
  elsif tg_table_name = 'local_tracks' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_old_rows;
    else
      select array_agg(side.library_id), array_agg(side.album_id) into library_ids, album_ids
      from relation_old_rows o join relation_new_rows n using (id),
        lateral (values (o.library_id, o.album_id), (n.library_id, n.album_id)) side(library_id, album_id)
      where (o.album_id, o.artist_id, o.title, o.disc_number, o.track_number, o.duration_seconds, o.metadata)
        is distinct from (n.album_id, n.artist_id, n.title, n.disc_number, n.track_number, n.duration_seconds, n.metadata);
    end if;
  elsif tg_table_name = 'local_track_files' then
    -- Inserts and deletes only (updates: 0321). A file whose track is already gone names no album, as before.
    if tg_op = 'INSERT' then
      select array_agg(distinct track_id) into track_ids from relation_new_rows;
    else
      select array_agg(distinct track_id) into track_ids from relation_old_rows;
    end if;
    select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
    from library.local_tracks tracks where tracks.id = any(track_ids);
  elsif tg_table_name = 'local_album_featured_artists' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from relation_old_rows;
    else
      select array_agg(side.library_id), array_agg(side.album_id) into library_ids, album_ids
      from relation_old_rows o join relation_new_rows n using (id),
        lateral (values (o.library_id, o.album_id), (n.library_id, n.album_id)) side(library_id, album_id)
      where (o.album_id, o.artist_id, o.featured_kind, o.metadata->'relation_evidence_kind')
        is distinct from (n.album_id, n.artist_id, n.featured_kind, n.metadata->'relation_evidence_kind');
    end if;
  end if;
  if library_ids is null then return null; end if;
  if keys is null then keys := array_fill(null::text, array[cardinality(library_ids)]); end if;
  -- Once per album and key: both sides of a changed row, and all songs of one album, name the same one.
  select array_agg(changed.library_id), array_agg(changed.album_id), array_agg(changed.previous_key)
    into library_ids, album_ids, keys
  from (select distinct given.library_id, given.album_id, given.previous_key
        from unnest(library_ids, album_ids, keys) as given(library_id, album_id, previous_key)) changed;
  if cardinality(library_ids) > 8 then
    perform library.mark_relation_albums_dirty(library_ids, album_ids, keys);
  else
    for position in 1 .. cardinality(library_ids) loop
      perform library.mark_relation_album_dirty(library_ids[position], album_ids[position], keys[position]);
    end loop;
  end if;
  return null;
end $$;
revoke all on function library.capture_relation_album_statement() from public;

-- 0945's function, with one mark read for each album of the families.
create or replace function library.wake_album_separation_families(selected_library_ids bigint[],
                                                                  selected_album_ids bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  with families as (
    select distinct albums.library_id, split_part(albums.album_key, '::part::', 1) as base_key
    from unnest(selected_library_ids, selected_album_ids) as woken(library_id, album_id)
    join library.local_albums albums on albums.id = woken.album_id and albums.library_id = woken.library_id
  )
  insert into library.album_separation_due (library_id, album_id)
  select family.library_id, family.id
  from families
  join library.local_albums family
    on family.library_id = families.library_id and split_part(family.album_key, '::part::', 1) = families.base_key
  where (select true from library.album_separation_due due
         where due.library_id = family.library_id and due.album_id = family.id limit 1)
  on conflict (library_id, album_id, marked_xid) do update set waiting = false
    where library.album_separation_due.waiting;
$$;
revoke all on function library.wake_album_separation_families(bigint[], bigint[]) from public;

-- The same for albums given by key: each album of the families is read once. A key no album holds wakes nothing.
create or replace function library.wake_album_separation_families_by_key(selected_library_ids bigint[],
                                                                         selected_album_keys text[])
returns void language sql security definer set search_path = pg_catalog as $$
  with families as (
    select changed.library_id, split_part(changed.album_key, '::part::', 1) as base_key,
           array_agg(changed.album_key) as album_keys
    from unnest(selected_library_ids, selected_album_keys) as changed(library_id, album_key)
    group by 1, 2
  ), members as materialized (
    select families.library_id, families.base_key, family.id, family.album_key = any(families.album_keys) as changed
    from families
    cross join lateral (
      select albums.id, albums.album_key from library.local_albums albums
      where albums.library_id = families.library_id
        and split_part(albums.album_key, '::part::', 1) = families.base_key
      offset 0) family
  )
  insert into library.album_separation_due (library_id, album_id)
  select members.library_id, members.id
  from members
  where exists (select 1 from members named
                where named.changed and named.library_id = members.library_id and named.base_key = members.base_key)
    and (select true from library.album_separation_due due
         where due.library_id = members.library_id and due.album_id = members.id limit 1)
  on conflict (library_id, album_id, marked_xid) do update set waiting = false
    where library.album_separation_due.waiting;
$$;
revoke all on function library.wake_album_separation_families_by_key(bigint[], text[]) from public;

-- 0770's branch for artist identities: an identity matters to a family with parts, and decides whether MusicBrainz
-- compares the album at all, so a waiting family is decided again.
create or replace function library.capture_album_identity_separation()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_keys text[];
begin
  if tg_op = 'INSERT' then
    select array_agg(library_id), array_agg(album_key) into library_ids, album_keys from new_rows;
  elsif tg_op = 'DELETE' then
    select array_agg(library_id), array_agg(album_key) into library_ids, album_keys from old_rows;
  else
    select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
    from new_rows n join old_rows o on (o.library_id, o.album_key) = (n.library_id, n.album_key)
    cross join lateral (values (o.library_id, o.album_key), (n.library_id, n.album_key))
      as changed(library_id, album_key)
    where (o.artist_mbid, o.decision_source) is distinct from (n.artist_mbid, n.decision_source);
  end if;
  if library_ids is null then return null; end if;
  perform library.queue_album_separation_families(library_ids, album_keys, true);
  perform library.wake_album_separation_families_by_key(library_ids, album_keys);
  return null;
end $$;
revoke all on function library.capture_album_identity_separation() from public;

drop trigger if exists local_album_artist_identities_separation_due_insert on library.local_album_artist_identities;
create trigger local_album_artist_identities_separation_due_insert
  after insert on library.local_album_artist_identities
  referencing new table as new_rows
  for each statement execute function library.capture_album_identity_separation();
drop trigger if exists local_album_artist_identities_separation_due_update on library.local_album_artist_identities;
create trigger local_album_artist_identities_separation_due_update
  after update on library.local_album_artist_identities
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.capture_album_identity_separation();
drop trigger if exists local_album_artist_identities_separation_due_delete on library.local_album_artist_identities;
create trigger local_album_artist_identities_separation_due_delete
  after delete on library.local_album_artist_identities
  referencing old table as old_rows
  for each statement execute function library.capture_album_identity_separation();

-- What a new decision of an album marks it for: the comparison with its release always (0260), the series tree always
-- (0398), Problematic Files where a label reads the decision (0393). In album order, as every writer of these marks.
create or replace function library.capture_album_releases_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  with decided as materialized (
    select added.library_id, albums.id,
           library.musicbrainz_label_input('local_album_musicbrainz_releases', to_jsonb(added)) is not null as labelled
    from new_rows added
    cross join lateral (
      select keyed.id from library.local_albums keyed
      where keyed.library_id = added.library_id and keyed.album_key = added.album_key offset 0) albums
  ), compared as (
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select decided.id from decided
  ), series as (
    insert into library.series_tree_dirty_albums (library_id, album_id)
    select decided.library_id, decided.id from decided order by 1, 2
    on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
      where library.series_tree_dirty_albums.marked_xid is distinct from excluded.marked_xid
  )
  insert into library.problematic_index_dirty_albums (library_id, album_id)
  select decided.library_id, decided.id from decided where decided.labelled order by 1, 2
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
    where library.problematic_index_dirty_albums.marked_xid is distinct from excluded.marked_xid;
  return null;
end $$;
revoke all on function library.capture_album_releases_added() from public;

drop trigger if exists local_album_releases_other_edition_added on library.local_album_musicbrainz_releases;
drop function if exists library.capture_local_edition_releases_added();
drop trigger if exists local_album_musicbrainz_releases_problematic_insert on library.local_album_musicbrainz_releases;
drop trigger if exists musicbrainz_correction_decision_change on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_decision_change
  after delete on library.local_album_musicbrainz_releases
  for each row execute function library.mark_musicbrainz_correction_album();
drop trigger if exists musicbrainz_releases_series_tree_dirty on library.local_album_musicbrainz_releases;
create trigger musicbrainz_releases_series_tree_dirty
  after update or delete on library.local_album_musicbrainz_releases
  for each row execute function library.capture_series_tree_changes();
drop trigger if exists local_album_releases_added on library.local_album_musicbrainz_releases;
create trigger local_album_releases_added
  after insert on library.local_album_musicbrainz_releases
  referencing new table as new_rows
  for each statement execute function library.capture_album_releases_added();
