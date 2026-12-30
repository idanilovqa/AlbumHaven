-- depends on: 0503_set_album_research_scope.sql
-- What the server's admins are told when the AI providers stop answering: one row per event, not per album or call.
-- Additive only.

-- A provider's own spending limit rests a key like the app's cap does.
alter table ops.research_key_blocks drop constraint if exists research_key_blocks_reason_check;
alter table ops.research_key_blocks add constraint research_key_blocks_reason_check
  check (reason in ('out_of_credit', 'key_refused', 'provider_limit'));
-- When that limit ends, where the provider said so; the key is still tried again every day.
alter table ops.research_key_blocks add column if not exists resets_at timestamptz;

create table if not exists ops.ai_notices (
  -- A limit's holds its month, so it is raised once per month; a key's own trouble names the key.
  notice_key text primary key check (char_length(notice_key) between 1 and 64),
  reason text not null check (reason in ('capped', 'provider_limit', 'out_of_credit', 'key_refused')),
  -- The key it is about, as provider:slot; null for a limit of every key.
  key_name text check (key_name is null or key_name ~ '^(claude|openai):[1-9]$'),
  provider text not null check (provider in ('claude', 'openai')),
  -- When it ends by itself; null when nobody said.
  resets_at timestamptz,
  -- Whether the work waits, or goes on with another key.
  work_waits boolean not null,
  -- jsonb-bound: per notice, one entry for each kind of work, each {count, one, many}
  waiting jsonb not null default '[]'::jsonb check (jsonb_typeof(waiting) = 'array' and jsonb_array_length(waiting) <= 20),
  raised_at timestamptz not null,
  resolved_at timestamptz
);
create index if not exists ai_notices_open_idx on ops.ai_notices (raised_at) where resolved_at is null;

-- Who was shown a notice's pop-up: it comes once for each admin.
create table if not exists ops.ai_notice_views (
  notice_key text not null references ops.ai_notices(notice_key) on delete cascade,
  account_id bigint not null references app.accounts(id) on delete cascade,
  primary key (notice_key, account_id)
);
create index if not exists ai_notice_views_account_idx on ops.ai_notice_views (account_id);

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table ops.ai_notices, ops.ai_notice_views to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table ops.ai_notices, ops.ai_notice_views to album_haven_app;
  end if;
end $$;
