-- depends on: 0464_queue_album_separation.sql
-- Marks of the separation queue (0464) never wait for another transaction. One statement queues its albums in album
-- order, but a transaction runs many: a scan that had marked album B and then marked album A waited for a MusicBrainz
-- decision that had marked A and then marked B, and PostgreSQL ended the scan ("deadlock detected"). The mark's
-- transaction is part of the key now, so every transaction writes rows of its own and no two writers meet on one row.
-- The background pass (album_separation_drain) reads an album once, however many marks it has, and deletes exactly the
-- marks it saw.
--
-- wake_album_separation_families adds a due mark beside the waiting one instead of rewriting it. The rows stored so
-- far stay as they are, one for each album. The triggers and their function (0770) stay.
-- Rollback: delete all marks but one of each album, put the key back to (library_id, album_id), and recreate
-- 0464's queue_album_separation and wake_album_separation_families.

alter table library.album_separation_due
  drop constraint if exists album_separation_due_pkey,
  add constraint album_separation_due_pkey primary key (library_id, album_id, marked_xid);

create or replace function library.queue_album_separation(selected_library_ids bigint[], selected_album_ids bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.album_separation_due (library_id, album_id)
  select distinct changed.library_id, changed.album_id
  from unnest(selected_library_ids, selected_album_ids) as changed(library_id, album_id)
  where changed.library_id is not null and changed.album_id is not null and changed.album_id > 0
  on conflict (library_id, album_id, marked_xid) do update set waiting = false
    where library.album_separation_due.waiting;
$$;

-- Every album of the families of the given albums that has a mark, waiting or not, is due by a mark of this
-- transaction: a batch that read the earlier marks neither clears it nor sets it waiting.
create or replace function library.wake_album_separation_families(selected_library_ids bigint[],
                                                                  selected_album_ids bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  with families as (
    select distinct albums.library_id, split_part(albums.album_key, '::part::', 1) as base_key
    from unnest(selected_library_ids, selected_album_ids) as woken(library_id, album_id)
    join library.local_albums albums on albums.id = woken.album_id and albums.library_id = woken.library_id
  )
  insert into library.album_separation_due (library_id, album_id)
  select distinct due.library_id, due.album_id
  from families
  join library.local_albums family
    on family.library_id = families.library_id and split_part(family.album_key, '::part::', 1) = families.base_key
  join library.album_separation_due due on due.library_id = family.library_id and due.album_id = family.id
  on conflict (library_id, album_id, marked_xid) do update set waiting = false
    where library.album_separation_due.waiting;
$$;
