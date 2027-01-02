-- 0929_keep_listen_links.sql
-- depends on: 0910_create_release_catalog.sql
--
-- "Listen on" (owner, 2027-01-01): an album's page at each streaming service, found in the background and read by
-- Album Details per album. A click never searches.
-- integration.release_listen_links: one row for each service that has the album (track_title = ''), or, for an
--   album no service has yet, for each of its songs that is out on its own.
-- integration.release_catalog.listen_checked_at: when the services were last asked; null = never.
-- integration.release_catalog.listen_again_at: when to ask again, for an album no service had and that is not long
--   out; null = not again.
--
-- Rollback: drop the table, the two columns and the two indexes.

create table if not exists integration.release_listen_links (
  release_id bigint not null references integration.release_catalog(id) on delete cascade,
  service text not null check (service in ('spotify', 'apple', 'deezer', 'bandcamp', 'youtube')),
  track_title text not null default '',
  url text not null check (url like 'https://%'),
  found_at timestamptz not null default now(),
  primary key (release_id, service, track_title)
);

alter table integration.release_catalog
  add column if not exists listen_checked_at timestamptz,
  add column if not exists listen_again_at timestamptz;

-- The albums never asked about, the newest first.
create index if not exists release_catalog_listen_new_idx
  on integration.release_catalog (release_date desc nulls last, id) where listen_checked_at is null;
-- The albums to ask about again, the longest waiting first.
create index if not exists release_catalog_listen_again_idx
  on integration.release_catalog (listen_again_at) where listen_again_at is not null;

revoke all on integration.release_listen_links from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_listen_links to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_listen_links to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_listen_links to album_haven_migrator;
  end if;
end $$;
