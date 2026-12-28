-- depends on: 0761_match_loose_tracks_with_musicbrainz.sql
-- MusicBrainz Delivery 2: a folder whose songs have neither an artist nor an album tag is matched to a release by the
-- songs together (file names, numbers, lengths, folder names, disc folders). Alone, such a song names nothing to ask.
--
-- library.untagged_folder_matches: one row per album folder (a disc folder counts as its parent, as the files' stored
-- scan_physical_album_container has it) that holds such a song, with what MusicBrainz said of its songs and the owner's
-- decision. "applies" is worked out from the two: only then do the folder's songs, and no others, take the album and
-- artist, and a song's own tags always come before them. It holds no tag and writes none.
-- One job a folder in the shared enrichment queue. A changed file marks its folder's row by key: a file without both
-- tags, or one that took them from its folder ("album_from_folder" in its stored scan entry). marked_xid tells a job
-- that the folder changed while it was asked about.
-- The first jobs come from the stored loose groups (0294), each asking the partial index of loose files once: no other
-- song, album or decision is read, and none is changed. The jobs table's checks are replaced as in 0466.
-- Rollback: drop the three triggers, the two functions, the jobs of the kind, the jobs' column and the table.

create table if not exists library.untagged_folder_matches (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  root_id bigint not null references library.library_roots(id) on delete cascade,
  -- As scan_physical_parent keys a folder.
  folder text not null check (folder <> ''),
  -- The folders beside it may hold the other discs of one release.
  parent_folder text generated always as (regexp_replace(folder, '/[^/]*$', '')) stored,
  marked_xid xid8 not null default pg_current_xact_id(),
  state text not null default 'waiting' check (state in ('waiting', 'certain', 'review', 'none')),
  reason text check (char_length(reason) between 1 and 64),
  release_group_mbid uuid,
  release_mbid uuid,
  album text check (char_length(album) between 1 and 1024),
  album_artist text check (char_length(album_artist) between 1 and 1024),
  release_year integer check (release_year between 1000 and 9999),
  -- jsonb-bound: per folder. [{"track_file_id", "disc", "number", "title", "artist"}], one entry a song.
  songs jsonb not null default '[]'::jsonb check (jsonb_typeof(songs) = 'array'),
  -- A digest of the names, tags and lengths the folder was asked with.
  asked_signature text check (char_length(asked_signature) between 1 and 64),
  matcher_version integer,
  observed_at timestamptz,
  decision text check (decision in ('approved', 'undone')),
  decided_at timestamptz,
  decided_by_account_id bigint,
  applies boolean generated always as (
    state in ('certain', 'review') and coalesce(decision, case state when 'certain' then 'approved' end, '') = 'approved'
  ) stored,
  constraint untagged_folder_matches_found_check check (
    (state in ('certain', 'review'))
    = (release_mbid is not null and album is not null and album_artist is not null and songs <> '[]'::jsonb)),
  unique (library_id, root_id, folder)
);
create index if not exists untagged_folder_matches_parent_idx
  on library.untagged_folder_matches (root_id, parent_folder);
-- When a folder is asked about again: MusicBrainz gains releases.
create index if not exists untagged_folder_matches_asked_idx
  on library.untagged_folder_matches (library_id, observed_at, id) where observed_at is not null;

comment on table library.untagged_folder_matches is
  'The release the songs of one folder without artist and album tags are together, and the decision on it.';

alter table ops.metadata_enrichment_jobs
  add column if not exists untagged_folder_id bigint references library.untagged_folder_matches(id) on delete cascade;
alter table ops.metadata_enrichment_jobs drop constraint if exists metadata_enrichment_jobs_target_kind_check;
alter table ops.metadata_enrichment_jobs
  add constraint metadata_enrichment_jobs_target_kind_check check (
    target_kind in ('artist', 'album', 'track_file', 'untagged_folder'));
alter table ops.metadata_enrichment_jobs drop constraint if exists metadata_enrichment_jobs_one_target_check;
alter table ops.metadata_enrichment_jobs
  add constraint metadata_enrichment_jobs_one_target_check check (
    num_nonnulls(local_artist_id, local_album_id, local_track_file_id, untagged_folder_id) = 1
    and case target_kind when 'artist' then local_artist_id when 'album' then local_album_id
             when 'track_file' then local_track_file_id when 'untagged_folder' then untagged_folder_id end is not null);
create unique index if not exists metadata_enrichment_jobs_active_untagged_folder_idx
  on ops.metadata_enrichment_jobs (untagged_folder_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and untagged_folder_id is not null;
-- Every job of a folder, for the cascade of its row, and how far the asking is, by when they were queued.
create index if not exists metadata_enrichment_jobs_untagged_folder_idx
  on ops.metadata_enrichment_jobs (untagged_folder_id) where untagged_folder_id is not null;
create index if not exists metadata_enrichment_jobs_untagged_folder_progress_idx
  on ops.metadata_enrichment_jobs (library_id, job_kind, created_at) where untagged_folder_id is not null;

-- Marks the album folder of one file and queues its job; once a transaction, however many of its files change. A job
-- that runs meanwhile finds the new mark when it stores, and asks again. A disc folder right under a library root
-- stays a folder of its own: the root is no album.
create or replace function library.queue_untagged_folder(
  selected_root_id bigint, selected_folder text, selected_directory text, selected_container text, selected_reason text,
  selected_priority integer)
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  marked record;
begin
  insert into library.untagged_folder_matches as matches (library_id, root_id, folder)
  select roots.library_id, roots.id,
         case when selected_container is not distinct from selected_directory
                or album_folder.key = replace(library.local_path_key(roots.root_path), chr(92), '/')
              then selected_folder else album_folder.key end
  from library.library_roots roots
  cross join (select regexp_replace(selected_folder, '/[^/]*$', '') as key) album_folder
  where roots.id = selected_root_id and selected_folder <> ''
  on conflict (library_id, root_id, folder) do update set marked_xid = excluded.marked_xid
    where matches.marked_xid is distinct from excluded.marked_xid
  returning matches.id, matches.library_id into marked;
  if marked.id is not null then
    insert into ops.metadata_enrichment_jobs (
      library_id, untagged_folder_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
      updated_at)
    values (marked.library_id, marked.id, 'untagged_folder', 'musicbrainz_untagged_folder', selected_reason, 'queued',
            selected_priority, now(), now(), now())
    on conflict (untagged_folder_id, job_kind)
      where state in ('queued', 'leased', 'retry_wait') and untagged_folder_id is not null
    do nothing;
  end if;
end $$;

create or replace function library.queue_changed_untagged_folder()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op <> 'INSERT' then
    perform library.queue_untagged_folder(old.library_root_id, old.scan_physical_parent, old.scan_source_directory,
                                          old.scan_physical_album_container, 'untagged_folder_changed', 0);
  end if;
  if tg_op = 'INSERT' or (tg_op = 'UPDATE' and (new.library_root_id, new.scan_physical_parent)
                                               is distinct from (old.library_root_id, old.scan_physical_parent)) then
    perform library.queue_untagged_folder(new.library_root_id, new.scan_physical_parent, new.scan_source_directory,
                                          new.scan_physical_album_container, 'untagged_folder_changed', 0);
  end if;
  return null;
end $$;
revoke all on function library.queue_untagged_folder(bigint, text, text, text, text, integer) from public;
revoke all on function library.queue_changed_untagged_folder() from public;

drop trigger if exists local_track_files_untagged_folder_inserted on library.local_track_files;
create trigger local_track_files_untagged_folder_inserted after insert on library.local_track_files
  for each row
  when (new.scan_cache_stale is false and (
    new.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
    or new.metadata #> '{scan_cache,file_entry,album_from_folder}' is not null))
  execute function library.queue_changed_untagged_folder();
drop trigger if exists local_track_files_untagged_folder_updated on library.local_track_files;
create trigger local_track_files_untagged_folder_updated
  after update of library_root_id, private_path, scan_cache_stale, metadata on library.local_track_files
  for each row
  when ((old.library_root_id, old.private_path, old.scan_cache_stale, old.metadata #> '{scan_cache,file_entry}')
          is distinct from
        (new.library_root_id, new.private_path, new.scan_cache_stale, new.metadata #> '{scan_cache,file_entry}')
        and (old.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
             or new.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
             or old.metadata #> '{scan_cache,file_entry,album_from_folder}' is not null
             or new.metadata #> '{scan_cache,file_entry,album_from_folder}' is not null))
  execute function library.queue_changed_untagged_folder();
drop trigger if exists local_track_files_untagged_folder_deleted on library.local_track_files;
create trigger local_track_files_untagged_folder_deleted after delete on library.local_track_files
  for each row
  when (old.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
        or old.metadata #> '{scan_cache,file_entry,album_from_folder}' is not null)
  execute function library.queue_changed_untagged_folder();

revoke all on table library.untagged_folder_matches from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, update, delete on library.untagged_folder_matches to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.untagged_folder_matches to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.untagged_folder_matches to album_haven_migrator;
  end if;
end $$;

-- One-time: one job for each folder that holds such a song now, behind every job queued from now on. A stored loose
-- group is one physical folder; one untagged file of it is found by 0294's index, or none. A loop, and no sequential
-- scan in it, so that a database without statistics reads no other files either.
do $$
declare
  loose record;
  found_file record;
  previous_seqscan text := current_setting('enable_seqscan');
begin
  perform set_config('enable_seqscan', 'off', true);
  for loose in select distinct root_id, folder from library.problematic_loose_groups order by 1, 2 loop
    select files.scan_source_directory, files.scan_physical_album_container into found_file
    from library.local_track_files files
    where files.library_root_id = loose.root_id and files.scan_physical_parent = loose.folder
      and files.scan_cache_stale is false
      and nullif(files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null
      and files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
    limit 1;
    if found then
      perform library.queue_untagged_folder(loose.root_id, loose.folder, found_file.scan_source_directory,
                                            found_file.scan_physical_album_container, 'untagged_folder_backfill', -10);
    end if;
  end loop;
  perform set_config('enable_seqscan', previous_seqscan, true);
end $$;
