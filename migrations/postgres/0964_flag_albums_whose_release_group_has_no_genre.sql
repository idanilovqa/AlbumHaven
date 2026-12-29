-- depends on: 0393_mark_musicbrainz_labels_for_problematic_index.sql
-- depends on: 0412_create_musicbrainz_genre_catalog.sql
-- depends on: 0415_create_copy_container_folders.sql
-- depends on: 0440_add_musicbrainz_bonus_disc_items.sql
-- depends on: 0442_allow_boxset_part_decisions.sql
-- depends on: 0465_index_musicbrainz_bonus_disc_decisions.sql
-- "MBID: Remote info update needed" for an album whose MusicBrainz release group carries no genre.
--
-- 1. The flag reason musicbrainz_genre_missing. An album has it while its decision names a release group that was
--    looked up (its tags are stored, 0411) and shows no genre by the gallery card's rule: no stored genre and no tag
--    a stored class (0412) calls a genre, a blank name or one voted below zero not counting. A group not looked up
--    yet raises nothing.
-- 2. Two statement triggers keep it current, each from its transition tables by key: a release group whose genres
--    or tags changed sets or clears the flag of the albums decided to it (the decisions' group index, 0411), and a
--    decision written, moved to another group or deleted sets or clears its own album's. A statement that changes
--    neither marks nothing. 0393's triggers on the flags mark each album for Problematic Files. A tag whose class
--    changes later is seen when its group is next stored (the 30-day refresh).
-- 3. The label and its filter keep their one name; an indexed item stores which of the label's reasons it has
--    (musicbrainz_remote_reasons), for the album's detail.
-- 4. library.musicbrainz_genre_missing_backfill: cursor, progress and completion marker of the one-time pass that
--    flags the albums decided before this migration (the application's decision passes, a batch at a time).
-- 5. A decision saved reads its release group for the flag, one row. 0440 read every decision of that group to learn
--    that none is a bonus disc; it now asks 0465's index, which holds only those. Its answer is the same.
--
-- Rollback: drop the four triggers and the functions, delete the flags of this reason (0393's triggers mark each
-- album they clear) and re-run 0440's mark_musicbrainz_bonus_disc_group. The reasons' check may keep the one added here.

-- The check keeps the reasons it already allows, whichever migrations ran before, and allows this one too.
do $$
declare present text;
begin
  select pg_get_expr(conbin, conrelid) into present from pg_constraint
  where conrelid = 'library.musicbrainz_contribution_flags'::regclass
    and conname = 'musicbrainz_contribution_flags_reason_check';
  if present is null then
    raise exception 'musicbrainz_contribution_flags_reason_check is missing';
  end if;
  if position(quote_literal('musicbrainz_genre_missing') in present) = 0 then
    alter table library.musicbrainz_contribution_flags drop constraint musicbrainz_contribution_flags_reason_check;
    execute format('alter table library.musicbrainz_contribution_flags add constraint'
      ' musicbrainz_contribution_flags_reason_check check ((%s) or reason = %L)', present, 'musicbrainz_genre_missing');
  end if;
end $$;

-- The gallery card's rule (library_browse_postgres._album_genre_sql) for the release group's own names.
create or replace function integration.musicbrainz_release_group_shows_genre(genres jsonb, tags jsonb)
returns boolean language sql stable set search_path = pg_catalog as $$
  select exists (
    select 1
    from jsonb_array_elements(case when jsonb_typeof(genres) = 'array' then genres else '[]'::jsonb end) genre(value)
    where btrim(genre.value ->> 'name') <> '' and coalesce((genre.value ->> 'count')::integer, 0) >= 0
  ) or exists (
    select 1
    from jsonb_array_elements(case when jsonb_typeof(tags) = 'array' then tags else '[]'::jsonb end) tag(value)
    join integration.musicbrainz_tag_classes classes
      on classes.tag_normalized = lower(normalize(btrim(tag.value ->> 'name'), NFC))
    where classes.tag_class = 'genre' and coalesce((tag.value ->> 'count')::integer, 0) >= 0
      and coalesce(classes.genre_name, btrim(tag.value ->> 'name')) <> ''
  );
$$;
revoke all on function integration.musicbrainz_release_group_shows_genre(jsonb, jsonb) from public;

-- Sets or clears the flag of each album named, by key, from the release group its decision names: no group clears it.
-- Every caller holds the decision's row, so it is not read again.
create or replace function library.refresh_genre_missing_flags(
  selected_library_ids bigint[], selected_album_keys text[], selected_release_groups uuid[])
returns void language sql security definer set search_path = pg_catalog as $$
  with affected as (
    select distinct named.library_id, named.album_key, named.release_group_mbid
    from unnest(selected_library_ids, selected_album_keys, selected_release_groups)
      as named(library_id, album_key, release_group_mbid)
    where named.library_id is not null and named.album_key is not null
  ), wanted as (
    select affected.library_id, affected.album_key
    from affected
    join integration.musicbrainz_release_groups release_group on release_group.mbid = affected.release_group_mbid
    where jsonb_typeof(release_group.tags) = 'array'
      and not integration.musicbrainz_release_group_shows_genre(release_group.genres, release_group.tags)
  ), cleared as (
    delete from library.musicbrainz_contribution_flags flags
    using affected
    where flags.library_id = affected.library_id and flags.album_key = affected.album_key
      and flags.target_kind = 'album' and flags.source = 'automatic' and flags.reason = 'musicbrainz_genre_missing'
      and not exists (select 1 from wanted
                      where wanted.library_id = affected.library_id and wanted.album_key = affected.album_key)
    returning 1
  )
  insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)
  select wanted.library_id, 'album', wanted.album_key, 'automatic', 'musicbrainz_genre_missing' from wanted
  on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing;
$$;
revoke all on function library.refresh_genre_missing_flags(bigint[], text[], uuid[]) from public;

create or replace function library.flag_albums_of_changed_release_groups()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.refresh_genre_missing_flags(
    array_agg(decision.library_id), array_agg(decision.album_key), array_agg(decision.release_group_mbid))
  from (select changed.mbid
        from changed_groups changed join previous_groups previous on previous.mbid = changed.mbid
        where (previous.genres, previous.tags) is distinct from (changed.genres, changed.tags)) written
  -- Each library's decisions of the group, by the decisions' group index (0411).
  cross join library.libraries libraries
  join library.local_album_musicbrainz_releases decision
    on decision.library_id = libraries.id and decision.release_group_mbid = written.mbid
  having count(*) > 0;
  return null;
end;
$$;
revoke all on function library.flag_albums_of_changed_release_groups() from public;

-- Named to run after 0412's classify trigger of the same statement (triggers fire in name order), so the tags the
-- statement brought already have their class.
drop trigger if exists release_group_genre_missing_update on integration.musicbrainz_release_groups;
create trigger release_group_genre_missing_update
  after update on integration.musicbrainz_release_groups
  referencing old table as previous_groups new table as changed_groups
  for each statement execute function library.flag_albums_of_changed_release_groups();

create or replace function library.flag_albums_of_changed_release_decisions()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'INSERT' then
    perform library.refresh_genre_missing_flags(
      array_agg(written.library_id), array_agg(written.album_key), array_agg(written.release_group_mbid))
    from changed_decisions written
    having count(*) > 0;
  elsif tg_op = 'DELETE' then
    perform library.refresh_genre_missing_flags(
      array_agg(written.library_id), array_agg(written.album_key), array_agg(null::uuid))
    from previous_decisions written
    having count(*) > 0;
  else
    -- A decision that kept its album and its release group changes nothing here.
    perform library.refresh_genre_missing_flags(
      array_agg(written.library_id), array_agg(written.album_key), array_agg(written.release_group_mbid))
    from (
      select changed.library_id, changed.album_key, changed.release_group_mbid from changed_decisions changed
      where not exists (select 1 from previous_decisions previous
                        where previous.library_id = changed.library_id and previous.album_key = changed.album_key
                          and previous.release_group_mbid is not distinct from changed.release_group_mbid)
      union all
      select previous.library_id, previous.album_key, null::uuid from previous_decisions previous
      where not exists (select 1 from changed_decisions changed
                        where changed.library_id = previous.library_id and changed.album_key = previous.album_key)
    ) written
    having count(*) > 0;
  end if;
  return null;
end;
$$;
revoke all on function library.flag_albums_of_changed_release_decisions() from public;

drop trigger if exists release_decision_genre_missing_insert on library.local_album_musicbrainz_releases;
create trigger release_decision_genre_missing_insert
  after insert on library.local_album_musicbrainz_releases
  referencing new table as changed_decisions
  for each statement execute function library.flag_albums_of_changed_release_decisions();
drop trigger if exists release_decision_genre_missing_update on library.local_album_musicbrainz_releases;
create trigger release_decision_genre_missing_update
  after update on library.local_album_musicbrainz_releases
  referencing old table as previous_decisions new table as changed_decisions
  for each statement execute function library.flag_albums_of_changed_release_decisions();
drop trigger if exists release_decision_genre_missing_delete on library.local_album_musicbrainz_releases;
create trigger release_decision_genre_missing_delete
  after delete on library.local_album_musicbrainz_releases
  referencing old table as previous_decisions
  for each statement execute function library.flag_albums_of_changed_release_decisions();

-- 0440's function, asking 0465's index whether the group has a bonus disc: a bonus disc always has its disc position
-- (0442's check).
create or replace function library.mark_musicbrainz_bonus_disc_group(
  p_library_id bigint, p_release_group uuid, was_bonus boolean)
returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  where decision.release_group_mbid = p_release_group and decision.library_id = p_library_id
    and decision.state = 'release'
    and (was_bonus or exists (
      select 1 from library.local_album_musicbrainz_releases bonus
      where bonus.release_group_mbid = p_release_group and bonus.library_id = p_library_id
        and bonus.state = 'release' and bonus.diagnostic = 'bonus_disc_of_local_album'
        and bonus.disc_position is not null));
$$;
revoke all on function library.mark_musicbrainz_bonus_disc_group(bigint, uuid, boolean) from public;

create table if not exists library.musicbrainz_genre_missing_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_groups bigint not null check (total_groups >= 0),
  checked_groups bigint not null default 0 check (checked_groups >= 0),
  after_release_group_mbid uuid,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.musicbrainz_genre_missing_backfill is
  'The one-time pass flagging albums decided before 0964 whose release group has no genre: cursor, progress and completion marker.';

revoke all on table library.musicbrainz_genre_missing_backfill from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.musicbrainz_genre_missing_backfill to album_haven_app;
    grant execute on function library.refresh_genre_missing_flags(bigint[], text[], uuid[]) to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_genre_missing_backfill to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_genre_missing_backfill to album_haven_migrator;
  end if;
end
$privileges$;
