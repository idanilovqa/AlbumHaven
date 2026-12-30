-- 0823_set_when_administrators_need_a_second_step.sql
-- Additive only. The date from which an account with administrator rights cannot go on without a second step: 14 days
-- after this migration is applied, so administrators are reminded at each sign-in before that. It counts only on a
-- server that offers two-step sign-in (ALBUM_HAVEN_SECRETS_KEY).
-- The shorter sessions of administrators count from the moment it is applied at the earliest, so that applying it signs
-- nobody out.
--
-- Records no user choice and changes no rows. Rollback: drop the table; the version before this one does not read it.

create table if not exists app.sign_in_policy (
  only_row boolean primary key default true check (only_row),
  administrators_need_second_step_from timestamptz not null,
  administrator_sessions_limited_from timestamptz not null default now()
);

insert into app.sign_in_policy (administrators_need_second_step_from) values (now() + interval '14 days')
on conflict (only_row) do nothing;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    revoke all on table app.sign_in_policy from album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    revoke all on table app.sign_in_policy from album_haven_app;
    grant select on table app.sign_in_policy to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on table app.sign_in_policy to album_haven_migrator;
  end if;
end $$;
