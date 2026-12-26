-- depends on: 0466_create_local_track_file_levels.sql
-- MusicBrainz Delivery 2: a loose track is matched by itself, by its named album and its song there, else by its
-- artist's recording of that title (musicbrainz_loose_tracks.py). The track stays a loose track: no album decision is
-- stored for it, and no album row is made.
--
-- local_track_musicbrainz_matches: what was found for one track and for which tag values (compared_*), so the same
-- values are not asked again. proposed_title and proposed_album are null where the tag stays. Nothing here writes a
-- tag.
-- local_track_file_kept_loose_albums: the album the app wrote into a loose track's empty album tag, stored BEFORE the
-- tag is written. While the file's album tag equals it, the file is grouped like an untagged one
-- (album_local_membership.keeps_loose_album); a tag a person changes differs, and the ordinary rules apply.
--
-- One job a track in the shared enrichment queue, keyed by its file (0466's track_file target), queued when its Loose
-- Tracks row is stored or its shown values change; the existing rows are queued once here, insert-only and by key.
-- Rollback: drop the two triggers, the function and the two tables, and delete the jobs of the kind.

create table if not exists library.local_track_musicbrainz_matches (
  library_id bigint not null references library.libraries(id) on delete cascade,
  track_id bigint not null references library.local_tracks(id) on delete cascade,
  state text not null check (state in ('certain', 'review', 'none')),
  reason text not null check (char_length(reason) between 1 and 64),
  compared_title text not null,
  compared_artist text not null,
  compared_album text not null,
  compared_seconds numeric(12, 3) not null,
  proposed_title text check (proposed_title is null or char_length(proposed_title) between 1 and 1024),
  proposed_album text check (proposed_album is null or char_length(proposed_album) between 1 and 1024),
  matcher_version integer not null,
  observed_at timestamptz not null,
  primary key (library_id, track_id),
  check (state <> 'none' or (proposed_title is null and proposed_album is null))
);

create table if not exists library.local_track_file_kept_loose_albums (
  track_file_id bigint primary key references library.local_track_files(id) on delete cascade,
  album text not null check (char_length(album) between 1 and 1024),
  written_at timestamptz not null default now()
);

comment on table library.local_track_musicbrainz_matches is
  'What MusicBrainz says of one loose track, for the tag values it was asked with. It holds no user choice.';
comment on table library.local_track_file_kept_loose_albums is
  'The album the app wrote into a loose track''s empty album tag; while the tag equals it the file stays loose.';

-- One job for the live file of each stored or changed row, by key; a row whose shown values did not change queues
-- none. The job itself skips a track asked before with the same values.
create or replace function library.queue_loose_track_matches()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into ops.metadata_enrichment_jobs (
    library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
    updated_at)
  select changed.library_id, file.id, 'track_file', 'musicbrainz_loose_track', 'loose_track_changed', 'queued', 0,
         now(), now(), now()
  from loose_rows changed
  cross join lateral (
    select files.id from library.local_track_files files
    where files.track_id = changed.track_id and files.scan_cache_stale is false
    order by files.id limit 1
  ) file
  on conflict (library_id, local_track_file_id, job_kind)
    where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
  do nothing;
  return null;
end $$;
revoke all on function library.queue_loose_track_matches() from public;

drop trigger if exists non_album_track_rows_match_insert on library.non_album_track_rows;
create trigger non_album_track_rows_match_insert after insert on library.non_album_track_rows
  referencing new table as loose_rows
  for each statement execute function library.queue_loose_track_matches();

create or replace function library.queue_changed_loose_track_matches()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into ops.metadata_enrichment_jobs (
    library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
    updated_at)
  select changed.library_id, file.id, 'track_file', 'musicbrainz_loose_track', 'loose_track_changed', 'queued', 0,
         now(), now(), now()
  from loose_rows changed
  join loose_rows_before before
    on before.library_id = changed.library_id and before.track_id = changed.track_id
   and before.track is distinct from changed.track
  cross join lateral (
    select files.id from library.local_track_files files
    where files.track_id = changed.track_id and files.scan_cache_stale is false
    order by files.id limit 1
  ) file
  on conflict (library_id, local_track_file_id, job_kind)
    where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
  do nothing;
  return null;
end $$;
revoke all on function library.queue_changed_loose_track_matches() from public;

drop trigger if exists non_album_track_rows_match_update on library.non_album_track_rows;
create trigger non_album_track_rows_match_update after update on library.non_album_track_rows
  referencing old table as loose_rows_before new table as loose_rows
  for each statement execute function library.queue_changed_loose_track_matches();

revoke all on table library.local_track_musicbrainz_matches, library.local_track_file_kept_loose_albums from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete
      on library.local_track_musicbrainz_matches, library.local_track_file_kept_loose_albums to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select
      on library.local_track_musicbrainz_matches, library.local_track_file_kept_loose_albums to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges
      on library.local_track_musicbrainz_matches, library.local_track_file_kept_loose_albums to album_haven_migrator;
  end if;
end $$;

-- One-time, insert-only, by key: one job for each loose track stored now, behind every job queued from now on.
insert into ops.metadata_enrichment_jobs (
  library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
  updated_at)
select stored.library_id, file.id, 'track_file', 'musicbrainz_loose_track', 'loose_track_backfill', 'queued', -10,
       now(), now(), now()
from library.non_album_track_rows stored
cross join lateral (
  select files.id from library.local_track_files files
  where files.track_id = stored.track_id and files.scan_cache_stale is false
  order by files.id limit 1
) file
on conflict (library_id, local_track_file_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
do nothing;
