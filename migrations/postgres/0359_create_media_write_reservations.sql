-- 0359_create_media_write_reservations.sql
--
-- Stored file identity, step 3 (owner-approved design 2026-12-08): media-write reservations live in Postgres, so
-- they hold across processes (the planned media worker included) instead of in one process's memory.
--
-- One row per waiting or granted reservation: its ticket (FIFO order) and its resource keys (album:<identity>,
-- path:<key>, file:<volume>:<object>). A reservation is granted when no earlier live reservation shares a key,
-- the fairness the in-process manager gave: a disjoint edit never waits behind a queue of overlapping ones, and
-- overlapping ones keep their submission order. The holder also takes a session advisory lock per key, so two
-- grants that raced each other still never write the same file at once.
--
-- Liveness: a granted row lives while its holder's backend does (pid plus backend start, so a reused pid is not
-- mistaken for it); a waiting row lives while its owner keeps renewing expires_at. A crashed process blocks no one
-- for longer than one expiry. A holder releases by closing its session connection; the next reservation prunes
-- a bounded batch of dead rows, so the table holds only reservations in flight.
--
-- The GIN index answers "an earlier reservation sharing one of my keys" per key, never by reading the queue.
-- Rollback: drop the table.

create table if not exists library.media_write_reservations (
  ticket bigint generated always as identity primary key,
  resource_keys text[] not null check (cardinality(resource_keys) > 0),
  holder_pid integer,
  holder_started_at timestamptz,
  created_at timestamptz not null default now(),
  granted_at timestamptz,
  expires_at timestamptz not null,
  constraint media_write_reservations_granted_holder check (
    (holder_pid is null) = (granted_at is null) and (holder_pid is null) = (holder_started_at is null)
  )
);

create index if not exists media_write_reservations_keys_idx
  on library.media_write_reservations using gin (resource_keys);

create index if not exists media_write_reservations_waiting_expiry_idx
  on library.media_write_reservations (expires_at)
  where holder_pid is null;

revoke all on library.media_write_reservations from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.media_write_reservations to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.media_write_reservations to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.media_write_reservations to album_haven_migrator;
  end if;
end $$;
