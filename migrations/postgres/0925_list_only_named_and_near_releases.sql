-- 0925_list_only_named_and_near_releases.sql
-- depends on: 0919_remember_met_albums_and_artists.sql
--
-- New and Upcoming list an album when a source names it, or when its artist is in the library or close to one the members
-- play (owner, 2027-01-01): MusicBrainz alone lists every record anybody ever entered.
--
-- * similar_artists: for an artist the members play, the artists Last.fm finds close. Read again after a month.
-- * release_catalog.near_library: an album of such an artist, listed first within its day.
-- The albums listed so far on MusicBrainz's word alone become 'page' rows: kept and opened as before, listed again by
-- the next daily read that finds them named or near.
--
-- Rollback: drop the table and the column; the next daily read lists the albums again.

create table if not exists integration.similar_artists (
  seed_key text not null,
  artist_key text not null,
  name text not null,
  match real not null,
  read_at timestamptz not null default now(),
  primary key (seed_key, artist_key)
);
create index if not exists similar_artists_artist_idx on integration.similar_artists (artist_key);

alter table integration.release_catalog add column if not exists near_library boolean not null default false;

update integration.release_catalog c set hidden_reason = 'page'
where c.hidden_reason = '' and c.source = ''
  and not exists (select 1 from integration.release_reviews r where r.identity_key = c.identity_key)
  and not exists (select 1 from integration.release_shop_links l where l.identity_key = c.identity_key)
  and not exists (select 1 from library.added_releases a where a.release_id = c.id)
  and not exists (select 1 from library.release_wants w where w.release_id = c.id)
  and not exists (select 1 from library.local_artists l
                  where library.release_artist_key(l.name) = library.release_artist_key(c.artist));

revoke all on integration.similar_artists from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.similar_artists to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.similar_artists to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.similar_artists to album_haven_migrator;
  end if;
end $$;
