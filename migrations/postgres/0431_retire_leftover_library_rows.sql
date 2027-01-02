-- Retires the library rows nothing holds any more, keeping each that holds an explicit choice of the owner.
--
-- 1. Artists. Saves, scans, the watcher and "Remove from library" take albums, tracks and album credits away
--    from artists, but nothing deleted an artist row, so an artist with nothing left stayed in the database
--    (and in matching). Now every statement that deletes such a row or moves it to another artist marks the
--    artist it leaves, and at commit the transaction retires each marked artist that
--    library.local_artist_is_retirable allows: no album, track or credit, and no owner choice about it (a manual
--    MusicBrainz match or contribution flag, a manual MBID assertion, or a family link the owner made). Its
--    automatic rows (matches, candidates, identities, enrichment jobs) cascade with it.
-- 2. Rows that name an album without a foreign key outlived it: automatic cover-provider outcomes
--    (ops.cover_lookup_tasks, family automatic_cover_provider_outcomes_v1, album id in task_key
--    "<album id>:<provider>"), cover-lookup notifications (by album_key), and the version and separate-release
--    marks keyed by album key. Deleting an album row now deletes them in the same statement
--    (library.delete_retired_album_key_rows); a separate-release key that still names another album's family
--    stays.
-- 3. CUE tracks. A newer sheet (or a sheet superseding another over the same image) retires the old program's
--    segments, but the tracks stayed, with no segment and no file to play. library.retire_unplayable_cue_tracks
--    deletes those of the given tracks that have neither and hold nothing the owner gave them (a preference,
--    listens, scrobbles, a loved mark, a saved loop, an exception or tag exception, a CUE correction or a
--    manual MBID assertion); CUE reconciliation calls it with the tracks it retires.
-- 4. The one-time pass (music_app/services/empty_album_retirement_backfill.py) for the rows earlier code left:
--    unplayable CUE tracks first, then every album with no track of any state, whatever it holds, then artists by the rule above, then the outcomes of albums
--    already gone and the cover-lookup notifications of albums gone (those migration 0100 archived included),
--    each in keyed batches by id. One row per library
--    holds its cursors, the counts shown while it runs and, once completed_at is set, the marker that keeps it
--    from running again.
--
-- No row changes at migration time. Rollback: drop the seven triggers, the trigger on
-- library.local_artist_retirement_marks, the five functions, the three indexes and both tables.

create or replace function library.local_artist_is_retirable(selected_library_id bigint, candidate_id bigint)
returns boolean
language sql
stable
set search_path = pg_catalog
as $$
  select not exists (select 1 from library.local_albums where artist_id = candidate_id)
    and not exists (select 1 from library.local_tracks where artist_id = candidate_id)
    and not exists (select 1 from library.local_album_featured_artists where artist_id = candidate_id)
    -- An explicit choice of the owner about the artist keeps it; automatic evidence does not.
    and not exists (select 1 from library.local_artist_musicbrainz_matches
                    where library_id = selected_library_id and local_artist_id = candidate_id
                      and decision_source = 'manual')
    and not exists (select 1 from library.musicbrainz_contribution_flags
                    where library_id = selected_library_id and local_artist_id = candidate_id
                      and target_kind = 'artist' and source = 'manual')
    and not exists (select 1 from library.local_artist_mbid_assertions
                    where artist_id = candidate_id and evidence_source like 'manual%')
    and not exists (select 1 from library.local_mbid_assertions
                    where artist_id = candidate_id and evidence_source like 'manual%')
    and not exists (select 1 from library.local_artists
                    where id = candidate_id and coalesce(evidence_source, '') like 'manual%')
    and not exists (select 1 from library.local_artist_family_links
                    where artist_id = candidate_id
                      and source_family not in ('folder_derived_runtime', 'folder_derived_current_v11'))
    and not exists (select 1 from library.local_artist_family_links
                    where related_artist_id = candidate_id
                      and source_family not in ('folder_derived_runtime', 'folder_derived_current_v11'))
$$;

-- Transaction-local: a mark is written and consumed by the transaction that left the artist.
create table if not exists library.local_artist_retirement_marks (
  artist_id bigint primary key
);

comment on table library.local_artist_retirement_marks is
  'Artists a transaction took an album, track or credit from; its commit retires each with nothing left.';

create or replace function library.mark_left_local_artists()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
  -- Emptying a test database is not a library change, as for the change journal (0189).
  if current_setting('album_haven.suppress_change_events', true) = 'on' then
    return null;
  end if;
  if tg_op = 'DELETE' then
    insert into library.local_artist_retirement_marks (artist_id)
    select distinct left_rows.artist_id from artist_left_rows as left_rows where left_rows.artist_id is not null
    on conflict (artist_id) do nothing;
  else
    insert into library.local_artist_retirement_marks (artist_id)
    select distinct left_rows.artist_id
    from artist_left_rows as left_rows
    join artist_new_rows as new_rows on new_rows.id = left_rows.id
    where left_rows.artist_id is not null and left_rows.artist_id is distinct from new_rows.artist_id
    on conflict (artist_id) do nothing;
  end if;
  return null;
end;
$$;

create or replace function library.retire_marked_local_artist()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
  marked library.local_artists%rowtype;
begin
  delete from library.local_artist_retirement_marks where artist_id = new.artist_id;
  -- Lock first: a writer giving the artist a track meanwhile commits before this statement's re-check sees it.
  select * into marked from library.local_artists where id = new.artist_id for update;
  if found then
    delete from library.local_artists
    where id = marked.id and library.local_artist_is_retirable(marked.library_id, marked.id);
  end if;
  return null;
end;
$$;

drop trigger if exists local_artist_retirement on library.local_artist_retirement_marks;
create constraint trigger local_artist_retirement
  after insert on library.local_artist_retirement_marks
  deferrable initially deferred
  for each row execute function library.retire_marked_local_artist();

drop trigger if exists local_albums_artist_left_delete on library.local_albums;
create trigger local_albums_artist_left_delete
  after delete on library.local_albums
  referencing old table as artist_left_rows
  for each statement execute function library.mark_left_local_artists();
drop trigger if exists local_albums_artist_left_update on library.local_albums;
create trigger local_albums_artist_left_update
  after update on library.local_albums
  referencing old table as artist_left_rows new table as artist_new_rows
  for each statement execute function library.mark_left_local_artists();

drop trigger if exists local_tracks_artist_left_delete on library.local_tracks;
create trigger local_tracks_artist_left_delete
  after delete on library.local_tracks
  referencing old table as artist_left_rows
  for each statement execute function library.mark_left_local_artists();
drop trigger if exists local_tracks_artist_left_update on library.local_tracks;
create trigger local_tracks_artist_left_update
  after update on library.local_tracks
  referencing old table as artist_left_rows new table as artist_new_rows
  for each statement execute function library.mark_left_local_artists();

drop trigger if exists local_album_featured_artists_artist_left_delete on library.local_album_featured_artists;
create trigger local_album_featured_artists_artist_left_delete
  after delete on library.local_album_featured_artists
  referencing old table as artist_left_rows
  for each statement execute function library.mark_left_local_artists();
drop trigger if exists local_album_featured_artists_artist_left_update on library.local_album_featured_artists;
create trigger local_album_featured_artists_artist_left_update
  after update on library.local_album_featured_artists
  referencing old table as artist_left_rows new table as artist_new_rows
  for each statement execute function library.mark_left_local_artists();

create or replace function library.retire_unplayable_cue_tracks(candidate_ids bigint[])
returns setof bigint
language sql
security definer
set search_path = pg_catalog
as $$
  delete from library.local_tracks as track
  where track.id = any(candidate_ids)
    and track.track_key like 'cue:%'
    and not exists (select 1 from library.cue_track_segments where track_id = track.id)
    and not exists (select 1 from library.local_track_files where track_id = track.id)
    and not exists (select 1 from app.track_preferences where track_id = track.id)
    and not exists (select 1 from integration.listen_history where track_id = track.id)
    and not exists (select 1 from integration.pending_scrobbles where track_id = track.id)
    and not exists (select 1 from integration.lastfm_loved_tracks where track_id = track.id)
    and not exists (select 1 from app.saved_loops where track_id = track.id)
    and not exists (select 1 from app.saved_loop_orders where track_id = track.id)
    and not exists (select 1 from library.exception_overrides where track_id = track.id)
    and not exists (select 1 from library.local_album_tag_exceptions where local_track_id = track.id)
    and not exists (select 1 from library.cue_corrections where track_id = track.id)
    and not exists (select 1 from library.local_mbid_assertions
                    where track_id = track.id and evidence_source like 'manual%')
  returning track.id
$$;

create index if not exists cover_provider_outcomes_album_idx
  on ops.cover_lookup_tasks (library_id, (split_part(task_key, ':', 1)))
  where metadata ->> 'source_family' = 'automatic_cover_provider_outcomes_v1';

create index if not exists cover_lookup_notifications_album_idx
  on ops.cover_lookup_tasks (library_id, album_key)
  where metadata ->> 'source_family' in (
    'cover_lookup_notifications', 'runtime_cover_lookup_notifications_adapter', 'obsolete_cover_lookup_notifications');

create index if not exists manual_versions_library_parent_idx
  on library.manual_versions (library_id, parent_key);

create or replace function library.delete_retired_album_key_rows()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
  delete from ops.cover_lookup_tasks as outcomes
  using retired_album_rows as retired
  where outcomes.metadata ->> 'source_family' = 'automatic_cover_provider_outcomes_v1'
    and outcomes.library_id = retired.library_id
    and split_part(outcomes.task_key, ':', 1) = retired.id::text;
  delete from ops.cover_lookup_tasks as notifications
  using retired_album_rows as retired
  where notifications.metadata ->> 'source_family' in (
      'cover_lookup_notifications', 'runtime_cover_lookup_notifications_adapter', 'obsolete_cover_lookup_notifications')
    and notifications.library_id = retired.library_id
    and notifications.album_key = retired.album_key;
  -- Marks keyed by the album key: only when no album holds that key any more (a family key stays while
  -- another album of the family does).
  delete from library.manual_versions as version
  using retired_album_rows as retired
  where version.library_id = retired.library_id
    and (version.child_key = retired.album_key or version.parent_key = retired.album_key)
    and not exists (select 1 from library.local_albums as album
                    where album.library_id = retired.library_id and album.album_key = retired.album_key);
  delete from library.ignored_versions as ignored
  using retired_album_rows as retired
  where ignored.library_id = retired.library_id and ignored.version_key = retired.album_key
    and not exists (select 1 from library.local_albums as album
                    where album.library_id = retired.library_id and album.album_key = retired.album_key);
  delete from library.separate_releases as separate_release
  using retired_album_rows as retired
  where separate_release.library_id = retired.library_id and separate_release.release_key = retired.album_key
    and not exists (select 1 from library.local_albums as album
                    where album.library_id = retired.library_id
                      and (album.album_key = retired.album_key
                           or starts_with(album.album_key, retired.album_key || '::')));
  return null;
end;
$$;

drop trigger if exists local_albums_key_rows_delete on library.local_albums;
create trigger local_albums_key_rows_delete
  after delete on library.local_albums
  referencing old table as retired_album_rows
  for each statement execute function library.delete_retired_album_key_rows();

create table if not exists library.empty_album_retirement_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  -- Unplayable CUE tracks are walked first; the album walk follows.
  after_cue_track_id bigint not null default 0,
  retired_cue_tracks bigint not null default 0 check (retired_cue_tracks >= 0),
  cue_tracks_completed_at timestamptz,
  total_albums bigint not null check (total_albums >= 0),
  after_album_id bigint not null default 0,
  checked_albums bigint not null default 0 check (checked_albums >= 0),
  retired_albums bigint not null default 0 check (retired_albums >= 0),
  -- Set when the album walk ends; the artist walk follows it.
  albums_completed_at timestamptz,
  total_artists bigint not null default 0 check (total_artists >= 0),
  after_artist_id bigint not null default 0,
  checked_artists bigint not null default 0 check (checked_artists >= 0),
  retired_artists bigint not null default 0 check (retired_artists >= 0),
  kept_artists bigint not null default 0 check (kept_artists >= 0),
  -- Set when the artist walk ends; the walk of outcomes whose album is gone follows it.
  artists_completed_at timestamptz,
  after_cover_task_id bigint not null default 0,
  checked_cover_tasks bigint not null default 0 check (checked_cover_tasks >= 0),
  retired_cover_outcomes bigint not null default 0 check (retired_cover_outcomes >= 0),
  started_at timestamptz not null default now(),
  completed_at timestamptz
);

comment on table library.empty_album_retirement_backfill is
  'The one-time retirement of empty, undecided album and artist rows and of outcomes of albums gone: cursors, '
  'progress and completion marker.';

revoke all on function library.local_artist_is_retirable(bigint, bigint) from public;
revoke all on function library.mark_left_local_artists() from public;
revoke all on function library.retire_marked_local_artist() from public;
revoke all on function library.delete_retired_album_key_rows() from public;
revoke all on function library.retire_unplayable_cue_tracks(bigint[]) from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.empty_album_retirement_backfill to album_haven_app;
    grant select, insert, delete on library.local_artist_retirement_marks to album_haven_app;
    grant execute on function library.local_artist_is_retirable(bigint, bigint) to album_haven_app;
    grant execute on function library.retire_unplayable_cue_tracks(bigint[]) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.empty_album_retirement_backfill to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.empty_album_retirement_backfill to album_haven_migrator;
    grant all privileges on library.local_artist_retirement_marks to album_haven_migrator;
  end if;
end $$;
