-- 0821_add_two_step_sign_in.sql
-- Additive only. Two-step sign-in with an authenticator app: the app's sealed key, one-time recovery codes,
-- sign-ins that wait for a code after a correct password, and browsers that need no code for 30 days.
-- Codes, tokens and keys are kept only as digests or sealed with ALBUM_HAVEN_SECRETS_KEY.
--
-- Records no user choice and changes no rows. Rollback: drop the four tables. An account that had the second step
-- on then signs in with its password alone again, so a rollback needs the owner's word.

create table if not exists app.auth_totp_factors (
  account_id bigint not null references app.accounts(id) on delete cascade,
  state text not null check (state in ('pending', 'active')),
  sealed_key text not null check (sealed_key like 'sealed1:%'),
  last_accepted_step bigint not null default 0,
  created_at timestamptz not null,
  primary key (account_id, state)
);

create table if not exists app.auth_recovery_codes (
  account_id bigint not null references app.accounts(id) on delete cascade,
  code_hash bytea not null check (octet_length(code_hash) = 32),
  used_at timestamptz,
  primary key (account_id, code_hash)
);

create table if not exists app.auth_pending_sign_ins (
  token_hash bytea primary key check (octet_length(token_hash) = 32),
  account_id bigint not null references app.accounts(id) on delete cascade,
  credential_version integer not null,
  wrong_codes integer not null default 0,
  created_at timestamptz not null,
  expires_at timestamptz not null check (expires_at > created_at)
);

create index if not exists auth_pending_sign_ins_account_idx on app.auth_pending_sign_ins (account_id);

create table if not exists app.auth_trusted_devices (
  token_hash bytea primary key check (octet_length(token_hash) = 32),
  account_id bigint not null references app.accounts(id) on delete cascade,
  session_id bigint not null references app.account_sessions(id) on delete cascade,
  credential_version integer not null,
  expires_at timestamptz not null
);

create index if not exists auth_trusted_devices_account_idx on app.auth_trusted_devices (account_id);
create index if not exists auth_trusted_devices_session_idx on app.auth_trusted_devices (session_id);

do $$
declare
  name text;
begin
  foreach name in array array[
    'auth_totp_factors', 'auth_recovery_codes', 'auth_pending_sign_ins', 'auth_trusted_devices'
  ] loop
    if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
      execute format('revoke all on table app.%I from album_haven_readonly', name);
    end if;
    if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
      execute format('revoke all on table app.%I from album_haven_app', name);
      execute format('grant select, insert, update, delete on table app.%I to album_haven_app', name);
    end if;
    if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
      execute format('grant all privileges on table app.%I to album_haven_migrator', name);
    end if;
  end loop;
end $$;
