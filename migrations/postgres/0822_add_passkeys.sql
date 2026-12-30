-- 0822_add_passkeys.sql
-- Additive only. Passkeys that sign a person in, and the one open passkey question a signed-in session may have.
-- A passkey's public key is not a secret; the private one never leaves the person's device.
--
-- Records no user choice and changes no rows. Rollback: drop both tables. An account whose only second step was a
-- passkey then signs in with its password alone again, so a rollback needs the owner's word.

create table if not exists app.auth_passkeys (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  credential_id bytea not null unique check (octet_length(credential_id) between 1 and 1023),
  public_key bytea not null,
  sign_count bigint not null,
  transports text[] not null default array[]::text[],
  name text not null check (char_length(name) between 1 and 60),
  created_at timestamptz not null,
  last_used_at timestamptz
);

create index if not exists auth_passkeys_account_idx on app.auth_passkeys (account_id);

create table if not exists app.auth_passkey_challenges (
  session_id bigint primary key references app.account_sessions(id) on delete cascade,
  challenge bytea not null check (octet_length(challenge) >= 16),
  expires_at timestamptz not null
);

do $$
declare
  name text;
begin
  foreach name in array array['auth_passkeys', 'auth_passkey_challenges'] loop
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
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant usage, select on sequence app.auth_passkeys_id_seq to album_haven_app;
  end if;
end $$;
