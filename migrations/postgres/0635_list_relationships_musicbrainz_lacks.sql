-- depends on: 0376_list_cue_sheets_without_album_in_problematic_files.sql
-- depends on: 0530_create_album_discogs_editions.sql
-- depends on: 0623_follow_artist_family_in_duplicate_check.sql
-- depends on: 0634_read_the_discogs_pages_of_family_members.sql
-- MusicBrainz Delivery 7: Problematic Files can list a membership Discogs states and MusicBrainz lacks ("MBID: Missing
-- relationship"), one entry per band and member. library.missing_artist_relationships is the one definition of such a
-- pair; every change that can make or end one marks the pair, by key, for the Problematic Files evaluator.
--
-- An entry is no album, so its mark lies with those of the CUE sheets, the other entries without one:
-- library.problematic_dirty_cue_sources, with source kind 'artist_relationship', "<band>:<member>" (Discogs ids) as the
-- identity and root 0. This changes no stored row. The app lists no pair until its own switch
-- (missing_relationships.LISTED) is on; the index backfill of that release lists the pairs there are by then.
-- Rollback: drop the four triggers and the six functions, and delete the marks of that source kind.

-- Of the given pairs of Discogs ids, those Discogs calls band and member and MusicBrainz does not relate, for each
-- library that holds one of the two. Certain only: each is the Discogs page of exactly one MusicBrainz artist, whose own
-- page was read to its end, and neither page names the other in any role the app keeps. A one-person "band" is no
-- band to MusicBrainz, which relates such a name to its person in another way.
create or replace function library.missing_artist_relationships(bands bigint[], members bigint[])
returns table (library_id bigint, band_discogs_id bigint, member_discogs_id bigint, band_mbid uuid, member_mbid uuid,
               band_name text, member_name text, band_kind text, active boolean)
language sql stable security definer set search_path = pg_catalog as $$
  select present.library_id, pair.band, pair.member, band.mbid, member.mbid, band.name, member.name, band.artist_kind,
         said.active
  from (select distinct given.band, given.member from unnest(bands, members) as given(band, member)) pair
  cross join lateral (
    select stored.mbid, stored.name, stored.artist_kind from integration.musicbrainz_family_artists stored
    where stored.discogs_artist_id = pair.band and stored.merged_into is null
      and stored.read_at is not null and stored.complete and stored.artist_kind is distinct from 'Person'
      and not exists (select 1 from integration.musicbrainz_family_artists other
                      where other.discogs_artist_id = pair.band and other.merged_into is null
                        and other.mbid <> stored.mbid)
    offset 0
  ) band
  cross join lateral (
    select stored.mbid, stored.name from integration.musicbrainz_family_artists stored
    where stored.discogs_artist_id = pair.member and stored.merged_into is null
      and stored.read_at is not null and stored.complete
      and not exists (select 1 from integration.musicbrainz_family_artists other
                      where other.discogs_artist_id = pair.member and other.merged_into is null
                        and other.mbid <> stored.mbid)
    offset 0
  ) member
  -- On either one's Discogs page; the member's own wins.
  cross join lateral (
    select stated.active from (
      select own.active, 0 as side from integration.discogs_artist_relationships own
      where own.discogs_artist_id = pair.member and own.kind = 'group' and own.related_discogs_artist_id = pair.band
      union all
      select listed.active, 1 from integration.discogs_artist_relationships listed
      where listed.discogs_artist_id = pair.band and listed.kind = 'member'
        and listed.related_discogs_artist_id = pair.member
    ) stated order by stated.side limit 1
  ) said
  -- The ids each is or was known by: a page may still name one MusicBrainz has merged since.
  cross join lateral (
    select library.musicbrainz_family_ids(array[band.mbid]) as band,
           library.musicbrainz_family_ids(array[member.mbid]) as member
    offset 0
  ) ids
  cross join lateral (
    select distinct matches.library_id from library.local_artist_musicbrainz_matches matches
    where matches.state = 'matched' and matches.artist_mbid = any(ids.band || ids.member)
  ) present
  where not exists (select 1 from integration.musicbrainz_artist_relationships named
                    where named.artist_mbid = any(ids.band) and named.related_mbid = any(ids.member))
    and not exists (select 1 from integration.musicbrainz_artist_relationships named
                    where named.artist_mbid = any(ids.member) and named.related_mbid = any(ids.band))
$$;

-- Marks the given pairs that are missing now, and those listed already: nothing else can change the list.
create or replace function library.mark_missing_artist_relationships(bands bigint[], members bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.problematic_dirty_cue_sources (library_id, item_key, root_id, source_kind, source_identity)
  select marked.library_id, 'missing-relationship::' || marked.identity, 0, 'artist_relationship', marked.identity
  from (
    select missing.library_id, missing.band_discogs_id || ':' || missing.member_discogs_id as identity
    from library.missing_artist_relationships(bands, members) missing
    union
    select items.library_id, pair.band || ':' || pair.member
    from unnest(bands, members) as pair(band, member)
    cross join library.libraries libraries
    join library.problematic_index_items items
      on items.library_id = libraries.id
     and items.item_key = 'missing-relationship::' || pair.band || ':' || pair.member
  ) marked
  order by marked.library_id, marked.identity
  on conflict (library_id, item_key) do update set marked_xid = excluded.marked_xid
    where library.problematic_dirty_cue_sources.marked_xid is distinct from excluded.marked_xid;
$$;

-- The pairs one of the given Discogs artists is in.
create or replace function library.mark_missing_relationships_of(discogs_ids bigint[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  bands bigint[];
  members bigint[];
begin
  if coalesce(cardinality(discogs_ids), 0) = 0 then
    return;
  end if;
  select array_agg(pair.band), array_agg(pair.member) into bands, members from (
    select case stored.kind when 'member' then stored.discogs_artist_id else stored.related_discogs_artist_id end as band,
           case stored.kind when 'member' then stored.related_discogs_artist_id else stored.discogs_artist_id end as member
    from (
      select own.discogs_artist_id, own.kind, own.related_discogs_artist_id
      from integration.discogs_artist_relationships own where own.discogs_artist_id = any(discogs_ids)
      union
      select other.discogs_artist_id, other.kind, other.related_discogs_artist_id
      from integration.discogs_artist_relationships other where other.related_discogs_artist_id = any(discogs_ids)
    ) stored
  ) pair;
  if bands is not null then
    perform library.mark_missing_artist_relationships(bands, members);
  end if;
end;
$$;

-- A Discogs page that names somebody new, or no longer names somebody. A page read again unchanged only updates rows.
create or replace function library.missing_relationships_discogs_changed()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  bands bigint[];
  members bigint[];
begin
  select array_agg(case changed.kind when 'member' then changed.discogs_artist_id
                                     else changed.related_discogs_artist_id end),
         array_agg(case changed.kind when 'member' then changed.related_discogs_artist_id
                                     else changed.discogs_artist_id end)
    into bands, members from changed_relationships as changed;
  if bands is not null then
    perform library.mark_missing_artist_relationships(bands, members);
  end if;
  return null;
end;
$$;
drop trigger if exists missing_relationships_discogs_insert on integration.discogs_artist_relationships;
create trigger missing_relationships_discogs_insert
  after insert on integration.discogs_artist_relationships referencing new table as changed_relationships
  for each statement execute function library.missing_relationships_discogs_changed();
drop trigger if exists missing_relationships_discogs_delete on integration.discogs_artist_relationships;
create trigger missing_relationships_discogs_delete
  after delete on integration.discogs_artist_relationships referencing old table as changed_relationships
  for each statement execute function library.missing_relationships_discogs_changed();

-- A MusicBrainz page that was read. Checked at the end of its transaction: the page's relationships are written after
-- the row of its artist.
create or replace function library.missing_relationships_page_read()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  discogs_ids bigint[] := array(
    select stored.discogs_artist_id from integration.musicbrainz_family_artists stored
    where stored.mbid = any(library.musicbrainz_family_ids(array[new.mbid])));
begin
  if TG_OP = 'UPDATE' then
    discogs_ids := discogs_ids || old.discogs_artist_id;
  end if;
  perform library.mark_missing_relationships_of(array_remove(discogs_ids, null));
  return null;
end;
$$;
drop trigger if exists missing_relationships_page on integration.musicbrainz_family_artists;
create constraint trigger missing_relationships_page
  after insert or update of read_at, merged_into, discogs_artist_id on integration.musicbrainz_family_artists
  deferrable initially deferred
  for each row when (new.read_at is not null or new.merged_into is not null)
  execute function library.missing_relationships_page_read();

-- An artist of the library that gets, changes or loses its MusicBrainz artist.
create or replace function library.missing_relationships_match_changed()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  mbids uuid[] := '{}';
begin
  if TG_OP = 'UPDATE' and (old.state, old.artist_mbid) is not distinct from (new.state, new.artist_mbid) then
    return null;
  end if;
  if TG_OP <> 'INSERT' and old.state = 'matched' then
    mbids := mbids || old.artist_mbid;
  end if;
  if TG_OP <> 'DELETE' and new.state = 'matched' then
    mbids := mbids || new.artist_mbid;
  end if;
  if mbids <> '{}' then
    perform library.mark_missing_relationships_of(array(
      select stored.discogs_artist_id from integration.musicbrainz_family_artists stored
      where stored.mbid = any(library.musicbrainz_family_ids(mbids)) and stored.discogs_artist_id is not null));
  end if;
  return null;
end;
$$;
drop trigger if exists missing_relationships_match on library.local_artist_musicbrainz_matches;
create trigger missing_relationships_match
  after insert or delete or update of state, artist_mbid on library.local_artist_musicbrainz_matches
  for each row execute function library.missing_relationships_match_changed();

revoke all on function library.missing_artist_relationships(bigint[], bigint[]),
  library.mark_missing_artist_relationships(bigint[], bigint[]), library.mark_missing_relationships_of(bigint[]),
  library.missing_relationships_discogs_changed(), library.missing_relationships_page_read(),
  library.missing_relationships_match_changed() from public;
do $$
declare
  role_name text;
begin
  foreach role_name in array array['album_haven_app', 'album_haven_readonly', 'album_haven_migrator'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      execute format('grant execute on function library.missing_artist_relationships(bigint[], bigint[]) to %I',
                     role_name);
    end if;
  end loop;
end $$;
