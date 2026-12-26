-- Physical collection: the records a user owns on a shelf, and the ones they want. Every entry is one exact
-- Discogs edition. It is not tied to local files: no row here references library.local_albums, so moving,
-- retagging or deleting files never touches a collection. album_match_key (normalised artist and title) only
-- answers "is some edition of this album owned" for the cover badge and the Album Details icon.
-- Rollback: drop table app.physical_wants, app.physical_copies, app.physical_editions.
create table if not exists app.physical_editions (
  discogs_release_id bigint primary key,
  discogs_master_id bigint,
  artist text not null,
  title text not null,
  album_match_key text not null,
  release_year integer,
  country text not null default '',
  format text not null default '',
  label text not null default '',
  catalog_number text not null default '',
  barcode text not null default '',
  thumbnail_url text not null default '',
  cover_url text not null default '',
  fetched_at timestamptz not null default now(),
  constraint physical_editions_release_id_check check (discogs_release_id > 0)
);

create index if not exists physical_editions_album_match_key_idx
  on app.physical_editions (album_match_key);

create table if not exists app.physical_copies (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  discogs_release_id bigint not null references app.physical_editions(discogs_release_id),
  media_condition text not null default '',
  sleeve_condition text not null default '',
  notes text not null default '',
  added_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint physical_copies_notes_length_check check (char_length(notes) <= 2000)
);

create index if not exists physical_copies_account_added_idx
  on app.physical_copies (account_id, added_at desc, id desc);

create index if not exists physical_copies_account_release_idx
  on app.physical_copies (account_id, discogs_release_id);

create table if not exists app.physical_wants (
  account_id bigint not null references app.accounts(id) on delete cascade,
  discogs_release_id bigint not null references app.physical_editions(discogs_release_id),
  added_at timestamptz not null default now(),
  primary key (account_id, discogs_release_id)
);

create index if not exists physical_wants_account_added_idx
  on app.physical_wants (account_id, added_at desc, discogs_release_id desc);

-- Finds the local album of a page of editions by title, read per key.
create index if not exists local_albums_library_lower_title_idx
  on library.local_albums (library_id, lower(title));

do $$
declare
  writer text;
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    execute 'grant select on table app.physical_editions, app.physical_copies, app.physical_wants to album_haven_readonly';
  end if;
  foreach writer in array array['album_haven_app', 'album_haven_migrator'] loop
    if exists (select 1 from pg_roles where rolname = writer) then
      execute format('grant select, insert, update on table app.physical_editions to %I', writer);
      execute format('grant select, insert, update, delete on table app.physical_copies, app.physical_wants to %I', writer);
      execute format('grant usage, select on sequence app.physical_copies_id_seq to %I', writer);
    end if;
  end loop;
end $$;
