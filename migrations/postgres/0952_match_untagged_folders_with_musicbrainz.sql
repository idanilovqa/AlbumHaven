-- depends on: 0295_keep_loose_track_rows.sql, 0939_correct_loose_track_tags.sql
-- MusicBrainz Delivery 2: a folder whose songs have neither an artist nor an album tag is matched to a release by the
-- songs together (file names, numbers, lengths, folder names, disc folders). Alone, such a song names nothing to ask.
--
-- library.untagged_folder_matches: one row per album folder (a disc folder counts as its parent, as the files' stored
-- scan_physical_album_container has it) that holds such a song, with what MusicBrainz said of its songs and what the
-- user decided. A decision is on the release it was taken on ("decided_release_mbid"): another one found later is never
-- applied by it. "applies" is worked out from these: only then do the folder's songs, and no others, take the album
-- and artist, and a song's own tags always come before them. It holds no tag and writes none.
-- What each song's tags are corrected to, and the decisions on it, are the loose tracks' rows (0939), and the song's
-- stored match names its folder. A decision on a song's album or artist is its folder's: a trigger takes it over.
-- One job a folder in the shared enrichment queue. A changed file marks its folder's row by key: a file without both
-- tags, or one that took them from its folder ("album_from_folder" in its stored scan entry). marked_xid tells a job
-- that the folder changed while it was asked about.
-- The first jobs come from the stored loose groups (0294), each asking the partial index of loose files once: no other
-- song, album or decision is read, and none is changed. The jobs table's checks are replaced as in 0466.
-- A whole folder of such songs, and one whose names give both an artist and an album, is an album by its own and its
-- files' names ("album_from_names" in its songs' stored scan entries): its job groups the songs so and drops its row. Those names are no tags, so an album is compared
-- with its release once more when its songs get or lose them.
-- library.placeholder_album_passes: where the one-time pass over the albums that only placeholder tags of other
-- languages name stands; the worker takes it in steps by album id.
-- library.loose_track_qualifies (0295): a song whose folder gives it its album is on that album, and no loose track.
-- Rollback: put back 0295's library.loose_track_qualifies; drop the five triggers, the five functions, the jobs of the kind, the added column of the jobs and of the
-- matches, and the two tables.

-- As in 0295, but for the album a folder gives a song that has none of its own. The function is called for a changed
-- file or a file without an album; it is read by no index.
create or replace function library.loose_track_qualifies(
  file_album text, track_album text, album_title text, file_metadata jsonb,
  override_exception_type text, override_payload jsonb
)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select (
      (
        lower(btrim(coalesce(file_album, track_album, album_title, '')))
          in ('', 'unknown', 'unknown artist', 'unknown album', 'none', 'null')
        or lower(btrim(coalesce(file_album, track_album, album_title, '')))
          ~ '^[!\-\s\[\(]*non[\s\-_]*album(?:\y.*)?$'
      )
      and coalesce(file_metadata #>> '{scan_cache,file_entry,album_from_names,album}',
                   file_metadata #>> '{scan_cache,file_entry,album_from_folder,album}') is null
    )
    or nullif(file_metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null
    or override_exception_type is not null
    or (
      not coalesce(override_payload ? 'exception_type', false)
      and lower(btrim(coalesce(file_metadata #>> '{scan_cache,file_entry,exception_type}', '')))
        in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')
    );
$$;

create table if not exists library.untagged_folder_matches (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  root_id bigint not null references library.library_roots(id) on delete cascade,
  -- As scan_physical_parent keys a folder.
  folder text not null check (folder <> ''),
  -- The folders beside it may hold the other discs of one release.
  parent_folder text not null generated always as (regexp_replace(folder, '/[^/]*$', '')) stored,
  -- Its disc folders that held such a song: with the folder itself, where its songs are read from.
  disc_folders text[] not null default '{}',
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
  decided_release_mbid uuid,
  applies boolean generated always as (
    case when decision is null then state = 'certain'
         else decision = 'approved' and state in ('certain', 'review')
              and decided_release_mbid is not distinct from release_mbid end
  ) stored,
  constraint untagged_folder_matches_decided_check check ((decision is null) = (decided_release_mbid is null)),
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

-- The folder a song's stored match is of; none for a song matched by itself.
alter table library.local_track_musicbrainz_matches
  add column if not exists untagged_folder_id bigint references library.untagged_folder_matches(id) on delete set null;
create index if not exists local_track_musicbrainz_matches_untagged_folder_idx
  on library.local_track_musicbrainz_matches (untagged_folder_id) where untagged_folder_id is not null;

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
-- Every job of a folder, for the cascade of its row.
create index if not exists metadata_enrichment_jobs_untagged_folder_idx
  on ops.metadata_enrichment_jobs (untagged_folder_id) where untagged_folder_id is not null;

-- One waiting job for a folder, at the highest priority it was asked with: a decision passes the folders still to be
-- compared. A job that runs meanwhile finds the folder's new mark when it ends, and asks again.
create or replace function library.ask_untagged_folder(selected_folder_id bigint, selected_reason text,
  selected_priority integer)
returns void language sql security definer set search_path = pg_catalog as $$
  insert into ops.metadata_enrichment_jobs as jobs (
    library_id, untagged_folder_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
    updated_at)
  select matches.library_id, matches.id, 'untagged_folder', 'musicbrainz_untagged_folder', selected_reason, 'queued',
         selected_priority, now(), now(), now()
  from library.untagged_folder_matches matches where matches.id = selected_folder_id
  on conflict (untagged_folder_id, job_kind)
    where state in ('queued', 'leased', 'retry_wait') and untagged_folder_id is not null
  do update set priority = excluded.priority where jobs.priority < excluded.priority;
$$;

-- Marks the album folder of one file and queues its job; once a transaction, however many of its files change. A disc
-- folder right under a library root stays a folder of its own: the root is no album.
create or replace function library.queue_untagged_folder(
  selected_root_id bigint, selected_folder text, selected_directory text, selected_container text, selected_reason text,
  selected_priority integer)
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  marked_id bigint;
begin
  insert into library.untagged_folder_matches as matches (library_id, root_id, folder, disc_folders)
  select roots.library_id, roots.id, place.folder,
         case when place.folder = selected_folder then '{}'::text[] else array[selected_folder] end
  from library.library_roots roots
  cross join (select regexp_replace(selected_folder, '/[^/]*$', '') as key) album_folder
  cross join lateral (
    select case when selected_container is not distinct from selected_directory
                  or album_folder.key = replace(library.local_path_key(roots.root_path), chr(92), '/')
                then selected_folder else album_folder.key end as folder) place
  where roots.id = selected_root_id and selected_folder <> ''
  on conflict (library_id, root_id, folder) do update
    set marked_xid = excluded.marked_xid,
        disc_folders = case when excluded.disc_folders <@ matches.disc_folders then matches.disc_folders
                            else matches.disc_folders || excluded.disc_folders end
    where matches.marked_xid is distinct from excluded.marked_xid
       or not excluded.disc_folders <@ matches.disc_folders
  returning matches.id into marked_id;
  if marked_id is not null then
    perform library.ask_untagged_folder(marked_id, selected_reason, selected_priority);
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

-- A song's album or artist approved, undone or taken back: so is its folder's release, and a job regroups the songs,
-- ahead of the folders still to be asked about.
create or replace function library.take_untagged_folder_decision()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  decided_id bigint;
begin
  update library.untagged_folder_matches folders
  set decision = new.decision, marked_xid = pg_current_xact_id(),
      decided_release_mbid = case when new.decision is not null then folders.release_mbid end
  from library.local_track_musicbrainz_matches matches
  where matches.library_id = new.library_id and matches.track_id = new.track_id
    and folders.id = matches.untagged_folder_id and folders.release_mbid is not null
    and (folders.decision is distinct from new.decision
         or new.decision is not null and folders.decided_release_mbid is distinct from folders.release_mbid)
  returning folders.id into decided_id;
  if decided_id is not null then
    perform library.ask_untagged_folder(decided_id, 'untagged_folder_decided', 100);
  end if;
  return null;
end $$;
-- A song's folder names came, went or changed: its album is compared again, also where the shown names stay the same.
create or replace function library.mark_album_named_by_its_folder()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select tracks.album_id from library.local_tracks tracks where tracks.id = new.track_id and tracks.album_id is not null;
  return null;
end $$;
revoke all on function library.ask_untagged_folder(bigint, text, integer) from public;
revoke all on function library.take_untagged_folder_decision() from public;
revoke all on function library.queue_untagged_folder(bigint, text, text, text, text, integer) from public;
revoke all on function library.queue_changed_untagged_folder() from public;
revoke all on function library.mark_album_named_by_its_folder() from public;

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
  -- The four labels first: a tagged file ends there, its whole entry is not compared.
  when ((old.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
         or new.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
         or old.metadata #> '{scan_cache,file_entry,album_from_folder}' is not null
         or new.metadata #> '{scan_cache,file_entry,album_from_folder}' is not null)
        and (old.library_root_id, old.private_path, old.scan_cache_stale, old.metadata #> '{scan_cache,file_entry}')
              is distinct from
            (new.library_root_id, new.private_path, new.scan_cache_stale, new.metadata #> '{scan_cache,file_entry}'))
  execute function library.queue_changed_untagged_folder();
drop trigger if exists local_track_files_untagged_folder_deleted on library.local_track_files;
create trigger local_track_files_untagged_folder_deleted after delete on library.local_track_files
  for each row
  when (old.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = 'Missing artist and album'
        or old.metadata #> '{scan_cache,file_entry,album_from_folder}' is not null)
  execute function library.queue_changed_untagged_folder();

drop trigger if exists local_track_files_album_from_names_updated on library.local_track_files;
create trigger local_track_files_album_from_names_updated after update of metadata on library.local_track_files
  for each row
  when (old.metadata #> '{scan_cache,file_entry,album_from_names}'
        is distinct from new.metadata #> '{scan_cache,file_entry,album_from_names}')
  execute function library.mark_album_named_by_its_folder();

drop trigger if exists local_track_musicbrainz_corrections_untagged_folder on
  library.local_track_musicbrainz_corrections;
create trigger local_track_musicbrainz_corrections_untagged_folder
  after update of decision on library.local_track_musicbrainz_corrections
  for each row
  when (old.decision is distinct from new.decision and new.field in ('album', 'artist'))
  execute function library.take_untagged_folder_decision();

create table if not exists library.placeholder_album_passes (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  after_album_id bigint not null default 0,
  finished_at timestamptz
);
comment on table library.placeholder_album_passes is
  'How far the one-time regrouping of albums named by placeholder tags alone has come, one row a library.';
insert into library.placeholder_album_passes (library_id)
  select distinct library_id from library.library_roots on conflict do nothing;

revoke all on table library.untagged_folder_matches, library.placeholder_album_passes from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, update, delete on library.untagged_folder_matches to album_haven_app;
    grant select, update on library.placeholder_album_passes to album_haven_app;
    grant execute on function library.ask_untagged_folder(bigint, text, integer) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.untagged_folder_matches, library.placeholder_album_passes to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.untagged_folder_matches, library.placeholder_album_passes to album_haven_migrator;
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
