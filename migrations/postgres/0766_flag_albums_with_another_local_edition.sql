-- depends on: 0760_move_album_title_editions_to_the_edition_tag.sql
-- MusicBrainz Delivery 2: whether the library holds another edition of an album, stored on the album.
--
-- Two albums with songs to play are editions of one album when
--   1. both are matched for certain, to different releases of one release group; or
--   2. one of them is not, and their files name the same album artist and title and different edition tags.
-- Two copies of one release are not, and a title alone never joins two albums.
--
-- The corrections refresh (0260) computes the flag of each album marked for it, and of the albums it may be an edition
-- of. The triggers below only append a mark, and only where an album has such a partner or is flagged, so a write that
-- changes no title, artist, edition tag, release or presence calls none of them, and no write changes another album's
-- row. After such a change one album of what it left and one of what it joined is marked: each reaches its partners.
--
-- Not followed: a library root switched off, and a CUE sheet that goes offline, keep the flag they had.
-- The one-time pass is a refresh run (0456) over one album of each such set; its progress is that run's.
-- Rollback: drop the triggers, the five functions and the column.

alter table library.local_albums
  add column if not exists other_local_edition boolean not null default false;

comment on column library.local_albums.other_local_edition is
  'Whether the library holds another edition of this album; kept by the corrections refresh.';

-- A release decision that may join two albums: certain, or chosen by hand.
create or replace function library.local_album_certain_release(p_library_id bigint, p_album_key text)
returns table (release_group_mbid uuid, release_mbid uuid)
language sql stable security definer set search_path = pg_catalog as $$
  select decision.release_group_mbid, decision.release_mbid
  from library.local_album_musicbrainz_releases decision
  where decision.library_id = p_library_id and decision.album_key = p_album_key and decision.state = 'release'
    and (decision.certainty_tier is null or decision.decision_source = 'manual')
$$;
revoke all on function library.local_album_certain_release(bigint, text) from public;

-- The library's albums of one artist and title (local_albums_artist_title_idx, 0490), and those matched into one
-- release group (local_album_musicbrainz_releases_release_group_idx, 0408), without the album itself.
create or replace function library.local_album_edition_partners(
  p_library_id bigint, p_album_id bigint, p_artist_id bigint, p_title text, p_release_group_mbid uuid)
returns setof bigint
language sql stable security definer set search_path = pg_catalog as $$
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
$$;
revoke all on function library.local_album_edition_partners(bigint, bigint, bigint, text, uuid) from public;

create or replace function library.local_album_has_other_edition(p_album_id bigint)
returns boolean
language sql stable security definer set search_path = pg_catalog as $$
  with own as (
    select albums.id, albums.library_id, albums.artist_id, albums.title,
           lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) as edition,
           certain.release_group_mbid, certain.release_mbid
    from library.local_albums albums
    left join lateral library.local_album_certain_release(albums.library_id, albums.album_key) certain on true
    where albums.id = p_album_id
  ), judged as (
    select own.id as partner_id, true as is_edition from own
    union all
    select albums.id,
           case when own.release_mbid is not null and certain.release_mbid is not null
                then own.release_group_mbid = certain.release_group_mbid and own.release_mbid <> certain.release_mbid
                else albums.artist_id = own.artist_id and lower(btrim(albums.title)) = lower(btrim(own.title))
                     and lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) <> own.edition end
    from own
    cross join lateral library.local_album_edition_partners(
      own.library_id, own.id, own.artist_id, own.title, own.release_group_mbid) partner(id)
    join library.local_albums albums on albums.id = partner.id
    left join lateral library.local_album_certain_release(albums.library_id, albums.album_key) certain on true
  ), present as (
    select judged.partner_id from judged
    where judged.is_edition and exists (
      select 1 from library.local_tracks tracks
      where tracks.album_id = judged.partner_id
        -- By key for each song: an exists() under an OR may be planned as a read of its whole table.
        and (coalesce((select true from library.local_track_files files
                       where files.track_id = tracks.id and files.scan_cache_stale is false limit 1), false)
             or coalesce((select true from library.cue_track_segments segments
                          where segments.track_id = tracks.id limit 1), false)))
  )
  select count(*) > 1 and bool_or(present.partner_id = p_album_id) from present
$$;
revoke all on function library.local_album_has_other_edition(bigint) from public;

-- Marks the album when it is flagged or has a partner (its refresh reaches them all).
create or replace function library.mark_local_album_editions(p_album_id bigint)
returns void
language sql security definer set search_path = pg_catalog as $$
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from library.local_albums albums
  left join library.local_album_musicbrainz_releases decision
    on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
  where albums.id = p_album_id
    and (albums.other_local_edition or exists (select 1 from library.local_album_edition_partners(
           albums.library_id, albums.id, albums.artist_id, albums.title, decision.release_group_mbid)))
$$;
revoke all on function library.mark_local_album_editions(bigint) from public;

create or replace function library.capture_local_edition_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_table_name = 'local_albums' then
    if tg_op <> 'INSERT' then  -- One of those left behind.
      insert into library.musicbrainz_correction_refresh_marks (album_id)
      select partner.id from library.local_album_edition_partners(
        old.library_id, old.id, old.artist_id, old.title, null) partner(id) limit 1;
    end if;
    if tg_op <> 'DELETE' then
      perform library.mark_local_album_editions(new.id);
    end if;
  elsif tg_table_name = 'local_album_musicbrainz_releases' then
    if tg_op <> 'INSERT' and old.state = 'release' then
      insert into library.musicbrainz_correction_refresh_marks (album_id)
      select albums.id
      from library.local_album_musicbrainz_releases decision
      join library.local_albums albums
        on albums.library_id = decision.library_id and albums.album_key = decision.album_key
      where decision.release_group_mbid = old.release_group_mbid and decision.library_id = old.library_id
        and decision.state = 'release' and decision.album_key <> old.album_key
      limit 1;
    end if;
    if tg_op <> 'DELETE' then
      perform library.mark_local_album_editions(albums.id) from library.local_albums albums
      where albums.library_id = new.library_id and albums.album_key = new.album_key;
    else
      perform library.mark_local_album_editions(albums.id) from library.local_albums albums
      where albums.library_id = old.library_id and albums.album_key = old.album_key;
    end if;
  elsif tg_table_name = 'local_tracks' then
    perform library.mark_local_album_editions(old.album_id);
    perform library.mark_local_album_editions(new.album_id);
  else  -- local_track_files
    if tg_op <> 'INSERT' then
      perform library.mark_local_album_editions(tracks.album_id) from library.local_tracks tracks
      where tracks.id = old.track_id;
    end if;
    if tg_op = 'INSERT' or tg_op = 'UPDATE' and new.track_id is distinct from old.track_id then
      perform library.mark_local_album_editions(tracks.album_id) from library.local_tracks tracks
      where tracks.id = new.track_id;
    end if;
  end if;
  return null;
end;
$$;
revoke all on function library.capture_local_edition_changes() from public;

-- Row triggers with a condition: an unchanged row costs the condition alone, no call.
drop trigger if exists local_albums_other_edition_added on library.local_albums;
create trigger local_albums_other_edition_added
  after insert or delete on library.local_albums
  for each row execute function library.capture_local_edition_changes();
drop trigger if exists local_albums_other_edition_changed on library.local_albums;
create trigger local_albums_other_edition_changed
  after update of title, artist_id, metadata on library.local_albums
  for each row when ((old.title, old.artist_id, old.metadata ->> 'edition')
    is distinct from (new.title, new.artist_id, new.metadata ->> 'edition'))
  execute function library.capture_local_edition_changes();

drop trigger if exists local_album_releases_other_edition_added on library.local_album_musicbrainz_releases;
create trigger local_album_releases_other_edition_added
  after insert or delete on library.local_album_musicbrainz_releases
  for each row execute function library.capture_local_edition_changes();
drop trigger if exists local_album_releases_other_edition_changed on library.local_album_musicbrainz_releases;
create trigger local_album_releases_other_edition_changed
  after update of state, release_group_mbid, release_mbid, certainty_tier, decision_source
  on library.local_album_musicbrainz_releases
  for each row when ((old.state, old.release_group_mbid, old.release_mbid, old.certainty_tier, old.decision_source)
    is distinct from (new.state, new.release_group_mbid, new.release_mbid, new.certainty_tier, new.decision_source))
  execute function library.capture_local_edition_changes();

drop trigger if exists local_tracks_other_edition_moved on library.local_tracks;
create trigger local_tracks_other_edition_moved
  after update of album_id on library.local_tracks
  for each row when (old.album_id is distinct from new.album_id)
  execute function library.capture_local_edition_changes();

drop trigger if exists local_track_files_other_edition_added on library.local_track_files;
create trigger local_track_files_other_edition_added
  after insert on library.local_track_files
  for each row when (new.scan_cache_stale is false)
  execute function library.capture_local_edition_changes();
drop trigger if exists local_track_files_other_edition_removed on library.local_track_files;
create trigger local_track_files_other_edition_removed
  after delete on library.local_track_files
  for each row when (old.scan_cache_stale is false)
  execute function library.capture_local_edition_changes();
drop trigger if exists local_track_files_other_edition_changed on library.local_track_files;
create trigger local_track_files_other_edition_changed
  after update of scan_cache_stale, track_id on library.local_track_files
  for each row when ((old.scan_cache_stale, old.track_id) is distinct from (new.scan_cache_stale, new.track_id))
  execute function library.capture_local_edition_changes();

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant execute on function
      library.local_album_edition_partners(bigint, bigint, bigint, text, uuid),
      library.local_album_has_other_edition(bigint) to album_haven_app;
  end if;
end
$privileges$;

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
    select found.album_id, run
    from (
      select min(albums.id) as album_id
      from library.local_album_musicbrainz_releases decision
      join library.local_albums albums
        on albums.library_id = decision.library_id and albums.album_key = decision.album_key
      where decision.library_id = library and decision.state = 'release'
      group by decision.release_group_mbid
      having count(distinct decision.release_mbid) > 1
      union
      select min(albums.id)
      from library.local_albums albums
      where albums.library_id = library and albums.artist_id is not null
      group by albums.artist_id, lower(btrim(albums.title))
      having count(distinct lower(btrim(coalesce(albums.metadata ->> 'edition', '')))) > 1
    ) found;
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
