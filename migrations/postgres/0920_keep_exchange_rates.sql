-- 0920_keep_exchange_rates.sql
-- depends on: 0918_prepare_release_covers_and_note_sources.sql
--
-- Shop prices are printed in US dollars (owner, 2026-12-30). integration.exchange_rates holds the European Central
-- Bank's reference rates, one row per currency: how much of it one euro buys. The daily refresh writes them.
--
-- Rollback: drop the table.

create table if not exists integration.exchange_rates (
  currency text primary key check (currency ~ '^[A-Z]{3}$'),
  per_euro numeric(18, 6) not null check (per_euro > 0),
  rate_date date not null
);

revoke all on integration.exchange_rates from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.exchange_rates to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.exchange_rates to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.exchange_rates to album_haven_migrator;
  end if;
end $$;
