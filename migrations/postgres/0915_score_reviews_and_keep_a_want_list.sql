-- 0915_score_reviews_and_keep_a_want_list.sql
-- depends on: 0913_add_release_reviews_and_member_sites.sql
--
-- New Releases (owner, 2026-12-29): reviews sorted by rating across sites that count differently, reviews of past
-- years, pictures and album pages for albums only a shop or a review names, and a notice when a wanted album is out.
--
-- integration.release_reviews.score: the rating on one scale of 0 to 100; null when the review states none.
--   score_by: who gave it, 'site' or 'claude' (an estimate made from the review's text); '' without a score.
--   page_checked_at: when the review's own page was read for what its feed leaves out.
-- integration.release_catalog.hidden_reason 'page': an album known only from a shop or a review. It has a page of
--   its own and can be added, but is not listed among the new or upcoming releases.
--   cover_checked_at: when a cover was last looked for by name.
-- integration.release_review_archives: how far the one-time read of a site's older reviews has come.
-- library.added_releases.released_seen_at: when the "Album released" notice of a wanted album was dismissed.
--
-- Rollback: drop the table, the columns and the indexes; delete the catalogue's 'page' rows.

alter table integration.release_reviews
  add column if not exists score smallint check (score between 0 and 100),
  add column if not exists score_by text not null default '' check (score_by in ('', 'site', 'claude')),
  add column if not exists page_checked_at timestamptz;
create index if not exists release_reviews_identity_idx on integration.release_reviews (identity_key);
create index if not exists release_reviews_score_idx
  on integration.release_reviews (score desc, posted desc, id desc) where score is not null;
create index if not exists release_reviews_page_unchecked_idx
  on integration.release_reviews (posted desc, id desc) where page_checked_at is null;

-- The quick search by band or album name.
do $index$
declare
  trigram_schema text;
begin
  select namespace.nspname into strict trigram_schema
  from pg_catalog.pg_extension extension join pg_catalog.pg_namespace namespace on namespace.oid = extension.extnamespace
  where extension.extname = 'pg_trgm';
  execute format('create index if not exists release_reviews_name_trgm on integration.release_reviews '
    'using gin (library.fold_search_accents(artist || '' '' || title) %I.gin_trgm_ops)', trigram_schema);
end $index$;

alter table integration.release_catalog add column if not exists cover_checked_at timestamptz;

create table if not exists integration.release_review_archives (
  source text primary key check (char_length(source) between 1 and 300),
  next_page integer not null default 1 check (next_page > 0),
  pages_read integer not null default 0,
  reviews_found integer not null default 0,
  oldest date,
  finished_at timestamptz,
  updated_at timestamptz not null default now()
);

alter table library.added_releases add column if not exists released_seen_at timestamptz;

revoke all on integration.release_review_archives from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_review_archives to album_haven_app;
    grant update on library.added_releases to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_review_archives to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_review_archives to album_haven_migrator;
  end if;
end $$;
