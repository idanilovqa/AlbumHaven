-- depends on: 0468_carry_track_key_copies.sql
-- MusicBrainz Delivery 2: the files the app has replaced or taken out of the library (a split's or a conversion's
-- original, a broken file), and what became of each. The app writes and checks its change first, then moves the old
-- file to the Recycle Bin and looks that the bin holds it; only then is the row 'in_bin'.
--
-- States: 'in_bin' (found there); 'not_moved' (the bin cannot take it: it stays in its folder, ignored by scans, with
-- its reason; one 'in_use' is tried again while its step is open); 'kept' (left for good and read by scans again:
-- another file has its name, or a new file is missing); 'gone' (taken away by someone else first); 'unknown' (moved,
-- but found neither in the bin nor in its folder). One row per library and path; a later file of that path replaces it.
create table if not exists library.replaced_files (
  library_id bigint not null references library.libraries (id) on delete cascade,
  path_key text not null,
  path text not null,
  root_id text not null,
  album_key text not null,
  kind text not null check (kind in ('split', 'convert', 'broken')),
  step_id bigint not null,
  -- The exact file, as it was when the step was recorded: another file under its name is never moved. Size and time
  -- are null where an older version recorded none.
  volume_id bigint,
  object_id numeric(39, 0),
  size_bytes bigint check (size_bytes >= 0),
  mtime_ns bigint,
  -- The finished Edits Queue change this file belongs to (replaced_file_changes.id); null for a broken file.
  change_id bigint,
  state text not null check (state in ('in_bin', 'not_moved', 'kept', 'gone', 'unknown')),
  reason text check (reason in ('too_large', 'no_room', 'switched_off', 'no_bin', 'in_use', 'refused', 'unsupported')),
  recorded_at timestamptz not null default now(),
  primary key (library_id, path_key),
  check ((state = 'not_moved') = (reason is not null))
);

comment on table library.replaced_files is
  'Files the app replaced or took out of the library, and whether the Recycle Bin holds them.';

-- A finished split or conversion as the Edits Queue goes on showing it: its own row leaves the comparison once the
-- files are new, so the change is kept here with what became of each old file. It leaves the queue 7 days after the
-- last old file was settled; one whose old file could not be moved stays until it is cleared.
-- jsonb-bound: per album change
create table if not exists library.replaced_file_changes (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries (id) on delete cascade,
  -- Null once the album is gone: the change is listed nowhere, its Log History entry is still completed.
  album_key text,
  field text not null,
  disc_number integer not null default 0,
  track_number integer not null default 0,
  current_value text not null,
  proposed_value text not null,
  kind text not null check (kind in ('one_file_split', 'files_convert')),
  -- The format a conversion made ('flac' or 'mp3').
  made text,
  -- One write of the change: the same change written again later starts its old files anew.
  run_id uuid not null,
  -- {step id: {"name", "state", "reason"}}, the old files by name only.
  old_files jsonb not null,
  -- The change's Log History entry without its sentence on the old files, to write it again as they are settled.
  log_entry jsonb,
  leaves_at timestamptz not null default 'infinity',
  cleared_at timestamptz,
  foreign key (library_id, album_key) references library.local_albums (library_id, album_key)
    on update cascade on delete set null (album_key),
  unique (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
);

comment on table library.replaced_file_changes is
  'Finished splits and conversions in the Edits Queue, with what became of their old files.';

-- The queue's counts belong to the album, not to its comparison: a finished change stays listed when the album is
-- unlinked or no longer compared. Each stored count's comparison belongs to an album already (0196), so the new key
-- holds for every row there is and none is read here (not valid).
alter table library.local_album_musicbrainz_correction_groups
  drop constraint if exists local_album_musicbrainz_correction_gr_library_id_album_key_fkey,
  drop constraint if exists local_album_musicbrainz_correction_groups_album_fkey,
  add constraint local_album_musicbrainz_correction_groups_album_fkey
    foreign key (library_id, album_key) references library.local_albums (library_id, album_key)
    on update cascade on delete cascade not valid;

revoke all on table library.replaced_files, library.replaced_file_changes from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete
      on table library.replaced_files, library.replaced_file_changes to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.replaced_files, library.replaced_file_changes to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges
      on table library.replaced_files, library.replaced_file_changes to album_haven_migrator;
  end if;
end
$privileges$;
