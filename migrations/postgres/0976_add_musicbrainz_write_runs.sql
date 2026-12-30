-- MusicBrainz Delivery 2: one Undo for a whole "Write to files".
--
-- musicbrainz_write_runs: one write run of the corrections writer, asked for by hand or hourly: who, when, how many
-- changes it wrote, and of its Undo who asked, how far it is and how it ended. Its row is stored with its first write,
-- so that a run the app was stopped in is ended at the next start with what it had written.
--
-- musicbrainz_write_run_writes: the run's writes in their order (an album's tags, its file names, a CUE sheet, a loose
-- track: one each), named as their own Log History entries name them (undo_ref; null: a write without an Undo). The
-- Undo of a run takes them back newest first, one at a time, and keeps here what became of each: that is its place.
--
-- A run leaves with its Log History entry, 90 days after it ended; one of a single write, which gets no entry, within
-- the hour. The app deletes them in small steps.
--
-- New tables only: no row is read or changed here. A write made before this keeps its own Undo and belongs to no run.
create table if not exists library.musicbrainz_write_runs (
  id bigint primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  account_id bigint,
  origin text not null check (origin in ('request', 'auto_submit')),
  started_at timestamptz not null,
  finished_at timestamptz,
  -- The changes its writes with an Undo wrote; set when it ends.
  changes bigint not null default 0 check (changes >= 0),
  undo_account_id bigint,
  undo_started_at timestamptz,
  undo_finished_at timestamptz,
  -- Of the changes: how many the Undo has passed, and how many of them went back.
  undo_checked bigint not null default 0 check (undo_checked >= 0),
  undo_back bigint not null default 0 check (undo_back >= 0),
  undo_note text
);

create index if not exists musicbrainz_write_runs_open_idx
  on library.musicbrainz_write_runs (library_id, id)
  where finished_at is null or (undo_started_at is not null and undo_finished_at is null);

-- The runs whose Log History entry is gone, oldest first.
create index if not exists musicbrainz_write_runs_finished_idx
  on library.musicbrainz_write_runs (library_id, finished_at) where finished_at is not null;

create table if not exists library.musicbrainz_write_run_writes (
  run_id bigint not null references library.musicbrainz_write_runs(id) on delete cascade,
  position integer not null check (position > 0),
  undo_ref text,
  album_key text,
  -- A loose track's write: when, as its changes hold it.
  written_at timestamptz,
  changes integer not null default 0 check (changes >= 0),
  -- What the run's Undo made of it: put back, left as it is, or found already undone.
  undo_state text check (undo_state in ('back', 'stayed', 'passed')),
  undo_note text,
  primary key (run_id, position)
);

create index if not exists musicbrainz_write_run_writes_to_undo_idx
  on library.musicbrainz_write_run_writes (run_id, position) where undo_state is null;

comment on table library.musicbrainz_write_runs is
  'A Write to files of the Edits Queue as a whole, and its Undo: who, when, how far, and its end.';
comment on table library.musicbrainz_write_run_writes is
  'The writes of a run in their order, and what the Undo of the run made of each.';

revoke all on table library.musicbrainz_write_runs, library.musicbrainz_write_run_writes from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.musicbrainz_write_runs, library.musicbrainz_write_run_writes
      to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_write_runs, library.musicbrainz_write_run_writes to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_write_runs, library.musicbrainz_write_run_writes
      to album_haven_migrator;
  end if;
end
$privileges$;
