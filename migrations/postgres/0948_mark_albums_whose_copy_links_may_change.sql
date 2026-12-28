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
-- library.copy_link_before: what a changed album was found by before the change, which its rows no longer tell:
--   a song's title, disc, number and length, when one of them or its album changed or it was deleted (one row for each
--     song): other albums may hold copies of the song it was, and an album that has no link because two albums could be
--     its source names neither;
--   the folder a file left, moved or deleted, or that of a song left without an album (one row for each folder);
--   the artist an album left (one row for each album).
-- The first state in a transaction is kept. No insert writes here, so a scan's new songs cost nothing more.
--
-- The publication that works out the links of a marked album deletes exactly the marks it read, in its own
-- transaction: an interrupted one leaves them. One mark for each album and transaction, so no writer waits for another.
--
-- Additive. The only rows written here are the albums that wait in the relation journal at this moment: what changed
-- in them is not known, so their links are worked out once more, as before this file.
-- Rollback: drop the four capture triggers, library.capture_copy_link_changes(), library.copy_link_marks and
-- library.copy_link_before.

create table if not exists library.copy_link_marks (
  library_id bigint not null references library.libraries(id) on delete cascade,
  -- No foreign key: a deleted album is marked too.
  album_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  primary key (library_id, album_id, marked_xid)
);

comment on table library.copy_link_marks is
  'Albums whose copy links may change; written by triggers, deleted by the publication that works the links out.';

-- A row holds one kind: a song (track_id), a folder (library_root_id, folder_key) or an artist (artist_id).
create table if not exists library.copy_link_before (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  track_id bigint not null default 0,
  library_root_id bigint not null default 0,
  folder_key text not null default '',
  artist_id bigint not null default 0,
  title text,
  disc_number integer,
  track_number integer,
  duration_seconds numeric(12, 3),
  primary key (library_id, album_id, marked_xid, track_id, library_root_id, folder_key, artist_id)
);
-- The album of a file deleted with its song (below).
create index if not exists copy_link_before_track_idx on library.copy_link_before (track_id) where track_id > 0;

comment on table library.copy_link_before is
  'What marked albums were found by before their change; deleted by the publication that works their copy links out.';

-- Each insert asks for the library's row: a library's deletion deletes its rows after that one, and marks nothing.
create or replace function library.capture_copy_link_changes()
returns trigger language plpgsql security definer
-- Planned at each call: the changed rows of that statement decide the plan, never an earlier one's.
set search_path = pg_catalog set plan_cache_mode = force_custom_plan as $$
declare
  library_ids bigint[];
  album_ids bigint[];
  left_album boolean;
begin
  if tg_table_name = 'local_tracks' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from old_rows;
      insert into library.copy_link_before (library_id, album_id, track_id, title, disc_number, track_number, duration_seconds)
      select o.library_id, o.album_id, o.id, o.title, o.disc_number, o.track_number, o.duration_seconds
      from old_rows o where o.album_id is not null and exists (select 1 from library.libraries where id = o.library_id)
      on conflict do nothing;
    else
      select array_agg(changed.library_id), array_agg(changed.album_id), bool_or(n.album_id is null)
        into library_ids, album_ids, left_album
      from new_rows n join old_rows o on o.id = n.id
      cross join lateral (values (o.library_id, o.album_id), (n.library_id, n.album_id)) as changed(library_id, album_id)
      where (o.album_id, o.title, o.disc_number, o.track_number, o.duration_seconds)
            is distinct from (n.album_id, n.title, n.disc_number, n.track_number, n.duration_seconds);
      if album_ids is not null then
        insert into library.copy_link_before (library_id, album_id, track_id, title, disc_number, track_number, duration_seconds)
        select o.library_id, o.album_id, o.id, o.title, o.disc_number, o.track_number, o.duration_seconds
        from new_rows n join old_rows o on o.id = n.id
        where o.album_id is not null and exists (select 1 from library.libraries where id = o.library_id)
          and (o.album_id, o.title, o.disc_number, o.track_number, o.duration_seconds)
              is distinct from (n.album_id, n.title, n.disc_number, n.track_number, n.duration_seconds)
        on conflict do nothing;
      end if;
      if left_album then
        -- A song of no album is read with none, so the folder it still sits in is named here.
        insert into library.copy_link_before (library_id, album_id, library_root_id, folder_key)
        select distinct o.library_id, o.album_id, files.library_root_id, files.folder_key
        from new_rows n join old_rows o on o.id = n.id
        cross join lateral (
          select held.library_root_id, regexp_replace(case when library.local_path_style(held.private_path) = 'windows'
          then replace(library.local_path_key(held.private_path), chr(92), '/')
          else library.local_path_key(held.private_path) end, '/[^/]*$', '') as folder_key
          from library.local_track_files held where held.track_id = n.id offset 0) files
        where o.album_id is not null and n.album_id is null and exists (select 1 from library.libraries where id = o.library_id)
        on conflict do nothing;
      end if;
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
      -- A song deleted with its files is gone by now: its own trigger, which ran first, named its album.
      insert into library.copy_link_before (library_id, album_id, library_root_id, folder_key)
      select distinct held.library_id, held.album_id, o.library_root_id, regexp_replace(case when library.local_path_style(o.private_path) = 'windows'
          then replace(library.local_path_key(o.private_path), chr(92), '/')
          else library.local_path_key(o.private_path) end, '/[^/]*$', '')
      from old_rows o cross join lateral (
        select tracks.library_id, tracks.album_id from library.local_tracks tracks
        where tracks.id = o.track_id and tracks.album_id is not null
        union all
        select songs.library_id, songs.album_id from library.copy_link_before songs
        where songs.track_id = o.track_id and songs.track_id > 0 and songs.marked_xid = pg_current_xact_id() offset 0) held
      where exists (select 1 from library.libraries where id = held.library_id)
      on conflict do nothing;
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
      if album_ids is not null then
        insert into library.copy_link_before (library_id, album_id, library_root_id, folder_key)
        select distinct held.library_id, held.album_id, o.library_root_id, was.folder_key
        from new_rows n join old_rows o on o.id = n.id
        cross join lateral (select regexp_replace(case when library.local_path_style(o.private_path) = 'windows'
          then replace(library.local_path_key(o.private_path), chr(92), '/')
          else library.local_path_key(o.private_path) end, '/[^/]*$', '') as folder_key offset 0) was
        cross join lateral (
          select tracks.library_id, tracks.album_id from library.local_tracks tracks
          where tracks.id = o.track_id and tracks.album_id is not null offset 0) held
        where exists (select 1 from library.libraries where id = held.library_id)
          and (o.track_id, o.library_root_id, o.private_path) is distinct from (n.track_id, n.library_root_id, n.private_path)
          and (o.track_id, o.library_root_id, was.folder_key) is distinct from (n.track_id, n.library_root_id,
          regexp_replace(case when library.local_path_style(n.private_path) = 'windows'
          then replace(library.local_path_key(n.private_path), chr(92), '/')
          else library.local_path_key(n.private_path) end, '/[^/]*$', ''))
        on conflict do nothing;
      end if;
    end if;
  elsif tg_table_name = 'local_albums' then
    -- An album added has no track yet: the tracks it gets mark it.
    if tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(id) into library_ids, album_ids from old_rows;
      insert into library.copy_link_before (library_id, album_id, artist_id)
      select o.library_id, o.id, o.artist_id from old_rows o where o.artist_id is not null and exists (select 1 from library.libraries where id = o.library_id)
      on conflict do nothing;
    else
      select array_agg(n.library_id), array_agg(n.id) into library_ids, album_ids
      from new_rows n join old_rows o on o.id = n.id
      where (o.title, o.album_key, o.release_year, o.artist_id, o.metadata ->> 'album_artist',
             o.metadata ? 'stray_duplicate_of')
            is distinct from (n.title, n.album_key, n.release_year, n.artist_id, n.metadata ->> 'album_artist',
             n.metadata ? 'stray_duplicate_of');
      if album_ids is not null then
        insert into library.copy_link_before (library_id, album_id, artist_id)
        select o.library_id, o.id, o.artist_id from new_rows n join old_rows o on o.id = n.id
        where o.artist_id is not null and o.artist_id is distinct from n.artist_id and exists (select 1 from library.libraries where id = o.library_id)
        on conflict do nothing;
      end if;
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
    where changed.album_id is not null and exists (select 1 from library.libraries where id = changed.library_id)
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

revoke all on table library.copy_link_marks, library.copy_link_before from public;
revoke all on function library.capture_copy_link_changes() from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.copy_link_marks, library.copy_link_before to album_haven_app;
    -- The replay journals the albums a worked-out link names (0941's function, as the triggers call it).
    grant execute on function library.mark_relation_albums_dirty(bigint[], bigint[], text[]) to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.copy_link_marks, library.copy_link_before to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.copy_link_marks, library.copy_link_before to album_haven_migrator;
  end if;
end $privileges$;
