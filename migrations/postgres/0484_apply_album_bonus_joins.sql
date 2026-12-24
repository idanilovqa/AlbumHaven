-- depends on: 0476_record_album_bonus_joins.sql
-- depends on: 0464_queue_album_separation.sql
-- The separation pass applies the bonus-only joins (album_bonus_join_apply.py). A record gets:
-- - an id, which its Log History entry names for Undo;
-- - when the join was applied (applied_at): until its songs are back, the empty bonus album row is kept (never
--   retired as empty albums are), so it keeps its id, key and everything it holds for itself;
-- - the bonus album as it was when joined (bonus_album: artist, title, year, metadata), to make the row again
--   should it be gone all the same;
-- - the album ratings carried to the main album, which held none for that account (carried: account, rating,
--   updated_at): one still unchanged leaves the main album again when the songs go back;
-- - the reasons the pass and the user end a join with: the bonus album holds a user choice the main one lacks or
--   holds otherwise (choices_differ), the main album is gone (album_changed), the user took it apart (user_apart).
-- A record written or changed queues its albums for the pass. The main album index covers every state: the
-- songs of a join that ended are found by it. A bonus album row kept for a join is found by
-- album_bonus_joins_pkey (the empty-album retirement predicate).
alter table library.album_bonus_joins add column if not exists id bigint generated always as identity;
-- jsonb-bound: per album (one album row's own fields)
alter table library.album_bonus_joins add column if not exists bonus_album jsonb;
alter table library.album_bonus_joins add column if not exists applied_at timestamptz;
-- jsonb-bound: per account (one album rating each)
alter table library.album_bonus_joins add column if not exists carried jsonb;
create unique index if not exists album_bonus_joins_id_idx on library.album_bonus_joins (id);

alter table library.album_bonus_joins drop constraint if exists album_bonus_joins_reason_check;
alter table library.album_bonus_joins add constraint album_bonus_joins_reason_check check (reason in (
  'uncertain_match', 'songs_overlap', 'not_on_one_edition', 'several_mains', 'choices_differ', 'album_changed',
  'user_apart'));

drop index if exists library.album_bonus_joins_main_idx;
create index if not exists album_bonus_joins_main_album_idx on library.album_bonus_joins (library_id, main_album_key);

create or replace function library.queue_album_bonus_joins()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_keys text[];
begin
  -- A decision written or changed; the pass's own record of applying a join (bonus_album, applied_at) is not one.
  -- (A statement on the insert trigger cannot name old_rows, so each operation has its own.)
  if tg_op = 'INSERT' then
    select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
    from new_rows rows
    cross join lateral (values (rows.library_id, rows.bonus_album_key), (rows.library_id, rows.main_album_key))
      changed(library_id, album_key);
  else
    select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
    from new_rows rows
    join old_rows earlier on earlier.library_id = rows.library_id and earlier.bonus_album_key = rows.bonus_album_key
    cross join lateral (values (rows.library_id, rows.bonus_album_key), (rows.library_id, rows.main_album_key),
                               (earlier.library_id, earlier.main_album_key)) changed(library_id, album_key)
    where (earlier.state, earlier.main_album_key, earlier.bonus_signature, earlier.main_signature)
          is distinct from (rows.state, rows.main_album_key, rows.bonus_signature, rows.main_signature);
  end if;
  if album_keys is not null then
    perform library.queue_album_separation_families(library_ids, album_keys, false);
  end if;
  return null;
end
$$;

drop trigger if exists album_bonus_joins_queue_insert on library.album_bonus_joins;
create trigger album_bonus_joins_queue_insert after insert on library.album_bonus_joins
  referencing new table as new_rows for each statement execute function library.queue_album_bonus_joins();
drop trigger if exists album_bonus_joins_queue_update on library.album_bonus_joins;
create trigger album_bonus_joins_queue_update after update on library.album_bonus_joins
  referencing old table as old_rows new table as new_rows for each statement
  execute function library.queue_album_bonus_joins();

revoke all on function library.queue_album_bonus_joins() from public;

-- A main album removed (all its files gone, or retired once empty) queues the bonus albums joined to it: the pass
-- ends those joins and retires a bonus album left without songs, so no empty row stays behind.
create or replace function library.queue_album_bonus_joins_of_removed_mains()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_keys text[];
begin
  select array_agg(joins.library_id), array_agg(joins.bonus_album_key) into library_ids, album_keys
  from old_rows removed
  join library.album_bonus_joins joins
    on joins.library_id = removed.library_id and joins.main_album_key = removed.album_key
  where joins.applied_at is not null;
  if album_keys is not null then
    perform library.queue_album_separation_families(library_ids, album_keys, false);
  end if;
  return null;
end
$$;

drop trigger if exists album_bonus_joins_queue_removed_mains on library.local_albums;
create trigger album_bonus_joins_queue_removed_mains after delete on library.local_albums
  referencing old table as old_rows for each statement
  execute function library.queue_album_bonus_joins_of_removed_mains();

revoke all on function library.queue_album_bonus_joins_of_removed_mains() from public;
