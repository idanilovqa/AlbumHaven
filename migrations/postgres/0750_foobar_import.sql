-- depends on: 0731_lastfm_history_import.sql
-- foobar2000 import, sync and write-back (the foobar2000 import and sync design, steps 2 to 5).
-- One source per account. What foobar2000 holds is kept as read: one row per statistics record and one per exact
-- play time, each with the time as stored and as corrected. Each song's foobar2000 plays, and how many of them no
-- other source saw, are kept ready to read by key. Additive only; no existing row changes. Rollback:
--   drop table if exists integration.foobar_write_back, integration.foobar_track_taste,
--     integration.foobar_loves, integration.foobar_track_plays, integration.foobar_plays, integration.foobar_records,
--     integration.foobar_sources;

-- The chosen folder or export file and where its import stands. imported_at: the account accepted the preview;
-- until then nothing read is shown or applied. source_stamp: the files' sizes and times at the last read, so an
-- unchanged source is not read again.
-- lastfm_counted_at, lastfm_matched_at: the Last.fm import state the plays were last compared with.
-- jsonb-bound: per account
create table if not exists integration.foobar_sources (
  account_id bigint primary key references app.accounts(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  kind text not null check (kind in ('folder', 'xml', 'text')),
  location text not null,
  zone text not null,
  sync_enabled boolean not null default false,
  write_back_enabled boolean not null default false,
  write_back_since timestamptz,
  imported_at timestamptz,
  read_at timestamptz,
  source_stamp text not null default '',
  preview jsonb,
  lastfm_counted_at timestamptz,
  lastfm_matched_at timestamptz,
  phase text not null default 'reading',
  last_error text,
  -- Why backward sync turned itself off, until it is switched on again.
  write_back_error text,
  updated_at timestamptz not null default now()
);

-- One foobar2000 statistics record, or one row of a text export. record_key is foobar2000's record ID, or the
-- file's path for a text export. track_id is the library song it was matched to; evidence says what decided
-- (path, names) or why there is none. fingerprint: the values as read, so an unchanged record costs nothing.
-- jsonb-bound: per record
create table if not exists integration.foobar_records (
  id bigint generated always as identity primary key,
  account_id bigint not null references integration.foobar_sources(account_id) on delete cascade,
  record_key text not null,
  fingerprint text not null,
  play_count integer not null default 0,
  first_played bigint,
  last_played bigint,
  rating smallint,
  loved boolean not null default false,
  files jsonb not null default '[]'::jsonb,
  tags jsonb not null default '{}'::jsonb,
  track_id bigint references library.local_tracks(id) on delete set null,
  evidence text,
  changed_at timestamptz not null default now()
);

create unique index if not exists foobar_records_identity_idx
  on integration.foobar_records (account_id, md5(record_key));

create index if not exists foobar_records_track_idx
  on integration.foobar_records (track_id)
  where track_id is not null;

-- Records read but not matched yet: the next run starts from these.
create index if not exists foobar_records_unmatched_idx
  on integration.foobar_records (account_id)
  where evidence is null;

-- One exact play time. stored_at is foobar2000's own second; played_at is corrected. lastfm_played_at and
-- lastfm_name_id name the Last.fm play that is the same play; listen_id the Album Haven listen that is.
-- written_back: Album Haven wrote this play into foobar2000, so it is no foobar2000 play of its own.
create table if not exists integration.foobar_plays (
  record_id bigint not null references integration.foobar_records(id) on delete cascade,
  stored_at bigint not null,
  account_id bigint not null,
  played_at bigint not null,
  lastfm_played_at bigint,
  lastfm_name_id bigint,
  listen_id bigint,
  uncertain boolean not null default false,
  written_back boolean not null default false,
  primary key (record_id, stored_at)
);

create index if not exists foobar_plays_account_time_idx
  on integration.foobar_plays (account_id, played_at);

-- A song's foobar2000 plays. foobar_plays: all of them, with and without a time. undated: those counted without a
-- time. only_foobar: plays no other source saw, which are added to the song's total. shared: plays another source
-- saw too. uncertain: pairs that may be one play and were counted once. Copies of one recording carry the same row.
create table if not exists integration.foobar_track_plays (
  account_id bigint not null references integration.foobar_sources(account_id) on delete cascade,
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  foobar_plays integer not null default 0,
  undated integer not null default 0,
  only_foobar integer not null default 0,
  shared integer not null default 0,
  uncertain integer not null default 0,
  primary key (account_id, track_id)
);

create index if not exists foobar_track_plays_track_idx
  on integration.foobar_track_plays (track_id);

-- A love as foobar2000 keeps it: by artist, album and title. track_ids: the library songs it marks; a title used
-- twice on one album is not guessed and marks none.
create table if not exists integration.foobar_loves (
  id bigint generated always as identity primary key,
  account_id bigint not null references integration.foobar_sources(account_id) on delete cascade,
  artist text not null,
  album text not null,
  title text not null,
  track_ids bigint[] not null default '{}',
  evidence text,
  removed_at timestamptz
);

create unique index if not exists foobar_loves_identity_idx
  on integration.foobar_loves (account_id, md5(artist || chr(31) || album || chr(31) || title));

create index if not exists foobar_loves_tracks_idx
  on integration.foobar_loves using gin (track_ids);

create index if not exists foobar_loves_unmatched_idx
  on integration.foobar_loves (account_id)
  where evidence is null;

-- What foobar2000 says about a song, and what the import wrote from it. rating_applied and love_applied are the
-- values the import itself saved: while the song still shows them, nobody changed it here and it follows
-- foobar2000. Anything else on the song is the account's own choice and is never changed.
create table if not exists integration.foobar_track_taste (
  account_id bigint not null references integration.foobar_sources(account_id) on delete cascade,
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  rating smallint,
  rating_applied smallint,
  loved boolean not null default false,
  love_applied boolean not null default false,
  primary key (account_id, track_id)
);

create index if not exists foobar_track_taste_track_idx
  on integration.foobar_track_taste (track_id);

-- An Album Haven listen to write into foobar2000, and whether it was. One row per listen, so a crash or a retry
-- writes it once: a row is 'writing' from before foobar2000's file is changed until that is confirmed.
-- written_at_second: the second it was written under, which the next read recognises.
create table if not exists integration.foobar_write_back (
  id bigint generated always as identity primary key,
  account_id bigint not null references integration.foobar_sources(account_id) on delete cascade,
  listen_id bigint not null,
  track_id bigint references library.local_tracks(id) on delete set null,
  played_at timestamptz not null,
  state text not null default 'waiting' check (state in ('waiting', 'writing', 'written', 'skipped')),
  record_key text,
  written_at_second bigint,
  -- The written play is marked as Album Haven's own on foobar2000's record.
  echo_stored boolean not null default false
);

create unique index if not exists foobar_write_back_listen_idx
  on integration.foobar_write_back (account_id, listen_id);

create index if not exists foobar_write_back_waiting_idx
  on integration.foobar_write_back (account_id)
  where state = 'waiting';

-- Rows a stopped run left between changing foobar2000's file and confirming it; looked for before every read.
create index if not exists foobar_write_back_writing_idx
  on integration.foobar_write_back (account_id)
  where state = 'writing';

create index if not exists foobar_write_back_unmarked_idx
  on integration.foobar_write_back (account_id)
  where state = 'written' and not echo_stored;

do $$
declare
  tables text := 'integration.foobar_sources, integration.foobar_records, integration.foobar_plays, '
    || 'integration.foobar_track_plays, integration.foobar_loves, integration.foobar_track_taste, '
    || 'integration.foobar_write_back';
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    execute 'grant select, insert, update, delete on ' || tables || ' to album_haven_app';
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    execute 'grant select on ' || tables || ' to album_haven_readonly';
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    execute 'grant all on ' || tables || ' to album_haven_migrator';
  end if;
end
$$;
