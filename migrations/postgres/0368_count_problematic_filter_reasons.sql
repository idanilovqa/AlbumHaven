-- 0368_count_problematic_filter_reasons.sql
-- depends on: 0294_mark_loose_groups_for_problematic_index.sql
-- Additive. The first Problematic Files page names every filter reason of the list (audit 2026-12-09, H13). It
-- read them as a distinct over the reasons of every indexed item; now it reads them by key from per-root counts.
--
-- 1. library.problematic_filter_reason: a problem reason as the filter names it (the client's
--    normalizeProblemFilterReason). The page filter and these counts both call it, so the mapping lives here only.
--    library.problematic_item_filter_reasons: an item's distinct filter reasons.
-- 2. library.problematic_index_reason_counts: (library, root key, filter reason) -> how many indexed items name
--    that reason. The root key is the item's root id, 0 for an album item (no root), so a read applies root
--    activity as the page does. A row whose count reaches 0 is deleted.
--    Three statement triggers on library.problematic_index_items (insert, update, delete) keep it current: each
--    statement's transition tables are aggregated once into one change per count, so a statement that rewrites
--    many items costs one pass, not a count update per item and reason.
-- 3. library.problematic_index_reason_counts_state: a library's completion marker. Items indexed before this
--    migration are counted once by the application's background backfill (problematic_index._maintain, with
--    progress), which writes the marker; until then the first page names no reasons. Nothing is counted here.
--
-- Rollback: drop the three triggers; the tables and functions are then unused.

create or replace function library.problematic_filter_reason(reason text)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select case
    when btrim(reason) = 'Inconsistent year' or btrim(reason) like 'Year mismatch%' then 'Year mismatch'
    when btrim(reason) like 'Incomplete track order:%' then 'Incomplete track order'
    else btrim(reason) end;
$$;

create or replace function library.problematic_item_filter_reasons(item jsonb)
returns setof text language sql immutable parallel safe set search_path = pg_catalog as $$
  select distinct library.problematic_filter_reason(reason)
  from jsonb_array_elements_text(case when jsonb_typeof(item -> 'problem_reasons') = 'array'
                                   then item -> 'problem_reasons' else '[]'::jsonb end) reason
  where library.problematic_filter_reason(reason) <> '';
$$;

create table if not exists library.problematic_index_reason_counts (
  library_id bigint not null references library.libraries(id) on delete cascade,
  root_key bigint not null,
  filter_reason text not null,
  item_count bigint not null,
  primary key (library_id, root_key, filter_reason)
);

create table if not exists library.problematic_index_reason_counts_state (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  completed_at timestamptz not null default now()
);

create or replace function library.count_problematic_index_reasons()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  -- One signed change per (library, root key, reason): removed items count -1, added items +1. A count that
  -- reaches 0 is deleted. Each branch names only the transition tables its trigger has. The item writers hold
  -- the index's evaluation lock, so no two statements merge the same counts at once.
  if tg_op = 'INSERT' then
    merge into library.problematic_index_reason_counts counts
    using (
      select changes.library_id, changes.root_key, changes.filter_reason, sum(changes.delta) as delta
      from (
        select items.library_id, coalesce(items.root_id, 0) as root_key, reasons.filter_reason, 1 as delta
        from new_items items
        cross join lateral library.problematic_item_filter_reasons(items.item) reasons(filter_reason)
      ) changes
      group by 1, 2, 3
      having sum(changes.delta) <> 0
    ) changed
    on counts.library_id = changed.library_id and counts.root_key = changed.root_key
      and counts.filter_reason = changed.filter_reason
    when matched and counts.item_count + changed.delta <= 0 then delete
    when matched then update set item_count = counts.item_count + changed.delta
    when not matched and changed.delta > 0 then
      insert (library_id, root_key, filter_reason, item_count)
      values (changed.library_id, changed.root_key, changed.filter_reason, changed.delta);
  elsif tg_op = 'DELETE' then
    merge into library.problematic_index_reason_counts counts
    using (
      select changes.library_id, changes.root_key, changes.filter_reason, sum(changes.delta) as delta
      from (
        select items.library_id, coalesce(items.root_id, 0) as root_key, reasons.filter_reason, -1 as delta
        from old_items items
        cross join lateral library.problematic_item_filter_reasons(items.item) reasons(filter_reason)
      ) changes
      group by 1, 2, 3
      having sum(changes.delta) <> 0
    ) changed
    on counts.library_id = changed.library_id and counts.root_key = changed.root_key
      and counts.filter_reason = changed.filter_reason
    when matched and counts.item_count + changed.delta <= 0 then delete
    when matched then update set item_count = counts.item_count + changed.delta
    when not matched and changed.delta > 0 then
      insert (library_id, root_key, filter_reason, item_count)
      values (changed.library_id, changed.root_key, changed.filter_reason, changed.delta);
  else
    merge into library.problematic_index_reason_counts counts
    using (
      select changes.library_id, changes.root_key, changes.filter_reason, sum(changes.delta) as delta
      from (
        select items.library_id, coalesce(items.root_id, 0) as root_key, reasons.filter_reason, -1 as delta
        from old_items items
        cross join lateral library.problematic_item_filter_reasons(items.item) reasons(filter_reason)
        union all
        select items.library_id, coalesce(items.root_id, 0) as root_key, reasons.filter_reason, 1 as delta
        from new_items items
        cross join lateral library.problematic_item_filter_reasons(items.item) reasons(filter_reason)
      ) changes
      group by 1, 2, 3
      having sum(changes.delta) <> 0
    ) changed
    on counts.library_id = changed.library_id and counts.root_key = changed.root_key
      and counts.filter_reason = changed.filter_reason
    when matched and counts.item_count + changed.delta <= 0 then delete
    when matched then update set item_count = counts.item_count + changed.delta
    when not matched and changed.delta > 0 then
      insert (library_id, root_key, filter_reason, item_count)
      values (changed.library_id, changed.root_key, changed.filter_reason, changed.delta);
  end if;
  return null;
end $$;

drop trigger if exists problematic_index_items_reason_counts_inserted on library.problematic_index_items;
create trigger problematic_index_items_reason_counts_inserted
  after insert on library.problematic_index_items
  referencing new table as new_items
  for each statement execute function library.count_problematic_index_reasons();
drop trigger if exists problematic_index_items_reason_counts_updated on library.problematic_index_items;
create trigger problematic_index_items_reason_counts_updated
  after update on library.problematic_index_items
  referencing old table as old_items new table as new_items
  for each statement execute function library.count_problematic_index_reasons();
drop trigger if exists problematic_index_items_reason_counts_deleted on library.problematic_index_items;
create trigger problematic_index_items_reason_counts_deleted
  after delete on library.problematic_index_items
  referencing old table as old_items
  for each statement execute function library.count_problematic_index_reasons();

revoke all on library.problematic_index_reason_counts, library.problematic_index_reason_counts_state from public;
revoke all on function library.count_problematic_index_reasons() from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.problematic_index_reason_counts,
      library.problematic_index_reason_counts_state to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.problematic_index_reason_counts, library.problematic_index_reason_counts_state
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.problematic_index_reason_counts, library.problematic_index_reason_counts_state
      to album_haven_migrator;
  end if;
end $$;
