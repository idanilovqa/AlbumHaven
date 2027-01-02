-- depends on: 0777_place_and_join_editions_known_only_from_discogs.sql
-- depends on: 0779_look_for_other_editions_once_per_album_of_new_files.sql
-- depends on: 0470_read_folder_files_through_the_physical_parent_index.sql
-- MusicBrainz Delivery 2: a first scan or a matching run writes many albums, files or release decisions in one
-- statement, and 0766, 0777 and 0779 called their functions once for each row or album of it. Now one statement looks
-- at all of its rows, each read by key. The albums marked are the same.
--
-- A new album has no songs, so the library holds no edition of it yet: 0766 looked for one there and again at its
-- files. Now only where the library comes to hold it: at its files, or at the segments of a CUE sheet, whose songs
-- have no files. Albums and decisions that change or go keep their row triggers, whose conditions skip the rows of
-- every other write.
--
-- mark_musicbrainz_folder_albums (0470) read the song and album of each new file before it asked whether MusicBrainz
-- has decided the album. A first scan has no decision: it now asks that first, and reads the rest by key.
--
-- Rollback: drop the four triggers and functions below and mark_local_albums_editions, restore 0766's
-- local_albums_other_edition_added and local_album_releases_other_edition_added, 0777's
-- local_album_releases_discogs_overruled_added and 0779's function, and re-run 0470's function.

-- mark_local_album_editions (0766) for many albums: marks those that are flagged or have a partner, by the rule of
-- local_album_edition_partners (0777). "offset 0" and the scalar reads keep every read one by key, whatever row
-- counts are planned for tables the statement has just filled.
create or replace function library.mark_local_albums_editions(p_album_ids bigint[])
returns void
language sql security definer set search_path = pg_catalog as $$
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  with named as materialized (
    select distinct unnest(p_album_ids) as id
  )
  select albums.id
  from named
  cross join lateral (
    select keyed.id, keyed.library_id, keyed.album_key, keyed.artist_id, keyed.title, keyed.other_local_edition
    from library.local_albums keyed where keyed.id = named.id offset 0
  ) albums
  where case
    when albums.other_local_edition then true
    when coalesce((
      select true from library.local_albums partner
      where partner.artist_id = albums.artist_id and lower(btrim(partner.title)) = lower(btrim(albums.title))
        and partner.library_id = albums.library_id and partner.id <> albums.id
      limit 1), false) then true
    when coalesce((
      select true
      from (
        select decision.release_group_mbid from library.local_album_musicbrainz_releases decision
        where decision.library_id = albums.library_id and decision.album_key = albums.album_key
          and decision.state = 'release' offset 0
      ) own
      cross join lateral (
        select decision.album_key from library.local_album_musicbrainz_releases decision
        where decision.release_group_mbid = own.release_group_mbid and decision.library_id = albums.library_id
          and decision.state = 'release' and decision.album_key <> albums.album_key offset 0
      ) other
      cross join lateral (
        select keyed.id from library.local_albums keyed
        where keyed.library_id = albums.library_id and keyed.album_key = other.album_key offset 0
      ) partner
      limit 1), false) then true
    -- Only an album with a Discogs match can have a partner by it.
    when coalesce(
      (select true from library.local_album_discogs_releases kept
       where kept.library_id = albums.library_id and kept.album_key = albums.album_key),
      (select true from library.local_album_discogs_lookups lookups
       where lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
         and lookups.state = 'found'), false)
    then coalesce((
      select true
      from library.local_album_discogs_only_release(albums.library_id, albums.album_key) discogs
      cross join lateral library.local_albums_of_discogs_master(albums.library_id, discogs.master_id) partner(id)
      where partner.id <> albums.id
      limit 1), false)
    else false
  end
$$;
revoke all on function library.mark_local_albums_editions(bigint[]) from public;

-- 0779's trigger calls it for the files of one statement.
create or replace function library.capture_local_edition_files_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_local_albums_editions(array(
    select distinct (select tracks.album_id from library.local_tracks tracks where tracks.id = files.track_id)
    from edition_added_files files
    where files.scan_cache_stale is false));
  return null;
end;
$$;
revoke all on function library.capture_local_edition_files_added() from public;

create or replace function library.capture_local_edition_segments_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_local_albums_editions(array(
    select distinct (select tracks.album_id from library.local_tracks tracks where tracks.id = segments.track_id)
    from edition_added_segments segments));
  return null;
end;
$$;
revoke all on function library.capture_local_edition_segments_added() from public;

create or replace function library.capture_local_edition_releases_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_local_albums_editions(array(
    select (select albums.id from library.local_albums albums
            where albums.library_id = added.library_id and albums.album_key = added.album_key)
    from edition_added_releases added));
  return null;
end;
$$;
revoke all on function library.capture_local_edition_releases_added() from public;

-- capture_discogs_edition_overruled (0777) for the decisions of one statement: only an album with a Discogs match
-- leaves the albums of its master.
create or replace function library.capture_discogs_editions_overruled_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_discogs_edition_left(matched.library_id, matched.album_key, matched.discogs_release_id)
  from (
    select added.library_id, added.album_key, unnest(array[
      (select lookups.discogs_release_id from library.local_album_discogs_lookups lookups
       where lookups.library_id = added.library_id and lookups.album_key = added.album_key
         and lookups.state = 'found'),
      (select kept.discogs_release_id from library.local_album_discogs_releases kept
       where kept.library_id = added.library_id and kept.album_key = added.album_key)]) as discogs_release_id
    from overruling_added_releases added
    where added.state = 'release'
    offset 0
  ) matched
  where matched.discogs_release_id is not null;
  return null;
end;
$$;
revoke all on function library.capture_discogs_editions_overruled_added() from public;

create or replace function library.mark_musicbrainz_folder_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_folder_file_counts' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select distinct tracks.album_id
    from library.library_roots roots
    join library.local_track_files files on files.library_root_id = roots.id
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.local_albums albums on albums.id = tracks.album_id
    where roots.library_id = case when TG_OP = 'DELETE' then old.library_id else new.library_id end
      and files.scan_cache_stale is false
      and library.local_file_folder_key(files.private_path) in (
            case when TG_OP <> 'INSERT' then old.folder_key end, case when TG_OP <> 'DELETE' then new.folder_key end)
      and exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  else  -- local_track_files, one statement's rows (a scan writes many at once)
    if not exists (select 1 from library.local_album_musicbrainz_releases) then
      return null;
    end if;
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from (
      select distinct (select tracks.album_id from library.local_tracks tracks where tracks.id = changed.track_id) as id
      from folder_changed_files changed
    ) named
    cross join lateral (
      select keyed.id, keyed.library_id, keyed.album_key from library.local_albums keyed
      where keyed.id = named.id offset 0
    ) albums
    where exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  end if;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_folder_albums() from public;

drop trigger if exists cue_track_segments_other_edition_added on library.cue_track_segments;
create trigger cue_track_segments_other_edition_added
  after insert on library.cue_track_segments
  referencing new table as edition_added_segments
  for each statement execute function library.capture_local_edition_segments_added();

drop trigger if exists local_albums_other_edition_added on library.local_albums;
drop trigger if exists local_albums_other_edition_removed on library.local_albums;
create trigger local_albums_other_edition_removed
  after delete on library.local_albums
  for each row execute function library.capture_local_edition_changes();

drop trigger if exists local_album_releases_other_edition_added on library.local_album_musicbrainz_releases;
create trigger local_album_releases_other_edition_added
  after insert on library.local_album_musicbrainz_releases
  referencing new table as edition_added_releases
  for each statement execute function library.capture_local_edition_releases_added();
drop trigger if exists local_album_releases_other_edition_removed on library.local_album_musicbrainz_releases;
create trigger local_album_releases_other_edition_removed
  after delete on library.local_album_musicbrainz_releases
  for each row execute function library.capture_local_edition_changes();

drop trigger if exists local_album_releases_discogs_overruled_added on library.local_album_musicbrainz_releases;
create trigger local_album_releases_discogs_overruled_added
  after insert on library.local_album_musicbrainz_releases
  referencing new table as overruling_added_releases
  for each statement execute function library.capture_discogs_editions_overruled_added();
