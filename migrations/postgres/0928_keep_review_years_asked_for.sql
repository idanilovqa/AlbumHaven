-- 0928_keep_review_years_asked_for.sql
-- depends on: 0915_score_reviews_and_keep_a_want_list.sql
--
-- A member asks for the reviews of an older year (owner, 2027-01-01): the sites' older pages are read in the
-- background, and a notice says when the year is there.
-- integration.release_review_year_requests: one row for each year a member asked for, until they dismiss its notice.
-- integration.release_review_archives.last_page_reached: the site has no older page, whatever year is asked for.
-- integration.release_review_archives.failed_reads: reads in a row that got no answer; a site that keeps failing is
--   left alone, so a year does not wait for it for ever.
--
-- Rollback: drop the table and the two columns.

create table if not exists integration.release_review_year_requests (
  year smallint not null check (year between 1990 and 2100),
  account_id bigint not null references app.accounts(id) on delete cascade,
  asked_at timestamptz not null default now(),
  primary key (account_id, year)
);
create index if not exists release_review_year_requests_year_idx
  on integration.release_review_year_requests (year);

alter table integration.release_review_archives
  add column if not exists last_page_reached boolean not null default false,
  add column if not exists failed_reads smallint not null default 0;

revoke all on integration.release_review_year_requests from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_review_year_requests to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_review_year_requests to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_review_year_requests to album_haven_migrator;
  end if;
end $$;
