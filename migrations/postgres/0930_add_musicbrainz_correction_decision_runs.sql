-- depends on: 0260_bound_musicbrainz_correction_reads.sql
-- MusicBrainz Delivery 2: Approve all and Undo all of the Edits Queue run in the background.
--
-- A request records one run and answers at once; a worker decides a batch of albums per transaction and keeps, in
-- that same transaction, the album key it has reached and how many changes it has passed. A stop or a restart
-- therefore continues where the last batch ended, and no change is decided twice. One run at a time per library.
-- New table only: no row is read or changed here.

create table if not exists library.musicbrainz_correction_decision_runs (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  action text not null check (action in ('approve', 'unapprove', 'undo')),
  sections text[] not null,
  account_id bigint,
  -- The newest change stored when the run was asked for: one stored later was not on the page and is not decided.
  last_row_id bigint not null,
  total_changes bigint not null check (total_changes >= 0),
  checked_changes bigint not null default 0 check (checked_changes >= 0),
  cursor_album_key text not null default '',
  -- The loose track reached; null until the last album is decided.
  loose_track_id bigint,
  started_at timestamptz not null,
  completed_at timestamptz,
  -- Ended before its last album because a batch could not be stored.
  failed boolean not null default false
);

create unique index if not exists musicbrainz_correction_decision_runs_open_idx
  on library.musicbrainz_correction_decision_runs (library_id) where completed_at is null;

create index if not exists musicbrainz_correction_decision_runs_latest_idx
  on library.musicbrainz_correction_decision_runs (library_id, id desc);

comment on table library.musicbrainz_correction_decision_runs is
  'An Approve all or Undo all of the Edits Queue: what it decides, how far it is, and its end.';

revoke all on table library.musicbrainz_correction_decision_runs from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.musicbrainz_correction_decision_runs to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_correction_decision_runs to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_correction_decision_runs
      to album_haven_migrator;
  end if;
end
$privileges$;
