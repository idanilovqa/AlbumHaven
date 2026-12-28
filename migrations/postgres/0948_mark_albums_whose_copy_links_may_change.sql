-- depends on: 0945_let_separation_marks_never_wait.sql
-- library.copy_link_marks: the albums whose copy links (music_app/services/copy_folder_links.py) may change. A
-- publication worked out the links of every album it published, so an album whose cover or rating changed compared
-- all its songs with their copies again. Now only a change of what a link is found by marks its album, in the
-- statement that makes the change:
--   a track's album, title, disc, number or length, or a track added or deleted;
--   a track file's track, folder, missing state or its loose-track label, or a file added or deleted;
--   an album's title, key, year, artist, album artist or stray-copy link, or an album deleted;
--   the name of an artist, for the artist's albums without an album artist of their own.
-- The link itself (metadata.incomplete_copy_of) marks nothing.
--
-- The publication that works out the links of a marked album deletes exactly the marks it read, in its own
-- transaction: an interrupted one leaves them. One mark for each album and transaction, so no writer waits for another.
--
-- Additive. The only rows written here are the albums that wait in the relation journal at this moment: what changed
-- in them is not known, so their links are worked out once more, as before this file.
-- Rollback: drop the four capture triggers, library.capture_copy_link_changes() and library.copy_link_marks.

create table if not exists library.copy_link_marks (
  library_id bigint not null references library.libraries(id) on delete cascade,
  -- No foreign key: a deleted album is marked too.
  album_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  primary key (library_id, album_id, marked_xid)
);

comment on table library.copy_link_marks is
  'Albums whose copy links may change; written by triggers, deleted by the publication that works the links out.';

create or replace function library.capture_copy_link_changes()
returns trigger language plpgsql security definer
-- Planned at each call: the changed rows of that statement decide the plan, never an earlier one's.
set search_path = pg_catalog set plan_cache_mode = force_custom_plan as $$
declare
  library_ids bigint[];
  album_ids bigint[];
begin
  if tg_table_name = 'local_tracks' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from old_rows;
    else
      select array_agg(changed.library_id), array_agg(changed.album_id) into library_ids, album_ids
      from new_rows n join old_rows o on o.id = n.id
      cross join lateral (values (o.library_id, o.album_id), (n.library_id, n.album_id)) as changed(library_id, album_id)
      where (o.album_id, o.title, o.disc_number, o.track_number, o.duration_seconds)
            is distinct from (n.album_id, n.title, n.disc_number, n.track_number, n.duration_seconds);
    end if;
  elsif tg_table_name = 'local_track_files' then
    -- Each file's track by its key.
    if tg_op = 'INSERT' then
      select array_agg(held.library_id), array_agg(held.album_id) into library_ids, album_ids
      from new_rows n cross join lateral (
        select tracks.library_id, tracks.album_id from library.local_tracks tracks where tracks.id = n.track_id offset 0) held;
    elsif tg_op = 'DELETE' then
      select array_agg(held.library_id), array_agg(held.album_id) into library_ids, album_ids
      from old_rows o cross join lateral (
        select tracks.library_id, tracks.album_id from library.local_tracks tracks where tracks.id = o.track_id offset 0) held;
    else
      select array_agg(held.library_id), array_agg(held.album_id) into library_ids, album_ids
      from new_rows n join old_rows o on o.id = n.id
      cross join lateral (values (o.track_id), (n.track_id)) as changed(track_id)
      cross join lateral (
        select tracks.library_id, tracks.album_id from library.local_tracks tracks
        where tracks.id = changed.track_id offset 0) held
      where (o.track_id, o.library_root_id, o.private_path, o.scan_cache_stale,
             o.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}')
            is distinct from (n.track_id, n.library_root_id, n.private_path, n.scan_cache_stale,
             n.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}');
    end if;
  elsif tg_table_name = 'local_albums' then
    -- An album added has no track yet: the tracks it gets mark it.
    if tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(id) into library_ids, album_ids from old_rows;
    else
      select array_agg(n.library_id), array_agg(n.id) into library_ids, album_ids
      from new_rows n join old_rows o on o.id = n.id
      where (o.title, o.album_key, o.release_year, o.artist_id, o.metadata ->> 'album_artist',
             o.metadata ? 'stray_duplicate_of')
            is distinct from (n.title, n.album_key, n.release_year, n.artist_id, n.metadata ->> 'album_artist',
             n.metadata ? 'stray_duplicate_of');
    end if;
  else
    select array_agg(held.library_id), array_agg(held.id) into library_ids, album_ids
    from new_rows n join old_rows o on o.id = n.id
    cross join lateral (
      select albums.library_id, albums.id from library.local_albums albums
      where albums.artist_id = n.id and coalesce(albums.metadata ->> 'album_artist', '') = '' offset 0) held
    where o.name is distinct from n.name;
  end if;
  if album_ids is not null then
    insert into library.copy_link_marks (library_id, album_id)
    select distinct changed.library_id, changed.album_id
    from unnest(library_ids, album_ids) as changed(library_id, album_id)
    where changed.album_id is not null
    on conflict (library_id, album_id, marked_xid) do nothing;
  end if;
  return null;
end $$;

do $triggers$
declare
  target record;
  event text;
begin
  for target in select * from (values
      ('local_tracks', array['INSERT', 'UPDATE', 'DELETE']),
      ('local_track_files', array['INSERT', 'UPDATE', 'DELETE']),
      ('local_albums', array['UPDATE', 'DELETE']),
      ('local_artists', array['UPDATE'])) as targets(table_name, events)
  loop
    foreach event in array target.events loop
      execute format('drop trigger if exists %I on library.%I',
                     target.table_name || '_copy_links_' || lower(event), target.table_name);
      execute format('create trigger %I after %s on library.%I referencing %s for each statement'
                     ' execute function library.capture_copy_link_changes()',
                     target.table_name || '_copy_links_' || lower(event), event, target.table_name,
                     case event when 'INSERT' then 'new table as new_rows'
                                when 'DELETE' then 'old table as old_rows'
                                else 'old table as old_rows new table as new_rows' end);
    end loop;
  end loop;
end $triggers$;

insert into library.copy_link_marks (library_id, album_id)
select waiting.library_id, waiting.album_id from library.local_relation_dirty_albums waiting where waiting.album_id > 0
on conflict (library_id, album_id, marked_xid) do nothing;

revoke all on table library.copy_link_marks from public;
revoke all on function library.capture_copy_link_changes() from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.copy_link_marks to album_haven_app;
    -- The replay journals the albums a worked-out link names (0941's function, as the triggers call it).
    grant execute on function library.mark_relation_albums_dirty(bigint[], bigint[], text[]) to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.copy_link_marks to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.copy_link_marks to album_haven_migrator;
  end if;
end $privileges$;
