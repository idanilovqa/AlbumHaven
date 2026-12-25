-- Last.fm catalogue, step 7. Additive only. Rollback:
--   drop table if exists integration.lastfm_refresh_hold;
--   alter table integration.lastfm_play_transfers drop column if exists counted;

-- At most one row: Last.fm refused the server's key ('refused') or asked for fewer requests ('limited'), so no page is
-- read before retry_at. Each further answer of the same kind for the same credentials doubles the pause; a page read
-- in full removes the row. credentials_hash is a one-way hash, so changed credentials are tried at once; the key itself
-- is never stored.
create table if not exists integration.lastfm_refresh_hold (
  only_row boolean primary key default true check (only_row),
  kind text not null check (kind in ('refused', 'limited')),
  error_code integer,
  message text not null,
  credentials_hash text not null check (credentials_hash ~ '^[0-9a-f]{64}$'),
  answers integer not null default 1 check (answers >= 1),
  first_at timestamptz not null default now(),
  retry_at timestamptz not null
);

-- Two copies of one album carry the same moved plays; the artists' totals take them once, from the counted row.
alter table integration.lastfm_play_transfers
  add column if not exists counted boolean not null default true;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_refresh_hold to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_refresh_hold to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_refresh_hold to album_haven_migrator;
  end if;
end
$$;
