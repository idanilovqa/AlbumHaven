-- depends on: 0393_mark_musicbrainz_labels_for_problematic_index.sql
-- depends on: 0424_mark_split_label_albums_not_the_gallery.sql
-- depends on: 0457_mark_edition_part_albums_for_problematic_index.sql
-- depends on: 0933_look_for_other_editions_once_per_statement_of_new_albums.sql
-- MusicBrainz Delivery 2: a tag save pays only for what it changes. What is marked stays the same.
--
-- 1. An album's new key, or its delete, reaches every table keyed by the album, and each one's statement trigger ran
--    its queries where the table held nothing of the album. Those of the Problematic Files index and of the split
--    labels now end first.
-- 2. Songs that moved to another album looked for other editions of both albums once for each song (0766). Now once
--    for each album of the statement.
-- 3. That look asked every rule in one planned query, Discogs' too. Now one keyed read at a time, until one answers.
--
-- Rollback: drop capture_local_edition_tracks_moved with its trigger and local_album_has_discogs_edition, restore
-- 0766's local_tracks_other_edition_moved, and re-run 0393's, 0424's, 0457's and 0766's functions.

create or replace function library.mark_musicbrainz_label_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  -- A statement that touched no row, as most cascades of an album's new key or its delete are.
  if tg_op = 'DELETE' then
    if not exists (select 1 from old_rows) then return null; end if;
  elsif not exists (select 1 from new_rows) then
    return null;
  end if;
  if tg_op = 'INSERT' then
    for selected in
      select distinct albums.library_id, albums.id from new_rows
      join library.local_albums albums
        on albums.library_id = new_rows.library_id and albums.album_key = new_rows.album_key
      where library.musicbrainz_label_input(tg_table_name, to_jsonb(new_rows)) is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct albums.library_id, albums.id from old_rows
      join library.local_albums albums
        on albums.library_id = old_rows.library_id and albums.album_key = old_rows.album_key
      where library.musicbrainz_label_input(tg_table_name, to_jsonb(old_rows)) is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  else
    for selected in
      with after_rows as (
        select new_rows.library_id, new_rows.album_key,
               library.musicbrainz_label_input(tg_table_name, to_jsonb(new_rows)) as input
        from new_rows
      ), before_rows as (
        select old_rows.library_id, old_rows.album_key,
               library.musicbrainz_label_input(tg_table_name, to_jsonb(old_rows)) as input
        from old_rows
      ), changed as (
        (select * from after_rows except select * from before_rows)
        union
        (select * from before_rows except select * from after_rows)
      )
      select distinct albums.library_id, albums.id from changed
      join library.local_albums albums
        on albums.library_id = changed.library_id and albums.album_key = changed.album_key
      where changed.input is not null
    loop perform library.mark_problematic_album_dirty(selected.library_id, selected.id); end loop;
  end if;
  return null;
end $$;

create or replace function library.invalidate_gallery_projection_split_labels()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed_sql text;
  artists_sql text;
  selected record;
begin
  -- A statement that touched no row, as most cascades of an album's new key or its delete are.
  if tg_op = 'DELETE' then
    if not exists (select 1 from gallery_old_rows) then return null; end if;
  elsif not exists (select 1 from gallery_new_rows) then
    return null;
  end if;
  if TG_TABLE_NAME = 'local_artist_musicbrainz_matches' then
    changed_sql := case TG_OP
      when 'UPDATE' then 'select n.library_id, n.local_artist_id as artist_id from gallery_old_rows o
                          join gallery_new_rows n using (id)
                          where (o.state = ''per_album'') is distinct from (n.state = ''per_album'')'
      when 'INSERT' then 'select library_id, local_artist_id as artist_id from gallery_new_rows
                          where state = ''per_album'''
      else 'select library_id, local_artist_id as artist_id from gallery_old_rows where state = ''per_album''' end;
    artists_sql := changed_sql;
  elsif TG_TABLE_NAME = 'local_album_artist_identities' then
    changed_sql := case TG_OP
      when 'UPDATE' then 'select n.library_id, n.album_key from gallery_old_rows o join gallery_new_rows n
                          on n.library_id = o.library_id and n.album_key = o.album_key
                          where o.artist_mbid is distinct from n.artist_mbid'
      when 'INSERT' then 'select library_id, album_key from gallery_new_rows'
      else 'select library_id, album_key from gallery_old_rows' end;
    -- Only a per_album artist's albums carry a label.
    artists_sql := 'select albums.library_id, albums.artist_id from (' || changed_sql || ') changed
      join library.local_albums albums on albums.library_id = changed.library_id and albums.album_key = changed.album_key
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
       and matches.state = ''per_album''';
  else
    if TG_TABLE_NAME = 'musicbrainz_artists' then
      changed_sql := case TG_OP
        when 'UPDATE' then 'select n.mbid from gallery_old_rows o join gallery_new_rows n using (mbid)
                            where (o.disambiguation, o.area_name, o.artist_kind)
                                  is distinct from (n.disambiguation, n.area_name, n.artist_kind)'
        else 'select null::uuid as mbid where false' end;
    else  -- musicbrainz_artist_countries
      changed_sql := case TG_OP
        when 'UPDATE' then 'select n.artist_mbid as mbid from gallery_old_rows o join gallery_new_rows n
                            using (artist_mbid, country_code)
                            where o.country_name is distinct from n.country_name'
        when 'INSERT' then 'select artist_mbid as mbid from gallery_new_rows'
        else 'select artist_mbid as mbid from gallery_old_rows' end;
    end if;
    -- The split artists with an album that names one of these MusicBrainz artists.
    artists_sql := 'select albums.library_id, albums.artist_id from (' || changed_sql || ') changed
      join library.local_album_artist_identities identities on identities.artist_mbid = changed.mbid
      join library.local_albums albums on albums.library_id = identities.library_id and albums.album_key = identities.album_key
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
       and matches.state = ''per_album''';
  end if;
  for selected in execute 'select distinct albums.library_id, albums.id from (
      select distinct library_id, artist_id from (' || artists_sql || ') found) artists
      join library.local_albums albums on albums.artist_id = artists.artist_id
       and albums.library_id = artists.library_id'
  loop
    perform library.mark_relation_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end;
$$;

create or replace function library.mark_edition_sibling_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  releases uuid[];
  selected record;
begin
  -- A statement that touched no row, as most cascades of an album's new key or its delete are.
  if tg_op = 'DELETE' then
    if not exists (select 1 from old_rows) then return null; end if;
  elsif not exists (select 1 from new_rows) then
    return null;
  end if;
  -- Each branch names only the transition tables its own trigger has.
  if tg_op = 'INSERT' then
    select array_agg(new_rows.release_mbid) into releases from new_rows where new_rows.state = 'release';
  elsif tg_op = 'DELETE' then
    select array_agg(old_rows.release_mbid) into releases from old_rows where old_rows.state = 'release';
  else
    select array_agg(changed.release_mbid) into releases
    from new_rows join old_rows using (library_id, album_key)
    cross join lateral (values (old_rows.release_mbid), (new_rows.release_mbid)) changed(release_mbid)
    where (old_rows.state, old_rows.release_mbid, old_rows.disc_position,
           'release_part_elsewhere' = any(old_rows.signals))
          is distinct from (new_rows.state, new_rows.release_mbid, new_rows.disc_position,
                            'release_part_elsewhere' = any(new_rows.signals));
  end if;
  if releases is null then return null; end if;
  for selected in
    select distinct albums.library_id, albums.id
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    where decisions.release_mbid = any(releases) and decisions.state = 'release'
      and (decisions.disc_position is not null or 'release_part_elsewhere' = any(decisions.signals))
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;

-- Whether another album holds a release of the Discogs master of this one, which only Discogs knows.
create or replace function library.local_album_has_discogs_edition(p_library_id bigint, p_album_key text, p_album_id bigint)
returns boolean language plpgsql stable security definer set search_path = pg_catalog as $$
begin
  if not exists (select 1 from library.local_album_discogs_releases kept
                 where kept.library_id = p_library_id and kept.album_key = p_album_key)
    and not exists (select 1 from library.local_album_discogs_lookups lookups
                    where lookups.library_id = p_library_id and lookups.album_key = p_album_key
                      and lookups.state = 'found')
  then return false; end if;
  return exists (
    select 1 from library.local_album_discogs_only_release(p_library_id, p_album_key) discogs
    cross join lateral library.local_albums_of_discogs_master(p_library_id, discogs.master_id) partner(id)
    where partner.id <> p_album_id);
end;
$$;
revoke all on function library.local_album_has_discogs_edition(bigint, text, bigint) from public;

-- 0766's rule with 0777's Discogs editions, asked one step at a time: the first answer ends it, and only an album
-- with a Discogs match is looked up by its master. plpgsql keeps the plans; the SQL function was planned at each call.
create or replace function library.mark_local_album_editions(p_album_id bigint)
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  album record;
  own_group uuid;
begin
  select albums.id, albums.library_id, albums.album_key, albums.artist_id, albums.title, albums.other_local_edition
    into album from library.local_albums albums where albums.id = p_album_id;
  if not found then return; end if;
  if not album.other_local_edition and not exists (
    select 1 from library.local_albums partner
    where partner.artist_id = album.artist_id and lower(btrim(partner.title)) = lower(btrim(album.title))
      and partner.library_id = album.library_id and partner.id <> album.id)
  then
    select decision.release_group_mbid into own_group from library.local_album_musicbrainz_releases decision
    where decision.library_id = album.library_id and decision.album_key = album.album_key and decision.state = 'release';
    if found then
      if not exists (
        select 1 from library.local_album_musicbrainz_releases decision
        join library.local_albums partner
          on partner.library_id = decision.library_id and partner.album_key = decision.album_key
        where decision.release_group_mbid = own_group and decision.library_id = album.library_id
          and decision.state = 'release' and partner.id <> album.id)
      then return; end if;
    elsif not library.local_album_has_discogs_edition(album.library_id, album.album_key, album.id) then
      return;
    end if;
  end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id) values (album.id);
end;
$$;

create or replace function library.capture_local_edition_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_table_name = 'local_albums' then
    if tg_op <> 'INSERT' then  -- One of those left behind.
      insert into library.musicbrainz_correction_refresh_marks (album_id)
      select partner.id from library.local_albums partner
      where partner.artist_id = old.artist_id and lower(btrim(partner.title)) = lower(btrim(old.title))
        and partner.library_id = old.library_id and partner.id <> old.id limit 1;
      -- The album itself is gone at a delete, and with it its Discogs match.
      if not found and tg_op = 'UPDATE'
        and library.local_album_has_discogs_edition(new.library_id, new.album_key, new.id) then
        insert into library.musicbrainz_correction_refresh_marks (album_id)
        select partner.id from library.local_album_edition_partners(
          old.library_id, old.id, old.artist_id, old.title, null) partner(id) limit 1;
      end if;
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

-- Songs that moved to another album: each album of the statement once, not both albums at each song.
create or replace function library.capture_local_edition_tracks_moved()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare moved bigint;
begin
  for moved in
    -- Set differences and no join: a plan kept from a one-song statement stays linear for a scan's thousands.
    select distinct changed.album_id from (
      (select id, album_id from edition_new_tracks except select id, album_id from edition_old_tracks)
      union all
      (select id, album_id from edition_old_tracks except select id, album_id from edition_new_tracks)
    ) changed
  loop
    perform library.mark_local_album_editions(moved);
  end loop;
  return null;
end;
$$;
revoke all on function library.capture_local_edition_tracks_moved() from public;
drop trigger if exists local_tracks_other_edition_moved on library.local_tracks;
create trigger local_tracks_other_edition_moved after update on library.local_tracks
  referencing old table as edition_old_tracks new table as edition_new_tracks
  for each statement execute function library.capture_local_edition_tracks_moved();
