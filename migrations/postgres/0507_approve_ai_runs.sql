-- depends on: 0506_group_albums_for_research.sql
-- No AI provider is called unless the server's owner switched AI on and approved a run: what it is about, how many
-- albums at most and the most it may cost. Each call names its run and is refused without one. Nothing runs after this
-- migration until the owner says so.

-- At most one row; no row: off.
create table if not exists app.ai_settings (
  settings_key smallint primary key default 1 check (settings_key = 1),
  enabled boolean not null default false,
  updated_at timestamptz not null default now()
);

create table if not exists ops.ai_runs (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  -- Whatever feature asks names its own kind. 'new_albums' takes in albums added after its approval.
  kind text not null check (kind ~ '^[a-z][a-z_]{0,31}$'),
  item_limit integer not null check (item_limit > 0),
  cost_limit_usd numeric(12, 6) not null check (cost_limit_usd > 0),
  state text not null default 'running' check (state in ('running', 'done', 'limit_reached', 'stopped')),
  approved_at timestamptz not null default now(),
  approved_by_account_id bigint references app.accounts(id) on delete set null,
  ended_at timestamptz,
  check ((state = 'running') = (ended_at is null))
);
-- One of a kind at a time.
create unique index if not exists ai_runs_running_idx on ops.ai_runs (library_id, kind) where state = 'running';
create index if not exists ai_runs_account_idx on ops.ai_runs (approved_by_account_id);

-- What the run may ask about, fixed when it is approved. For an album its key.
create table if not exists ops.ai_run_items (
  run_id bigint not null references ops.ai_runs(id) on delete cascade,
  item_key text not null,
  finished_at timestamptz,
  primary key (run_id, item_key)
);
create index if not exists ai_run_items_open_idx on ops.ai_run_items (run_id, item_key) where finished_at is null;

alter table ops.research_calls add column if not exists run_id bigint references ops.ai_runs(id) on delete set null;
create index if not exists research_calls_run_idx on ops.research_calls (run_id) where run_id is not null;

-- Which groups a run covers. Rounds 3 and 4 are runs of their own now.
alter table app.album_research_settings add column if not exists unmatched boolean not null default true;
alter table app.album_research_settings drop column if exists deepest_round;

-- When everything about the entry that costs nothing was last done; null: not since it was queued. What is left waits for
-- a run. 0500's and 0502's functions with it.
alter table library.research_queue add column if not exists compared_at timestamptz;
create index if not exists research_queue_free_idx on library.research_queue (id) where priority = 0 or compared_at is null;
-- The albums no page proved in either of the first two rounds: no run for albums takes them, and no count holds them.
create index if not exists research_answers_left_open_idx on library.research_answers (library_id, album_key)
  where subject_kind = 'album' and is_current and round >= 2 and verdict in ('not_sure', 'not_found') and not second_opinion_due;
create or replace function library.queue_album_research(wanted_library_id bigint, wanted_album_key text, wanted_priority smallint)
returns void language sql set search_path = pg_catalog as $$
  insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
  values (wanted_library_id, 'album', wanted_album_key, wanted_priority)
  on conflict (library_id, album_key) where subject_kind = 'album' do update
  set priority = excluded.priority, requeued = queue.lease_owner is not null, compared_at = null
$$;
create or replace function library.queue_web_fact_check(wanted_library_id bigint, wanted_album_key text)
returns void language sql set search_path = pg_catalog as $$
  insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
  select albums.library_id, 'album', albums.album_key, 0
  from library.local_albums albums
  where albums.library_id = wanted_library_id and albums.album_key = wanted_album_key
    and exists (select 1 from library.web_facts facts
                where facts.library_id = albums.library_id and facts.album_key = albums.album_key)
  on conflict (library_id, album_key) where subject_kind = 'album' do update
  set requeued = queue.lease_owner is not null, compared_at = null
$$;

-- 'app': the program itself found the page behind the artist's own links; no provider was asked.
alter table library.research_answers drop constraint if exists research_answers_provider_check;
alter table library.research_answers add constraint research_answers_provider_check
  check (provider in ('claude', 'openai', 'app'));
alter table library.web_facts drop constraint if exists web_facts_provider_check;
alter table library.web_facts add constraint web_facts_provider_check check (provider in ('claude', 'openai', 'app'));

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table app.ai_settings, ops.ai_runs, ops.ai_run_items to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table app.ai_settings to album_haven_app;
    grant select, insert, update, delete on table ops.ai_runs, ops.ai_run_items to album_haven_app;
    grant usage, select on sequence ops.ai_runs_id_seq to album_haven_app;
  end if;
end $$;
