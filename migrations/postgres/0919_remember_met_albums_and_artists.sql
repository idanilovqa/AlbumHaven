-- 0919_remember_met_albums_and_artists.sql
-- depends on: 0918_prepare_release_covers_and_note_sources.sql
--
-- Albums and artists the app has met (owner, 2026-12-30): each is looked up once, in the background, and what was
-- found is kept: ids, tracks, genre and covers. integration.release_catalog holds one row per met album.
--
-- integration.release_artists: one row per met artist. identity is 'mbid:…', else 'discogs:…', else 'name:…', so two
--   artists of one name stay apart once their ids are known.
-- integration.release_names: the other names of an album ("woob 1126" for "1126"), so meeting one asks nobody again.
-- integration.release_covers: every good cover found for an album, best first.
-- integration.release_catalog.lookup_due_at: when the album is asked about next; null when all is known. A new row is
--   due at once. lookup_misses: how often something was not found, so each next try waits longer.
-- MusicBrainz and Discogs ids are kept by value, without foreign keys to the tables that mirror those databases.
--
-- Rollback: drop the three tables and the four columns.

create table if not exists integration.release_artists (
  id bigint generated always as identity primary key,
  identity text not null unique check (char_length(identity) between 6 and 1100),
  name text not null check (char_length(name) between 1 and 1024),
  name_key text not null,
  mbid uuid,
  discogs_id bigint check (discogs_id > 0),
  first_met_at timestamptz not null default now()
);
create index if not exists release_artists_name_idx on integration.release_artists (name_key);

alter table integration.release_catalog
  add column if not exists artist_id bigint references integration.release_artists(id) on delete set null,
  add column if not exists discogs_release_id bigint check (discogs_release_id > 0),
  add column if not exists lookup_due_at timestamptz default now(),
  add column if not exists lookup_misses smallint not null default 0;
create index if not exists release_catalog_artist_idx on integration.release_catalog (artist_id);
create index if not exists release_catalog_lookup_due_idx
  on integration.release_catalog (hidden_reason, lookup_due_at, id) where lookup_due_at is not null;

create table if not exists integration.release_names (
  identity_key text primary key,
  release_id bigint not null references integration.release_catalog(id) on delete cascade,
  learned_at timestamptz not null default now()
);
create index if not exists release_names_release_idx on integration.release_names (release_id);

create table if not exists integration.release_covers (
  release_id bigint not null references integration.release_catalog(id) on delete cascade,
  url text not null check (char_length(url) between 9 and 2048),
  thumbnail_url text not null default '',
  source text not null check (source in ('archive', 'site', 'search')),
  position smallint not null check (position >= 0),
  found_at timestamptz not null default now(),
  primary key (release_id, url)
);

revoke all on integration.release_artists, integration.release_names, integration.release_covers from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_artists, integration.release_names,
      integration.release_covers to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_artists, integration.release_names, integration.release_covers
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_artists, integration.release_names, integration.release_covers
      to album_haven_migrator;
  end if;
end $$;
