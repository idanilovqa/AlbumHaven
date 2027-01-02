-- depends on: 0915_score_reviews_and_keep_a_want_list.sql
-- 0917_keep_a_want_list_per_member.sql
--
-- Each member has their own want list (owner, 2026-12-30).
--
-- library.release_wants: one row per member and wanted album, with when that member dismissed its "Album released"
-- notice. library.added_releases stays what the library's shared gallery shows: a row there lasts while anyone wants it.
--
-- Whoever added an album keeps it on their own list; that is the recorded action, nothing is guessed.
-- Reads are by (library, member). Additive only. Rollback: drop the table.

create table if not exists library.release_wants (
  library_id bigint not null,
  account_id bigint not null references app.accounts(id) on delete cascade,
  release_id bigint not null,
  added_at timestamptz not null default now(),
  released_seen_at timestamptz,
  primary key (library_id, account_id, release_id),
  foreign key (library_id, release_id) references library.added_releases (library_id, release_id) on delete cascade
);
create index if not exists release_wants_release_idx on library.release_wants (library_id, release_id);
create index if not exists release_wants_account_idx on library.release_wants (account_id);

insert into library.release_wants (library_id, account_id, release_id, added_at, released_seen_at)
select library_id, added_by_account_id, release_id, added_at, released_seen_at
from library.added_releases where added_by_account_id is not null
on conflict do nothing;

revoke all on library.release_wants from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.release_wants to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.release_wants to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.release_wants to album_haven_migrator;
  end if;
end $$;
