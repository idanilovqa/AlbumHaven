-- Discogs account of a user, and the changes waiting to be sent to it. One row per user: each member connects
-- their own Discogs account and nobody else's token is ever used for them. Token and secret are stored encrypted
-- (music_app/services/credential_encryption.py). A disconnected row keeps only the username, so connecting a
-- different Discogs account later can be noticed.
-- Rollback: drop table integration.discogs_outbox, integration.discogs_oauth_requests, integration.discogs_accounts;
--           alter table app.physical_copies drop column discogs_instance_id, drop column discogs_folder_id.

create table if not exists integration.discogs_accounts (
  account_id bigint primary key references app.accounts(id) on delete cascade,
  discogs_username text not null,
  token_encrypted text not null default '',
  token_secret_encrypted text not null default '',
  state text not null default 'connected',
  connected_at timestamptz not null default now(),
  last_full_read_at timestamptz,
  last_sync_at timestamptz,
  last_error text not null default '',
  constraint discogs_accounts_state_check check (state in ('connected', 'confirm_account', 'revoked', 'disconnected'))
);

-- A sign-in that was started and not finished. Discogs lets it live 15 minutes.
create table if not exists integration.discogs_oauth_requests (
  request_token text primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  request_secret_encrypted text not null,
  return_origin text not null,
  created_at timestamptz not null default now()
);

create index if not exists discogs_oauth_requests_account_idx on integration.discogs_oauth_requests (account_id);

create table if not exists integration.discogs_outbox (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  action text not null,
  release_id bigint not null,
  copy_id bigint,
  payload jsonb not null default '{}'::jsonb,
  attempts integer not null default 0,
  next_try_at timestamptz not null default now(),
  last_error text not null default '',
  created_at timestamptz not null default now(),
  constraint discogs_outbox_action_check check (action in ('add_copy', 'update_copy', 'remove_copy', 'add_want', 'remove_want'))
);

create index if not exists discogs_outbox_account_idx on integration.discogs_outbox (account_id, id);

alter table app.physical_copies add column if not exists discogs_instance_id bigint;
alter table app.physical_copies add column if not exists discogs_folder_id bigint;
create unique index if not exists physical_copies_account_instance_idx
  on app.physical_copies (account_id, discogs_instance_id) where discogs_instance_id is not null;

do $$
declare
  writer text;
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    execute 'grant select (account_id, discogs_username, state, connected_at, last_full_read_at, last_sync_at, last_error) on table integration.discogs_accounts to album_haven_readonly';
    execute 'grant select on table integration.discogs_outbox to album_haven_readonly';
  end if;
  foreach writer in array array['album_haven_app', 'album_haven_migrator'] loop
    if exists (select 1 from pg_roles where rolname = writer) then
      execute format('grant select, insert, update, delete on table integration.discogs_accounts, integration.discogs_oauth_requests, integration.discogs_outbox to %I', writer);
      execute format('grant usage, select on sequence integration.discogs_outbox_id_seq to %I', writer);
    end if;
  end loop;
end $$;
