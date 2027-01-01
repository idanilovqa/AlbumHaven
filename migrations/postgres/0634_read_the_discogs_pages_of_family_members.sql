-- depends on: 0620_create_musicbrainz_artist_family.sql
-- depends on: 0623_follow_artist_family_in_duplicate_check.sql
-- depends on: 0633_compare_discogs_relationships_without_a_join.sql
-- MusicBrainz Delivery 7: a band Discogs says a member of the opened band belongs to is family too. Delivery 4 reads
-- the Discogs pages of the library's own artists only; the enrichment worker now also reads those of the members of
-- its bands, one request each, and again when a page is older than 90 days and the band is looked at again.
--
-- The step that keeps an artist's family links (0623) says whose page it wants; a page read queues, by key, the
-- artists whose family it can change. No page load asks Discogs.
-- Rollback: drop the trigger artist_family_links_discogs_people and its function, create queue_discogs_family_links
-- again as 0623 has it, drop the two tables and the index.
create table if not exists integration.discogs_family_people (
  discogs_artist_id bigint primary key check (discogs_artist_id > 0),
  -- null: read, and nobody asked for it again.
  due_at timestamptz,
  read_at timestamptz,
  failure_count integer not null default 0 check (failure_count >= 0)
);
create index if not exists discogs_family_people_due_idx
  on integration.discogs_family_people (due_at, discogs_artist_id) where due_at is not null;

-- A person by the Discogs page MusicBrainz links them to.
create index if not exists musicbrainz_family_artists_discogs_idx
  on integration.musicbrainz_family_artists (discogs_artist_id) where discogs_artist_id is not null;

-- As in 0623, and the bands of the library whose MusicBrainz page names one of the given Discogs artists a member.
create or replace function library.queue_discogs_family_links(discogs_ids bigint[])
returns void language plpgsql set search_path = pg_catalog as $$
declare
  selected record;
  people uuid[];
begin
  for selected in
    select identities.library_id, array_agg(identities.local_artist_id) as artist_ids
    from library.libraries libraries
    join library.local_artist_discogs_identities identities on identities.library_id = libraries.id
    where identities.state = 'found' and identities.discogs_artist_id = any(array(
      select unnest(discogs_ids)
      union select stored.related_discogs_artist_id from integration.discogs_artist_relationships stored
        where stored.discogs_artist_id = any(discogs_ids)
      union select stored.discogs_artist_id from integration.discogs_artist_relationships stored
        where stored.related_discogs_artist_id = any(discogs_ids)
      -- Discogs lists an alias on both pages.
      union select (alias.value ->> 'id')::bigint from integration.discogs_artists artist
        cross join lateral jsonb_array_elements(artist.aliases) as alias(value)
        where artist.id = any(discogs_ids) and alias.value ->> 'id' ~ '^[1-9][0-9]{0,17}$'))
    group by identities.library_id
  loop
    perform library.queue_artist_family_links(selected.library_id, selected.artist_ids);
  end loop;
  people := array(select artist.mbid from integration.musicbrainz_family_artists artist
                  where artist.discogs_artist_id = any(discogs_ids));
  if people = '{}' then
    return;
  end if;
  people := library.musicbrainz_family_ids(people);
  for selected in
    select matches.library_id, array_agg(matches.local_artist_id) as artist_ids
    from library.libraries libraries
    join library.local_artist_musicbrainz_matches matches on matches.library_id = libraries.id
    where matches.state = 'matched' and matches.artist_mbid = any(library.musicbrainz_family_ids(array(
      select stored.artist_mbid from integration.musicbrainz_artist_relationships stored
      where stored.related_mbid = any(people) and not stored.forward)))
    group by matches.library_id
  loop
    perform library.queue_artist_family_links(selected.library_id, selected.artist_ids);
  end loop;
end;
$$;

-- A band the library comes to know on Discogs is family of the other bands of its members, whose own pages may name
-- it already: everybody related to it is asked about too, not only the band.
create or replace function library.discogs_family_band_identified()
returns trigger language plpgsql set search_path = pg_catalog as $$
declare
  bands bigint[] := '{}';
begin
  if TG_OP <> 'INSERT' and old.state = 'found' then
    bands := bands || old.discogs_artist_id;
  end if;
  if TG_OP <> 'DELETE' and new.state = 'found' then
    bands := bands || new.discogs_artist_id;
  end if;
  if TG_OP = 'UPDATE' and (old.state, old.discogs_artist_id) is not distinct from (new.state, new.discogs_artist_id) then
    return null;
  end if;
  bands := array(
    select stored.related_discogs_artist_id from integration.discogs_artist_relationships stored
      where stored.discogs_artist_id = any(bands) and stored.kind = 'member'
    union select stored.discogs_artist_id from integration.discogs_artist_relationships stored
      where stored.related_discogs_artist_id = any(bands) and stored.kind = 'group');
  if bands <> '{}' then
    perform library.queue_discogs_family_links(bands);
  end if;
  return null;
end;
$$;
drop trigger if exists artist_family_links_discogs_people on library.local_artist_discogs_identities;
create trigger artist_family_links_discogs_people
  after insert or delete or update of state, discogs_artist_id on library.local_artist_discogs_identities
  for each row execute function library.discogs_family_band_identified();

-- The one-time part: every artist whose family is known already is worked out once more, which asks for its members'
-- pages. The worker shows how far it is on the Library status line until the pages asked for are read.
create table if not exists integration.discogs_family_people_fill (
  only_row boolean primary key default true check (only_row),
  -- The fill's rows of library.artist_family_link_queue are those up to this id.
  last_queue_id bigint not null,
  completed_at timestamptz
);
with queued as (
  insert into library.artist_family_link_queue (library_id, local_artist_id)
  select known.library_id, known.local_artist_id from (
    select matches.library_id, matches.local_artist_id
    from library.local_artist_musicbrainz_matches matches
    join integration.musicbrainz_family_artists artist on artist.mbid = matches.artist_mbid
    where matches.state = 'matched' and (artist.read_at is not null or artist.merged_into is not null)
    union
    select identities.library_id, identities.local_artist_id
    from library.local_artist_discogs_identities identities
    where identities.state = 'found' and identities.certainty_tier is null
  ) known
  where not exists (select 1 from integration.discogs_family_people_fill)
  returning id
)
insert into integration.discogs_family_people_fill (last_queue_id)
select max(id) from queued having count(*) > 0
on conflict (only_row) do nothing;

revoke all on function library.queue_discogs_family_links(bigint[]), library.discogs_family_band_identified() from public;
revoke all on table integration.discogs_family_people, integration.discogs_family_people_fill from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.discogs_family_people, integration.discogs_family_people_fill
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table integration.discogs_family_people to album_haven_app;
    grant select, update on table integration.discogs_family_people_fill to album_haven_app;
    grant execute on function library.queue_discogs_family_links(bigint[]) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update on table integration.discogs_family_people, integration.discogs_family_people_fill
      to album_haven_migrator;
    grant execute on function library.queue_discogs_family_links(bigint[]) to album_haven_migrator;
  end if;
end $$;
