-- depends on: 0513_put_the_artists_own_pages_first.sql
-- MusicBrainz Delivery 3: which music sites have shown albums of this library, kept page by page as the pages are stored,
-- refused and forgotten. It only orders where a search looks first; it proves nothing.
alter table integration.music_sites
  add column if not exists albums_confirmed integer not null default 0 check (albums_confirmed >= 0),
  add column if not exists lists_with_lengths integer not null default 0 check (lists_with_lengths >= 0),
  add column if not exists lists_from_search integer not null default 0 check (lists_from_search >= 0),
  -- Questions whose search took in the site and returned no page of it; and its pages that did not open.
  add column if not exists searched_in_vain integer not null default 0 check (searched_in_vain >= 0),
  add column if not exists refused_count integer not null default 0 check (refused_count >= 0),
  add column if not exists refused_at timestamptz;
create index if not exists music_sites_in_vain_idx on integration.music_sites (searched_in_vain desc) where searched_in_vain >= 20;

-- The albums each site has confirmed, with what was counted for each, so that it can be taken away again.
create table if not exists integration.music_site_albums (
  host text not null references integration.music_sites(host) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_key text not null check (char_length(album_key) between 1 and 2048),
  with_lengths boolean not null,
  from_search boolean not null,
  traits text[] not null check (cardinality(traits) <= 8),
  primary key (library_id, album_key, host)
);
create index if not exists music_site_albums_host_idx on integration.music_site_albums (host);

-- How many albums of a style, a country or a script each site has confirmed: "style:metal", "country:JP", "script:cyrillic".
create table if not exists integration.music_site_traits (
  trait text not null check (char_length(trait) between 3 and 300),
  host text not null references integration.music_sites(host) on delete cascade,
  albums_confirmed integer not null check (albums_confirmed >= 0),
  primary key (trait, host)
);
create index if not exists music_site_traits_rank_idx on integration.music_site_traits (trait, albums_confirmed desc, host);
create index if not exists music_site_traits_host_idx on integration.music_site_traits (host);

create or replace function library.album_site_traits(for_library bigint, for_album text) returns text[]
language sql stable set search_path = pg_catalog, pg_temp as $$
  select array(select distinct trait from (
    select 'style:' || case when genres.tag ~ 'metal|grindcore|djent' then 'metal'
                            when genres.tag ~ '\mprog|art rock|krautrock|zeuhl|canterbury|symphonic rock' then 'progressive'
                            when genres.tag ~ 'jazz|\mbop|bebop|fusion|\mswing\M' then 'jazz'
                            else genres.tag end as trait
    from (select lower(ranked.tag_name) as tag from integration.musicbrainz_artist_display_genres ranked
          where ranked.artist_mbid = named.artist_mbid and ranked.display_rank <= 3) genres
    union all
    select 'country:' || listed.country_code
    from (select countries.country_code from integration.musicbrainz_artist_countries countries
          where countries.artist_mbid = named.artist_mbid order by countries.country_code limit 3) listed
    union all
    select 'script:' || case when named.words ~ '[\u0400-\u04ff]' then 'cyrillic'
                             when named.words ~ '[\u3040-\u30ff\u3400-\u9fff]' then 'japanese' end
  ) traits where trait is not null order by trait)
  from (
    select coalesce(decision.artist_mbid, identities.artist_mbid, matches.artist_mbid) as artist_mbid,
           concat_ws(' ', albums.title, artists.name) as words
    from library.local_albums albums
    left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
    where albums.library_id = for_library and albums.album_key = for_album
  ) named
$$;

-- One site and one album, by key: what is counted for them is what the album's pages there say now.
create or replace function library.count_music_site_album(for_site text, for_library bigint, for_album text) returns void
language plpgsql set search_path = pg_catalog, pg_temp as $$
declare
  counted integration.music_site_albums;
  now_there record;
  -- Each artist has an address of its own there.
  site_host text := case when for_site like '%.bandcamp.com' then 'bandcamp.com' else for_site end;
begin
  select bool_or(not pages.lacks_lengths) as with_lengths, bool_and(pages.from_search) as from_search into now_there
  from library.web_release_pages pages
  where pages.library_id = for_library and pages.album_key = for_album and pages.proves_album and pages.rejected_at is null
    -- An artist's own website has no album of another artist.
    and (not pages.artists_own or site_host = 'bandcamp.com')
    and (pages.site = site_host or site_host = 'bandcamp.com' and pages.site like '%.bandcamp.com');
  select * into counted from integration.music_site_albums albums
  where albums.library_id = for_library and albums.album_key = for_album and albums.host = site_host;
  if (counted.with_lengths, counted.from_search) is not distinct from (now_there.with_lengths, now_there.from_search) then
    return;
  end if;
  if counted.host is not null then
    delete from integration.music_site_albums albums
    where albums.library_id = for_library and albums.album_key = for_album and albums.host = site_host;
    update integration.music_sites sites
    set albums_confirmed = sites.albums_confirmed - 1,
        lists_with_lengths = sites.lists_with_lengths - counted.with_lengths::integer,
        lists_from_search = sites.lists_from_search - counted.from_search::integer
    where sites.host = site_host;
    update integration.music_site_traits traits set albums_confirmed = traits.albums_confirmed - 1
    where traits.host = site_host and traits.trait = any(counted.traits);
  end if;
  if now_there.with_lengths is not null then
    insert into integration.music_sites as sites (host, albums_confirmed, lists_with_lengths, lists_from_search)
    values (site_host, 1, now_there.with_lengths::integer, now_there.from_search::integer)
    on conflict (host) do update
    set albums_confirmed = sites.albums_confirmed + 1,
        lists_with_lengths = sites.lists_with_lengths + excluded.lists_with_lengths,
        lists_from_search = sites.lists_from_search + excluded.lists_from_search, last_seen_at = now();
    insert into integration.music_site_albums (host, library_id, album_key, with_lengths, from_search, traits)
    values (site_host, for_library, for_album, now_there.with_lengths, now_there.from_search,
            coalesce(library.album_site_traits(for_library, for_album), '{}'))
    returning * into counted;
    insert into integration.music_site_traits as traits (trait, host, albums_confirmed)
    select trait, site_host, 1 from unnest(counted.traits) as named(trait)
    on conflict (trait, host) do update set albums_confirmed = traits.albums_confirmed + 1;
  end if;
end $$;

create or replace function library.learn_from_web_page() returns trigger
language plpgsql set search_path = pg_catalog, pg_temp as $$
begin
  if tg_op = 'DELETE' then
    perform library.count_music_site_album(old.site, old.library_id, old.album_key);
  else
    perform library.count_music_site_album(new.site, new.library_id, new.album_key);
  end if;
  return null;
end $$;

drop trigger if exists web_release_pages_learn on library.web_release_pages;
create trigger web_release_pages_learn
  after insert or delete or update of proves_album, rejected_at, lacks_lengths, from_search, artists_own on library.web_release_pages
  for each row execute function library.learn_from_web_page();

-- What the pages kept before this say. The table is filled by research alone, so it is small.
select library.count_music_site_album(pages.site, pages.library_id, pages.album_key)
from (select distinct site, library_id, album_key from library.web_release_pages where proves_album and rejected_at is null) pages;

revoke all on table integration.music_site_albums, integration.music_site_traits from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.music_site_albums, integration.music_site_traits to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.music_site_albums, integration.music_site_traits to album_haven_app;
  end if;
end $$;
