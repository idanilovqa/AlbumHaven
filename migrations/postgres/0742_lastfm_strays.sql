-- Plays Last.fm lists on one artist's page for an album another artist released, in place of the moves of 0732, which
-- knew only albums the page's own artist plays on.
--
-- Rollback: drop table if exists integration.lastfm_strays; drop index if exists integration.lastfm_page_items_album_idx;
--   and create integration.lastfm_play_transfers again as 0732 and 0735 did. All of it is derived: the next
--   recalculation fills it.

drop table if exists integration.lastfm_play_transfers;

create table if not exists integration.lastfm_strays (
  page_id bigint not null references integration.lastfm_artist_pages(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_key text not null,
  to_artist_id bigint not null references library.local_artists(id) on delete cascade,
  -- The album's plays on that page.
  plays bigint not null,
  -- jsonb-bound: per album (its own songs)
  -- Title key -> [plays that may be the album's, plays of the song on that page]: albums that share a song divide it.
  songs jsonb not null default '{}'::jsonb,
  -- Of two artists of a library that have the album, one connected with the page's artist gets it, then the one whose
  -- own pages list more plays of it.
  connected boolean not null,
  own_plays bigint not null,
  primary key (page_id, library_id, album_key)
);

create index if not exists lastfm_strays_to_idx on integration.lastfm_strays (to_artist_id, album_key);

-- Which pages list an album of a title, the most played first.
create index if not exists lastfm_page_items_album_idx
  on integration.lastfm_page_items (name_key, plays desc) where kind = 'album';

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_strays to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_strays to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_strays to album_haven_migrator;
  end if;
end
$$;
