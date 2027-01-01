-- depends on: 0086_create_root_gallery_projection.sql
-- depends on: 0455_compare_richer_discogs_titles.sql
-- depends on: 0507_approve_ai_runs.sql
-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- depends on: 0607_read_an_album_type_once.sql
-- depends on: 0663_list_titles_and_read_albums_by_one_refresh.sql
-- depends on: 0794_ask_who_settled_an_album_only_for_a_group.sql
-- depends on: 0795_look_again_at_right_covers_of_rematched_albums.sql
-- depends on: 0796_compare_held_albums_again_when_a_cover_choice_changes.sql
-- depends on: 0942_tag_saves_ask_only_what_changed.sql
-- depends on: 0947_read_an_album_once_when_its_release_is_saved.sql
-- depends on: 0964_flag_albums_whose_release_group_has_no_genre.sql
-- depends on: 0983_look_on_for_albums_that_refuse_one_release.sql
-- A release saved for an album was told to eight triggers that each looked the same album up by its key, and an artist
-- to three; three of them read the same release group. What each stores and marks is the same; only how often a row is read
-- changes.
--
-- 1. A new release decision reads the albums of its family once, with the release group, for the cover's look, the
--    type, the Contribute items, the separation marks, the corrections, series and Problematic Files marks (0947), the
--    songs' identities and the missing genre.
-- 2. A new artist identity reads the albums of its family once for the split labels, the corrections and the waiting
--    families. A family marked in this transaction already is not marked again.
-- 3. Album research gets the decision its trigger holds, and looks for the album only where a group is stored or to
--    store. The check of an album's web facts looks for the facts first: most albums have none.
-- 4. The other albums of an edition that lie on a disc of their own have an index, so a decision without a disc reads
--    no decision of its release.
-- 5. A gallery change reads the library's row only for a library that has no generation yet.
--
-- Rollback: create the functions again as the migrations named above have them, and the triggers dropped here as 0455,
-- 0464, 0560, 0600, 0650, 0700, 0947, 0258 and 0964 have them; then drop the index and the functions added here.

-- 4. Its predicate is the one mark_edition_sibling_albums names (0942), word for word.
create index if not exists local_album_musicbrainz_releases_edition_part_idx
  on library.local_album_musicbrainz_releases (release_mbid)
  where state = 'release' and (disc_position is not null or 'release_part_elsewhere' = any(signals));

-- What a wait for covers asks of an album's own row.
create or replace function library.album_cover_facts(album_id bigint, cover_path text, metadata jsonb)
returns jsonb language sql stable set search_path = pg_catalog as $$
  select jsonb_build_object(
    'id', album_id,
    'missing', nullif(cover_path, '') is null,
    'linked', coalesce(metadata ->> 'remote_cover_url', '') <> '',
    'is_open', not library.cover_is_settled(metadata)
      and (nullif(cover_path, '') is null or library.cover_is_the_apps(album_id, metadata)),
    'chosen', library.cover_is_chosen(metadata))
$$;

-- 0795's function for albums already read: "known" holds the facts above of each. The planner expects a hundred albums
-- of a JSON list and would read every cover state for them, so each state is looked up for its album by key, and written where it was found.
create or replace function library.wait_for_covers_of_known(
  known jsonb, from_states text[], editions_too boolean, rematched boolean)
returns void language plpgsql set search_path = pg_catalog set enable_seqscan = off as $$
declare
  locked record;
begin
  for locked in
    with albums as materialized (
      select album.id, album.missing, album.linked, album.is_open, album.chosen
      from jsonb_to_recordset(coalesce(known, '[]')) album(
        id bigint, missing boolean, linked boolean, is_open boolean, chosen boolean)
      order by album.id
    )
    select found.*
    from albums
    cross join lateral (
      select states.ctid as place, states.lease_owner is not null as leased,
             free.look as free_look, free.was_right,
             case when free.look then 3
                  when states.state = 'waiting' and states.priority = 0 then 0
                  when states.state = 'waiting' and states.priority = 3 and (albums.linked or not albums.missing) then 3
                  when albums.missing then 1 else 2 end as wanted_priority,
             states.state = 'waiting' and not states.by_id_done and states.attempt_count = 0
               and states.next_attempt_at <= now() as waits_already,
             states.priority, states.requeued
      from library.album_cover_states states
      cross join lateral (
        select states.lease_owner is null and not albums.is_open and (albums.linked or not albums.missing)
               and (editions_too and states.state = 'not_sure' and states.other_recording is not null
                    or rematched and states.state = 'confirmed' and not albums.chosen) as look,
               states.state = 'confirmed' as was_right
      ) free
      where states.album_id = albums.id
        and (states.state = any(from_states) and (states.state = 'waiting' or albums.is_open) or free.look)
      for update of states
    ) found
  loop
    continue when locked.waits_already and locked.priority = locked.wanted_priority and locked.requeued = locked.leased;
    update library.album_cover_states states
    set state = 'waiting', by_id_done = false, attempt_count = 0, next_attempt_at = now(),
        priority = locked.wanted_priority, requeued = locked.leased,
        free_look = states.free_look or locked.free_look,
        asked_from_state = case when not locked.free_look then states.asked_from_state when locked.was_right then states.state end,
        asked_from_priority = case when not locked.free_look then states.asked_from_priority when locked.was_right then states.priority end,
        waiting_since = case when states.state = 'waiting' then states.waiting_since else now() end
    where states.ctid = locked.place;
  end loop;
  insert into library.album_edition_checks as checks (album_id)
  select album.id from jsonb_to_recordset(coalesce(known, '[]')) album(id bigint) where editions_too order by album.id
  on conflict (album_id) do update
  set state = 'waiting', pictures_done = false, open_pictures = 0, attempt_count = 0, next_attempt_at = now(),
      requeued = checks.lease_owner is not null, main_cover = null, main_looked_for = null
  where not (checks.state = 'waiting' and not checks.pictures_done and checks.open_pictures = 0
             and checks.attempt_count = 0 and checks.next_attempt_at <= now()
             and checks.requeued = (checks.lease_owner is not null)
             and checks.main_cover is null and checks.main_looked_for is null);
end $$;

create or replace function library.wait_for_covers_of(
  wanted_album_ids bigint[], changed_library_id bigint, changed_album_keys text[], from_states text[],
  editions_too boolean, rematched boolean)
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_covers_of_known((
    select jsonb_agg(library.album_cover_facts(found.id, found.cover_path, found.metadata))
    from (
      select id, cover_path, metadata from library.local_albums where id = any(wanted_album_ids)
      union all
      select id, cover_path, metadata from library.local_albums
      where library_id = changed_library_id and album_key = any(changed_album_keys)
    ) found), from_states, editions_too, rematched)
$$;

-- The refreshes of an album's type and Contribute items take the release group with an album they are handed
-- ("release_group"), as they take its decision, and read it where it is left out.
do $$
declare
  target record;
  definition text;
begin
  for target in select * from (values
      ('refresh_known_album_types', 'null::jsonb as decision', 'null::jsonb as decision, null::jsonb as release_group'),
      ('refresh_known_album_types', 'album.album_key, album.decision', 'album.album_key, album.decision, album.release_group'),
      ('refresh_known_album_types', 'album_key text, decision jsonb)', 'album_key text, decision jsonb, release_group jsonb)'),
      ('refresh_known_album_types',
       'left join integration.musicbrainz_release_groups groups on groups.mbid = decisions.release_group_mbid',
       'left join lateral (
        select given.mbid, given.title, given.disambiguation, given.primary_type, given.secondary_types
        from jsonb_to_record(albums.release_group) given(
          mbid uuid, title text, disambiguation text, primary_type text, secondary_types text[])
        where albums.release_group is not null
        union all
        select read.mbid, read.title, read.disambiguation, read.primary_type, read.secondary_types
        from integration.musicbrainz_release_groups read
        where albums.release_group is null and read.mbid = decisions.release_group_mbid
      ) groups on true'),
      ('refresh_known_album_contributions', 'null::jsonb as decision', 'null::jsonb as decision, null::jsonb as release_group'),
      ('refresh_known_album_contributions', 'album.artist, album.decision', 'album.artist, album.decision, album.release_group'),
      ('refresh_known_album_contributions', 'artist text, decision jsonb)', 'artist text, decision jsonb, release_group jsonb)'),
      ('refresh_known_album_contributions',
       'left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid',
       'left join lateral (
        select given.mbid, given.primary_type, given.secondary_types
        from jsonb_to_record(albums.release_group) given(mbid uuid, primary_type text, secondary_types text[])
        where albums.release_group is not null
        union all
        select read.mbid, read.primary_type, read.secondary_types
        from integration.musicbrainz_release_groups read
        where albums.release_group is null and read.mbid = decision.release_group_mbid
      ) groups on true')
    ) as targets(function_name, old_part, new_part)
  loop
    definition := pg_get_functiondef(format('library.%I(bigint[], jsonb)', target.function_name)::regprocedure);
    if position(target.new_part in definition) = 0 then
      if position(target.old_part in definition) = 0 then
        raise exception 'library.%(bigint[], jsonb) does not read its albums as expected', target.function_name;
      end if;
      execute replace(definition, target.old_part, target.new_part);
    end if;
  end loop;
end $$;

-- 0964's function in two: what the release group says, and what is stored for it.
create or replace function library.store_genre_missing_flags(
  selected_library_ids bigint[], selected_album_keys text[], lack_a_genre boolean[])
returns void language sql security definer set search_path = pg_catalog as $$
  with affected as (
    select named.library_id, named.album_key, bool_or(coalesce(named.lacks, false)) as lacks
    from unnest(selected_library_ids, selected_album_keys, lack_a_genre) as named(library_id, album_key, lacks)
    where named.library_id is not null and named.album_key is not null
    group by 1, 2
  ), cleared as (
    delete from library.musicbrainz_contribution_flags flags
    using affected
    where flags.library_id = affected.library_id and flags.album_key = affected.album_key
      and flags.target_kind = 'album' and flags.source = 'automatic' and flags.reason = 'musicbrainz_genre_missing'
      and not affected.lacks
    returning 1
  )
  insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)
  select affected.library_id, 'album', affected.album_key, 'automatic', 'musicbrainz_genre_missing'
  from affected where affected.lacks
  on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing;
$$;

create or replace function library.refresh_genre_missing_flags(
  selected_library_ids bigint[], selected_album_keys text[], selected_release_groups uuid[])
returns void language sql security definer set search_path = pg_catalog as $$
  select library.store_genre_missing_flags(
    array_agg(named.library_id), array_agg(named.album_key),
    array_agg(jsonb_typeof(release_group.tags) = 'array'
              and not integration.musicbrainz_release_group_shows_genre(release_group.genres, release_group.tags)))
  from unnest(selected_library_ids, selected_album_keys, selected_release_groups)
    as named(library_id, album_key, release_group_mbid)
  left join integration.musicbrainz_release_groups release_group on release_group.mbid = named.release_group_mbid;
$$;

-- 1. 0947's function, which now tells every reader of a new decision from its one read. The full join keeps the plan of
-- a session's first call from comparing each decision with each album; a sibling has no decision of this statement.
create or replace function library.capture_album_releases_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  family_library_ids bigint[];
  family_ids bigint[];
  library_ids bigint[];
  album_ids bigint[];
  album_keys text[];
  labelled boolean[];
  lack_a_genre boolean[];
  known jsonb;
  covers jsonb;
  unmatched record;
begin
  if not exists (select 1 from new_rows) then return null; end if;
  with decided as materialized (
    select stored.*, library.musicbrainz_label_input('local_album_musicbrainz_releases', to_jsonb(stored)) is not null
             as labelled
    from new_rows stored
  ), families as (
    select distinct added.library_id, split_part(added.album_key, '::part::', 1) as base_key from decided added
  ), members as materialized (
    select family.*
    from families
    cross join lateral (
      select albums.id, albums.library_id, albums.album_key, albums.artist_id, albums.cover_path, albums.metadata,
             coalesce(albums.corrected_title, albums.title) as title, albums.corrected_album_artist
      from library.local_albums albums
      where albums.library_id = families.library_id
        and split_part(albums.album_key, '::part::', 1) = families.base_key
      offset 0) family
  )
  select array_agg(members.library_id), array_agg(members.id),
         array_agg(members.library_id) filter (where added.album_key is not null),
         array_agg(members.id) filter (where added.album_key is not null),
         array_agg(members.album_key) filter (where added.album_key is not null),
         array_agg(added.labelled) filter (where added.album_key is not null),
         array_agg(jsonb_typeof(groups.tags) = 'array'
                   and not integration.musicbrainz_release_group_shows_genre(groups.genres, groups.tags))
           filter (where added.album_key is not null),
         jsonb_agg(jsonb_build_object(
             'id', members.id, 'library_id', members.library_id, 'album_key', members.album_key,
             'artist_id', members.artist_id, 'title', members.title, 'artist', members.corrected_album_artist,
             'decision', jsonb_build_object(
               'state', added.state, 'release_group_mbid', added.release_group_mbid, 'release_mbid', added.release_mbid,
               'signals', added.signals, 'diagnostic', added.diagnostic))
           || case when groups.mbid is null then '{}' else jsonb_build_object('release_group', jsonb_build_object(
                'mbid', groups.mbid, 'title', groups.title, 'disambiguation', groups.disambiguation,
                'primary_type', groups.primary_type, 'secondary_types', groups.secondary_types)) end)
           filter (where added.album_key is not null),
         jsonb_agg(library.album_cover_facts(members.id, members.cover_path, members.metadata))
           filter (where added.album_key is not null
                   and coalesce(added.release_mbid, added.release_group_mbid) is not null)
  into family_library_ids, family_ids, library_ids, album_ids, album_keys, labelled, lack_a_genre, known, covers
  from members
  full join decided added on added.library_id = members.library_id and added.album_key = members.album_key
  left join lateral (
    select read.mbid, read.title, read.disambiguation, read.primary_type, read.secondary_types, read.genres, read.tags
    from integration.musicbrainz_release_groups read
    where read.mbid = added.release_group_mbid
    offset 0) groups on true;

  -- The cover: a look for an album that came to a release, and 0700's answer for one that came to none.
  if covers is not null then
    perform library.wait_for_covers_of_known(
      covers, array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover'], true, true);
  end if;
  for unmatched in
    select added.library_id, array_agg(added.album_key) as keys from new_rows added
    where coalesce(added.release_mbid, added.release_group_mbid) is null group by 1 order by 1
  loop
    perform library.wait_for_cover_of_release_change(unmatched.library_id, unmatched.keys);
  end loop;

  perform library.refresh_known_album_types('{}', known);
  perform library.refresh_known_album_contributions('{}', known);
  perform library.queue_album_separation(family_library_ids, family_ids);

  -- The comparison with its release always (0260), the songs' identities always (0560), the series tree always (0398),
  -- Problematic Files where a label reads the decision (0393). In album order, as every writer of these marks.
  insert into library.musicbrainz_correction_refresh_marks (album_id) select unnest(album_ids);
  insert into library.track_identity_marks (album_id) select unnest(album_ids);
  insert into library.series_tree_dirty_albums (library_id, album_id)
  select decided.library_id, decided.id from unnest(library_ids, album_ids) decided(library_id, id) order by 1, 2
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
    where library.series_tree_dirty_albums.marked_xid is distinct from excluded.marked_xid;
  insert into library.problematic_index_dirty_albums (library_id, album_id)
  select decided.library_id, decided.id from unnest(library_ids, album_ids, labelled) decided(library_id, id, labelled)
  where decided.labelled order by 1, 2
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
    where library.problematic_index_dirty_albums.marked_xid is distinct from excluded.marked_xid;

  perform library.store_genre_missing_flags(library_ids, album_keys, lack_a_genre);
  return null;
end $$;

drop trigger if exists album_types_insert on library.local_album_musicbrainz_releases;
drop trigger if exists contributions_insert on library.local_album_musicbrainz_releases;
drop trigger if exists local_album_musicbrainz_releases_separation_due_insert on library.local_album_musicbrainz_releases;
drop trigger if exists track_identity_decision_insert on library.local_album_musicbrainz_releases;
drop trigger if exists release_decision_genre_missing_insert on library.local_album_musicbrainz_releases;
drop trigger if exists local_album_musicbrainz_releases_cover on library.local_album_musicbrainz_releases;
create trigger local_album_musicbrainz_releases_cover
  after update or delete on library.local_album_musicbrainz_releases
  for each row execute function library.wait_for_cover_of_release();

-- 2. An identity that comes: the split labels of an artist matched album by album (0942), the corrections (0455), and
-- the families (0947).
create or replace function library.capture_album_identities_added()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  family_library_ids bigint[];
  family_ids bigint[];
  album_ids bigint[];
  library_ids bigint[];
  artist_ids bigint[];
  selected record;
begin
  if not exists (select 1 from new_rows) then return null; end if;
  with families as (
    select distinct added.library_id, split_part(added.album_key, '::part::', 1) as base_key from new_rows added
  ), members as materialized (
    select family.*
    from families
    cross join lateral (
      select albums.id, albums.library_id, albums.album_key, albums.artist_id from library.local_albums albums
      where albums.library_id = families.library_id
        and split_part(albums.album_key, '::part::', 1) = families.base_key
      offset 0) family
  )
  select array_agg(members.library_id), array_agg(members.id),
         array_agg(members.id) filter (where added.album_key is not null),
         array_agg(members.library_id) filter (where added.album_key is not null),
         array_agg(members.artist_id) filter (where added.album_key is not null)
  into family_library_ids, family_ids, album_ids, library_ids, artist_ids
  from members
  full join new_rows added on added.library_id = members.library_id and added.album_key = members.album_key;

  -- The artist's match first, and its albums only where it is matched album by album.
  for selected in
    select artists.library_id, listed.id
    from (select distinct changed.library_id, changed.artist_id
          from unnest(library_ids, artist_ids) changed(library_id, artist_id)
          cross join lateral (
            select 1 from library.local_artist_musicbrainz_matches matches
            where matches.library_id = changed.library_id and matches.local_artist_id = changed.artist_id
              and matches.state = 'per_album'
            offset 0) matched) artists
    cross join lateral (
      select albums.id from library.local_albums albums
      where albums.artist_id = artists.artist_id and albums.library_id = artists.library_id
      offset 0) listed
  loop
    perform library.mark_relation_album_dirty(selected.library_id, selected.id);
  end loop;

  insert into library.musicbrainz_correction_refresh_marks (album_id) select unnest(album_ids);

  perform library.queue_album_separation_families(array_agg(added.library_id), array_agg(added.album_key), true)
  from new_rows added;
  -- A family that waits is due again. The newest mark of each album is read, and says whether this transaction made it.
  insert into library.album_separation_due (library_id, album_id)
  select family.library_id, family.id
  from unnest(family_library_ids, family_ids) family(library_id, id)
  where (select due.waiting or due.marked_xid is distinct from pg_current_xact_id()
         from library.album_separation_due due
         where due.library_id = family.library_id and due.album_id = family.id
         order by due.marked_xid desc limit 1)
  on conflict (library_id, album_id, marked_xid) do update set waiting = false
    where library.album_separation_due.waiting;
  return null;
end $$;

drop trigger if exists gallery_split_label_insert on library.local_album_artist_identities;
drop trigger if exists local_album_artist_identities_separation_due_insert on library.local_album_artist_identities;
drop trigger if exists musicbrainz_correction_album_identity_change on library.local_album_artist_identities;
create trigger musicbrainz_correction_album_identity_change
  after delete on library.local_album_artist_identities
  for each row execute function library.mark_musicbrainz_correction_artist_identity();
drop trigger if exists local_album_artist_identities_added on library.local_album_artist_identities;
create trigger local_album_artist_identities_added
  after insert on library.local_album_artist_identities
  referencing new table as new_rows
  for each statement execute function library.capture_album_identities_added();

-- 3. 0794's function. The album is read only where a group is wanted or stored: neither question needs its row.
create or replace function library.group_album_for_research(changed_library_id bigint, changed_album_key text, wanted smallint)
returns void language sql set search_path = pg_catalog as $$
  insert into library.album_research_states as states (library_id, album_key, research_group)
  select albums.library_id, albums.album_key, sorted.research_group
  from library.local_albums albums
  cross join lateral (select case when coalesce(wanted, 0) = 0 then null
    when nullif(albums.metadata -> 'stray_duplicate_of', 'null'::jsonb) is null
      and not library.album_settled_by_owner(albums.library_id, albums.album_key)
    then case wanted when 4 then 1 else wanted end end as research_group) sorted
  where albums.library_id = changed_library_id and albums.album_key = changed_album_key
    and (coalesce(wanted, 0) <> 0 or exists (
      select 1 from library.album_research_states stored
      where stored.library_id = changed_library_id and stored.album_key = changed_album_key))
    and (sorted.research_group is not null or exists (
      select 1 from library.album_research_states kept
      where kept.library_id = albums.library_id and kept.album_key = albums.album_key))
  on conflict (library_id, album_key) do update set research_group = excluded.research_group
  where states.research_group is distinct from excluded.research_group
$$;

-- 0983's sort_album_for_research in two: which group an album belongs to, and what follows from it.
create or replace function library.place_album_for_research(
  changed_library_id bigint, changed_album_key text, decided_state text, wanted smallint)
returns void language plpgsql set search_path = pg_catalog as $$
begin
  perform library.group_album_for_research(changed_library_id, changed_album_key, wanted);
  if wanted is not null then
    perform library.queue_album_research(changed_library_id, changed_album_key, wanted);
  else
    delete from library.research_queue queue
    where queue.library_id = changed_library_id and queue.album_key = changed_album_key and queue.subject_kind = 'album'
      and queue.priority > 0 and queue.lease_owner is null;
  end if;
  update library.research_answers answers set is_current = false
  where answers.library_id = changed_library_id and answers.album_key = changed_album_key and answers.subject_kind = 'album'
    and answers.is_current and (answers.about = 'extra_tracks' and wanted is distinct from 3
      or answers.about = 'album' and coalesce(decided_state, 'unresolved') = 'unresolved' and coalesce(wanted, 0) = 0
         and answers.verdict in ('not_sure', 'not_found'));
end $$;

create or replace function library.sort_album_for_research(changed_library_id bigint, changed_album_key text)
returns void language plpgsql set search_path = pg_catalog as $$
declare wanted smallint; decided library.local_album_musicbrainz_releases;
begin
  select * into decided from library.local_album_musicbrainz_releases decision
  where decision.library_id = changed_library_id and decision.album_key = changed_album_key;
  if found then
    wanted := library.research_priority(decided);
  elsif exists (select 1 from library.local_albums albums
                join library.local_artist_musicbrainz_matches matches
                  on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
                where albums.library_id = changed_library_id and albums.album_key = changed_album_key
                  and matches.state = 'not_found')
     or library.only_refused_release_found(changed_library_id, changed_album_key) then
    -- MusicBrainz lacks the artist, so its albums get no decision; or the look-up found only the release the album refuses.
    wanted := library.unmatched_research_priority(changed_library_id, changed_album_key);
  else
    return;
  end if;
  perform library.place_album_for_research(changed_library_id, changed_album_key, decided.state, wanted);
end $$;

create or replace function library.queue_research_of_decision()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'DELETE' then
    perform library.retire_album_research(old.library_id, old.album_key, null::library.local_album_musicbrainz_releases);
    return null;
  end if;
  if tg_op = 'UPDATE' and old.decision_source = 'manual'
     and (old.release_group_mbid, old.release_mbid) is distinct from (new.release_group_mbid, new.release_mbid) then
    perform library.retire_album_research(new.library_id, new.album_key, null::library.local_album_musicbrainz_releases);
  else
    perform library.retire_album_research(new.library_id, new.album_key, new);
  end if;
  perform library.place_album_for_research(new.library_id, new.album_key, new.state, library.research_priority(new));
  return null;
end $$;

-- 0507's function: the facts are looked for by the given key, so an album without any is not read.
create or replace function library.queue_web_fact_check(wanted_library_id bigint, wanted_album_key text)
returns void language sql set search_path = pg_catalog as $$
  insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
  select albums.library_id, 'album', albums.album_key, 0
  from library.local_albums albums
  where albums.library_id = wanted_library_id and albums.album_key = wanted_album_key
    and exists (select 1 from library.web_facts facts
                where facts.library_id = wanted_library_id and facts.album_key = wanted_album_key)
  on conflict (library_id, album_key) where subject_kind = 'album' do update
  set requeued = queue.lease_owner is not null, compared_at = null
$$;

-- 5. 0086's function in place: the stored generation first, and the library where there is none yet.
create or replace function library.invalidate_gallery_projection_statement()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed_rows_sql text;
  affected_ids bigint[];
  affected_id bigint;
  held cursor (asked_id bigint) for
    select state.last_invalidation_xid as counted_by from library.gallery_projection_state state
    where state.library_id = asked_id for no key update;
  counted record;
  mutation_xid xid8 := pg_current_xact_id();
begin
  if TG_OP = 'TRUNCATE' then
    select array_agg(id order by id) into affected_ids from library.libraries;
  else
    if TG_OP = 'UPDATE' then
      changed_rows_sql := format(
        'select to_jsonb(o) as source_row from gallery_old_rows o full join gallery_new_rows n using (id)
         where library.gallery_source_dependency(%L,to_jsonb(o)) is distinct from library.gallery_source_dependency(%L,to_jsonb(n))
         union all
         select to_jsonb(n) from gallery_old_rows o full join gallery_new_rows n using (id)
         where library.gallery_source_dependency(%L,to_jsonb(o)) is distinct from library.gallery_source_dependency(%L,to_jsonb(n))',
        TG_TABLE_NAME,TG_TABLE_NAME,TG_TABLE_NAME,TG_TABLE_NAME);
    elsif TG_OP = 'INSERT' then
      changed_rows_sql := 'select to_jsonb(n) as source_row from gallery_new_rows n';
    else
      changed_rows_sql := 'select to_jsonb(o) as source_row from gallery_old_rows o';
    end if;
    if TG_TABLE_NAME = 'local_track_files' then
      execute 'with changed as (' || changed_rows_sql || ')
        select array_agg(distinct tracks.library_id order by tracks.library_id)
        from changed join library.local_tracks tracks on tracks.id = (source_row->>''track_id'')::bigint'
        into affected_ids;
    elsif TG_TABLE_NAME = 'libraries' then
      execute 'with changed as (' || changed_rows_sql || ')
        select array_agg(distinct (source_row->>''id'')::bigint order by (source_row->>''id'')::bigint) from changed'
        into affected_ids;
    else
      execute 'with changed as (' || changed_rows_sql || ')
        select array_agg(distinct (source_row->>''library_id'')::bigint order by (source_row->>''library_id'')::bigint) from changed'
        into affected_ids;
    end if;
  end if;
  -- No advisory/source-row lock here: existing writers may already own them.
  -- Deterministic state-row order also covers old writers without app hooks.
  foreach affected_id in array coalesce(affected_ids, array[]::bigint[]) loop
    -- Looked up once: the row is written where it was found, and not at all when this transaction has counted.
    open held(affected_id);
    fetch held into counted;
    if found then
      if counted.counted_by is distinct from mutation_xid then
        update library.gallery_projection_state
          set generation = generation + 1, last_invalidation_xid = mutation_xid
          where current of held;
      end if;
      close held;
      continue;
    end if;
    close held;
    -- Legacy inventory writers issue one statement per artist/album. Coalesce
    -- those writes transactionally; xid8 includes the epoch and cannot alias
    -- an old marker after 32-bit transaction ID wraparound.
    insert into library.gallery_projection_state(library_id, generation, last_invalidation_xid)
      select id, 1, mutation_xid from library.libraries where id = affected_id
    on conflict (library_id) do update
      set generation = library.gallery_projection_state.generation + 1,
          last_invalidation_xid = excluded.last_invalidation_xid
      where library.gallery_projection_state.last_invalidation_xid
        is distinct from excluded.last_invalidation_xid;
  end loop;
  return null;
end;
$$;

revoke all on function library.album_cover_facts(bigint, text, jsonb),
  library.wait_for_covers_of_known(jsonb, text[], boolean, boolean),
  library.store_genre_missing_flags(bigint[], text[], boolean[]),
  library.capture_album_identities_added(),
  library.place_album_for_research(bigint, text, text, smallint) from public;
