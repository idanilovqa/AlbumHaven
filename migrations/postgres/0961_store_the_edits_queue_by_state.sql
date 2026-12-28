-- depends on: 0950_store_the_flat_order_of_the_edits_queue.sql
-- MusicBrainz Delivery 2: the Edits Queue is filtered by state and by kind.
--
-- Beside its listed groups each album stores how many of its changes stand in each state, a group per state and kind.
-- Every change is in exactly one of them, so several states together are a sum. Their totals follow by the trigger
-- every group has (0768, below once per statement). The states are finer than what the filter names:
--   state_pending          waits for approval
--   state_approved         approved, Write to files writes it
--   state_approved_shown   approved, shown in the app only
--   state_applied          applied by itself, written where the library writes automatic changes
--   state_chosen           applied by itself and approved, Write to files writes it
--   state_applied_shown    applied, shown in the app only
--   state_written          written
--   state_undone           undone
--   state_held             its write was taken back, waits again (stored by a later version)
--   state_failed_approved, state_failed_applied, state_failed_chosen
--                          as the ones above, but the last write left the file as it was
-- A change that has left the queue and that Write to files still writes stays counted, as leaving at '-infinity'.
--
-- The groups stored before this take their states from the app's one-time fill, a batch at a time; its run row (0456)
-- is its progress, and the filter works only once that run is complete. No row is read or changed here.

alter table library.local_album_musicbrainz_correction_groups
  drop constraint if exists local_album_musicbrainz_correction_groups_section_check,
  add constraint local_album_musicbrainz_correction_groups_section_check
    check (section in ('applied', 'review', 'needed', 'write',
      'state_pending', 'state_approved', 'state_approved_shown', 'state_applied', 'state_chosen', 'state_applied_shown',
      'state_written', 'state_undone', 'state_held',
      'state_failed_approved', 'state_failed_applied', 'state_failed_chosen')) not valid;

-- The totals follow their groups once per statement and not once per row: a change of many albums, each with the groups
-- above besides its own, adds one row to each total it moves. A total is still never updated by two writers.
create or replace function library.count_musicbrainz_correction_groups()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_OP = 'INSERT' then
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, sum(album_count), sum(row_count) from added
    group by library_id, section, grouping, leaves_at;
  elsif TG_OP = 'DELETE' then
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, -sum(album_count), -sum(row_count) from removed
    group by library_id, section, grouping, leaves_at;
  else
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, sum(album_count), sum(row_count)
    from (select library_id, section, grouping, leaves_at, album_count, row_count from added
          union all
          select library_id, section, grouping, leaves_at, -album_count, -row_count from removed) moved
    group by library_id, section, grouping, leaves_at
    having sum(album_count) <> 0 or sum(row_count) <> 0;
  end if;
  return null;
end;
$$;
revoke all on function library.count_musicbrainz_correction_groups() from public;

drop trigger if exists musicbrainz_correction_group_change on library.local_album_musicbrainz_correction_groups;
drop trigger if exists musicbrainz_correction_group_recount on library.local_album_musicbrainz_correction_groups;
drop trigger if exists musicbrainz_correction_groups_insert on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_groups_insert after insert on library.local_album_musicbrainz_correction_groups
  referencing new table as added
  for each statement execute function library.count_musicbrainz_correction_groups();
drop trigger if exists musicbrainz_correction_groups_delete on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_groups_delete after delete on library.local_album_musicbrainz_correction_groups
  referencing old table as removed
  for each statement execute function library.count_musicbrainz_correction_groups();
drop trigger if exists musicbrainz_correction_groups_update on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_groups_update after update on library.local_album_musicbrainz_correction_groups
  referencing old table as removed new table as added
  for each statement execute function library.count_musicbrainz_correction_groups();

-- Flat's order within one state and kind. A page reads the first rows of each wanted pair.
create index if not exists local_album_musicbrainz_correction_groups_flat_state_idx
  on library.local_album_musicbrainz_correction_groups
  (library_id, section, grouping, flat_artist, flat_title, album_key collate "C", leaves_at)
  where left(section, 6) = 'state_';

-- A change whose last write left the file as it was, named by its change as its decision is, and why. The next write
-- that saves it removes the row.
create table if not exists library.local_album_musicbrainz_correction_failures (
  library_id bigint not null,
  album_key text not null,
  field text not null,
  disc_number integer not null,
  track_number integer not null,
  current_value text not null,
  proposed_value text not null,
  reason text not null check (char_length(reason) between 1 and 1024),
  failed_at timestamptz not null,
  primary key (library_id, album_key, field, disc_number, track_number, current_value, proposed_value),
  constraint local_album_musicbrainz_correction_failures_album_fkey
    foreign key (library_id, album_key) references library.local_albums (library_id, album_key)
    on update cascade on delete cascade
);
comment on table library.local_album_musicbrainz_correction_failures is
  'Changes of the Edits Queue whose last write left the file as it was, and why.';

-- The same of a loose track's change.
alter table library.local_track_musicbrainz_corrections add column if not exists write_failed_at timestamptz;

-- An Approve all or Undo all of a filtered queue: the stored states and the kinds it covers, null for all of them, and
-- the states whose changes it covers also after they left the queue.
alter table library.musicbrainz_correction_decision_runs
  add column if not exists states text[],
  add column if not exists states_left text[] not null default '{}',
  add column if not exists kinds text[];

revoke all on table library.local_album_musicbrainz_correction_failures from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.local_album_musicbrainz_correction_failures to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.local_album_musicbrainz_correction_failures to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.local_album_musicbrainz_correction_failures
      to album_haven_migrator;
  end if;
end
$privileges$;
