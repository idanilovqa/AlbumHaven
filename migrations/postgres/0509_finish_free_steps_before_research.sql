-- depends on: 0508_keep_research_steps.sql
-- MusicBrainz Delivery 3: whatever costs nothing comes before any paid question about an album: matching by the newest
-- rules, Discogs, the artist's own linked pages, and the lists of album pages this server keeps. An entry is ready for a
-- run (research_queue.compared_at) only once each of them has answered; one that did not makes the album wait, and
-- never counts as "not found". Additive only.

-- The step that has not answered yet; null: none was found waiting.
alter table library.research_queue add column if not exists waits_for text
  check (waits_for in ('matching', 'discogs', 'linked_pages', 'page_lists'));
-- Earlier entries were ready without these steps.
update library.research_queue set compared_at = null where priority > 0 and compared_at is not null;

-- 0507's function. A change that can be what the album waited for has it looked at again at once.
create or replace function library.queue_album_research(wanted_library_id bigint, wanted_album_key text, wanted_priority smallint)
returns void language sql set search_path = pg_catalog as $$
  insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
  values (wanted_library_id, 'album', wanted_album_key, wanted_priority)
  on conflict (library_id, album_key) where subject_kind = 'album' do update
  set priority = excluded.priority, requeued = queue.lease_owner is not null, compared_at = null,
      next_attempt_at = case when queue.waits_for is null then queue.next_attempt_at else least(queue.next_attempt_at, now()) end,
      waits_for = null
$$;

-- Sites whose own published list of album addresses this server keeps. While one is read in, albums wait for it.
create table if not exists integration.album_page_lists (
  site text primary key check (char_length(site) between 1 and 253),
  state text not null check (state in ('loading', 'loaded', 'refused')),
  updated_at timestamptz not null default now()
);

revoke all on table integration.album_page_lists from public;

-- Pages kept for an album that no answer replaces: what the app's own look found, and the outside links MusicBrainz has.
alter table library.web_release_pages add column if not exists origin text
  check (origin in ('own_look', 'album_link', 'artist_link'));
-- Confirmed without any track length, for a later search for a page that has them. Nothing starts one.
alter table library.web_release_pages add column if not exists lacks_lengths boolean not null default false;
alter table library.research_answers add column if not exists lacks_lengths boolean not null default false;
create index if not exists web_release_pages_lacks_lengths_idx on library.web_release_pages (library_id, album_key)
  where lacks_lengths and proves_album and rejected_at is null;
create index if not exists research_answers_lacks_lengths_idx on library.research_answers (library_id, album_key)
  where lacks_lengths and is_current;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.album_page_lists to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.album_page_lists to album_haven_app;
  end if;
end $$;
