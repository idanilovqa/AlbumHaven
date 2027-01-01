-- depends on: 0600_create_local_album_types.sql
-- depends on: 0605_name_an_unknown_type_only_when_matched.sql
-- An album whose type becomes or stops being unknown is marked for the Problematic Files index only while it is matched.
--
-- "MBID: Unknown album type" is a matched album's label (0605). The refresh of 0600 marked an unmatched album too, so
-- each one was worked out again for the index at its first look-up, for a label it cannot have. Gaining or losing the
-- match marks the album by itself (library.musicbrainz_label_input). The function is 0600's body with that one
-- condition; which type an album gets, and when it is written, stay as they were. No stored row is changed.
-- Rollback: re-run 0600's create or replace function.

create or replace function library.refresh_local_album_types(selected bigint[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare changed record;
begin
  -- Two writers of one album take turns, so the later one reads what the earlier one saved.
  perform 1 from library.local_album_types where album_id = any(selected) order by album_id for update;
  for changed in
    with facts as (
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
             (decisions.album_key is not null and decisions.diagnostic is distinct from 'budget_exhausted')
               or discogs.id is not null or choices.album_id is not null as looked_up,
             coalesce(decisions.state in ('release', 'release_group'), false) as matched
      from library.local_albums albums
      left join library.local_album_type_choices choices on choices.album_id = albums.id
      left join library.local_album_musicbrainz_releases decisions
        on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
      left join integration.musicbrainz_release_groups groups on groups.mbid = decisions.release_group_mbid
      left join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      left join library.local_album_discogs_releases fallback
        on fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
      left join library.local_album_discogs_lookups lookups
        on lookups.library_id = albums.library_id and lookups.album_key = albums.album_key and lookups.state = 'found'
      left join integration.discogs_releases discogs
        on discogs.id = coalesce(fallback.discogs_release_id, lookups.discogs_release_id)
      where albums.id = any(selected)
    ), typed as (
      select album_id, library_id, release_key, matched,
             coalesce(chosen, musicbrainz_type, discogs_type, 'unknown') as album_type,
             case when chosen is not null then 'user' when musicbrainz_type is not null then 'musicbrainz'
                  when discogs_type is not null then 'discogs' end as source
      from facts where looked_up
    ), before as (
      select album_id, album_type from library.local_album_types where album_id = any(selected)
    ), removed as (
      delete from library.local_album_types stored
      where stored.album_id = any(selected) and not exists (select 1 from typed where typed.album_id = stored.album_id)
    ), written as (
      insert into library.local_album_types as stored (album_id, library_id, album_type, source, release_key)
      select album_id, library_id, album_type, source, release_key from typed
      on conflict (album_id) do update
        set library_id = excluded.library_id, album_type = excluded.album_type, source = excluded.source,
            release_key = excluded.release_key, updated_at = now()
        where (stored.library_id, stored.album_type, stored.source, stored.release_key)
              is distinct from (excluded.library_id, excluded.album_type, excluded.source, excluded.release_key)
    )
    select typed.album_id, typed.library_id
    from typed left join before using (album_id)
    where typed.matched and (before.album_type is not distinct from 'unknown') <> (typed.album_type = 'unknown')
  loop
    perform library.mark_problematic_album_dirty(changed.library_id, changed.album_id);
  end loop;
end $$;
