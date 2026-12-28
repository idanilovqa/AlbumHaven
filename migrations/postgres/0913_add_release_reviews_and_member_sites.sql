-- 0913_add_release_reviews_and_member_sites.sql
--
-- New Releases (owner approved mockup v017, 2026-12-28): a Reviews section, sites a member adds by address, and a
-- switch per site that applies to that member only.
--
-- integration.release_member_sites: one row per address a member added, read once a day whoever added it.
-- integration.release_member_site_members: who added it. Its reviews and shop editions are shown to them only.
-- integration.release_site_switches: the sites a member switched off; a row means "off", so nothing is stored
--   for the usual case. source is the refresh's name of a built-in site ('feed:…', 'shop:…') or 'site:<id>'.
-- integration.release_reviews: one row per review post, with the reviewer's rating or verdict as written.
-- integration.release_shop_links.site_id: set on editions read from a member's site.
--
-- Reads are by posted date (newest first, bounded) and by key. Rollback: drop the four tables and the column.

create table if not exists integration.release_member_sites (
  id bigint generated always as identity primary key,
  address text not null unique check (char_length(address) between 1 and 2048),
  name text not null check (char_length(name) between 1 and 200),
  kind text not null default 'news' check (kind in ('news', 'shop')),
  -- How it is read; '' until an address could be read.
  reader text not null default '' check (reader in ('', 'feed', 'shopify', 'woocommerce')),
  read_url text not null default '' check (char_length(read_url) <= 2048),
  status text not null default 'waiting' check (status in ('waiting', 'ok', 'unreadable')),
  reason text not null default '' check (char_length(reason) <= 300),
  checked_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists integration.release_member_site_members (
  account_id bigint not null references app.accounts(id) on delete cascade,
  site_id bigint not null references integration.release_member_sites(id) on delete cascade,
  added_at timestamptz not null default now(),
  primary key (account_id, site_id)
);
create index if not exists release_member_site_members_site_idx
  on integration.release_member_site_members (site_id);

create table if not exists integration.release_site_switches (
  account_id bigint not null references app.accounts(id) on delete cascade,
  source text not null check (char_length(source) between 1 and 300),
  primary key (account_id, source)
);

create table if not exists integration.release_reviews (
  id bigint generated always as identity primary key,
  source text not null check (char_length(source) between 1 and 300),
  site_id bigint references integration.release_member_sites(id) on delete cascade,
  site_name text not null,
  url text not null check (char_length(url) between 1 and 2048),
  identity_key text not null,
  artist text not null,
  title text not null,
  verdict text not null default '' check (char_length(verdict) <= 60),
  image_url text not null default '' check (char_length(image_url) <= 2048),
  posted date not null,
  seen_at timestamptz not null default now(),
  unique (source, url)
);
create index if not exists release_reviews_posted_idx on integration.release_reviews (posted desc, id desc);
create index if not exists release_reviews_site_idx on integration.release_reviews (site_id) where site_id is not null;

alter table integration.release_shop_links
  add column if not exists site_id bigint references integration.release_member_sites(id) on delete cascade;
create index if not exists release_shop_links_site_idx
  on integration.release_shop_links (site_id) where site_id is not null;

revoke all on integration.release_member_sites, integration.release_member_site_members,
  integration.release_site_switches, integration.release_reviews from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_member_sites,
      integration.release_member_site_members, integration.release_site_switches, integration.release_reviews
      to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_member_sites, integration.release_member_site_members,
      integration.release_site_switches, integration.release_reviews to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_member_sites, integration.release_member_site_members,
      integration.release_site_switches, integration.release_reviews to album_haven_migrator;
  end if;
end $$;
