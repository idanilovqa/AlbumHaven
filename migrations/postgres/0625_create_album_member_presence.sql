-- depends on: 0623_follow_artist_family_in_duplicate_check.sql
-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- depends on: 0530_create_album_discogs_editions.sql
-- depends on: 0500_create_album_research.sql
-- depends on: 0405_store_whole_discogs_releases.sql
-- MusicBrainz Delivery 7: whether a band's member is on one of its albums. The album's own lineup decides, never
-- the membership alone: the performer credits of its MusicBrainz release, then its Discogs release's credits
-- (0405), then a web page's lineup (0500), then the
-- years of the membership, else unknown. library.album_member_presence holds the answer per album and member; a
-- worker keeps it, some queued albums per step, from stored facts only. No request works it out.

-- Who performs on a release, credited on the release or on its recordings. Writers and producers are not kept.
-- The track identity reader (0560) stores them from the release it reads anyway: one row here per release read.
create table if not exists integration.musicbrainz_release_performer_reads (
  release_mbid uuid primary key,
  read_at timestamptz not null,
  -- The credits that are not a guest's. Zero: the release gives no lineup, and the next evidence answers.
  lineup_credits integer not null check (lineup_credits >= 0),
  -- The roles a band has one of ('lead vocals', 'drums', 'bass', 'keyboards') that those credits give somebody
  -- for the whole release or most of its tracks: a band's member with that role who is not credited is not on it.
  taken_roles text[] not null default '{}'::text[] check (cardinality(taken_roles) <= 8)
);

create table if not exists integration.musicbrainz_release_performers (
  release_mbid uuid not null references integration.musicbrainz_release_performer_reads(release_mbid) on delete cascade,
  artist_mbid uuid not null,
  primary key (release_mbid, artist_mbid)
);

create table if not exists library.album_member_presence (
  library_id bigint not null,
  album_key text not null,
  -- A member of the album's band, as MusicBrainz knows them (integration.musicbrainz_family_artists).
  artist_mbid uuid not null,
  state text not null check (state in ('on', 'not_on', 'unknown')),
  source text not null
    check (source in ('musicbrainz_credits', 'discogs_credits', 'web_lineup', 'membership_years', 'none')),
  primary key (library_id, album_key, artist_mbid),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  check ((state = 'unknown') = (source = 'none'))
);

create table if not exists library.album_member_presence_queue (
  -- One row per change, never updated: a change made while the worker works the album out adds its own.
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  -- How often the worker could not work the album out; it gives up after a few.
  attempts smallint not null default 0
);
create index if not exists album_member_presence_queue_album_idx
  on library.album_member_presence_queue (library_id, album_key);
-- The one-time fill counts what still waits of its own rows.
create index if not exists album_member_presence_queue_library_idx
  on library.album_member_presence_queue (library_id, id);

create or replace function library.queue_album_member_presence(selected_library_id bigint, album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  insert into library.album_member_presence_queue (library_id, album_key)
  select distinct selected_library_id, changed.album_key from unnest(album_keys) as changed(album_key)
  where changed.album_key is not null;
$$;
-- The queue is never searched for a row that is already there: a trigger only appends, and the worker takes an
-- album that waits more than once as one.

-- New albums, one statement at a time: a scan that adds a thousand albums queues them with one insert.
create or replace function library.album_member_presence_albums_added()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  insert into library.album_member_presence_queue (library_id, album_key)
  select added.library_id, added.album_key from added_albums added;
  return null;
end;
$$;

-- Every album of the local artists that are one of the given MusicBrainz artists.
create or replace function library.queue_album_member_presence_of(mbids uuid[])
returns void language plpgsql set search_path = pg_catalog as $$
declare
  selected record;
  family uuid[] := library.musicbrainz_family_ids(mbids);
begin
  for selected in
    select found.library_id, array_agg(found.album_key) as album_keys from (
      select albums.library_id, albums.album_key
      from library.local_artist_musicbrainz_matches matches
      join library.local_albums albums on albums.artist_id = matches.local_artist_id
      where matches.artist_mbid = any(family) and matches.state = 'matched'
      union
      select identities.library_id, identities.album_key from library.local_album_artist_identities identities
      where identities.artist_mbid = any(family)
    ) found group by found.library_id
  loop
    perform library.queue_album_member_presence(selected.library_id, selected.album_keys);
  end loop;
end;
$$;

create or replace function library.album_member_presence_source_changed()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_albums' then  -- a changed artist or year; new albums: album_member_presence_albums_added
    perform library.queue_album_member_presence(new.library_id, array[new.album_key]);
  elsif TG_TABLE_NAME = 'local_album_musicbrainz_releases' then
    if TG_OP <> 'DELETE' then
      perform library.queue_album_member_presence(new.library_id, array[new.album_key]);
    else
      perform library.queue_album_member_presence(old.library_id, array[old.album_key]);
    end if;
  elsif TG_TABLE_NAME in ('local_album_artist_identities', 'web_release_pages', 'local_album_discogs_editions',
                          'local_album_discogs_releases', 'local_album_discogs_lookups') then
    if TG_OP <> 'INSERT' then
      perform library.queue_album_member_presence(old.library_id, array[old.album_key]);
    end if;
    if TG_OP <> 'DELETE' then
      perform library.queue_album_member_presence(new.library_id, array[new.album_key]);
    end if;
  elsif TG_TABLE_NAME = 'local_artist_musicbrainz_matches' then
    if TG_OP <> 'INSERT' then
      perform library.queue_album_member_presence(old.library_id, array(
        select albums.album_key from library.local_albums albums where albums.artist_id = old.local_artist_id));
    end if;
    if TG_OP <> 'DELETE' then
      perform library.queue_album_member_presence(new.library_id, array(
        select albums.album_key from library.local_albums albums where albums.artist_id = new.local_artist_id));
    end if;
  elsif TG_TABLE_NAME = 'discogs_releases' then
    -- Its credits were stored (0405): the albums that are this release, three lookups by its id.
    insert into library.album_member_presence_queue (library_id, album_key)
    select edition.library_id, edition.album_key from library.local_album_discogs_editions edition
    where edition.discogs_release_id = new.id
    union
    select kept.library_id, kept.album_key from library.local_album_discogs_releases kept
    where kept.discogs_release_id = new.id
    union
    select lookups.library_id, lookups.album_key from library.local_album_discogs_lookups lookups
    where lookups.discogs_release_id = new.id and lookups.state = 'found';
  elsif TG_TABLE_NAME = 'musicbrainz_release_performer_reads' then
    insert into library.album_member_presence_queue (library_id, album_key)
    select decided.library_id, decided.album_key from library.local_album_musicbrainz_releases decided
    where decided.release_mbid = new.release_mbid and decided.state = 'release';
  end if;
  return null;
end;
$$;

-- The bands a person is a member of, by the person's page (forward) or the band's (backward).
create or replace function library.bands_of(persons uuid[])
returns setof uuid language sql stable set search_path = pg_catalog as $$
  select memberships.related_mbid from integration.musicbrainz_artist_relationships memberships
  where memberships.artist_mbid = any(persons) and memberships.relationship_type = 'member of band'
    and memberships.forward
  union
  select memberships.artist_mbid from integration.musicbrainz_artist_relationships memberships
  where memberships.related_mbid = any(persons) and memberships.relationship_type = 'member of band'
    and not memberships.forward;
$$;

-- A membership that comes or goes: the albums of its band. A person's other name: the bands of both names.
-- A page's relationships are written anew with every read of the page (deleted, then inserted), so changed years,
-- and the names and Discogs id of a member read with the same page, reach the albums through these two triggers.
create or replace function library.album_member_presence_relationships_changed()
returns trigger language plpgsql set search_path = pg_catalog as $$
declare
  bands uuid[];
begin
  if TG_OP = 'DELETE' then
    select array_agg(distinct case when changed.forward then changed.related_mbid else changed.artist_mbid end)
      filter (where changed.relationship_type = 'member of band')
        || array(select library.bands_of(array_agg(changed.artist_mbid) || array_agg(changed.related_mbid))
                 from old_relationships changed where changed.relationship_type = 'is person')
      into bands from old_relationships changed;
  else
    select array_agg(distinct case when changed.forward then changed.related_mbid else changed.artist_mbid end)
      filter (where changed.relationship_type = 'member of band')
        || array(select library.bands_of(array_agg(changed.artist_mbid) || array_agg(changed.related_mbid))
                 from new_relationships changed where changed.relationship_type = 'is person')
      into bands from new_relationships changed;
  end if;
  if cardinality(bands) > 0 then
    perform library.queue_album_member_presence_of(bands);
  end if;
  return null;
end;
$$;

revoke all on function library.queue_album_member_presence(bigint, text[]), library.bands_of(uuid[]),
  library.queue_album_member_presence_of(uuid[]), library.album_member_presence_source_changed(),
  library.album_member_presence_albums_added(),
  library.album_member_presence_relationships_changed() from public;

-- A row that comes or goes queues its album; an update only when one of the columns the lineup reads really
-- changed: a scan or a save that writes an album's row back as it was queues nothing.
create index if not exists local_album_discogs_editions_release_idx
  on library.local_album_discogs_editions (discogs_release_id) where discogs_release_id is not null;
drop trigger if exists album_member_presence_album on library.local_albums;
create trigger album_member_presence_album
  after insert on library.local_albums referencing new table as added_albums
  for each statement execute function library.album_member_presence_albums_added();
drop trigger if exists album_member_presence_album_changed on library.local_albums;
create trigger album_member_presence_album_changed
  after update of artist_id, release_year on library.local_albums
  for each row when ((old.artist_id, old.release_year) is distinct from (new.artist_id, new.release_year))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_release on library.local_album_musicbrainz_releases;
create trigger album_member_presence_release
  after insert or delete on library.local_album_musicbrainz_releases
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_release_changed on library.local_album_musicbrainz_releases;
create trigger album_member_presence_release_changed
  after update of state, release_mbid, release_group_mbid on library.local_album_musicbrainz_releases
  for each row when ((old.state, old.release_mbid, old.release_group_mbid) is distinct from (new.state, new.release_mbid, new.release_group_mbid))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_identity on library.local_album_artist_identities;
create trigger album_member_presence_identity
  after insert or delete on library.local_album_artist_identities
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_identity_changed on library.local_album_artist_identities;
create trigger album_member_presence_identity_changed
  after update of artist_mbid on library.local_album_artist_identities
  for each row when ((old.artist_mbid) is distinct from (new.artist_mbid))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_web_page on library.web_release_pages;
create trigger album_member_presence_web_page
  after insert or delete on library.web_release_pages
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_web_page_changed on library.web_release_pages;
create trigger album_member_presence_web_page_changed
  after update of lineup, proves_album on library.web_release_pages
  for each row when ((old.lineup, old.proves_album) is distinct from (new.lineup, new.proves_album))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_discogs_edition on library.local_album_discogs_editions;
create trigger album_member_presence_discogs_edition
  after insert or delete on library.local_album_discogs_editions
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_discogs_edition_changed on library.local_album_discogs_editions;
create trigger album_member_presence_discogs_edition_changed
  after update of state, discogs_release_id on library.local_album_discogs_editions
  for each row when ((old.state, old.discogs_release_id) is distinct from (new.state, new.discogs_release_id))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_discogs_release on library.local_album_discogs_releases;
create trigger album_member_presence_discogs_release
  after insert or delete on library.local_album_discogs_releases
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_discogs_release_changed on library.local_album_discogs_releases;
create trigger album_member_presence_discogs_release_changed
  after update of discogs_release_id on library.local_album_discogs_releases
  for each row when ((old.discogs_release_id) is distinct from (new.discogs_release_id))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_discogs_lookup on library.local_album_discogs_lookups;
create trigger album_member_presence_discogs_lookup
  after insert or delete on library.local_album_discogs_lookups
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_discogs_lookup_changed on library.local_album_discogs_lookups;
create trigger album_member_presence_discogs_lookup_changed
  after update of state, discogs_release_id on library.local_album_discogs_lookups
  for each row when ((old.state, old.discogs_release_id) is distinct from (new.state, new.discogs_release_id))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_match on library.local_artist_musicbrainz_matches;
create trigger album_member_presence_match
  after insert or delete on library.local_artist_musicbrainz_matches
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_match_changed on library.local_artist_musicbrainz_matches;
create trigger album_member_presence_match_changed
  after update of state, artist_mbid on library.local_artist_musicbrainz_matches
  for each row when ((old.state, old.artist_mbid) is distinct from (new.state, new.artist_mbid))
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_discogs_credits on integration.discogs_releases;
drop trigger if exists album_member_presence_discogs_credits_changed on integration.discogs_releases;
create trigger album_member_presence_discogs_credits_changed
  after update of details_version, extraartists, tracks on integration.discogs_releases
  for each row when ((old.details_version, old.extraartists, old.tracks) is distinct from (new.details_version, new.extraartists, new.tracks) and new.details_version >= 1)
  execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_performers on integration.musicbrainz_release_performer_reads;
create trigger album_member_presence_performers
  after insert or update on integration.musicbrainz_release_performer_reads
  for each row execute function library.album_member_presence_source_changed();
drop trigger if exists album_member_presence_relationships_insert on integration.musicbrainz_artist_relationships;
create trigger album_member_presence_relationships_insert
  after insert on integration.musicbrainz_artist_relationships referencing new table as new_relationships
  for each statement execute function library.album_member_presence_relationships_changed();
drop trigger if exists album_member_presence_relationships_delete on integration.musicbrainz_artist_relationships;
create trigger album_member_presence_relationships_delete
  after delete on integration.musicbrainz_artist_relationships referencing old table as old_relationships
  for each statement execute function library.album_member_presence_relationships_changed();

-- The one-time fill: every album there is now is queued once and worked out by the worker, which shows how far it
-- is on the Library status line. A release's performers come as the track identity reader reads it.
create table if not exists library.album_member_presence_fill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total integer not null check (total >= 0),
  -- The fill's rows are those of this library up to this queue id.
  last_queue_id bigint not null,
  completed_at timestamptz
);
with queued as (
  insert into library.album_member_presence_queue (library_id, album_key)
  select albums.library_id, albums.album_key from library.local_albums albums
  where not exists (select 1 from library.album_member_presence_fill fill where fill.library_id = albums.library_id)
  returning id, library_id
)
insert into library.album_member_presence_fill (library_id, total, last_queue_id)
select library_id, count(*), max(id) from queued group by library_id
on conflict (library_id) do nothing;

revoke all on table integration.musicbrainz_release_performer_reads, integration.musicbrainz_release_performers,
  library.album_member_presence, library.album_member_presence_queue, library.album_member_presence_fill from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.musicbrainz_release_performer_reads,
      integration.musicbrainz_release_performers, library.album_member_presence,
      library.album_member_presence_queue, library.album_member_presence_fill to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.musicbrainz_release_performer_reads,
      integration.musicbrainz_release_performers, library.album_member_presence to album_haven_app;
    grant select, insert, delete on table library.album_member_presence_queue to album_haven_app;
    grant select, update on table library.album_member_presence_fill to album_haven_app;
    grant execute on function library.queue_album_member_presence(bigint, text[]), library.bands_of(uuid[]),
      library.queue_album_member_presence_of(uuid[]) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table integration.musicbrainz_release_performer_reads,
      integration.musicbrainz_release_performers, library.album_member_presence to album_haven_migrator;
    grant select, insert, delete on table library.album_member_presence_queue to album_haven_migrator;
    grant select, insert, update on table library.album_member_presence_fill to album_haven_migrator;
    grant execute on function library.queue_album_member_presence(bigint, text[]), library.bands_of(uuid[]),
      library.queue_album_member_presence_of(uuid[]) to album_haven_migrator;
  end if;
end $$;
