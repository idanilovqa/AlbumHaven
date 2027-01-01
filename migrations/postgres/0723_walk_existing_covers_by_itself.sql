-- depends on: 0720_look_again_at_anothers_cover_after_a_release_change.sql
-- Additive. The free look at the covers albums came with starts by itself: the cover worker walks
-- library.album_cover_states by its primary key, a small batch at a time, once for each version of the free rules
-- (cover_judgment_postgres.EXISTING_COVER_RULE), and lets the albums of each batch wait for their look.
--
-- library.existing_cover_pass is that walk's one row: its cursor, its progress and, once completed_at is set, the
-- marker that keeps it from running again until the rule version rises. It holds no user choice.
-- album_cover_states.looked_under is the rule version an album was last taken under by the walk: nullable, no
-- default, so no row is rewritten.
-- Rollback leaves the table and the column unused.
create table if not exists library.existing_cover_pass (
  only_one boolean primary key default true check (only_one),
  rule_version smallint not null check (rule_version > 0),
  after_album_id bigint not null default 0,
  walked_albums bigint not null default 0,
  total_albums bigint not null,
  started_at timestamptz not null default now(),
  completed_at timestamptz,
  constraint existing_cover_pass_counts_check check (total_albums >= 0 and walked_albums >= 0)
);

alter table library.album_cover_states
  add column if not exists looked_under smallint;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on library.existing_cover_pass to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.existing_cover_pass to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.existing_cover_pass to album_haven_migrator;
  end if;
end $$;
