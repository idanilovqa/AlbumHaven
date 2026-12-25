-- depends on: 0468_carry_track_key_copies.sql
-- MusicBrainz Delivery 2: the files the app has replaced or taken out of the library and still has to put in the
-- Recycle Bin (a split's or a conversion's original, a broken file). The app writes its change first and leaves the
-- old file in its folder, ignored by scans (library.track_file_handoffs, kind 'original'). A helper in the signed-in
-- desktop session moves it and looks that the bin holds it; only then is the row 'in_bin'.
--
-- States: 'waiting' (in its folder, for the helper); 'in_bin' (found there); 'not_moved' (the bin cannot take it: it
-- stays in its folder, still ignored, with its reason); 'kept' (left for good and read by scans again: another file
-- has its name, or a new file is missing); 'gone' (taken away by someone else first); 'unknown' (moved, but found
-- neither in the bin nor in its folder). One row per library and path; a later file of that path replaces it.
-- jsonb-bound: per replaced file
create table if not exists library.replaced_files (
  library_id bigint not null references library.libraries (id) on delete cascade,
  path_key text not null,
  path text not null,
  root_id text not null,
  album_key text not null,
  kind text not null check (kind in ('split', 'convert', 'broken')),
  step_id bigint not null,
  -- The exact file, as it was when the change was published: another file under its name is never moved.
  volume_id bigint,
  object_id numeric(39, 0),
  size_bytes bigint not null check (size_bytes >= 0),
  mtime_ns bigint not null,
  -- The songs that play its new files: the old file is given to the helper only while each still has a file.
  track_ids bigint[] not null default '{}',
  -- The Edits Queue row whose change this was (its field, part and values), for its finished row.
  queue_row jsonb,
  state text not null default 'waiting'
    check (state in ('waiting', 'in_bin', 'not_moved', 'kept', 'gone', 'unknown')),
  reason text check (reason in ('too_large', 'no_room', 'switched_off', 'no_bin', 'in_use', 'refused', 'unsupported')),
  created_at timestamptz not null default now(),
  -- When the helper (or the app, for a file it cannot give to one) first said what became of it.
  reported_at timestamptz,
  primary key (library_id, path_key),
  check ((state = 'not_moved') = (reason is not null)),
  check ((state = 'waiting') = (reported_at is null))
);
create unique index if not exists replaced_files_step_idx on library.replaced_files (library_id, step_id);
-- What the helper asks for: the files waiting, and the ones that were in use, which it tries again at its next start.
create index if not exists replaced_files_open_idx on library.replaced_files (library_id, step_id)
  where state = 'waiting' or reason = 'in_use';
create index if not exists replaced_files_album_idx on library.replaced_files (library_id, album_key);

comment on table library.replaced_files is
  'Files the app replaced or took out of the library, and whether the Recycle Bin holds them.';

revoke all on table library.replaced_files from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.replaced_files to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.replaced_files to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.replaced_files to album_haven_migrator;
  end if;
end
$privileges$;
