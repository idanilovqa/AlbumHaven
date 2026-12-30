-- depends on: 0507_approve_ai_runs.sql
-- What each question about an album did on the web, in order: every search with the links it returned, and every page
-- the provider tried with whether it opened. Addresses only, no page text. Read for one album by key; no page of the
-- library loads it.
create table if not exists library.research_steps (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  asked_at timestamptz not null,
  round smallint not null check (round between 1 and 4),
  provider text not null check (provider in ('claude', 'openai')),
  query text check (char_length(query) between 1 and 500),
  links text[] not null default '{}' check (cardinality(links) <= 100),
  url text check (char_length(url) between 1 and 2048),
  opened boolean,
  check ((query is null) <> (url is null)),
  check ((url is null) = (opened is null)),
  check (url is null or cardinality(links) = 0),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create index if not exists research_steps_album_idx on library.research_steps (library_id, album_key, id);

revoke all on table library.research_steps from public;
revoke all on sequence library.research_steps_id_seq from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.research_steps to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.research_steps to album_haven_app;
    grant usage, select on sequence library.research_steps_id_seq to album_haven_app;
  end if;
end $$;
