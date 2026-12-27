-- depends on: 0802_create_physical_folders.sql
-- The scanned list: what a user scanned (a barcode, or text read from a photo) and the editions Discogs found
-- for it, until the user adds or removes the entry. The same list on every device. No photo is stored.
-- ops.record_photo_spending: what reading photos cost on each Claude key this month, in UTC. A call's highest
-- possible cost is held before it is sent and replaced by the real one after; a call lost with its process
-- stays held, so the cap is never passed.
-- Rollback: drop table ops.record_photo_spending, app.physical_scans.
create table if not exists app.physical_scans (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  kind text not null check (kind in ('barcode', 'photo')),
  query text not null check (btrim(query) <> '' and char_length(query) <= 200),
  -- False while Discogs has not answered for this entry.
  searched boolean not null default false,
  -- jsonb-bound: per scan, at most 50 editions of a fixed set of short fields
  editions jsonb not null default '[]'::jsonb check (jsonb_typeof(editions) = 'array' and jsonb_array_length(editions) <= 50),
  scanned_at timestamptz not null default now()
);

-- Scanning the same record again moves its entry to the top.
create unique index if not exists physical_scans_account_query_idx on app.physical_scans (account_id, lower(query));
create index if not exists physical_scans_account_scanned_idx on app.physical_scans (account_id, scanned_at desc, id desc);

create table if not exists ops.record_photo_spending (
  key_slot smallint not null check (key_slot between 1 and 9),
  month date not null check (extract(day from month) = 1),
  reserved_usd numeric(12, 6) not null default 0 check (reserved_usd >= 0),
  spent_usd numeric(12, 6) not null default 0 check (spent_usd >= 0),
  call_count integer not null default 0,
  primary key (key_slot, month)
);

do $$
declare
  writer text;
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    execute 'grant select on table app.physical_scans, ops.record_photo_spending to album_haven_readonly';
  end if;
  foreach writer in array array['album_haven_app', 'album_haven_migrator'] loop
    if exists (select 1 from pg_roles where rolname = writer) then
      execute format('grant select, insert, update, delete on table app.physical_scans to %I', writer);
      execute format('grant usage, select on sequence app.physical_scans_id_seq to %I', writer);
      execute format('grant select, insert, update on table ops.record_photo_spending to %I', writer);
    end if;
  end loop;
end $$;
