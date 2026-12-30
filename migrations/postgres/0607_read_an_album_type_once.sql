-- depends on: 0600_create_local_album_types.sql
-- depends on: 0606_mark_only_matched_albums_of_unknown_type.sql
-- The types of 0600, found with fewer reads. What a type is, and when it is written, stay as they were.
--
-- 1. An answer that is stored again as it was refreshes nothing: its trigger compares the columns a type is made of.
-- 2. The trigger of an answer finds its album by key and hands it on, with the MusicBrainz decision where that is what
--    changed, so the refresh reads neither again.
-- 3. The refresh reads a stored type once, where it takes its lock, and writes or removes only by what it read there.
-- 4. The Problematic Files marks follow 0606's rule, by the type read there and the decision already at hand.
-- 5. library_id repeats the album's own library, whose rows go with the album: it needs no check of its own.
--
-- Rollback: create the refresh again as 0606 has it and its trigger function as 0600 has it, and drop the function
-- added here.

alter table library.local_album_types drop constraint if exists local_album_types_library_id_fkey;

-- Recomputes albums by key and writes only what differs. "selected" are albums to look up; "known" are albums the
-- caller has just read and whose key cannot change before it commits: [{id, library_id, album_key, decision}], decision
-- being the album's stored MusicBrainz decision, or left out where it has yet to be read.
create or replace function library.refresh_known_album_types(selected bigint[], known jsonb)
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  stored library.local_album_types[];
  changed record;
begin
  -- Two writers of one album take turns, so the later one reads what the earlier one saved.
  select array_agg(locked.kept) into stored
  from (select types as kept from library.local_album_types types
        where types.album_id = any(selected || array(
          select (album ->> 'id')::bigint from jsonb_array_elements(known) album)) order by types.album_id for update) locked;
  for changed in
    with albums as (
      select found.id, found.library_id, found.album_key, null::jsonb as decision
      from library.local_albums found where found.id = any(selected)
      union all
      select album.id, album.library_id, album.album_key, album.decision
      from jsonb_to_recordset(known) album(id bigint, library_id bigint, album_key text, decision jsonb)
    ), facts as (
      select albums.id as album_id, albums.library_id, choices.album_type as chosen,
             library.album_type_of(
               groups.primary_type, groups.secondary_types,
               'box_set_discs' = any(decisions.signals)
                 or library.says_box_set(groups.title, groups.disambiguation, releases.title, releases.disambiguation)
             ) as musicbrainz_type,
             library.discogs_album_type(discogs.formats) as discogs_type,
             coalesce('mb:' || decisions.release_group_mbid, 'discogs-master:' || discogs.master_id,
                      'discogs-release:' || discogs.id, 'album:' || albums.id) as release_key,
             -- A lookup that ran out of its budget is not finished.
             (decisions.is_stored and decisions.diagnostic is distinct from 'budget_exhausted')
               or discogs.id is not null or choices.album_id is not null as looked_up,
             coalesce(decisions.state in ('release', 'release_group'), false) as matched
      from albums
      left join library.local_album_type_choices choices on choices.album_id = albums.id
      left join lateral (
        select true as is_stored, given.state, given.release_group_mbid, given.release_mbid, given.signals, given.diagnostic
        from jsonb_to_record(albums.decision) given(
          state text, release_group_mbid uuid, release_mbid uuid, signals text[], diagnostic text)
        where albums.decision is not null
        union all
        select true, read.state, read.release_group_mbid, read.release_mbid, read.signals, read.diagnostic
        from library.local_album_musicbrainz_releases read
        where albums.decision is null and read.library_id = albums.library_id and read.album_key = albums.album_key
      ) decisions on true
      left join integration.musicbrainz_release_groups groups on groups.mbid = decisions.release_group_mbid
      left join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      left join library.local_album_discogs_releases fallback
        on fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
      left join library.local_album_discogs_lookups lookups
        on lookups.library_id = albums.library_id and lookups.album_key = albums.album_key and lookups.state = 'found'
      left join integration.discogs_releases discogs
        on discogs.id = coalesce(fallback.discogs_release_id, lookups.discogs_release_id)
    ), typed as (
      select album_id, library_id, release_key, matched,
             coalesce(chosen, musicbrainz_type, discogs_type, 'unknown') as album_type,
             case when chosen is not null then 'user' when musicbrainz_type is not null then 'musicbrainz'
                  when discogs_type is not null then 'discogs' end as source
      from facts where looked_up
    ), removed as (
      delete from library.local_album_types gone
      where gone.album_id = any(array(
        select kept.album_id from unnest(stored) kept except select typed.album_id from typed))
    ), written as (
      insert into library.local_album_types as stored_type (album_id, library_id, album_type, source, release_key)
      select typed.album_id, typed.library_id, typed.album_type, typed.source, typed.release_key
      from typed left join unnest(stored) kept on kept.album_id = typed.album_id
      where (kept.library_id, kept.album_type, kept.source, kept.release_key)
            is distinct from (typed.library_id, typed.album_type, typed.source, typed.release_key)
      on conflict (album_id) do update
        set library_id = excluded.library_id, album_type = excluded.album_type, source = excluded.source,
            release_key = excluded.release_key, updated_at = now()
        where (stored_type.library_id, stored_type.album_type, stored_type.source, stored_type.release_key)
              is distinct from (excluded.library_id, excluded.album_type, excluded.source, excluded.release_key)
    )
    select typed.library_id, typed.album_id
    from typed left join unnest(stored) kept on kept.album_id = typed.album_id
    where typed.matched and (kept.album_type is not distinct from 'unknown') <> (typed.album_type = 'unknown')
  loop
    perform library.mark_problematic_album_dirty(changed.library_id, changed.album_id);
  end loop;
end $$;

create or replace function library.refresh_local_album_types(selected bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  select library.refresh_known_album_types(selected, '[]')
$$;

-- An answer that comes or changes holds its album's key until its writer commits. One that goes holds nothing, so
-- its album is looked up by the refresh itself.
create or replace function library.refresh_album_types_by_key()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  ids bigint[];
  library_ids bigint[];
  album_keys text[];
  decisions jsonb[];
  known jsonb;
begin
  -- Each branch names only the transition tables its own trigger has, and the columns its own table has.
  --
  -- An update matches its old rows with its new ones by a full join. A session keeps the plan of its first call, and
  -- any other join, planned for one row, compares each old row with each new one from then on. The conditions must
  -- hold for a missing side too, or the planner makes it such a join again. A row whose album has another key now
  -- comes twice: its old form has no key here and finds no album.
  if tg_op = 'DELETE' then
    select array_agg(albums.id) into ids from old_rows join library.local_albums albums using (library_id, album_key);
    if ids is not null then
      perform library.refresh_local_album_types(ids);
    end if;
    return null;
  end if;
  if tg_op = 'INSERT' and tg_table_name = 'local_album_musicbrainz_releases' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key),
           array_agg(jsonb_build_object(
             'state', new_rows.state, 'release_group_mbid', new_rows.release_group_mbid,
             'release_mbid', new_rows.release_mbid, 'signals', new_rows.signals, 'diagnostic', new_rows.diagnostic))
    into library_ids, album_keys, decisions
    from new_rows;
  elsif tg_op = 'INSERT' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key) into library_ids, album_keys from new_rows;
  elsif tg_table_name = 'local_album_musicbrainz_releases' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key),
           array_agg(jsonb_build_object(
             'state', new_rows.state, 'release_group_mbid', new_rows.release_group_mbid,
             'release_mbid', new_rows.release_mbid, 'signals', new_rows.signals, 'diagnostic', new_rows.diagnostic))
    into library_ids, album_keys, decisions
    from new_rows full join old_rows using (library_id, album_key)
    where old_rows.album_key is null
       or (old_rows.release_group_mbid, old_rows.release_mbid, 'box_set_discs' = any(old_rows.signals),
           old_rows.diagnostic is not distinct from 'budget_exhausted')
          is distinct from
          (new_rows.release_group_mbid, new_rows.release_mbid, 'box_set_discs' = any(new_rows.signals),
           new_rows.diagnostic is not distinct from 'budget_exhausted');
  elsif tg_table_name = 'local_album_discogs_lookups' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key) into library_ids, album_keys
    from new_rows full join old_rows using (library_id, album_key)
    where old_rows.album_key is null
       or (old_rows.state, old_rows.discogs_release_id) is distinct from (new_rows.state, new_rows.discogs_release_id);
  else
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key) into library_ids, album_keys
    from new_rows full join old_rows using (library_id, album_key)
    where old_rows.album_key is null or old_rows.discogs_release_id is distinct from new_rows.discogs_release_id;
  end if;
  if album_keys is null then
    return null;
  end if;
  select jsonb_agg(jsonb_build_object(
           'id', albums.id, 'library_id', albums.library_id, 'album_key', albums.album_key)
         || case when changed.decision is null then '{}' else jsonb_build_object('decision', changed.decision) end)
  into known
  from unnest(library_ids, album_keys, decisions) changed(library_id, album_key, decision)
  join library.local_albums albums using (library_id, album_key);
  if known is not null then
    perform library.refresh_known_album_types('{}', known);
  end if;
  return null;
end $$;

revoke all on function library.refresh_known_album_types(bigint[], jsonb) from public;
