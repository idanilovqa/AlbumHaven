-- 0320_create_exception_override_intents.sql
-- depends on: 0298_create_ignored_repair_intents.sql
-- An exception override (Interview, Non-album rarity, ...) marks its file's loose group (0294's trigger). A
-- save or scan marks its groups under the inventory publication lock, so an override write takes that lock
-- first, waiting at most a moment. Past that bound it keeps an intent here and answers; the drain applies
-- the intents in id order under the lock once the publication ends, and deletes them. Every read of the
-- overrides lays the pending intents over the stored rows meanwhile. The table holds only intents not yet
-- applied, and those a drain could not apply (failed_at), which reads skip.

create table if not exists library.exception_override_intents (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  -- 'upsert' merges each payload into its track's override; 'replace' also drops every other override.
  action text not null check (action in ('replace', 'upsert')),
  -- {track_key: override_payload}, normalized as the stored rows are.
  overrides jsonb not null,
  recorded_at timestamptz not null default now(),
  failed_at timestamptz,
  failure text
);
create index if not exists exception_override_intents_pending_idx
  on library.exception_override_intents (library_id, id) where failed_at is null;
-- Loose Tracks and album membership look up a file's pending override by its path (overrides ? path).
create index if not exists exception_override_intents_paths_idx
  on library.exception_override_intents using gin (overrides) where failed_at is null;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.exception_override_intents to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.exception_override_intents to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.exception_override_intents to album_haven_migrator;
  end if;
end $$;
