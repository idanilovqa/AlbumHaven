-- depends on: 0776_count_other_local_editions_by_key.sql
-- MusicBrainz Delivery 2: the edition of an album that only Discogs knows, treated as one MusicBrainz knows.
--
-- 1. Where the edition's own songs stand (0765's columns, on both tables that hold an album's Discogs match). The plain
--    edition is the album's MusicBrainz release group where one is known, else the main release of the Discogs master.
--    Read as 0765 does, only for an album that shows an edition: edition_read_due marks it, kept by the statement that
--    writes the album's shown values; edition_checked says the match was read, found or not. The idle step of the
--    Discogs lookups reads the marked matches by partial indexes, a few at a time, and never on a page request. The
--    albums that show an edition now are marked here.
-- 2. Whether the library holds another edition (0766): two albums only Discogs knows, matched to different releases of
--    one master. An album with a MusicBrainz release is judged by that release alone.
--
-- Rollback: drop the triggers, the new functions, the columns and the table, and restore 0766's partners and 0776's count.

create table if not exists integration.discogs_masters (
  id bigint primary key check (id > 0),
  -- The release Discogs shows for the master; null when Discogs has no such master or release any more.
  main_release_id bigint references integration.discogs_releases(id) on delete restrict,
  refreshed_at timestamptz not null
);
comment on table integration.discogs_masters is
  'The main release of each Discogs master an edition was compared with, asked for once.';
revoke all on table integration.discogs_masters from public;

-- jsonb-bound: per album, at most one [disc, track] pair per local track.
alter table library.local_album_discogs_lookups
  add column if not exists edition_read_due boolean not null default false,
  add column if not exists edition_checked boolean not null default false,
  add column if not exists edition_placement text
    constraint local_album_discogs_lookups_edition_placement_check
    check (edition_placement in ('after', 'inside', 'none')),
  add column if not exists edition_own_tracks jsonb not null default '[]'::jsonb
    constraint local_album_discogs_lookups_edition_own_tracks_check
    check (jsonb_typeof(edition_own_tracks) = 'array');
-- jsonb-bound: per album, at most one [disc, track] pair per local track.
alter table library.local_album_discogs_releases
  add column if not exists edition_read_due boolean not null default false,
  add column if not exists edition_checked boolean not null default false,
  add column if not exists edition_placement text
    constraint local_album_discogs_releases_edition_placement_check
    check (edition_placement in ('after', 'inside', 'none')),
  add column if not exists edition_own_tracks jsonb not null default '[]'::jsonb
    constraint local_album_discogs_releases_edition_own_tracks_check
    check (jsonb_typeof(edition_own_tracks) = 'array');

create index if not exists local_album_discogs_lookups_edition_read_idx
  on library.local_album_discogs_lookups (library_id, album_key) where edition_read_due;
create index if not exists local_album_discogs_releases_edition_read_idx
  on library.local_album_discogs_releases (library_id, album_key) where edition_read_due;
create index if not exists discogs_releases_master_idx
  on integration.discogs_releases (master_id) where master_id is not null;

-- The Discogs release of an album without a MusicBrainz release: the artist fallback's, else a lookup's.
create or replace function library.local_album_discogs_only_release(p_library_id bigint, p_album_key text)
returns table (release_id bigint, master_id bigint)
language sql stable security definer rows 1 set search_path = pg_catalog as $$
  select releases.id, releases.master_id
  from integration.discogs_releases releases
  where releases.id = coalesce(
      (select kept.discogs_release_id from library.local_album_discogs_releases kept
       where kept.library_id = p_library_id and kept.album_key = p_album_key),
      (select lookups.discogs_release_id from library.local_album_discogs_lookups lookups
       where lookups.library_id = p_library_id and lookups.album_key = p_album_key and lookups.state = 'found'))
    and not exists (select 1 from library.local_album_musicbrainz_releases decision
                    where decision.library_id = p_library_id and decision.album_key = p_album_key
                      and decision.state = 'release')
$$;
revoke all on function library.local_album_discogs_only_release(bigint, text) from public;

-- The library's albums matched to a release of one Discogs master, MusicBrainz' own among them.
create or replace function library.local_albums_of_discogs_master(p_library_id bigint, p_master_id bigint)
returns setof bigint
language sql stable security definer rows 2 set search_path = pg_catalog as $$
  select album.id
  from integration.discogs_releases releases
  cross join lateral (
    select kept.album_key from library.local_album_discogs_releases kept
    where kept.discogs_release_id = releases.id and kept.library_id = p_library_id
    union
    select lookups.album_key from library.local_album_discogs_lookups lookups
    where lookups.discogs_release_id = releases.id and lookups.library_id = p_library_id and lookups.state = 'found'
  ) matched
  cross join lateral (
    select albums.id from library.local_albums albums
    where albums.library_id = p_library_id and albums.album_key = matched.album_key offset 0
  ) album
  where releases.master_id = p_master_id
$$;
revoke all on function library.local_albums_of_discogs_master(bigint, bigint) from public;

-- 0766's, with the albums of the same Discogs master. A replaced function loses the row count 0776 gave it.
create or replace function library.local_album_edition_partners(
  p_library_id bigint, p_album_id bigint, p_artist_id bigint, p_title text, p_release_group_mbid uuid)
returns setof bigint
language sql stable security definer rows 2 set search_path = pg_catalog as $$
  select albums.id from library.local_albums albums
  where albums.artist_id = p_artist_id and lower(btrim(albums.title)) = lower(btrim(p_title))
    and albums.library_id = p_library_id and albums.id <> p_album_id
  union
  select albums.id
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  where decision.release_group_mbid = p_release_group_mbid and decision.library_id = p_library_id
    and decision.state = 'release' and albums.id <> p_album_id
  union
  select partner.id
  from library.local_albums own
  cross join lateral library.local_album_discogs_only_release(own.library_id, own.album_key) discogs
  cross join lateral library.local_albums_of_discogs_master(own.library_id, discogs.master_id) partner(id)
  where own.id = p_album_id and partner.id <> p_album_id
$$;

-- 0776's, with a third pair of releases that decide alone: two that only Discogs knows.
create or replace function library.local_album_has_other_edition(p_album_id bigint)
returns boolean
language sql stable security definer set search_path = pg_catalog as $$
  with own as materialized (
    select albums.id, albums.library_id, albums.artist_id, albums.title,
           lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) as edition,
           certain.release_group_mbid, certain.release_mbid,
           discogs.release_id as discogs_release_id, discogs.master_id as discogs_master_id
    from library.local_albums albums
    left join lateral library.local_album_certain_release(albums.library_id, albums.album_key) certain on true
    left join lateral library.local_album_discogs_only_release(albums.library_id, albums.album_key) discogs on true
    where albums.id = p_album_id
  ), judged as (
    select own.id as partner_id, true as is_edition from own
    union all
    select albums.id,
           case when own.release_mbid is not null and certain.release_mbid is not null
                then own.release_group_mbid = certain.release_group_mbid and own.release_mbid <> certain.release_mbid
                when own.discogs_release_id = discogs.release_id then false
                when own.discogs_master_id is not null and discogs.master_id is not null
                then own.discogs_master_id = discogs.master_id
                else albums.artist_id = own.artist_id and lower(btrim(albums.title)) = lower(btrim(own.title))
                     and lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) <> own.edition end
    from own
    cross join lateral library.local_album_edition_partners(
      own.library_id, own.id, own.artist_id, own.title, own.release_group_mbid) partner(id)
    cross join lateral (
      select keyed.id, keyed.library_id, keyed.album_key, keyed.artist_id, keyed.title, keyed.metadata
      from library.local_albums keyed where keyed.id = partner.id offset 0
    ) albums
    left join lateral library.local_album_certain_release(albums.library_id, albums.album_key) certain on true
    left join lateral library.local_album_discogs_only_release(albums.library_id, albums.album_key) discogs on true
  ), present as (
    select judged.partner_id from judged
    where judged.is_edition and coalesce((
      select true from library.local_tracks tracks
      where tracks.album_id = judged.partner_id
        and (coalesce((select true from library.local_track_files files
                       where files.track_id = tracks.id and files.scan_cache_stale is false limit 1), false)
             or coalesce((select true from library.cue_track_segments segments
                          where segments.track_id = tracks.id limit 1), false))
      limit 1), false)
  )
  select count(*) > 1 and bool_or(present.partner_id = p_album_id) from present
$$;

-- An album whose match changes is marked by the triggers of 0404 and 0766, and its refresh reaches those it joins; this
-- marks one of those it leaves: one that only Discogs knows, whose own refresh reaches the rest.
create or replace function library.mark_discogs_edition_left(
  p_library_id bigint, p_album_key text, p_discogs_release_id bigint)
returns void
language sql security definer set search_path = pg_catalog as $$
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from integration.discogs_releases releases
  cross join lateral library.local_albums_of_discogs_master(p_library_id, releases.master_id) partner(id)
  cross join lateral (
    select keyed.id, keyed.album_key from library.local_albums keyed where keyed.id = partner.id offset 0
  ) albums
  cross join lateral library.local_album_discogs_only_release(p_library_id, albums.album_key) discogs
  where releases.id = p_discogs_release_id and albums.album_key <> p_album_key
    and discogs.master_id = releases.master_id
  limit 1
$$;
revoke all on function library.mark_discogs_edition_left(bigint, text, bigint) from public;

create or replace function library.capture_discogs_edition_left()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_discogs_edition_left(old.library_id, old.album_key, old.discogs_release_id);
  return null;
end;
$$;
revoke all on function library.capture_discogs_edition_left() from public;

-- A match that decides before one the album keeps: a MusicBrainz release, or the artist fallback's before a lookup's.
create or replace function library.capture_discogs_edition_overruled()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_discogs_edition_left(new.library_id, new.album_key, lookups.discogs_release_id)
  from library.local_album_discogs_lookups lookups
  where lookups.library_id = new.library_id and lookups.album_key = new.album_key and lookups.state = 'found';
  if tg_table_name = 'local_album_musicbrainz_releases' then
    perform library.mark_discogs_edition_left(new.library_id, new.album_key, kept.discogs_release_id)
    from library.local_album_discogs_releases kept
    where kept.library_id = new.library_id and kept.album_key = new.album_key;
  end if;
  return null;
end;
$$;
revoke all on function library.capture_discogs_edition_overruled() from public;

drop trigger if exists local_album_releases_discogs_overruled_added on library.local_album_musicbrainz_releases;
create trigger local_album_releases_discogs_overruled_added
  after insert on library.local_album_musicbrainz_releases
  for each row when (new.state = 'release')
  execute function library.capture_discogs_edition_overruled();
drop trigger if exists local_album_releases_discogs_overruled_changed on library.local_album_musicbrainz_releases;
create trigger local_album_releases_discogs_overruled_changed
  after update of state on library.local_album_musicbrainz_releases
  for each row when (old.state <> 'release' and new.state = 'release')
  execute function library.capture_discogs_edition_overruled();
drop trigger if exists local_album_discogs_releases_overruled on library.local_album_discogs_releases;
create trigger local_album_discogs_releases_overruled
  after insert on library.local_album_discogs_releases
  for each row execute function library.capture_discogs_edition_overruled();

drop trigger if exists local_album_discogs_lookups_edition_left on library.local_album_discogs_lookups;
create trigger local_album_discogs_lookups_edition_left
  after update of state, discogs_release_id on library.local_album_discogs_lookups
  for each row when (old.state = 'found' and old.discogs_release_id is distinct from new.discogs_release_id)
  execute function library.capture_discogs_edition_left();
drop trigger if exists local_album_discogs_lookups_edition_deleted on library.local_album_discogs_lookups;
create trigger local_album_discogs_lookups_edition_deleted
  after delete on library.local_album_discogs_lookups
  for each row when (old.state = 'found')
  execute function library.capture_discogs_edition_left();
drop trigger if exists local_album_discogs_releases_edition_left on library.local_album_discogs_releases;
create trigger local_album_discogs_releases_edition_left
  after update of discogs_release_id on library.local_album_discogs_releases
  for each row when (old.discogs_release_id is distinct from new.discogs_release_id)
  execute function library.capture_discogs_edition_left();
drop trigger if exists local_album_discogs_releases_edition_deleted on library.local_album_discogs_releases;
create trigger local_album_discogs_releases_edition_deleted
  after delete on library.local_album_discogs_releases
  for each row execute function library.capture_discogs_edition_left();

-- A match written anew forgets its placement, whoever writes it. With another release the album is compared, and marked,
-- again (0404); with the same release paired otherwise it is read again where it was read before.
create or replace function library.forget_discogs_edition()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  new.edition_read_due := old.edition_read_due or old.edition_checked;
  new.edition_checked := false;
  new.edition_placement := null;
  new.edition_own_tracks := '[]'::jsonb;
  return new;
end;
$$;
revoke all on function library.forget_discogs_edition() from public;
drop trigger if exists local_album_discogs_lookups_edition_forgotten on library.local_album_discogs_lookups;
create trigger local_album_discogs_lookups_edition_forgotten
  before update of discogs_release_id, track_pairing on library.local_album_discogs_lookups
  for each row when ((old.discogs_release_id, old.track_pairing) is distinct from (new.discogs_release_id, new.track_pairing))
  execute function library.forget_discogs_edition();
drop trigger if exists local_album_discogs_releases_edition_forgotten on library.local_album_discogs_releases;
create trigger local_album_discogs_releases_edition_forgotten
  before update of discogs_release_id, track_pairing on library.local_album_discogs_releases
  for each row when ((old.discogs_release_id, old.track_pairing) is distinct from (new.discogs_release_id, new.track_pairing))
  execute function library.forget_discogs_edition();

update library.local_album_discogs_lookups matched
set edition_read_due = true
from library.local_albums albums
where albums.library_id = matched.library_id and albums.album_key = matched.album_key
  and matched.state = 'found' and not matched.edition_checked
  and btrim(coalesce(albums.corrected_edition, albums.metadata ->> 'edition', '')) <> ''
  and not exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = matched.library_id and decision.album_key = matched.album_key
                    and decision.state = 'release');
update library.local_album_discogs_releases matched
set edition_read_due = true
from library.local_albums albums
where albums.library_id = matched.library_id and albums.album_key = matched.album_key
  and not matched.edition_checked
  and btrim(coalesce(albums.corrected_edition, albums.metadata ->> 'edition', '')) <> ''
  and not exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = matched.library_id and decision.album_key = matched.album_key
                    and decision.state = 'release');

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table integration.discogs_masters to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table integration.discogs_masters to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table integration.discogs_masters to album_haven_migrator;
  end if;
end
$privileges$;

-- Once: a refresh run (0456) over one album of each master the library holds two releases of.
do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'local-editions') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select min(albums.id), run
    from (select kept.album_key from library.local_album_discogs_releases kept where kept.library_id = library
          union
          select lookups.album_key from library.local_album_discogs_lookups lookups
          where lookups.library_id = library and lookups.state = 'found') matched
    join library.local_albums albums on albums.library_id = library and albums.album_key = matched.album_key
    cross join lateral library.local_album_discogs_only_release(library, matched.album_key) discogs
    where discogs.master_id is not null
    group by discogs.master_id
    having count(distinct discogs.release_id) > 1;
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
