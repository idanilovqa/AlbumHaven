-- depends on: 0509_finish_free_steps_before_research.sql
-- MusicBrainz Delivery 3: album addresses a site publishes, kept so that an album is looked up in this database and never
-- by the site's own search; what a stored page says of its track list; and the step that comes after the paid question.
-- Additive only.

alter table library.research_queue drop constraint if exists research_queue_waits_for_check;
alter table library.research_queue add constraint research_queue_waits_for_check
  check (waits_for in ('matching', 'discogs', 'linked_pages', 'page_lists', 'youtube'));

-- 'not_loaded' and 'loading' make albums wait; 'refused' (the site turns this program away) and 'off' leave the list out.
alter table integration.album_page_lists drop constraint if exists album_page_lists_state_check;
alter table integration.album_page_lists add constraint album_page_lists_state_check
  check (state in ('not_loaded', 'loading', 'loaded', 'refused', 'off'));
alter table integration.album_page_lists add column if not exists files_total integer not null default 0 check (files_total >= 0);
alter table integration.album_page_lists add column if not exists files_read integer not null default 0 check (files_read >= 0);
insert into integration.album_page_lists (site, state) values ('musify.club', 'not_loaded') on conflict (site) do nothing;

-- The files of a list, so that one that did not change is not read again.
create table if not exists integration.album_page_list_files (
  site text not null references integration.album_page_lists (site) on delete cascade,
  address text not null check (char_length(address) between 1 and 2048),
  changed text,
  addresses integer not null check (addresses >= 0),
  read_at timestamptz not null default now(),
  primary key (site, address)
);

-- One address each. name_key: 64 bits of the folded words before the year (album_page_lists.name_key); slug: as it stands
-- in the address, without the site and the page's number.
create table if not exists integration.album_page_addresses (
  site text not null references integration.album_page_lists (site) on delete cascade,
  page_number bigint not null,
  name_key bigint not null,
  release_year smallint,
  slug text not null check (char_length(slug) between 1 and 1000),
  primary key (site, page_number)
);
create index if not exists album_page_addresses_name_idx on integration.album_page_addresses (site, name_key);

-- from_search: the list was copied from a search result and nobody could hold it against the page, so nothing of it changes
-- a tag without the library owner's approval. titles_cleaned: the page writes a name or number before every title, removed.
alter table library.web_release_pages add column if not exists from_search boolean not null default false;
alter table library.web_release_pages add column if not exists titles_cleaned boolean not null default false;

-- When the free steps that come after the paid question have looked at an album it left open.
alter table library.research_answers add column if not exists later_looked_at timestamptz;
create index if not exists research_answers_later_look_idx on library.research_answers (id)
  where is_current and subject_kind = 'album' and round >= 2 and not second_opinion_due
    and verdict in ('not_sure', 'not_found') and later_looked_at is null;

revoke all on table integration.album_page_list_files, integration.album_page_addresses from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.album_page_list_files, integration.album_page_addresses to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.album_page_list_files, integration.album_page_addresses to album_haven_app;
  end if;
end $$;
