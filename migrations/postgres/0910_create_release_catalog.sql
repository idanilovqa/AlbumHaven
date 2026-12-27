-- 0910_create_release_catalog.sql
--
-- New Releases and Home (owner request 2026-12-26). Albums that are not files in any library: what came out in
-- the last year and what is announced, kept current by the daily `releases.refresh` background job from
-- ListenBrainz, MusicBrainz and shop feeds. The catalogue is one per server; "Add to Library" is per library.
--
-- integration.release_catalog: one row per album (never per edition, never per feed). identity_key is the
--   normalised artist and core title, so an album named by several feeds is stored once.
-- integration.release_shop_links: one row per edition and shop; the same edition at several shops shares
--   edition_key, so it reads as one line with several links.
-- library.added_releases: the albums a library's members added; every member of that library sees them.
-- integration.release_refresh_state: when each source last ran, so the daily job survives restarts.
--
-- Reads are by release_date range (New / Upcoming) and by primary key; no request reads the whole catalogue.
-- Rollback: drop the four tables.

create table if not exists integration.release_catalog (
  id bigint generated always as identity primary key,
  identity_key text not null unique,
  release_group_mbid uuid unique,
  release_mbid uuid,
  artist text not null,
  title text not null,
  release_date date not null,
  date_precision text not null default 'day' check (date_precision in ('day', 'month', 'year')),
  release_type text not null check (release_type in ('Album', 'EP')),
  genre text not null,
  label text not null default '',
  cover_url text not null default '',
  cover_thumbnail_url text not null default '',
  track_count integer check (track_count is null or track_count >= 0),
  length_seconds integer check (length_seconds is null or length_seconds >= 0),
  -- jsonb-bound: per release
  tracks jsonb,
  details_checked_at timestamptz,
  -- Why the album is kept but not shown ('live': its track list is a concert recording); '' when shown.
  hidden_reason text not null default '',
  first_seen_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists release_catalog_release_date_idx
  on integration.release_catalog (release_date, id)
  where hidden_reason = '';

create index if not exists release_catalog_details_pending_idx
  on integration.release_catalog (release_date desc)
  where details_checked_at is null and release_mbid is not null;

create table if not exists integration.release_shop_links (
  id bigint generated always as identity primary key,
  edition_key text not null,
  shop text not null,
  url text not null,
  identity_key text not null,
  artist text not null,
  title text not null,
  format text not null default '',
  edition_name text not null default '',
  release_date date,
  listed_date date,
  image_url text not null default '',
  preorder boolean not null default false,
  seen_at timestamptz not null default now(),
  constraint release_shop_links_edition_shop_key unique (edition_key, shop)
);

create index if not exists release_shop_links_album_idx
  on integration.release_shop_links (identity_key);

create index if not exists release_shop_links_seen_idx
  on integration.release_shop_links (seen_at);

create table if not exists library.added_releases (
  library_id bigint not null references library.libraries(id) on delete cascade,
  release_id bigint not null references integration.release_catalog(id) on delete cascade,
  added_by_account_id bigint references app.accounts(id) on delete set null,
  added_at timestamptz not null default now(),
  primary key (library_id, release_id)
);

create table if not exists integration.release_refresh_state (
  source text primary key,
  last_started_at timestamptz,
  last_finished_at timestamptz,
  last_status text not null default '',
  last_error_class text not null default '',
  item_count integer not null default 0
);

revoke all on integration.release_catalog, integration.release_shop_links,
  library.added_releases, integration.release_refresh_state from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_catalog, integration.release_shop_links,
      library.added_releases, integration.release_refresh_state to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_catalog, integration.release_shop_links,
      library.added_releases, integration.release_refresh_state to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_catalog, integration.release_shop_links,
      library.added_releases, integration.release_refresh_state to album_haven_migrator;
  end if;
end $$;
