-- 0369_count_musicbrainz_artist_present_albums.sql
-- depends on: 0171_create_musicbrainz_artist_enrichment.sql
-- Audit 2026-12-09 H14/H15: the MusicBrainz artist review list and the artist status (attention) list read every
-- present artist on each request: an albums x tracks EXISTS, an album count(*) and lateral reads per artist, sorted
-- by name, unpaged. The status poll serialised and hashed the whole list even to answer 304.
--
-- One keyed row per artist now holds what both lists filter and sort on: the artist's name, its album count, how
-- many of its albums have a track (present albums), its current active problem and whether a first lookup is
-- pending. Statement triggers on the source tables recompute only the artists a statement touched, each by key
-- (library.refresh_musicbrainz_artist_attention). changed_xid stamps the transaction that last changed what the
-- status list shows, so an unchanged status poll is one keyed index probe and a changed one returns only the
-- artists changed since the poller's snapshot. Keyset indexes page the review, attention and problem lists in SQL.
--
-- Artists that exist when this migration runs are counted once by the application's background backfill
-- (library.backfill_musicbrainz_artist_attention, in batches, with progress) recorded in
-- library.musicbrainz_artist_attention_backfills; its completed_at is the completion marker. A library with no
-- backfill row has no artist older than the triggers.
--
-- The owner's MusicBrainz sync enqueued every eligible artist inside its request. It now writes one keyed row of
-- library.musicbrainz_artist_syncs; a background batch enqueues the eligible artists by id range and records its
-- progress there, and completed_at marks the sync done. Rollback: drop the triggers, the functions, the three
-- tables and metadata_enrichment_jobs_artist_latest_idx; nothing else changes.

create table if not exists library.musicbrainz_artist_attention (
  library_id bigint not null,
  local_artist_id bigint not null,
  artist_name text not null,
  album_count integer not null default 0,
  present_album_count integer not null default 0,
  problem_occurrence_id bigint,
  problem_reason_code text,
  pending boolean not null default false,
  changed_xid xid8 not null default pg_current_xact_id(),
  primary key (library_id, local_artist_id),
  -- By id alone, as the other artist-owned tables: a key that includes library_id would answer a library move
  -- with its own violation before local_artists_library_id_immutable does.
  foreign key (local_artist_id) references library.local_artists(id) on delete cascade
);

create index if not exists musicbrainz_artist_attention_review_idx
  on library.musicbrainz_artist_attention (library_id, lower(artist_name), local_artist_id)
  where present_album_count > 0;
create index if not exists musicbrainz_artist_attention_status_idx
  on library.musicbrainz_artist_attention (library_id, lower(artist_name), local_artist_id)
  where present_album_count > 0 and (problem_occurrence_id is not null or pending);
create index if not exists musicbrainz_artist_attention_problem_idx
  on library.musicbrainz_artist_attention (library_id, lower(artist_name), local_artist_id)
  where present_album_count > 0 and problem_occurrence_id is not null;
create index if not exists musicbrainz_artist_attention_changed_idx
  on library.musicbrainz_artist_attention (library_id, changed_xid, local_artist_id);
-- The review row's latest job, read per listed artist.
create index if not exists metadata_enrichment_jobs_artist_latest_idx
  on ops.metadata_enrichment_jobs (library_id, local_artist_id, updated_at desc, id desc);

create table if not exists library.musicbrainz_artist_attention_backfills (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  through_artist_id bigint not null,
  next_artist_id bigint not null default 0,
  counted integer not null default 0,
  total integer not null,
  completed_at timestamptz
);

-- One artist, recomputed from its own rows. The row lock serialises concurrent writers of one artist, so a
-- writer that waited recounts what the other committed.
create or replace function library.refresh_musicbrainz_artist_attention(p_library_id bigint, p_artist_id bigint)
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  v_name text;
  v_album_count integer;
  v_present_album_count integer;
  v_problem_id bigint;
  v_problem_reason text;
  v_pending boolean;
begin
  if p_library_id is null or p_artist_id is null then
    return;
  end if;
  select artists.name into v_name
  from library.local_artists artists
  where artists.id = p_artist_id and artists.library_id = p_library_id;
  if not found then
    delete from library.musicbrainz_artist_attention attention
    where attention.library_id = p_library_id and attention.local_artist_id = p_artist_id;
    return;
  end if;
  insert into library.musicbrainz_artist_attention (library_id, local_artist_id, artist_name)
  values (p_library_id, p_artist_id, v_name)
  on conflict (library_id, local_artist_id) do nothing;
  perform 1 from library.musicbrainz_artist_attention attention
  where attention.library_id = p_library_id and attention.local_artist_id = p_artist_id
  for update;

  select artists.name into v_name
  from library.local_artists artists
  where artists.id = p_artist_id and artists.library_id = p_library_id;
  select count(*)::integer,
         (count(*) filter (where exists (
           select 1 from library.local_tracks tracks
           where tracks.library_id = albums.library_id and tracks.album_id = albums.id)))::integer
    into v_album_count, v_present_album_count
  from library.local_albums albums
  where albums.library_id = p_library_id and albums.artist_id = p_artist_id;
  select problems.id, problems.reason_code into v_problem_id, v_problem_reason
  from library.metadata_enrichment_problems problems
  where problems.library_id = p_library_id
    and problems.local_artist_id = p_artist_id
    and problems.target_kind = 'artist'
    and problems.lifecycle_state = 'active'
  order by problems.last_observed_at desc, problems.id desc
  limit 1;
  v_pending := v_problem_id is null and exists (
    select 1 from ops.metadata_enrichment_jobs jobs
    where jobs.library_id = p_library_id
      and jobs.local_artist_id = p_artist_id
      and jobs.target_kind = 'artist'
      and jobs.state in ('queued', 'leased', 'retry_wait'));

  update library.musicbrainz_artist_attention attention
  set artist_name = v_name,
      album_count = v_album_count,
      present_album_count = v_present_album_count,
      problem_occurrence_id = v_problem_id,
      problem_reason_code = v_problem_reason,
      pending = v_pending,
      changed_xid = case
        when (attention.artist_name, attention.present_album_count > 0, attention.problem_occurrence_id,
              attention.problem_reason_code, attention.pending)
          is distinct from (v_name, v_present_album_count > 0, v_problem_id, v_problem_reason, v_pending)
        then pg_current_xact_id()
        else attention.changed_xid
      end
  where attention.library_id = p_library_id
    and attention.local_artist_id = p_artist_id
    and (attention.artist_name, attention.album_count, attention.present_album_count, attention.problem_occurrence_id,
         attention.problem_reason_code, attention.pending)
      is distinct from (v_name, v_album_count, v_present_album_count, v_problem_id, v_problem_reason, v_pending);
end $$;
revoke all on function library.refresh_musicbrainz_artist_attention(bigint, bigint) from public;

-- Albums: the artists of every inserted, deleted or re-owned album, once each.
create or replace function library.capture_musicbrainz_attention_album_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_op = 'INSERT' then
    for selected in
      select distinct library_id, artist_id from attention_new_albums where artist_id is not null order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct library_id, artist_id from attention_old_albums where artist_id is not null order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  else
    for selected in
      with changed as (
        select o.library_id as old_library_id, o.artist_id as old_artist_id,
               n.library_id as new_library_id, n.artist_id as new_artist_id
        from attention_old_albums o full join attention_new_albums n using (id)
        where (o.library_id, o.artist_id) is distinct from (n.library_id, n.artist_id)
      )
      select distinct library_id, artist_id from (
        select old_library_id as library_id, old_artist_id as artist_id from changed
        union all
        select new_library_id, new_artist_id from changed
      ) sides
      where library_id is not null and artist_id is not null
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.capture_musicbrainz_attention_album_changes() from public;

-- Tracks: the artists of every album that gained or lost a track, once each.
create or replace function library.capture_musicbrainz_attention_track_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_op = 'INSERT' then
    for selected in
      select distinct albums.library_id, albums.artist_id
      from (select distinct album_id from attention_new_tracks) tracks
      join library.local_albums albums on albums.id = tracks.album_id
      where albums.artist_id is not null
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct albums.library_id, albums.artist_id
      from (select distinct album_id from attention_old_tracks) tracks
      join library.local_albums albums on albums.id = tracks.album_id
      where albums.artist_id is not null
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  else
    for selected in
      with changed as (
        select o.album_id as old_album_id, n.album_id as new_album_id
        from attention_old_tracks o full join attention_new_tracks n using (id)
        where o.album_id is distinct from n.album_id
      ), album_ids as (
        select old_album_id as album_id from changed union select new_album_id from changed
      )
      select distinct albums.library_id, albums.artist_id
      from album_ids join library.local_albums albums on albums.id = album_ids.album_id
      where albums.artist_id is not null
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.capture_musicbrainz_attention_track_changes() from public;

-- Artists: a renamed artist (its name is the lists' sort key).
create or replace function library.capture_musicbrainz_attention_artist_renames()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  for selected in
    select n.library_id, n.id
    from attention_old_artists o join attention_new_artists n using (id)
    where o.name is distinct from n.name
    order by 1, 2
  loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.id); end loop;
  return null;
end $$;
revoke all on function library.capture_musicbrainz_attention_artist_renames() from public;

-- Problems and jobs: the artists whose active problem or active lookup may have changed, once each.
create or replace function library.capture_musicbrainz_attention_problem_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_op = 'INSERT' then
    for selected in
      select distinct library_id, local_artist_id from attention_new_problems where local_artist_id is not null order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.local_artist_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct library_id, local_artist_id from attention_old_problems where local_artist_id is not null order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.local_artist_id); end loop;
  else
    for selected in
      with changed as (
        select o.library_id as old_library_id, o.local_artist_id as old_artist_id,
               n.library_id as new_library_id, n.local_artist_id as new_artist_id
        from attention_old_problems o full join attention_new_problems n using (id)
        where (o.library_id, o.local_artist_id, o.target_kind, o.reason_code, o.lifecycle_state, o.last_observed_at)
          is distinct from (n.library_id, n.local_artist_id, n.target_kind, n.reason_code, n.lifecycle_state,
                            n.last_observed_at)
      )
      select distinct library_id, artist_id from (
        select old_library_id as library_id, old_artist_id as artist_id from changed
        union all
        select new_library_id, new_artist_id from changed
      ) sides
      where library_id is not null and artist_id is not null
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.capture_musicbrainz_attention_problem_changes() from public;

create or replace function library.capture_musicbrainz_attention_job_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_op = 'INSERT' then
    for selected in
      select distinct library_id, local_artist_id from attention_new_jobs where local_artist_id is not null order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.local_artist_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct library_id, local_artist_id from attention_old_jobs where local_artist_id is not null order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.local_artist_id); end loop;
  else
    for selected in
      with changed as (
        select o.library_id as old_library_id, o.local_artist_id as old_artist_id,
               n.library_id as new_library_id, n.local_artist_id as new_artist_id
        from attention_old_jobs o full join attention_new_jobs n using (id)
        where (o.library_id, o.local_artist_id, o.target_kind, o.state)
          is distinct from (n.library_id, n.local_artist_id, n.target_kind, n.state)
      )
      select distinct library_id, artist_id from (
        select old_library_id as library_id, old_artist_id as artist_id from changed
        union all
        select new_library_id, new_artist_id from changed
      ) sides
      where library_id is not null and artist_id is not null
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  end if;
  return null;
end $$;
revoke all on function library.capture_musicbrainz_attention_job_changes() from public;

-- A trigger with transition tables takes one event, so each source table has one per event; an insert trigger
-- sees only its new table and a delete trigger only its old one, so the capture functions branch on tg_op.
drop trigger if exists local_albums_musicbrainz_attention_insert on library.local_albums;
create trigger local_albums_musicbrainz_attention_insert after insert on library.local_albums
  referencing new table as attention_new_albums
  for each statement execute function library.capture_musicbrainz_attention_album_changes();
drop trigger if exists local_albums_musicbrainz_attention_update on library.local_albums;
create trigger local_albums_musicbrainz_attention_update after update on library.local_albums
  referencing old table as attention_old_albums new table as attention_new_albums
  for each statement execute function library.capture_musicbrainz_attention_album_changes();
drop trigger if exists local_albums_musicbrainz_attention_delete on library.local_albums;
create trigger local_albums_musicbrainz_attention_delete after delete on library.local_albums
  referencing old table as attention_old_albums
  for each statement execute function library.capture_musicbrainz_attention_album_changes();

drop trigger if exists local_tracks_musicbrainz_attention_insert on library.local_tracks;
create trigger local_tracks_musicbrainz_attention_insert after insert on library.local_tracks
  referencing new table as attention_new_tracks
  for each statement execute function library.capture_musicbrainz_attention_track_changes();
drop trigger if exists local_tracks_musicbrainz_attention_update on library.local_tracks;
create trigger local_tracks_musicbrainz_attention_update after update on library.local_tracks
  referencing old table as attention_old_tracks new table as attention_new_tracks
  for each statement execute function library.capture_musicbrainz_attention_track_changes();
drop trigger if exists local_tracks_musicbrainz_attention_delete on library.local_tracks;
create trigger local_tracks_musicbrainz_attention_delete after delete on library.local_tracks
  referencing old table as attention_old_tracks
  for each statement execute function library.capture_musicbrainz_attention_track_changes();

drop trigger if exists local_artists_musicbrainz_attention_update on library.local_artists;
create trigger local_artists_musicbrainz_attention_update after update on library.local_artists
  referencing old table as attention_old_artists new table as attention_new_artists
  for each statement execute function library.capture_musicbrainz_attention_artist_renames();

drop trigger if exists metadata_enrichment_problems_attention_insert on library.metadata_enrichment_problems;
create trigger metadata_enrichment_problems_attention_insert after insert on library.metadata_enrichment_problems
  referencing new table as attention_new_problems
  for each statement execute function library.capture_musicbrainz_attention_problem_changes();
drop trigger if exists metadata_enrichment_problems_attention_update on library.metadata_enrichment_problems;
create trigger metadata_enrichment_problems_attention_update after update on library.metadata_enrichment_problems
  referencing old table as attention_old_problems new table as attention_new_problems
  for each statement execute function library.capture_musicbrainz_attention_problem_changes();
drop trigger if exists metadata_enrichment_problems_attention_delete on library.metadata_enrichment_problems;
create trigger metadata_enrichment_problems_attention_delete after delete on library.metadata_enrichment_problems
  referencing old table as attention_old_problems
  for each statement execute function library.capture_musicbrainz_attention_problem_changes();

drop trigger if exists metadata_enrichment_jobs_attention_insert on ops.metadata_enrichment_jobs;
create trigger metadata_enrichment_jobs_attention_insert after insert on ops.metadata_enrichment_jobs
  referencing new table as attention_new_jobs
  for each statement execute function library.capture_musicbrainz_attention_job_changes();
drop trigger if exists metadata_enrichment_jobs_attention_update on ops.metadata_enrichment_jobs;
create trigger metadata_enrichment_jobs_attention_update after update on ops.metadata_enrichment_jobs
  referencing old table as attention_old_jobs new table as attention_new_jobs
  for each statement execute function library.capture_musicbrainz_attention_job_changes();
drop trigger if exists metadata_enrichment_jobs_attention_delete on ops.metadata_enrichment_jobs;
create trigger metadata_enrichment_jobs_attention_delete after delete on ops.metadata_enrichment_jobs
  referencing old table as attention_old_jobs
  for each statement execute function library.capture_musicbrainz_attention_job_changes();

-- One backfill batch: the next p_batch artists of one library that predate the triggers, by id. Returns that
-- library's progress, or no row once every library is counted.
create or replace function library.backfill_musicbrainz_artist_attention(p_batch integer)
returns table (backfill_library_id bigint, counted_artists integer, total_artists integer, completed boolean)
language plpgsql security definer set search_path = pg_catalog as $$
declare
  v_state library.musicbrainz_artist_attention_backfills%rowtype;
  v_artist_id bigint;
  v_last bigint := null;
  v_count integer := 0;
begin
  select * into v_state
  from library.musicbrainz_artist_attention_backfills backfills
  where backfills.completed_at is null
  order by backfills.library_id
  limit 1
  for update skip locked;
  if not found then
    return;
  end if;
  for v_artist_id in
    select artists.id from library.local_artists artists
    where artists.library_id = v_state.library_id
      and artists.id > v_state.next_artist_id
      and artists.id <= v_state.through_artist_id
    order by artists.id
    limit greatest(p_batch, 1)
  loop
    perform library.refresh_musicbrainz_artist_attention(v_state.library_id, v_artist_id);
    v_last := v_artist_id;
    v_count := v_count + 1;
  end loop;
  update library.musicbrainz_artist_attention_backfills backfills
  set next_artist_id = coalesce(v_last, backfills.through_artist_id),
      counted = least(backfills.counted + v_count, backfills.total),
      completed_at = case when v_count < greatest(p_batch, 1) then now() end
  where backfills.library_id = v_state.library_id
  returning backfills.library_id, backfills.counted, backfills.total, backfills.completed_at is not null
    into backfill_library_id, counted_artists, total_artists, completed;
  return next;
end $$;
revoke all on function library.backfill_musicbrainz_artist_attention(integer) from public;

insert into library.musicbrainz_artist_attention_backfills (library_id, through_artist_id, total)
select artists.library_id, max(artists.id), count(*)::integer
from library.local_artists artists
group by artists.library_id
on conflict (library_id) do nothing;

-- The owner's "Sync MusicBrainz" request, one row per library: a background batch enqueues the eligible
-- artists by id range, so the request itself writes one keyed row. A request while one runs joins it.
create table if not exists library.musicbrainz_artist_syncs (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  reason text not null,
  retry_recent_unresolved boolean not null,
  requested_at timestamptz not null,
  next_artist_id bigint not null default 0,
  enqueued_count integer not null default 0,
  completed_at timestamptz
);
create index if not exists musicbrainz_artist_syncs_pending_idx
  on library.musicbrainz_artist_syncs (requested_at, library_id)
  where completed_at is null;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select on library.musicbrainz_artist_attention, library.musicbrainz_artist_attention_backfills
      to album_haven_app;
    grant select, insert, update on library.musicbrainz_artist_syncs to album_haven_app;
    grant execute on function library.backfill_musicbrainz_artist_attention(integer) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.musicbrainz_artist_attention, library.musicbrainz_artist_attention_backfills,
      library.musicbrainz_artist_syncs to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.musicbrainz_artist_attention, library.musicbrainz_artist_attention_backfills,
      library.musicbrainz_artist_syncs to album_haven_migrator;
  end if;
end $$;
