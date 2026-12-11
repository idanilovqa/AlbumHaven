-- 0368_count_problematic_filter_reasons.sql
-- depends on: 0294_mark_loose_groups_for_problematic_index.sql
-- Additive. The first Problematic Files page names every filter reason of the list (audit 2026-12-09, H13). It
-- read them as a distinct over the reasons of every indexed item; now it reads them by key from per-root counts.
--
-- 1. library.problematic_filter_reason: a problem reason as the filter names it, the SQL of
--    problematic_index._FILTER_REASON_SQL (and the client's normalizeProblemFilterReason).
-- 2. library.problematic_index_reason_counts: (library, root key, filter reason) -> how many indexed items name
--    that reason. The root key is the item's root id, 0 for an album item (no root), so a read applies root
--    activity as the page does. A row trigger on library.problematic_index_items keeps it current per item.
-- 3. library.problematic_index_reason_counts_state: a library's completion marker. Items indexed before this
--    migration are counted once by the application's background backfill (problematic_index._maintain, with
--    progress), which writes the marker; until then the first page names no reasons. Nothing is counted here.
--
-- Rollback: drop the trigger; the tables and functions are then unused.

create or replace function library.problematic_filter_reason(reason text)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select case
    when btrim(reason) = 'Inconsistent year' or btrim(reason) like 'Year mismatch%' then 'Year mismatch'
    when btrim(reason) like 'Incomplete track order:%' then 'Incomplete track order'
    else btrim(reason) end;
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
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op <> 'INSERT' then
    update library.problematic_index_reason_counts counts
    set item_count = counts.item_count - 1
    from (
      select distinct library.problematic_filter_reason(reason) as filter_reason
      from jsonb_array_elements_text(case when jsonb_typeof(old.item -> 'problem_reasons') = 'array'
                                       then old.item -> 'problem_reasons' else '[]'::jsonb end) reason
    ) reasons
    where counts.library_id = old.library_id and counts.root_key = coalesce(old.root_id, 0)
      and counts.filter_reason = reasons.filter_reason;
  end if;
  if tg_op <> 'DELETE' then
    insert into library.problematic_index_reason_counts (library_id, root_key, filter_reason, item_count)
    select new.library_id, coalesce(new.root_id, 0), reasons.filter_reason, 1
    from (
      select distinct library.problematic_filter_reason(reason) as filter_reason
      from jsonb_array_elements_text(case when jsonb_typeof(new.item -> 'problem_reasons') = 'array'
                                       then new.item -> 'problem_reasons' else '[]'::jsonb end) reason
    ) reasons
    where reasons.filter_reason <> ''
    order by reasons.filter_reason
    on conflict (library_id, root_key, filter_reason)
      do update set item_count = library.problematic_index_reason_counts.item_count + 1;
  end if;
  return null;
end $$;

drop trigger if exists problematic_index_items_reason_counts on library.problematic_index_items;
create trigger problematic_index_items_reason_counts
  after insert or delete on library.problematic_index_items
  for each row execute function library.count_problematic_index_reasons();
drop trigger if exists problematic_index_items_reason_counts_updated on library.problematic_index_items;
create trigger problematic_index_items_reason_counts_updated
  after update on library.problematic_index_items
  for each row
  when ((old.library_id, old.root_id, old.item -> 'problem_reasons')
    is distinct from (new.library_id, new.root_id, new.item -> 'problem_reasons'))
  execute function library.count_problematic_index_reasons();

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
