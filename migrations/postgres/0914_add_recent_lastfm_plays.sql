-- 0914_add_recent_lastfm_plays.sql
--
-- Home's Recent shows what was played anywhere, not only here (owner, 2026-12-29): opening it reads the account's new
-- Last.fm scrobbles (music_app/services/recent_lastfm.py).
--
-- integration.recent_lastfm_plays: one row per scrobble whose song is in the library; older than a year is pruned.
-- integration.recent_lastfm_reads: how far an account has been read, and when, so a page load reads new plays only.
--
-- Reads are by (account, library, time). Additive only. Rollback: drop the two tables. The Last.fm history import, once
-- merged, holds these plays itself and may drop them.

create table if not exists integration.recent_lastfm_plays (
  account_id bigint not null references app.accounts(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  played_at bigint not null check (played_at > 0),
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  primary key (account_id, library_id, played_at, track_id)
);
create index if not exists recent_lastfm_plays_track_idx on integration.recent_lastfm_plays (track_id);
create index if not exists recent_lastfm_plays_library_idx on integration.recent_lastfm_plays (library_id);

create table if not exists integration.recent_lastfm_reads (
  account_id bigint not null references app.accounts(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  read_to bigint not null default 0,
  checked_at timestamptz not null default now(),
  primary key (account_id, library_id)
);
create index if not exists recent_lastfm_reads_library_idx on integration.recent_lastfm_reads (library_id);

revoke all on integration.recent_lastfm_plays, integration.recent_lastfm_reads from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.recent_lastfm_plays, integration.recent_lastfm_reads
      to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.recent_lastfm_plays, integration.recent_lastfm_reads to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.recent_lastfm_plays, integration.recent_lastfm_reads to album_haven_migrator;
  end if;
end $$;
