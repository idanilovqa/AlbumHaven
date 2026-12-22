-- depends on: 0429_part_album_semantic_identity.sql
-- Album grouping (MusicBrainz Delivery 2): which albums the separation pass decides again, and the joins it
-- remembers. Additive only; no row is written at migration time (albums from before are the one-time regroup
-- backfill's, 0444).
--
-- 1. album_separation_due: albums whose separation may have changed. Statement-level triggers queue the distinct
--    albums a statement changed, in album order, from: a track's album, title, disc, number or length; a file
--    added, removed, moved or marked missing; a MusicBrainz decision or Discogs lookup of the family; and, for a
--    family that has parts, a rating, disc rating or artist identity. A Full Rescan that rewrites unchanged rows
--    queues nothing; a first build queues every album once. Startup, a library-wide marker and a journal replay
--    write nothing here. The background pass (album_separation_drain) takes rows by key in small batches and
--    deletes those it took (marked_xid) and those its own moves queued, in its batch's transaction.
--    A family MusicBrainz or Discogs is still working on stays here as waiting, which the pass does not read;
--    the end of the matching job of its artist or album, or a new decision of the family, makes it due again.
-- 2. album_separation_joins: a family the pass made one album again because one release covered its parts'
--    pairs folder by folder. Until its files and tags (files_signature) or its base album's decision for that
--    release change, the family stays one album even when a later match of the whole album pairs less.

create table if not exists library.album_separation_due (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  waiting boolean not null default false,
  primary key (library_id, album_id)
);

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
create or replace function library.queue_album_separation_families(
  selected_library_ids bigint[], selected_album_keys text[], parted_only boolean
) returns void language sql security definer set search_path = pg_catalog as $$
  select library.queue_album_separation(array_agg(family.library_id), array_agg(family.id))
  from (select distinct changed.library_id, split_part(changed.album_key, '::part::', 1) as base_key
        from unnest(selected_library_ids, selected_album_keys) as changed(library_id, album_key)
        where changed.album_key is not null) families
  join library.local_albums family
    on family.library_id = families.library_id
   and split_part(family.album_key, '::part::', 1) = families.base_key
  where not parted_only or exists (
    select 1 from library.album_separation_parts parts
    where parts.library_id = families.library_id and parts.album_key = families.base_key);
$$;

create or replace function library.capture_album_separation_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  library_ids bigint[];
  album_ids bigint[];
  album_keys text[];
begin
  if tg_table_name = 'local_tracks' then
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_id) into library_ids, album_ids from old_rows;
    else
      select array_agg(changed.library_id), array_agg(changed.album_id) into library_ids, album_ids
      from new_rows new join old_rows old on old.id = new.id
      cross join lateral (values (old.library_id, old.album_id), (new.library_id, new.album_id))
        as changed(library_id, album_id)
      where (old.album_id, old.title, old.disc_number, old.track_number, old.duration_seconds)
            is distinct from (new.album_id, new.title, new.disc_number, new.track_number, new.duration_seconds);
    end if;
    perform library.queue_album_separation(library_ids, album_ids);
  elsif tg_table_name = 'local_track_files' then
    if tg_op = 'INSERT' then
      select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
      from new_rows new join library.local_tracks tracks on tracks.id = new.track_id;
    elsif tg_op = 'DELETE' then
      select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
      from old_rows old join library.local_tracks tracks on tracks.id = old.track_id;
    else
      select array_agg(tracks.library_id), array_agg(tracks.album_id) into library_ids, album_ids
      from new_rows new join old_rows old on old.id = new.id
      cross join lateral (values (old.track_id), (new.track_id)) as changed(track_id)
      join library.local_tracks tracks on tracks.id = changed.track_id
      where (old.track_id, old.private_path, old.scan_cache_stale)
            is distinct from (new.track_id, new.private_path, new.scan_cache_stale);
    end if;
    perform library.queue_album_separation(library_ids, album_ids);
  elsif tg_table_name = 'metadata_enrichment_jobs' then
    -- A matching job that ended, with an answer or without one: the albums it held waiting are due again.
    update library.album_separation_due due
    set waiting = false, marked_xid = pg_current_xact_id()
    from (select distinct albums.library_id, albums.id
          from new_rows new join old_rows old on old.id = new.id
          join library.local_albums albums
            on albums.library_id = new.library_id
           and (albums.artist_id = new.local_artist_id or albums.id = new.local_album_id)
          where new.job_kind in ('musicbrainz_album_releases', 'album_discogs_lookup')
            and old.state in ('queued', 'leased', 'retry_wait')
            and new.state not in ('queued', 'leased', 'retry_wait')) ended
    where due.library_id = ended.library_id and due.album_id = ended.id and due.waiting;
  else
    if tg_op = 'INSERT' then
      select array_agg(library_id), array_agg(album_key) into library_ids, album_keys from new_rows;
    elsif tg_op = 'DELETE' then
      select array_agg(library_id), array_agg(album_key) into library_ids, album_keys from old_rows;
    elsif tg_table_name = 'local_album_musicbrainz_releases' then
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows new join old_rows old on (old.library_id, old.album_key) = (new.library_id, new.album_key)
      cross join lateral (values (old.library_id, old.album_key), (new.library_id, new.album_key))
        as changed(library_id, album_key)
      where (old.state, old.release_mbid, old.match_quality, old.track_pairing)
            is distinct from (new.state, new.release_mbid, new.match_quality, new.track_pairing);
    elsif tg_table_name = 'local_album_discogs_lookups' then
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows new join old_rows old on (old.library_id, old.album_key) = (new.library_id, new.album_key)
      cross join lateral (values (old.library_id, old.album_key), (new.library_id, new.album_key))
        as changed(library_id, album_key)
      where (old.state, old.discogs_release_id, old.match_quality, old.track_pairing)
            is distinct from (new.state, new.discogs_release_id, new.match_quality, new.track_pairing);
    elsif tg_table_name = 'local_album_artist_identities' then
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows new join old_rows old on (old.library_id, old.album_key) = (new.library_id, new.album_key)
      cross join lateral (values (old.library_id, old.album_key), (new.library_id, new.album_key))
        as changed(library_id, album_key)
      where (old.artist_mbid, old.decision_source) is distinct from (new.artist_mbid, new.decision_source);
    else
      select array_agg(changed.library_id), array_agg(changed.album_key) into library_ids, album_keys
      from new_rows new join old_rows old on old.id = new.id
      cross join lateral (values (old.library_id, old.album_key), (new.library_id, new.album_key))
        as changed(library_id, album_key)
      where (old.album_key, old.rating) is distinct from (new.album_key, new.rating);
    end if;
    -- A rating or an artist identity matters only to a family with parts (whether its parts may join).
    perform library.queue_album_separation_families(library_ids, album_keys,
      tg_table_name in ('album_ratings', 'album_disc_ratings', 'local_album_artist_identities'));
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

revoke all on table library.album_separation_due, library.album_separation_joins from public;
revoke all on function library.queue_album_separation(bigint[], bigint[]) from public;
revoke all on function library.queue_album_separation_families(bigint[], text[], boolean) from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.album_separation_due, library.album_separation_joins
      to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.album_separation_due, library.album_separation_joins to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.album_separation_due, library.album_separation_joins
      to album_haven_migrator;
  end if;
end $privileges$;
