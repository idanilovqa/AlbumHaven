-- Last.fm history and loved-songs import (step 2 of the Last.fm listens design).
-- One row per play, pointing at a name stored once, so a long history stays small; each song's plays are kept
-- ready to read by key. Additive only; no existing row changes. Rollback:
--   drop table if exists integration.lastfm_love_changes, integration.lastfm_love_tracks, integration.lastfm_loves, integration.lastfm_track_plays,
--     integration.lastfm_artist_links, integration.lastfm_plays, integration.lastfm_play_names,
--     integration.lastfm_import_state;
--   drop index if exists library.local_tracks_first_seen_idx;

-- Where an account's import stands. history_before: plays older than this second are still to read (null before
-- the first page). newest_played_at: later runs read from here. matched_at: the last time every play was matched.
-- plays_stored counts the plays as they are added, so progress is read from this row. plays_counted_at: the songs'
-- stored plays include everything Last.fm had by then; Album Haven's own later plays are added when shown.
create table if not exists integration.lastfm_import_state (
  account_id bigint primary key references app.accounts(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  provider_username text not null,
  history_before bigint,
  history_complete boolean not null default false,
  newest_played_at bigint not null default 0,
  plays_expected integer not null default 0,
  plays_stored integer not null default 0,
  loves_read_at timestamptz,
  matched_at timestamptz,
  plays_counted_at timestamptz,
  library_seen_at timestamptz,
  -- The account's choice: a love removed on Last.fm is removed here too.
  unlove_removed boolean not null default false,
  last_error text,
  updated_at timestamptz not null default now()
);

-- Every artist, title and album the history names, as Last.fm sent it. artist_key is the matcher's key for the
-- artist, so one artist's names are read together.
create table if not exists integration.lastfm_play_names (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  artist text not null,
  title text not null,
  album text not null default '',
  mbid text not null default '',
  artist_key text not null default ''
);

create unique index if not exists lastfm_play_names_identity_idx
  on integration.lastfm_play_names (account_id, md5(artist || chr(31) || title || chr(31) || album || chr(31) || mbid));

create index if not exists lastfm_play_names_artist_key_idx
  on integration.lastfm_play_names (account_id, artist_key);

-- One play. track_id is the library song it was matched to; evidence says what decided, or why there is none.
create table if not exists integration.lastfm_plays (
  account_id bigint not null references app.accounts(id) on delete cascade,
  played_at bigint not null,
  name_id bigint not null references integration.lastfm_play_names(id) on delete cascade,
  track_id bigint references library.local_tracks(id) on delete set null,
  evidence text,
  primary key (account_id, played_at, name_id)
);

create index if not exists lastfm_plays_name_idx
  on integration.lastfm_plays (name_id);

-- Plays stored but not matched yet: the next run starts from these.
create index if not exists lastfm_plays_unmatched_idx
  on integration.lastfm_plays (account_id)
  where evidence is null;

create index if not exists lastfm_plays_track_idx
  on integration.lastfm_plays (track_id)
  where track_id is not null;

-- Which library artists a Last.fm artist name was matched to, so new plays are matched against those artists only.
create table if not exists integration.lastfm_artist_links (
  account_id bigint not null references app.accounts(id) on delete cascade,
  artist_key text not null,
  artist_id bigint not null references library.local_artists(id) on delete cascade,
  primary key (account_id, artist_key, artist_id)
);

create index if not exists lastfm_artist_links_artist_idx
  on integration.lastfm_artist_links (artist_id);

-- A song's imported plays: `plays` the history places on it, `estimated` its share of plays that fit several songs.
create table if not exists integration.lastfm_track_plays (
  account_id bigint not null references app.accounts(id) on delete cascade,
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  plays integer not null default 0,
  estimated integer not null default 0,
  primary key (account_id, track_id)
);

create index if not exists lastfm_track_plays_track_idx
  on integration.lastfm_track_plays (track_id);

-- A love as Last.fm keeps it: one per artist and title. removed_at: a complete read no longer listed it.
-- loved_here: Album Haven sent it, so it marks only the songs loved here, not every song of the title.
create table if not exists integration.lastfm_loves (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  artist text not null,
  title text not null,
  artist_key text not null default '',
  loved_at bigint not null default 0,
  loved_here boolean not null default false,
  -- Last.fm's own list showed this love; only such a love can later be found removed there.
  listed_at timestamptz,
  seen_at timestamptz not null default now(),
  removed_at timestamptz
);

create unique index if not exists lastfm_loves_identity_idx
  on integration.lastfm_loves (account_id, md5(artist || chr(31) || title));

create index if not exists lastfm_loves_artist_key_idx
  on integration.lastfm_loves (account_id, artist_key);

-- The library songs a love marks. applied_at: the import turned Love on for the song. removed_here_at: the user
-- turned it off for this song only, so later imports leave it off.
create table if not exists integration.lastfm_love_tracks (
  love_id bigint not null references integration.lastfm_loves(id) on delete cascade,
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  applied_at timestamptz,
  removed_here_at timestamptz,
  primary key (love_id, track_id)
);

create index if not exists lastfm_love_tracks_track_idx
  on integration.lastfm_love_tracks (track_id);

-- Ties still to apply: each run reads only these.
create index if not exists lastfm_love_tracks_due_idx
  on integration.lastfm_love_tracks (love_id)
  where applied_at is null and removed_here_at is null;

-- A love change waiting to be sent to Last.fm. One row per artist and title, so quick clicks send the last state.
create table if not exists integration.lastfm_love_changes (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  artist text not null,
  title text not null,
  loved boolean not null,
  requested_at timestamptz not null default now(),
  last_error text
);

create unique index if not exists lastfm_love_changes_identity_idx
  on integration.lastfm_love_changes (account_id, md5(artist || chr(31) || title));

-- Songs added since the last run, so only their artists are matched again.
create index if not exists local_tracks_first_seen_idx
  on library.local_tracks (first_seen_at);

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_import_state, integration.lastfm_play_names, integration.lastfm_plays,
      integration.lastfm_artist_links, integration.lastfm_track_plays, integration.lastfm_loves,
      integration.lastfm_love_tracks, integration.lastfm_love_changes to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_import_state, integration.lastfm_play_names, integration.lastfm_plays,
      integration.lastfm_artist_links, integration.lastfm_track_plays, integration.lastfm_loves,
      integration.lastfm_love_tracks, integration.lastfm_love_changes to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_import_state, integration.lastfm_play_names, integration.lastfm_plays,
      integration.lastfm_artist_links, integration.lastfm_track_plays, integration.lastfm_loves,
      integration.lastfm_love_tracks, integration.lastfm_love_changes to album_haven_migrator;
  end if;
end
$$;
