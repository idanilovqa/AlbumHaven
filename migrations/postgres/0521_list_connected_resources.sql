-- depends on: 0520_keep_copied_track_lists.sql
-- MusicBrainz Delivery 3: an album's connected resources. A page a person added (chose from its address, or pasted the
-- text of) is told from one that was found; an album page of a site that refuses programs is kept as a link nobody read;
-- and the one source an album's tags are corrected from can be a person's own choice. Read and written by the album's key.
-- No row is given a choice nobody made: only the page already chosen in the app (chosen_at, written by that action alone)
-- is marked as added by that person.

-- How a person added the page: 'chosen' by its address, 'pasted' as text copied from it. Null for a page that was found.
alter table library.web_release_pages add column if not exists added_by text check (added_by in ('chosen', 'pasted'));
alter table library.web_release_pages add column if not exists added_at timestamptz;
alter table library.web_release_pages add column if not exists added_by_account_id bigint references app.accounts(id) on delete set null;
alter table library.web_release_pages drop constraint if exists web_release_pages_added_check;
alter table library.web_release_pages add constraint web_release_pages_added_check check ((added_by is null) = (added_at is null));
create index if not exists web_release_pages_added_account_idx on library.web_release_pages (added_by_account_id)
  where added_by_account_id is not null;
-- What a pasted text gave beside label, year and line-up, which the row has already.
alter table library.web_release_pages add column if not exists catalogue_number text check (char_length(catalogue_number) between 1 and 128);
update library.web_release_pages set added_by = 'chosen', added_at = chosen_at, added_by_account_id = chosen_by_account_id
where chosen_at is not null and added_by is null;

-- 'unread_link': the address of the album's own page on a site that lets no program read it, as an answer found it. It
-- has no track list and proves nothing.
alter table library.web_release_pages drop constraint if exists web_release_pages_origin_check;
alter table library.web_release_pages add constraint web_release_pages_origin_check
  check (origin in ('own_look', 'album_link', 'artist_link', 'unread_link'));

-- 'owner': read from text the library owner pasted, who says which page it is from.
alter table library.web_facts drop constraint if exists web_facts_provider_check;
alter table library.web_facts add constraint web_facts_provider_check check (provider in ('claude', 'openai', 'app', 'owner'));

-- The request is about pasted text, which the server holds only until it is read.
alter table library.album_page_requests add column if not exists pasted boolean not null default false;
-- Problematic Files says which of the two is being read (0519's mark).
drop trigger if exists album_page_request_update on library.album_page_requests;
create trigger album_page_request_update after update on library.album_page_requests
  for each row when ((old.url, old.state, old.message, old.page, old.pasted)
                     is distinct from (new.url, new.state, new.message, new.page, new.pasted))
  execute function library.mark_page_request_album();

-- The source an album's tags are corrected from, where a person chose it; without a row the app's own order decides.
create table if not exists library.album_tag_sources (
  library_id bigint not null,
  album_key text not null,
  source text not null check (source in ('musicbrainz', 'discogs', 'web')),
  -- The release's MBID, the Discogs release's number, or the page's address: the choice holds while the album still has it.
  reference text not null check (char_length(reference) between 1 and 2048),
  chosen_by_account_id bigint references app.accounts(id) on delete set null,
  chosen_at timestamptz not null,
  primary key (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create index if not exists album_tag_sources_account_idx on library.album_tag_sources (chosen_by_account_id)
  where chosen_by_account_id is not null;

-- The choice decides what the album is compared with (0260's marks).
create or replace function library.mark_tag_source_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare chosen library.album_tag_sources;
begin
  if TG_OP = 'DELETE' then chosen := old; else chosen := new; end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = chosen.library_id and albums.album_key = chosen.album_key;
  return null;
end $$;
revoke all on function library.mark_tag_source_album() from public;
drop trigger if exists album_tag_source_change on library.album_tag_sources;
create trigger album_tag_source_change after insert or delete or update of source, reference on library.album_tag_sources
  for each row execute function library.mark_tag_source_album();

revoke all on table library.album_tag_sources from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.album_tag_sources to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.album_tag_sources to album_haven_app;
  end if;
end $$;
