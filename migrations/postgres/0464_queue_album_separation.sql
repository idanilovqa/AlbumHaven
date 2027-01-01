-- depends on: 0429_part_album_semantic_identity.sql
-- Album grouping (MusicBrainz Delivery 2): which albums the separation pass decides again, and the joins it
-- remembers. Additive only; no row is written at migration time (albums from before are the one-time regroup
-- backfill's, 0444).
--
-- 1. album_separation_due: albums whose separation may have changed. Statement-level triggers queue the distinct
--    albums a statement changed, in album order, from: a track's album, title, disc, number or length; a file
--    added, removed, moved or marked missing; a MusicBrainz decision or Discogs lookup of the family (its
--    release, pairing or whether it was chosen by hand); and, for a family that has parts, a rating, disc rating,
--    artist identity, chosen cover or additional artwork: what decides whether its parts may join. A Full Rescan that rewrites unchanged rows
--    queues nothing; a first build queues every album once. Startup, a library-wide marker and a journal replay
--    write nothing here. The background pass (album_separation_drain) takes rows by key in small batches and
--    deletes those it took (marked_xid) and those its own moves queued, in its batch's transaction.
--    A family MusicBrainz or Discogs is still working on stays here as waiting, which the pass does not read.
--    Its whole family is due again (wake_album_separation_families, waiting or not, with a new marked_xid so a
--    batch in flight neither clears nor parks it) when a matching job of an album in it ends, however it ends;
--    when its artist's MusicBrainz match or an album's artist identity changes; and on a new decision of the
--    family. album_separation_sources holds the sources the pass last waited for: when one is switched off,
--    the pass wakes every waiting album once.
-- 2. album_separation_joins: a family the pass made one album again because one release covered its parts'
--    pairs folder by folder. Until its files and tags (files_signature) change or a release is chosen by hand
--    for one of its albums other than that one, the family stays one album, whatever a later automatic match
--    of the whole album names.

create table if not exists library.album_separation_due (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  waiting boolean not null default false,
  primary key (library_id, album_id)
);

-- A writer decides the albums its own transaction queued (album_separation_drain.decide_own_marks) by this
-- index, so a large queue left by a first build is never read by a save or scan batch.
create index if not exists album_separation_due_marked_xid_idx
  on library.album_separation_due (marked_xid);

create table if not exists library.album_separation_joins (
  library_id bigint not null,
  -- The family's base key, as album_separation_parts keys a family.
  album_key text not null,
  source text not null check (source in ('musicbrainz', 'discogs')),
  release text not null check (btrim(release) <> ''),
  files_signature text not null check (files_signature ~ '^[0-9a-f]{40}$'),
  joined_at timestamptz not null default now(),
  primary key (library_id, album_key),
  constraint album_separation_joins_album_fkey foreign key (library_id, album_key)
    references library.local_albums (library_id, album_key) on update cascade on delete cascade
);

create table if not exists library.album_separation_sources (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  sources text[] not null,
  updated_at timestamptz not null default now()
);

comment on table library.album_separation_due is
  'Albums whose separation the background pass decides again; marked by triggers, cleared by the pass.';
comment on table library.album_separation_joins is
  'Families joined again by one release, held joined until their files, tags or that decision change.';

-- One ordered insert of distinct albums, so two writers never wait on each other's order.
create or replace function library.queue_album_separation(selected_library_ids bigint[], selected_album_ids bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.album_separation_due (library_id, album_id)
  select distinct changed.library_id, changed.album_id
  from unnest(selected_library_ids, selected_album_ids) as changed(library_id, album_id)
  where changed.library_id is not null and changed.album_id is not null and changed.album_id > 0
  order by changed.library_id, changed.album_id
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid, waiting = false
    where library.album_separation_due.marked_xid is distinct from excluded.marked_xid
       or library.album_separation_due.waiting;
$$;

-- The family of each (library, album key): its base album and part albums, by local_albums_part_family_idx.
-- With parted_only the parts are looked up first, so a family without parts reads no album.
create or replace function library.queue_album_separation_families(
  selected_library_ids bigint[], selected_album_keys text[], parted_only boolean
) returns void language sql security definer set search_path = pg_catalog as $$
  select library.queue_album_separation(array_agg(family.library_id), array_agg(family.id))
  from (select distinct changed.library_id, split_part(changed.album_key, '::part::', 1) as base_key
        from unnest(selected_library_ids, selected_album_keys) as changed(library_id, album_key)
        where changed.album_key is not null and (not parted_only or exists (
          select 1 from library.album_separation_parts parts
          where parts.library_id = changed.library_id
            and parts.album_key = split_part(changed.album_key, '::part::', 1)))) families
  cross join lateral (
    select albums.library_id, albums.id from library.local_albums albums
    where albums.library_id = families.library_id
      and split_part(albums.album_key, '::part::', 1) = families.base_key
    offset 0) family;
$$;

-- Every due album of the families of the given albums, waiting or not, takes this transaction's mark: it is
-- read again, and a batch that took it before neither clears it nor sets it waiting. Locked in album order.
create or replace function library.wake_album_separation_families(selected_library_ids bigint[],
                                                                  selected_album_ids bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  with families as (
    select distinct albums.library_id, split_part(albums.album_key, '::part::', 1) as base_key
    from unnest(selected_library_ids, selected_album_ids) as woken(library_id, album_id)
    join library.local_albums albums on albums.id = woken.album_id and albums.library_id = woken.library_id
  ), woken as (
    select due.library_id, due.album_id
    from families
    join library.local_albums family
      on family.library_id = families.library_id and split_part(family.album_key, '::part::', 1) = families.base_key
    join library.album_separation_due due on due.library_id = family.library_id and due.album_id = family.id
    where due.marked_xid is distinct from pg_current_xact_id()
    order by due.library_id, due.album_id
    for update of due
  )
  update library.album_separation_due due
  set waiting = false, marked_xid = pg_current_xact_id()
  from woken
  where due.library_id = woken.library_id and due.album_id = woken.album_id;
$$;

create or replace function library.capture_album_separation_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_ids bigint[];
  artist_ids bigint[];
  album_keys text[];
begin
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
    select array_agg(albums.library_id), array_agg(albums.id) into library_ids, album_ids
    from unnest(library_ids, artist_ids) changed(library_id, artist_id)
    join library.local_albums albums
      on albums.library_id = changed.library_id and albums.artist_id = changed.artist_id;
    perform library.wake_album_separation_families(library_ids, album_ids);
  elsif tg_table_name = 'local_albums' then
    -- The cover the user chose, which decides whether a family with parts may join: only a real change.
    select array_agg(n.library_id), array_agg(n.album_key) into library_ids, album_keys
    from new_rows n join old_rows o on o.id = n.id
    where (o.cover_path, o.metadata ->> 'cover_selection_origin', o.metadata ->> 'remote_cover_url',
           o.metadata ->> 'selected_local_cover_source_path')
          is distinct from (n.cover_path, n.metadata ->> 'cover_selection_origin',
                            n.metadata ->> 'remote_cover_url', n.metadata ->> 'selected_local_cover_source_path');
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
    select array_agg(albums.library_id), array_agg(albums.album_key) into library_ids, album_keys
    from library.local_albums albums
    where albums.id = any(album_ids) and exists (select 1 from library.album_separation_parts);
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

do $triggers$
declare
  target record;
  event text;
begin
  for target in select * from (values
      ('library', 'local_tracks', array['INSERT', 'UPDATE', 'DELETE']),
      ('library', 'local_track_files', array['INSERT', 'UPDATE', 'DELETE']),
      ('library', 'local_album_musicbrainz_releases', array['INSERT', 'UPDATE', 'DELETE']),
      ('library', 'local_album_discogs_lookups', array['INSERT', 'UPDATE', 'DELETE']),
      ('library', 'local_album_artist_identities', array['INSERT', 'UPDATE', 'DELETE']),
      ('app', 'album_ratings', array['INSERT', 'UPDATE', 'DELETE']),
      ('app', 'album_disc_ratings', array['INSERT', 'UPDATE', 'DELETE']),
      ('library', 'local_artist_musicbrainz_matches', array['INSERT', 'UPDATE', 'DELETE']),
      ('library', 'local_albums', array['UPDATE']),
      ('library', 'local_album_additional_artworks', array['INSERT', 'UPDATE', 'DELETE']),
      ('ops', 'metadata_enrichment_jobs', array['UPDATE'])) as targets(schema_name, table_name, events)
  loop
    foreach event in array target.events loop
      execute format('drop trigger if exists %I on %I.%I',
                     target.table_name || '_separation_due_' || lower(event), target.schema_name, target.table_name);
      execute format('create trigger %I after %s on %I.%I referencing %s for each statement'
                     ' execute function library.capture_album_separation_changes()',
                     target.table_name || '_separation_due_' || lower(event), event, target.schema_name,
                     target.table_name,
                     case event when 'INSERT' then 'new table as new_rows'
                                when 'DELETE' then 'old table as old_rows'
                                else 'old table as old_rows new table as new_rows' end);
    end loop;
  end loop;
end $triggers$;

-- 3. compare_again: a join or split whose artist's (or artist-less album's) MusicBrainz job is already leased.
--    That job may have read the album's old songs, and 0429's request for a new comparison met it and was
--    dropped. The move now flags the leased job (in the row the conflict locks, so a completion at that moment
--    either sees the flag or has ended, and the move then queues a new job). When a flagged job ends
--    (succeeded, needs_review, exhausted), one new queued job compares the albums again. A retry, an expired
--    lease or a new lease reads the album again anyway: they only clear the flag. Both triggers are off unless
--    the job was flagged.
alter table ops.metadata_enrichment_jobs add column if not exists compare_again boolean not null default false;

-- 0429's move, its comparison requests flagged on a leased job instead of dropped.
create or replace function library.move_album_part_tracks(
  target_library_id bigint,
  track_ids bigint[],
  target_keys text[]
)
returns setof text
language plpgsql
as $$
begin
  perform set_config('album_haven.album_separation_move', 'on', true);

  insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
  select base.library_id, base.artist_id, targets.target_key, base.title, base.release_year, base.metadata
  from (select distinct target_key from unnest(target_keys) as target_key
        where position('::part::' in target_key) > 0) as targets
  join library.local_albums as base
    on base.library_id = target_library_id
   and base.album_key = split_part(targets.target_key, '::part::', 1)
  on conflict (library_id, album_key) do nothing;

  return query
  with moves as (
    select * from unnest(track_ids, target_keys) as moves(track_id, target_key)
  ), previous as (
    select tracks.id as track_id, tracks.album_id, albums.album_key
    from moves
    join library.local_tracks as tracks on tracks.id = moves.track_id and tracks.library_id = target_library_id
    join library.local_albums as albums on albums.id = tracks.album_id
  ), moved as (
    update library.local_tracks as tracks
    set album_id = albums.id
    from moves
    join library.local_albums as albums
      on albums.library_id = target_library_id and albums.album_key = moves.target_key
    where tracks.id = moves.track_id
      and tracks.library_id = target_library_id
      and tracks.album_id is distinct from albums.id
    returning tracks.id as track_id, albums.id as album_id, albums.album_key
  ), exceptions as (
    update library.local_album_tag_exceptions as exceptions
    set album_key = moved.album_key
    from moved
    where exceptions.library_id = target_library_id
      and exceptions.local_track_id = moved.track_id
      and exceptions.album_key is distinct from moved.album_key
    returning exceptions.id
  ), assertions as (
    update library.local_mbid_assertions as assertions
    set album_id = moved.album_id
    from moved
    where assertions.track_id = moved.track_id
      and assertions.target_kind = 'track'
      and assertions.album_id is distinct from moved.album_id
    returning assertions.id
  ), changed as (
    select distinct albums.artist_id, albums.id as album_id
    from library.local_albums as albums
    where albums.library_id = target_library_id
      and albums.id in (select moved.album_id from moved
                        union select previous.album_id from previous join moved using (track_id))
  ), compared_artists as (
    -- The albums the tracks left and joined hold other songs now: their artist's albums are compared with
    -- MusicBrainz again, one job per artist, as for a new album. A job already leased may have read the old
    -- songs: it is flagged, and its end queues the comparison again (0464).
    insert into ops.metadata_enrichment_jobs as jobs (
      library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
    select distinct target_library_id, changed.artist_id, 'artist', 'musicbrainz_album_releases', 'album_separated',
           'queued', now(), now(), now()
    from changed where changed.artist_id is not null
    on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
    do update set compare_again = true where jobs.state = 'leased'
    returning jobs.id
  ), compared_albums as (
    -- An album with no artist has its own job (0403), flagged the same way.
    insert into ops.metadata_enrichment_jobs as jobs (
      library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
    select target_library_id, changed.album_id, 'album', 'musicbrainz_album_releases', 'album_separated',
           'queued', now(), now(), now()
    from changed where changed.artist_id is null
    on conflict (library_id, local_album_id, job_kind)
      where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
    do update set compare_again = true where jobs.state = 'leased'
    returning jobs.id
  )
  select moved.album_key from moved
  union
  select previous.album_key from previous join moved using (track_id);

  perform set_config('album_haven.album_separation_move', '', true);
end;
$$;

create or replace function library.compare_again_clear()
returns trigger
language plpgsql
as $$
begin
  new.compare_again := false;
  return new;
end;
$$;

create or replace function library.compare_again_queue()
returns trigger
language plpgsql
as $$
begin
  insert into ops.metadata_enrichment_jobs (
    library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
    created_at, updated_at)
  values (new.library_id, new.local_artist_id, new.local_album_id, new.target_kind, new.job_kind,
          'album_separated', 'queued', now(), now(), now())
  on conflict do nothing;
  return null;
end;
$$;

drop trigger if exists metadata_enrichment_jobs_compare_again_clear on ops.metadata_enrichment_jobs;
create trigger metadata_enrichment_jobs_compare_again_clear
  before update on ops.metadata_enrichment_jobs
  for each row
  when (old.compare_again and new.compare_again
        and (new.state is distinct from old.state or new.lease_expires_at is distinct from old.lease_expires_at))
  execute function library.compare_again_clear();

drop trigger if exists metadata_enrichment_jobs_compare_again_queue on ops.metadata_enrichment_jobs;
create trigger metadata_enrichment_jobs_compare_again_queue
  after update on ops.metadata_enrichment_jobs
  for each row
  when (old.compare_again and old.state = 'leased' and new.state in ('succeeded', 'needs_review', 'exhausted'))
  execute function library.compare_again_queue();

revoke all on function library.compare_again_clear() from public;
revoke all on function library.compare_again_queue() from public;

-- 4. one_time_grouping_passes: the one-time grouping passes the worker runs once per library, in order:
--    'regroup' (album_regroup_backfill: albums scanned before the current grouping rules decided again),
--    'carry' (album_part_carry_over: parts separated before carry-over given what the album held), and
--    'copy_labels' (album_copy_label_pass: "Duplicate track outside album folder" cleared from a folder of its
--    own album's songs). Per library and pass: the rules version it ran under (a newer version runs it
--    again), its resume point, counts and completion marker. No row is written at migration time.
create table if not exists library.one_time_grouping_passes (
  library_id bigint not null references library.libraries (id) on delete cascade,
  pass text not null check (pass in ('regroup', 'carry', 'copy_labels')),
  version integer not null check (version > 0),
  status text not null check (status in ('building', 'ready')),
  resume_after bigint not null default 0 check (resume_after >= 0),
  done integer not null default 0 check (done >= 0),
  changed integer not null default 0 check (changed >= 0),
  total integer not null default 0 check (total >= 0),
  updated_at timestamptz not null default now(),
  primary key (library_id, pass)
);

comment on table library.one_time_grouping_passes is
  'One-time grouping passes per library: rules version, resume point, counts and completion marker.';

revoke all on table library.album_separation_due, library.album_separation_joins,
  library.album_separation_sources, library.one_time_grouping_passes from public;
revoke all on function library.wake_album_separation_families(bigint[], bigint[]) from public;
revoke all on function library.queue_album_separation(bigint[], bigint[]) from public;
revoke all on function library.queue_album_separation_families(bigint[], text[], boolean) from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.album_separation_due, library.album_separation_joins,
      library.album_separation_sources, library.one_time_grouping_passes to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.album_separation_due, library.album_separation_joins,
      library.album_separation_sources, library.one_time_grouping_passes to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.album_separation_due, library.album_separation_joins,
      library.album_separation_sources, library.one_time_grouping_passes
      to album_haven_migrator;
  end if;
end $privileges$;
