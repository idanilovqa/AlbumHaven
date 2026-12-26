-- depends on: 0750_foobar_import.sql
-- Playlists and Album Tops, and the preview of an imported playlist file. Additive only; no existing row changes.
-- Rollback: drop table if exists app.playlist_import_items, app.playlist_imports, app.saved_list_items,
--   app.saved_lists; drop index if exists library.local_track_files_basename_idx;

-- One account's own list: a playlist holds songs, an Album Top holds albums.
create table if not exists app.saved_lists (
  id bigint generated always as identity primary key,
  ref uuid not null unique default gen_random_uuid(),
  account_id bigint not null references app.accounts(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  kind text not null check (kind in ('playlist', 'album_top')),
  title text not null check (char_length(title) between 1 and 100 and title = btrim(title)),
  entry_count integer not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists saved_lists_account_idx
  on app.saved_lists (account_id, library_id, kind, lower(title));

-- An entry in the owner's order. A playlist's entry is the song itself. An Album Top's entry is one song of the
-- album: the album is the one that song is on now, so the entry follows a renamed or merged album. The names are
-- the song's (or the album's) when it was added; they find it again when its row is gone.
create table if not exists app.saved_list_items (
  id bigint generated always as identity primary key,
  list_id bigint not null references app.saved_lists(id) on delete cascade,
  position integer not null,
  track_id bigint references library.local_tracks(id) on delete set null,
  artist text not null default '',
  album text not null default '',
  title text not null default ''
);

create unique index if not exists saved_list_items_order_idx
  on app.saved_list_items (list_id, position);

create unique index if not exists saved_list_items_track_idx
  on app.saved_list_items (list_id, track_id);

create index if not exists saved_list_items_tracks_idx
  on app.saved_list_items (track_id)
  where track_id is not null;

-- A read playlist file waiting for its owner's answer. Another file read later replaces the account's old ones.
-- counts: what the preview shows.
-- jsonb-bound: per import
create table if not exists app.playlist_imports (
  id bigint generated always as identity primary key,
  ref uuid not null unique default gen_random_uuid(),
  account_id bigint not null references app.accounts(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  title text not null,
  counts jsonb not null,
  created_at timestamptz not null default now()
);

create index if not exists playlist_imports_account_idx
  on app.playlist_imports (account_id, created_at);

create table if not exists app.playlist_import_items (
  import_id bigint not null references app.playlist_imports(id) on delete cascade,
  position integer not null,
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  primary key (import_id, position)
);

create index if not exists playlist_import_items_tracks_idx
  on app.playlist_import_items (track_id);

-- A playlist file names songs by paths of another time or computer: the file's own name finds them by key.
create index if not exists local_track_files_basename_idx
  on library.local_track_files ((lower(btrim(regexp_replace(coalesce(private_path, ''), '^.*[\\/]', '')))));

do $$
declare
  tables text := 'app.saved_lists, app.saved_list_items, app.playlist_imports, app.playlist_import_items';
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    execute 'grant select, insert, update, delete on ' || tables || ' to album_haven_app';
  end if;
  -- A list is its owner's private data.
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    execute 'revoke all on ' || tables || ' from album_haven_readonly';
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    execute 'grant all on ' || tables || ' to album_haven_migrator';
  end if;
end
$$;
