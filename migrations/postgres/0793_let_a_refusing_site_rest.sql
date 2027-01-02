-- depends on: 0792_make_each_free_album_search_once.sql
-- MusicBrainz Delivery 3: a site with a kept list of album pages that does not let this program in rests, longer after each
-- refusal, and is then tried with one page. Only the fourth refusal in a row leaves it out ('refused') until the server's owner has it
-- tried again. Its addresses stay.
-- And one pace for each site, shared by every program on this database.
-- Additive only. Rollback: drop both columns and the table.
alter table integration.album_page_lists add column if not exists refusals smallint not null default 0 check (refusals between 0 and 4);
alter table integration.album_page_lists add column if not exists rests_until timestamptz;

-- One refusal was enough so far: a whole list left out for it is tried again.
update integration.album_page_lists set state = 'loaded', refusals = 1
where state = 'refused' and files_total > 0 and files_read >= files_total;

-- When a site may next be asked, robots.txt included: whoever asks takes a turn first. Rows a day old are removed as turns are taken.
create table if not exists integration.site_request_times (
  site text primary key check (char_length(site) between 1 and 253),
  next_at timestamptz not null
);
create index if not exists site_request_times_next_at_idx on integration.site_request_times (next_at);

revoke all on table integration.site_request_times from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.site_request_times to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.site_request_times to album_haven_app;
  end if;
end $$;
