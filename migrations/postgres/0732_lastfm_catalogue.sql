-- Last.fm catalogue and popularity (steps 3 and 4 of the Last.fm listens design).
-- What Last.fm says about artists, their albums and tracks, kept small: names exactly as Last.fm returns them, no raw
-- answers, no pictures, one row per page or item, and a new count replaces the old one. Local artists, albums and
-- tracks get their numbers and a 0-100 score from it, stored ready to read by key. Additive only. Rollback:
--   drop table if exists integration.lastfm_popularity, integration.lastfm_play_transfers,
--     integration.lastfm_artist_page_links, integration.lastfm_refresh_reasons, integration.lastfm_refresh_lists,
--     integration.lastfm_artist_tags, integration.lastfm_similar_artists, integration.lastfm_page_items,
--     integration.lastfm_artist_pages, integration.lastfm_request_limit;

-- One Last.fm artist page. plays and listeners are unknown (null) until read. fetched_at: totals were read;
-- full_fetched_at: albums, tracks, similar artists and tags were read too. next_due_at: when the shortest reason asks
-- for it again (null: no reason asks). missing: Last.fm has no such page.
create table if not exists integration.lastfm_artist_pages (
  id bigint generated always as identity primary key,
  name text not null,
  name_key text not null,
  mbid text not null default '',
  plays bigint,
  listeners bigint,
  missing boolean not null default false,
  fetched_at timestamptz,
  full_fetched_at timestamptz,
  next_due_at timestamptz,
  last_error text,
  created_at timestamptz not null default now()
);

create unique index if not exists lastfm_artist_pages_name_idx
  on integration.lastfm_artist_pages (md5(name));

create index if not exists lastfm_artist_pages_name_key_idx
  on integration.lastfm_artist_pages (name_key);

-- Pages to fetch next: new ones first, then the longest overdue.
create index if not exists lastfm_artist_pages_due_idx
  on integration.lastfm_artist_pages (next_due_at)
  where next_due_at is not null;

-- An album or track listed on a page, also when the library has no such music.
create table if not exists integration.lastfm_page_items (
  page_id bigint not null references integration.lastfm_artist_pages(id) on delete cascade,
  kind text not null check (kind in ('album', 'track')),
  name text not null,
  name_key text not null,
  plays bigint not null,
  listeners bigint,
  fetched_at timestamptz not null default now()
);

create unique index if not exists lastfm_page_items_identity_idx
  on integration.lastfm_page_items (page_id, kind, md5(name));

create index if not exists lastfm_page_items_key_idx
  on integration.lastfm_page_items (page_id, kind, name_key);

create table if not exists integration.lastfm_similar_artists (
  page_id bigint not null references integration.lastfm_artist_pages(id) on delete cascade,
  similar_page_id bigint not null references integration.lastfm_artist_pages(id) on delete cascade,
  rank integer not null,
  score real not null,
  primary key (page_id, similar_page_id)
);

create index if not exists lastfm_similar_artists_similar_idx
  on integration.lastfm_similar_artists (similar_page_id);

create table if not exists integration.lastfm_artist_tags (
  page_id bigint not null references integration.lastfm_artist_pages(id) on delete cascade,
  tag text not null,
  weight integer not null,
  primary key (page_id, tag)
);

create index if not exists lastfm_artist_tags_tag_idx
  on integration.lastfm_artist_tags (tag, weight desc);

-- Why a page is kept fresh: 'played', 'recent', 'main', 'chart', 'genre' or 'library'. A page with several reasons is
-- fetched once, at the shortest interval and with the most similar artists.
create table if not exists integration.lastfm_refresh_reasons (
  page_id bigint not null references integration.lastfm_artist_pages(id) on delete cascade,
  reason text not null,
  similar_count integer not null,
  interval_seconds integer not null,
  primary key (page_id, reason)
);

create index if not exists lastfm_refresh_reasons_reason_idx
  on integration.lastfm_refresh_reasons (reason);

-- When each list of artists (the chart, the genres, the listener's recent and main artists) was last read.
create table if not exists integration.lastfm_refresh_lists (
  reason text primary key,
  read_at timestamptz not null
);

-- Which pages are a local artist's: its own name and its other spellings. Their numbers are added up.
create table if not exists integration.lastfm_artist_page_links (
  artist_id bigint not null references library.local_artists(id) on delete cascade,
  page_id bigint not null references integration.lastfm_artist_pages(id) on delete cascade,
  primary key (artist_id, page_id)
);

create index if not exists lastfm_artist_page_links_page_idx
  on integration.lastfm_artist_page_links (page_id);

-- Plays Last.fm lists under one artist for an album the library credits to another: taken from the first artist's
-- total and added to the second's.
create table if not exists integration.lastfm_play_transfers (
  from_artist_id bigint not null references library.local_artists(id) on delete cascade,
  album_id bigint not null references library.local_albums(id) on delete cascade,
  to_artist_id bigint not null references library.local_artists(id) on delete cascade,
  plays bigint not null,
  primary key (from_artist_id, album_id)
);

create index if not exists lastfm_play_transfers_to_idx
  on integration.lastfm_play_transfers (to_artist_id);

-- A local artist's, album's or track's numbers on Last.fm and its score from 0 to 100. No row: unknown, never zero.
-- estimated: a share of plays that fit several local recordings, or an album counted from its songs.
create table if not exists integration.lastfm_popularity (
  kind text not null check (kind in ('artist', 'album', 'track')),
  local_id bigint not null,
  plays bigint not null,
  listeners bigint,
  estimated boolean not null default false,
  score smallint not null check (score between 0 and 100),
  score_version smallint not null,
  updated_at timestamptz not null default now(),
  primary key (kind, local_id)
);

-- The one request limit every process shares: the next moment a request to Last.fm may start.
create table if not exists integration.lastfm_request_limit (
  only_row boolean primary key default true check (only_row),
  next_request_at timestamptz not null default now()
);

insert into integration.lastfm_request_limit default values on conflict do nothing;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_artist_pages, integration.lastfm_page_items,
      integration.lastfm_similar_artists, integration.lastfm_artist_tags, integration.lastfm_refresh_reasons,
      integration.lastfm_refresh_lists, integration.lastfm_artist_page_links, integration.lastfm_play_transfers,
      integration.lastfm_popularity, integration.lastfm_request_limit to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_artist_pages, integration.lastfm_page_items,
      integration.lastfm_similar_artists, integration.lastfm_artist_tags, integration.lastfm_refresh_reasons,
      integration.lastfm_refresh_lists, integration.lastfm_artist_page_links, integration.lastfm_play_transfers,
      integration.lastfm_popularity, integration.lastfm_request_limit to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_artist_pages, integration.lastfm_page_items,
      integration.lastfm_similar_artists, integration.lastfm_artist_tags, integration.lastfm_refresh_reasons,
      integration.lastfm_refresh_lists, integration.lastfm_artist_page_links, integration.lastfm_play_transfers,
      integration.lastfm_popularity, integration.lastfm_request_limit to album_haven_migrator;
  end if;
end
$$;
