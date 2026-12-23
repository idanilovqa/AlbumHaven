-- 0468_carry_track_key_copies.sql
-- A track keeps what is stored for it by key when its key changes: a moved or renamed file (repoint_track_files),
-- an Edit Tags copy re-keyed to its kept path. Ratings and love tiers, Last.fm loves, plays, pending scrobbles,
-- Rules overrides and their pending intents are stored by track key, often without a track id, so they stayed
-- behind on the old key and the track showed none of them.
--
-- One row-level trigger on a change of local_tracks.track_key rewrites the old key's copies to the new key, in
-- the same statement's transaction, and fills a missing track id. Each table is reached by its track_key index;
-- an update of any other column never fires it.
--
-- A new key that already holds a row of its own for the same account (or library) is an older orphan: no track
-- had that key. The track's own row, the one shown, takes the key. The orphan keeps its values under
-- 'superseded:<row id>:<its key>', which no file can have, and a Log History entry says so unless the two rows
-- hold the same values. Nothing is overwritten or merged.

create or replace function library.log_superseded_track_copy(selected_library_id bigint, message text)
returns void language sql security definer set search_path = pg_catalog as $$
  with head as (
    insert into ops.log_history_heads as heads (library_id, revision) values (selected_library_id, 1)
    on conflict (library_id) do update set revision = heads.revision + 1
    returning revision
  ), entry as (
    select md5(random()::text || clock_timestamp()::text) as id, now() as at
  )
  insert into ops.log_history_events (library_id, event_id, revision, event_timestamp, payload)
  select selected_library_id, entry.id, head.revision, entry.at,
         jsonb_build_object(
           'id', entry.id,
           'timestamp', to_char(entry.at at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'),
           'action', 'Older value kept aside', 'event_type', 'track_copy_superseded', 'source', 'library',
           'level', 'info', 'message', message)
  from head cross join entry;
$$;

create or replace function library.carry_track_key_copies()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  orphan record;
  -- The song as Log History names it: its title, else its file's name; never the path.
  song text := coalesce(nullif(btrim(new.title), ''), regexp_replace(new.track_key, '^.*[\\/]', ''));
begin
  -- Ratings and love tiers, one row per account and key.
  for orphan in
    update app.track_preferences kept_aside set track_key = 'superseded:' || kept_aside.id || ':' || kept_aside.track_key
    from app.track_preferences own
    where kept_aside.track_key = new.track_key and own.track_key = old.track_key
      and own.account_id = kept_aside.account_id
      and coalesce(own.library_id, new.library_id) = new.library_id
      and coalesce(kept_aside.library_id, new.library_id) = new.library_id
    returning kept_aside.rating, kept_aside.love_tier, own.rating as own_rating, own.love_tier as own_love_tier
  loop
    if (orphan.rating, orphan.love_tier) is distinct from (orphan.own_rating, orphan.own_love_tier) then
      perform library.log_superseded_track_copy(new.library_id, format(
        'An older rating %s of "%s" was kept aside; the track keeps %s.',
        coalesce(orphan.rating::text, 'none'), song, coalesce(orphan.own_rating::text, 'none')));
    end if;
  end loop;
  -- The key is unique per account across libraries: a row of another library of the account on the new key is
  -- left as it is, and this library's row keeps its old key, linked to its track by id, and is logged.
  for orphan in
    update app.track_preferences stays set track_id = coalesce(stays.track_id, new.id)
    where stays.track_key = old.track_key and coalesce(stays.library_id, new.library_id) = new.library_id
      and (select true from app.track_preferences other
           where other.account_id = stays.account_id and other.track_key = new.track_key limit 1)
    returning stays.id
  loop
    perform library.log_superseded_track_copy(new.library_id, format(
      'The rating of "%s" stays on its old path: another library of the account has a song at the new one.', song));
  end loop;
  update app.track_preferences own set track_key = new.track_key, track_id = coalesce(own.track_id, new.id)
  where own.track_key = old.track_key and coalesce(own.library_id, new.library_id) = new.library_id
    and (select true from app.track_preferences other
         where other.account_id = own.account_id and other.track_key = new.track_key limit 1) is null;

  -- Last.fm loves, one row per account and key.
  for orphan in
    update integration.lastfm_loved_tracks kept_aside
    set track_key = 'superseded:' || kept_aside.id || ':' || kept_aside.track_key
    from integration.lastfm_loved_tracks own
    where kept_aside.track_key = new.track_key and own.track_key = old.track_key
      and own.account_id = kept_aside.account_id
      and coalesce(own.library_id, new.library_id) = new.library_id
      and coalesce(kept_aside.library_id, new.library_id) = new.library_id
    returning kept_aside.lastfm_loved, own.lastfm_loved as own_loved
  loop
    if orphan.lastfm_loved is distinct from orphan.own_loved then
      perform library.log_superseded_track_copy(new.library_id, format(
        'An older Last.fm love of "%s" was kept aside.', song));
    end if;
  end loop;
  for orphan in
    update integration.lastfm_loved_tracks stays set track_id = coalesce(stays.track_id, new.id)
    where stays.track_key = old.track_key and coalesce(stays.library_id, new.library_id) = new.library_id
      and (select true from integration.lastfm_loved_tracks other
           where other.account_id = stays.account_id and other.track_key = new.track_key limit 1)
    returning stays.id
  loop
    perform library.log_superseded_track_copy(new.library_id, format(
      'The Last.fm love of "%s" stays on its old path: another library of the account has a song at the new one.',
      song));
  end loop;
  update integration.lastfm_loved_tracks own set track_key = new.track_key, track_id = coalesce(own.track_id, new.id)
  where own.track_key = old.track_key and coalesce(own.library_id, new.library_id) = new.library_id
    and (select true from integration.lastfm_loved_tracks other
         where other.account_id = own.account_id and other.track_key = new.track_key limit 1) is null;

  -- Plays and scrobbles waiting to be sent: no key is unique, so nothing collides.
  update integration.listen_history set track_key = new.track_key, track_id = coalesce(track_id, new.id)
  where track_key = old.track_key and coalesce(library_id, new.library_id) = new.library_id;
  update integration.pending_scrobbles set track_key = new.track_key, track_id = coalesce(track_id, new.id)
  where track_key = old.track_key and coalesce(library_id, new.library_id) = new.library_id;

  -- Rules overrides, one row per library and key, and the intents not applied yet.
  for orphan in
    update library.exception_overrides kept_aside
    set track_key = 'superseded:' || kept_aside.id || ':' || kept_aside.track_key
    from library.exception_overrides own
    where kept_aside.library_id = new.library_id and kept_aside.track_key = new.track_key
      and own.library_id = new.library_id and own.track_key = old.track_key
    returning kept_aside.override_payload, own.override_payload as own_payload
  loop
    if orphan.override_payload is distinct from orphan.own_payload then
      perform library.log_superseded_track_copy(new.library_id, format(
        'An older Rules entry of "%s" was kept aside.', song));
    end if;
  end loop;
  update library.exception_overrides set track_key = new.track_key, track_id = coalesce(track_id, new.id)
  where library_id = new.library_id and track_key = old.track_key;
  update library.exception_override_intents
  set overrides = (overrides - old.track_key) || jsonb_build_object(new.track_key, overrides -> old.track_key)
  where library_id = new.library_id and overrides ? old.track_key;
  return null;
end;
$$;

drop trigger if exists local_tracks_carry_track_key_copies on library.local_tracks;
create trigger local_tracks_carry_track_key_copies
  after update of track_key on library.local_tracks
  for each row when (old.track_key is distinct from new.track_key and old.track_key is not null
                     and new.track_key is not null)
  execute function library.carry_track_key_copies();

revoke all on function library.log_superseded_track_copy(bigint, text) from public;
revoke all on function library.carry_track_key_copies() from public;

-- A file change of the app's own (library_file_changes.apply_file_change) removes the row of a file it replaced:
-- a song given its own file leaves the album's one file behind. Rows keyed by the file's id cascade.
do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant delete on table library.local_track_files to album_haven_app;
  end if;
end
$privileges$;

-- A file step's handoff (library_file_changes): one row per path it hands over. A 'new' row names a file the
-- step wrote and the existing track it plays, from the step's record until apply_file_change takes it over; an
-- 'original' row names the file it replaced, from the apply until that file is in the Recycle Bin. A scan or
-- watcher pass skips every handed-off path, and applies a step's 'new' rows all at once only when the step is
-- proven and all of its files are there. No expiry by the clock: a step's recovery or its completion removes
-- them. One row per library and path.
create table if not exists library.track_file_handoffs (
  library_id bigint not null references library.libraries (id) on delete cascade,
  path_key text not null,
  path text not null,
  kind text not null check (kind in ('new', 'original')),
  step_id bigint not null,
  album_id bigint,
  track_id bigint references library.local_tracks (id) on delete cascade,
  offset_seconds numeric(12, 3) not null default 0 check (offset_seconds >= 0),
  original_path text,
  proven boolean not null default false,
  created_at timestamptz not null default now(),
  primary key (library_id, path_key),
  check ((kind = 'new') = (track_id is not null and original_path is not null))
);
create index if not exists track_file_handoffs_step_idx on library.track_file_handoffs (library_id, step_id);
create index if not exists track_file_handoffs_track_idx on library.track_file_handoffs (track_id);

comment on table library.track_file_handoffs is
  'File steps'' handed-over paths: written files waiting for their apply, replaced files waiting for the Recycle Bin.';

revoke all on table library.track_file_handoffs from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.track_file_handoffs to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.track_file_handoffs to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.track_file_handoffs to album_haven_migrator;
  end if;
end
$privileges$;

-- A file row a step replaced (converted or split): a playback reference or resume token names the row by id,
-- so its id names the track that took its songs while the old path does, and a song playing, paused, queued or
-- preloaded from it plays on from the track's new file.
alter table library.local_track_file_moves add column if not exists old_file_id bigint;
create index if not exists local_track_file_moves_old_file_idx
  on library.local_track_file_moves (library_id, old_file_id) where old_file_id is not null;
