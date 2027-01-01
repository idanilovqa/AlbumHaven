-- depends on: 0650_create_musicbrainz_contribution_items.sql
-- What an update of many rows costs the Contribute list does not depend on how few rows the session updated before.
--
-- These triggers match a statement's old rows with its new ones. A session keeps the plan of its first call, and the
-- plan made for one row compares each old row with each new one, also when a later statement changes hundreds. A full
-- join is never planned that way. An update never changes these keys, so it finds what the plain join found.
-- No condition may need a value of one side alone ("is not null", "<>"): the planner then takes a plain join again.
--
-- Three functions of 0650, for the statements that write hundreds of rows: a batch of Discogs releases whose genres are
-- named again, the tracks of an album, the recordings of a release. The others are given a row or a few at a time.
-- Only the join changes. No row is read or written here. Rollback: 0650's functions again.

create or replace function library.refresh_contributions_by_discogs_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[]; releases bigint[];
begin
  if tg_table_name = 'discogs_release_musicbrainz_releases' then
    select array_agg(discogs_release_id) into releases from new_rows;
  else
    select array_agg(new_rows.id) into releases
    from new_rows full join old_rows using (id)
    where (old_rows.barcodes, old_rows.released, old_rows.release_year, old_rows.country)
          is distinct from (new_rows.barcodes, new_rows.released, new_rows.release_year, new_rows.country);
  end if;
  if releases is null then
    return null;
  end if;
  select array_agg(distinct albums.id) into changed
  from (
    select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = any(releases)
    union
    select library_id, album_key from library.local_album_discogs_lookups
    where discogs_release_id = any(releases) and state = 'found'
    union
    select library_id, album_key from library.local_album_discogs_editions where discogs_release_id = any(releases)
  ) held
  join library.local_albums albums on albums.library_id = held.library_id and albums.album_key = held.album_key;
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

create or replace function library.refresh_contributions_by_recording()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed uuid[];
begin
  if tg_op = 'DELETE' then
    select array_agg(distinct recording_mbid) into changed from old_rows where recording_mbid is not null;
  elsif tg_table_name = 'local_track_identities' and tg_op = 'UPDATE' then
    select array_agg(distinct moved.recording_mbid) into changed
    from new_rows full join old_rows using (track_id)
    cross join lateral (values (old_rows.recording_mbid), (new_rows.recording_mbid)) moved(recording_mbid)
    where old_rows.recording_mbid is distinct from new_rows.recording_mbid and moved.recording_mbid is not null;
  else
    select array_agg(distinct recording_mbid) into changed from new_rows where recording_mbid is not null;
  end if;
  if changed is not null then
    perform library.refresh_recording_contributions(changed);
  end if;
  return null;
end $$;

create or replace function library.refresh_contributions_by_recording_text()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed uuid[];
begin
  if tg_op = 'INSERT' then
    select array_agg(mbid) into changed from new_rows;
  else
    select array_agg(new_rows.mbid) into changed
    from new_rows full join old_rows using (mbid)
    where (old_rows.title, old_rows.title_key, old_rows.length_ms, old_rows.disambiguation, old_rows.artist_credit,
           old_rows.artist_mbid)
          is distinct from (new_rows.title, new_rows.title_key, new_rows.length_ms, new_rows.disambiguation,
                            new_rows.artist_credit, new_rows.artist_mbid);
  end if;
  if changed is not null then
    perform library.refresh_recording_contributions(changed);
  end if;
  return null;
end $$;
