-- depends on: 0565_grant_track_identity_tables_by_name.sql
-- What a track or album title means in English where neither a release nor MusicBrainz says: one row for each
-- distinct title, asked of an AI model once, in a run the server's owner approved (0507). Whatever came of the
-- question stays, so the same title is never asked about again. Nothing is asked by this migration.
create table if not exists library.title_translations (
  library_id bigint not null references library.libraries(id) on delete cascade,
  -- md5 of the title as shown, without surrounding spaces.
  title_key text not null check (title_key ~ '^[0-9a-f]{32}$'),
  title text not null check (char_length(title) between 1 and 300),
  -- 'same': it is English already, or a name that means nothing else. 'unanswered': asked, and no usable answer.
  state text not null default 'waiting' check (state in ('waiting', 'translated', 'same', 'unanswered')),
  english text check (english is null or char_length(english) between 1 and 300),
  model text,
  created_at timestamptz not null default now(),
  answered_at timestamptz,
  primary key (library_id, title_key),
  check ((state = 'translated') = (english is not null)),
  check ((state = 'waiting') = (answered_at is null))
);
-- The titles a run takes in, oldest first.
create index if not exists title_translations_waiting_idx on library.title_translations (library_id, created_at, title_key)
  where state = 'waiting';

do $$
begin
  revoke all on library.title_translations from public;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.title_translations to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.title_translations to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.title_translations to album_haven_migrator;
  end if;
end $$;
