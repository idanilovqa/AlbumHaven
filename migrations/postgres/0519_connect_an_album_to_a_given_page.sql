-- depends on: 0518_name_songs_of_a_note_as_shown.sql
-- MusicBrainz Delivery 3: the web page a person asks to connect an album to, while it is not connected: Claude is to read
-- it, too few of the songs are on it, or it could not be read. One row an album, read and written by key; it goes when the
-- page is connected or taken off. Additive only.
-- jsonb-bound: per album

create table if not exists library.album_page_requests (
  library_id bigint not null,
  album_key text not null,
  url text not null check (url ~ '^https://' and char_length(url) <= 2048),
  state text not null check (state in ('asking', 'few_fit', 'failed')),
  -- One sentence for the person who asked: why the page was not used.
  message text check (char_length(message) between 1 and 300),
  -- The page as it was read, with at most 200 tracks and 1000 pairs of the album's files; no text of the page
  page jsonb check (jsonb_typeof(page) = 'object'),
  requested_by_account_id bigint references app.accounts(id) on delete set null,
  requested_at timestamptz not null,
  -- The approved run that pays for the question.
  run_id bigint references ops.ai_runs(id) on delete set null,
  attempt_count smallint not null default 0,
  next_attempt_at timestamptz not null,
  primary key (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  check ((state = 'few_fit') = (page is not null))
);
create index if not exists album_page_requests_asking_idx on library.album_page_requests (next_attempt_at) where state = 'asking';
create index if not exists album_page_requests_account_idx on library.album_page_requests (requested_by_account_id);
create index if not exists album_page_requests_run_idx on library.album_page_requests (run_id) where run_id is not null;

-- Problematic Files shows how the request stands.
create or replace function library.mark_page_request_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare request library.album_page_requests;
begin
  if TG_OP = 'DELETE' then request := old; else request := new; end if;
  perform library.mark_problematic_album_dirty(albums.library_id, albums.id) from library.local_albums albums
  where albums.library_id = request.library_id and albums.album_key = request.album_key;
  return null;
end $$;
revoke all on function library.mark_page_request_album() from public;
drop trigger if exists album_page_request_change on library.album_page_requests;
create trigger album_page_request_change after insert or delete on library.album_page_requests
  for each row execute function library.mark_page_request_album();
drop trigger if exists album_page_request_update on library.album_page_requests;
create trigger album_page_request_update after update on library.album_page_requests
  for each row when ((old.url, old.state, old.message, old.page) is distinct from (new.url, new.state, new.message, new.page))
  execute function library.mark_page_request_album();

revoke all on table library.album_page_requests from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.album_page_requests to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.album_page_requests to album_haven_app;
  end if;
end $$;
