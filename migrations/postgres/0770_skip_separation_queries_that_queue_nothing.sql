-- depends on: 0464_queue_album_separation.sql
-- 0464's trigger function again, with the same queue rows and fewer queries: a statement that changed nothing it
-- watches ends before the queue is asked, as does a rating, disc rating, chosen cover or additional artwork while
-- no album has parts. Before, each of them ran the queue's query on empty lists, several times per tag save and
-- once per table when an emptied album was deleted. The triggers stay as they are; no row is written here.
create or replace function library.capture_album_separation_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_ids bigint[];
  artist_ids bigint[];
  album_keys text[];
begin
  -- A statement that touched no row, as a deleted album's cascades mostly are. (A foreign key's delete fires here too.)
  if tg_op = 'DELETE' then
    if not exists (select 1 from old_rows) then return null; end if;
  elsif not exists (select 1 from new_rows) then
    return null;
  end if;
  -- These matter only to a family with parts: while no album has any, there is nothing to queue.
  if tg_table_name in ('album_ratings', 'album_disc_ratings', 'local_albums', 'local_album_additional_artworks')
     and not exists (select 1 from library.album_separation_parts) then
    return null;
  end if;
  if tg_table_name = 'local_tracks' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from old_rows;
    else
      select array_agg(changed.library_id), array_agg(changed.album_id) into library_ids, album_ids
      from new_rows n join old_rows o on o.id = n.id
      cross join lateral (values (o.library_id, o.album_id), (n.library_id, n.album_id))
        as changed(library_id, album_id)
      where (o.album_id, o.title, o.disc_number, o.track_number, o.duration_seconds)
            is distinct from (n.album_id, n.title, n.disc_number, n.track_number, n.duration_seconds);
    end if;
    if library_ids is null then return null; end if;
    perform library.queue_album_separation(library_ids, album_ids);
  elsif tg_table_name = 'local_track_files' then
    if tg_op = 'INSERT' then
      select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
      from new_rows n join library.local_tracks tracks on tracks.id = n.track_id;
    elsif tg_op = 'DELETE' then
      select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
      from old_rows o join library.local_tracks tracks on tracks.id = o.track_id;
    else
      select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
      from new_rows n join old_rows o on o.id = n.id
      cross join lateral (values (o.track_id), (n.track_id)) as changed(track_id)
      join library.local_tracks tracks on tracks.id = changed.track_id
      where (o.track_id, o.private_path, o.scan_cache_stale)
            is distinct from (n.track_id, n.private_path, n.scan_cache_stale);
    end if;
    if library_ids is null then return null; end if;
    perform library.queue_album_separation(library_ids, album_ids);
  elsif tg_table_name = 'metadata_enrichment_jobs' then
    -- A matching job that ended, with an answer or without one: the families of its albums are due again.
    select array_agg(albums.library_id), array_agg(albums.id) into library_ids, album_ids
    from (select n.library_id, n.local_artist_id, n.local_album_id
          from new_rows n join old_rows o on o.id = n.id
          where n.job_kind in ('musicbrainz_album_releases', 'album_discogs_lookup')
            and o.state in ('queued', 'leased', 'retry_wait')
            and n.state not in ('queued', 'leased', 'retry_wait')) ended
    cross join lateral (
      select albums.library_id, albums.id from library.local_albums albums
      where albums.library_id = ended.library_id and albums.artist_id = ended.local_artist_id
      union all
      select albums.library_id, albums.id from library.local_albums albums
      where albums.library_id = ended.library_id and albums.id = ended.local_album_id) albums;
    if library_ids is null then return null; end if;
    perform library.wake_album_separation_families(library_ids, album_ids);
  elsif tg_table_name = 'local_artist_musicbrainz_matches' then
    -- Whether MusicBrainz compares the artist's albums at all: a family waiting on it is decided again.
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(local_artist_id) into library_ids, artist_ids from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(local_artist_id) into library_ids, artist_ids from old_rows;
    else
      select array_agg(n.library_id), array_agg(n.local_artist_id) into library_ids, artist_ids
      from new_rows n join old_rows o on o.id = n.id
      where (o.state, o.artist_mbid, o.decision_source, o.local_artist_id)
            is distinct from (n.state, n.artist_mbid, n.decision_source, n.local_artist_id);
    end if;
    if library_ids is null then return null; end if;
    select array_agg(albums.library_id), array_agg(albums.id) into library_ids, album_ids
    from unnest(library_ids, artist_ids) changed(library_id, artist_id)
    join library.local_albums albums
      on albums.library_id = changed.library_id and albums.artist_id = changed.artist_id;
    if library_ids is null then return null; end if;
    perform library.wake_album_separation_families(library_ids, album_ids);
  elsif tg_table_name = 'local_albums' then
    -- The cover the user chose, which decides whether a family with parts may join: only a real change.
    select array_agg(n.library_id), array_agg(n.album_key) into library_ids, album_keys
    from new_rows n join old_rows o on o.id = n.id
    where (o.cover_path, o.metadata ->> 'cover_selection_origin', o.metadata ->> 'remote_cover_url',
           o.metadata ->> 'selected_local_cover_source_path')
          is distinct from (n.cover_path, n.metadata ->> 'cover_selection_origin',
                            n.metadata ->> 'remote_cover_url', n.metadata ->> 'selected_local_cover_source_path');
    if library_ids is null then return null; end if;
    perform library.queue_album_separation_families(library_ids, album_keys, true);
  elsif tg_table_name = 'local_album_additional_artworks' then
    -- Additional artwork, which decides whether a family with parts may join: no album is read while none has parts.
    if tg_op = 'INSERT' then
      select array_agg(album_id) into album_ids from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(album_id) into album_ids from old_rows;
    else
      select array_agg(changed.album_id) into album_ids
      from new_rows n full join old_rows o
        on (o.album_id, o.slot, o.position) = (n.album_id, n.slot, n.position)
      cross join lateral (values (o.album_id), (n.album_id)) as changed(album_id)
      where (o.source_kind, o.cover_path, o.remote_url) is distinct from (n.source_kind, n.cover_path, n.remote_url);
    end if;
    if album_ids is null then return null; end if;
    select array_agg(albums.library_id), array_agg(albums.album_key) into library_ids, album_keys
    from library.local_albums albums
    where albums.id = any(album_ids);
    if library_ids is null then return null; end if;
    perform library.queue_album_separation_families(library_ids, album_keys, true);
  else
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_key) into library_ids, album_keys from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_key) into library_ids, album_keys from old_rows;
    elsif tg_table_name = 'local_album_musicbrainz_releases' then
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows n join old_rows o on (o.library_id, o.album_key) = (n.library_id, n.album_key)
      cross join lateral (values (o.library_id, o.album_key), (n.library_id, n.album_key))
        as changed(library_id, album_key)
      where (o.state, o.release_mbid, o.match_quality, o.track_pairing, o.decision_source)
            is distinct from (n.state, n.release_mbid, n.match_quality, n.track_pairing, n.decision_source);
    elsif tg_table_name = 'local_album_discogs_lookups' then
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows n join old_rows o on (o.library_id, o.album_key) = (n.library_id, n.album_key)
      cross join lateral (values (o.library_id, o.album_key), (n.library_id, n.album_key))
        as changed(library_id, album_key)
      where (o.state, o.discogs_release_id, o.match_quality, o.track_pairing)
            is distinct from (n.state, n.discogs_release_id, n.match_quality, n.track_pairing);
    elsif tg_table_name = 'local_album_artist_identities' then
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows n join old_rows o on (o.library_id, o.album_key) = (n.library_id, n.album_key)
      cross join lateral (values (o.library_id, o.album_key), (n.library_id, n.album_key))
        as changed(library_id, album_key)
      where (o.artist_mbid, o.decision_source) is distinct from (n.artist_mbid, n.decision_source);
    else
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows n join old_rows o on o.id = n.id
      cross join lateral (values (o.library_id, o.album_key), (n.library_id, n.album_key))
        as changed(library_id, album_key)
      where (o.album_key, o.rating) is distinct from (n.album_key, n.rating);
    end if;
    if library_ids is null then return null; end if;
    -- A rating or an artist identity matters only to a family with parts (whether its parts may join).
    perform library.queue_album_separation_families(library_ids, album_keys,
      tg_table_name in ('album_ratings', 'album_disc_ratings', 'local_album_artist_identities'));
    if tg_table_name = 'local_album_artist_identities' then
      -- An identity also decides whether MusicBrainz compares the album: a waiting family is decided again.
      perform library.wake_album_separation_families(
        (select array_agg(albums.library_id) from unnest(library_ids, album_keys) changed(library_id, album_key)
         join library.local_albums albums on albums.library_id = changed.library_id
          and albums.album_key = changed.album_key),
        (select array_agg(albums.id) from unnest(library_ids, album_keys) changed(library_id, album_key)
         join library.local_albums albums on albums.library_id = changed.library_id
          and albums.album_key = changed.album_key));
    end if;
  end if;
  return null;
end $$;
