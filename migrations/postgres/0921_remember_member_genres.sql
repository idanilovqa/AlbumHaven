-- 0921_remember_member_genres.sql
-- depends on: 0910_create_release_catalog.sql
--
-- The genres of New Releases a member is interested in (owner, 2026-12-30): New and Upcoming open with them selected.
-- One row per chosen genre, read by account; no row means every genre is shown.
--
-- Rollback: drop the table.

create table if not exists integration.release_member_genres (
  account_id bigint not null references app.accounts(id) on delete cascade,
  genre text not null check (char_length(genre) between 1 and 40),
  primary key (account_id, genre)
);

revoke all on integration.release_member_genres from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_member_genres to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_member_genres to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_member_genres to album_haven_migrator;
  end if;
end $$;
