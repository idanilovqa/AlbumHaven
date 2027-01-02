-- Songs that no list of their artist's Last.fm pages holds, looked up one by one (lastfm_song_lookup), and the index
-- behind the most heard artists of the catalogue. Additive only. Rollback:
--   drop table if exists integration.lastfm_song_lookups;
--   drop index if exists integration.lastfm_artist_pages_listeners_idx;

-- artist and title: the song's page on Last.fm; empty when it has none. looked_at: null until the first answer.
create table if not exists integration.lastfm_song_lookups (
  track_id bigint primary key references library.local_tracks(id) on delete cascade,
  artist text not null default '',
  title text not null default '',
  plays bigint not null default 0,
  listeners bigint,
  looked_at timestamptz,
  due_at timestamptz not null default now()
);

create index if not exists lastfm_song_lookups_due_idx
  on integration.lastfm_song_lookups (due_at, track_id);

create index if not exists lastfm_artist_pages_listeners_idx
  on integration.lastfm_artist_pages (listeners desc, id) where listeners is not null and not missing;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_song_lookups to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_song_lookups to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_song_lookups to album_haven_migrator;
  end if;
end
$$;
