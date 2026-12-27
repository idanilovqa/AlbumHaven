-- depends on: 0431_retire_leftover_library_rows.sql
-- An artist with no album, track or credit goes as soon as its last manual choice does. 0431 looks at an artist only
-- when an album, a track or a credit leaves it, so one kept by a manual choice stayed after that choice was undone.
--
-- 1. Each kind of choice that keeps an artist (library.local_artist_is_retirable, unchanged) marks the artist in
--    library.local_artist_retirement_marks when its row goes, names another artist, or stops being manual. The
--    commit retires the artist when nothing is left (library.retire_marked_local_artist, 0431). A family link made
--    by hand is such a choice, for both of its artists.
--    The conditions stand on the triggers: a bulk save, or a recheck of automatic rows, calls no function.
-- 2. A database that finished 0431's one-time pass goes through its artist phase once more, for the artists left
--    behind that way: in batches, with progress on /status as before. The other phases stay done.

create or replace function library.mark_unkept_local_artist()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
  artist_column text;
begin
  if current_setting('album_haven.suppress_change_events', true) = 'on' then
    return null;
  end if;
  -- The trigger's arguments name the columns that hold the artists the choice kept.
  foreach artist_column in array tg_argv loop
    insert into library.local_artist_retirement_marks (artist_id)
    select (to_jsonb(old) ->> artist_column)::bigint
    where to_jsonb(old) ->> artist_column is not null
    on conflict (artist_id) do nothing;
  end loop;
  return null;
end;
$$;

revoke all on function library.mark_unkept_local_artist() from public;

drop trigger if exists local_artist_musicbrainz_matches_unkept_delete on library.local_artist_musicbrainz_matches;
create trigger local_artist_musicbrainz_matches_unkept_delete
  after delete on library.local_artist_musicbrainz_matches
  for each row when (old.decision_source = 'manual')
  execute function library.mark_unkept_local_artist('local_artist_id');
drop trigger if exists local_artist_musicbrainz_matches_unkept_update on library.local_artist_musicbrainz_matches;
create trigger local_artist_musicbrainz_matches_unkept_update
  after update on library.local_artist_musicbrainz_matches
  for each row when (old.decision_source = 'manual'
                     and (new.decision_source <> 'manual' or new.local_artist_id is distinct from old.local_artist_id))
  execute function library.mark_unkept_local_artist('local_artist_id');

drop trigger if exists musicbrainz_contribution_flags_unkept_delete on library.musicbrainz_contribution_flags;
create trigger musicbrainz_contribution_flags_unkept_delete
  after delete on library.musicbrainz_contribution_flags
  for each row when (old.target_kind = 'artist' and old.source = 'manual')
  execute function library.mark_unkept_local_artist('local_artist_id');
drop trigger if exists musicbrainz_contribution_flags_unkept_update on library.musicbrainz_contribution_flags;
create trigger musicbrainz_contribution_flags_unkept_update
  after update on library.musicbrainz_contribution_flags
  for each row when (old.target_kind = 'artist' and old.source = 'manual'
                     and (new.target_kind <> 'artist' or new.source <> 'manual'
                          or new.local_artist_id is distinct from old.local_artist_id))
  execute function library.mark_unkept_local_artist('local_artist_id');

drop trigger if exists local_artist_mbid_assertions_unkept_delete on library.local_artist_mbid_assertions;
create trigger local_artist_mbid_assertions_unkept_delete
  after delete on library.local_artist_mbid_assertions
  for each row when (old.evidence_source like 'manual%')
  execute function library.mark_unkept_local_artist('artist_id');
drop trigger if exists local_artist_mbid_assertions_unkept_update on library.local_artist_mbid_assertions;
create trigger local_artist_mbid_assertions_unkept_update
  after update on library.local_artist_mbid_assertions
  for each row when (old.evidence_source like 'manual%'
                     and (new.evidence_source not like 'manual%' or new.artist_id is distinct from old.artist_id))
  execute function library.mark_unkept_local_artist('artist_id');

drop trigger if exists local_mbid_assertions_unkept_delete on library.local_mbid_assertions;
create trigger local_mbid_assertions_unkept_delete
  after delete on library.local_mbid_assertions
  for each row when (old.evidence_source like 'manual%')
  execute function library.mark_unkept_local_artist('artist_id');
drop trigger if exists local_mbid_assertions_unkept_update on library.local_mbid_assertions;
create trigger local_mbid_assertions_unkept_update
  after update on library.local_mbid_assertions
  for each row when (old.evidence_source like 'manual%'
                     and (new.evidence_source not like 'manual%' or new.artist_id is distinct from old.artist_id))
  execute function library.mark_unkept_local_artist('artist_id');

drop trigger if exists local_artist_family_links_unkept_delete on library.local_artist_family_links;
create trigger local_artist_family_links_unkept_delete
  after delete on library.local_artist_family_links
  for each row when (old.source_family not in ('folder_derived_runtime', 'folder_derived_current_v11'))
  execute function library.mark_unkept_local_artist('artist_id', 'related_artist_id');
drop trigger if exists local_artist_family_links_unkept_update on library.local_artist_family_links;
create trigger local_artist_family_links_unkept_update
  after update on library.local_artist_family_links
  for each row when (old.source_family not in ('folder_derived_runtime', 'folder_derived_current_v11')
                     and (new.source_family in ('folder_derived_runtime', 'folder_derived_current_v11')
                          or new.artist_id is distinct from old.artist_id or new.related_artist_id is distinct from old.related_artist_id))
  execute function library.mark_unkept_local_artist('artist_id', 'related_artist_id');

drop trigger if exists local_artists_unkept_update on library.local_artists;
create trigger local_artists_unkept_update
  after update on library.local_artists
  for each row when (old.evidence_source like 'manual%'
                     and (new.evidence_source is null or new.evidence_source not like 'manual%'))
  execute function library.mark_unkept_local_artist('id');

update library.empty_album_retirement_backfill
set after_artist_id = 0, checked_artists = 0, kept_artists = 0, artists_completed_at = null, completed_at = null
where artists_completed_at is not null;
