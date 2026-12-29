-- depends on: 0950_store_the_flat_order_of_the_edits_queue.sql
-- MusicBrainz Delivery 2: the Edits Queue is filtered by state and by kind.
--
-- Beside its listed groups each album stores how many of its changes stand in each state, a group per state and kind.
-- Every change is in exactly one of them, so several states together are a sum. Their totals follow by triggers as
-- every group's do (0768, below once per statement), in a table of their own. The states are finer than what the
-- filter names:
--   state_pending          waits for approval
--   state_approved         approved, Write to files writes it
--   state_approved_shown   approved, shown in the app only
--   state_applied          applied by itself, written where the library writes automatic changes
--   state_chosen           applied by itself and approved, Write to files writes it
--   state_applied_shown    applied, shown in the app only
--   state_written          written
--   state_undone           undone, listed with the applied ones
--   state_undone_waited    undone while it waited for approval: only the filter lists it
--   state_held             its write was taken back and it waits again. Nothing stores it yet: "Undo write" of a
--                          written change will, with the record of a write run; the name is kept for it here so
--                          that this check is not rewritten then
--   state_failed_approved, state_failed_applied, state_failed_chosen
--                          as the ones above, but the last write left the file as it was
-- A change that has left the queue and that Write to files still writes stays counted, under its state's own section
-- for those (state_left_approved, …) and as leaving at '-infinity'.
--
-- The groups stored before this take their states from the app's one-time fill, a batch at a time; its run row (0456)
-- is its progress, and the filter works only once that run is complete. No stored group is changed here.
--
-- What this migration does change, in its one transaction and so with the app stopped:
--   * it reads the stored groups once, to check their sections (below);
--   * it rewrites the loose tracks' table of changes once, to add their stored state, and takes two new indexes for
--     the two that ordered its pages, under an exclusive lock that
--     holds back every read and write of that table until the migration ends;
--   * it fills the loose changes' totals once, from that table.

alter table library.local_album_musicbrainz_correction_groups
  drop constraint if exists local_album_musicbrainz_correction_groups_section_check,
  add constraint local_album_musicbrainz_correction_groups_section_check
    check (section in ('applied', 'review', 'needed', 'write',
      'state_pending', 'state_approved', 'state_approved_shown', 'state_applied', 'state_chosen', 'state_applied_shown',
      'state_written', 'state_undone', 'state_undone_waited', 'state_held',
      'state_failed_approved', 'state_failed_applied', 'state_failed_chosen',
      -- One of these that left the queue and is still to be written: stored apart, so a read of the listed ones
      -- never meets it.
      'state_left_approved', 'state_left_chosen', 'state_left_failed_approved', 'state_left_failed_chosen',
      'state_left_applied', 'state_left_failed_applied')) not valid;
-- Checked in a statement of its own, which reads the stored groups once. Run alone it would hold back no write; in
-- this file's transaction the lock the statement above took on the table stays until the end.
alter table library.local_album_musicbrainz_correction_groups
  validate constraint local_album_musicbrainz_correction_groups_section_check;

-- The states' totals, apart from the sections': a read of the queue, or a decision, meets no total that only the filter
-- needs. A change adds rows to them, and the background refresh folds these.
create table if not exists library.musicbrainz_correction_state_counts (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  section text not null,
  grouping text not null,
  leaves_at timestamptz not null,
  album_count bigint not null,
  row_count bigint not null
);
comment on table library.musicbrainz_correction_state_counts is
  'How many changes of the Edits Queue stand in each stored state, by kind: a total is the sum of its rows.';
create index if not exists musicbrainz_correction_state_counts_leaves_idx
  on library.musicbrainz_correction_state_counts (library_id, section, grouping, leaves_at);

-- The totals follow stored and removed groups once per statement and not once per row: a change of many albums, each
-- with the groups above besides its own, adds one row to each total it moves.
create or replace function library.count_musicbrainz_correction_groups()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_OP = 'INSERT' then
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, sum(album_count), sum(row_count) from added
    where left(section, 6) <> 'state_' group by library_id, section, grouping, leaves_at;
    insert into library.musicbrainz_correction_state_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, sum(album_count), sum(row_count) from added
    where left(section, 6) = 'state_' group by library_id, section, grouping, leaves_at;
  else
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, -sum(album_count), -sum(row_count) from removed
    where left(section, 6) <> 'state_' group by library_id, section, grouping, leaves_at;
    insert into library.musicbrainz_correction_state_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, -sum(album_count), -sum(row_count) from removed
    where left(section, 6) = 'state_' group by library_id, section, grouping, leaves_at;
  end if;
  return null;
end;
$$;
revoke all on function library.count_musicbrainz_correction_groups() from public;

-- A state's group whose counts change, as 0768's trigger counts a section's.
create or replace function library.count_musicbrainz_correction_state()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_state_counts
    (library_id, section, grouping, leaves_at, album_count, row_count)
  values (old.library_id, old.section, old.grouping, old.leaves_at, -old.album_count, -old.row_count),
         (new.library_id, new.section, new.grouping, new.leaves_at, new.album_count, new.row_count);
  return null;
end;
$$;
revoke all on function library.count_musicbrainz_correction_state() from public;

drop trigger if exists musicbrainz_correction_group_change on library.local_album_musicbrainz_correction_groups;
drop trigger if exists musicbrainz_correction_groups_insert on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_groups_insert after insert on library.local_album_musicbrainz_correction_groups
  referencing new table as added
  for each statement execute function library.count_musicbrainz_correction_groups();
drop trigger if exists musicbrainz_correction_groups_delete on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_groups_delete after delete on library.local_album_musicbrainz_correction_groups
  referencing old table as removed
  for each statement execute function library.count_musicbrainz_correction_groups();
-- A group whose counts change keeps 0768's trigger, a state's has its own. A save that gives an album another key, and
-- with it only its groups' key, fires neither.
drop trigger if exists musicbrainz_correction_group_recount on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_group_recount
  after update of row_count, album_count on library.local_album_musicbrainz_correction_groups
  for each row when (left(new.section, 6) <> 'state_'
                     and (old.row_count, old.album_count) is distinct from (new.row_count, new.album_count))
  execute function library.count_musicbrainz_correction_group();
drop trigger if exists musicbrainz_correction_state_recount on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_state_recount
  after update of row_count, album_count on library.local_album_musicbrainz_correction_groups
  for each row when (left(new.section, 6) = 'state_'
                     and (old.row_count, old.album_count) is distinct from (new.row_count, new.album_count))
  execute function library.count_musicbrainz_correction_state();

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

-- A loose track's change keeps its stored state in a column of its own, so a page takes its rows by index. It is a short
-- key, a letter for each thing the state is read from: (c)ertain or (r)eview; the decision, (a)pproved or (u)ndone;
-- (w)ritten; (f)ailed, its last write; (l)eft the queue, once the background refresh has marked the row (leaves_at
-- '-infinity'). A dash stands for none.
-- Two indexes begin with the key and take the place of the two that ordered the queue (0939) and Flat (0950), which are
-- dropped first: a page reads the next tracks of each key it lists.
-- Adding a stored generated column rewrites this one table once, under an exclusive lock that holds back its reads
-- and writes until this migration ends: one row for each proposed change of a loose track (a track has at most four),
-- and its indexes are built again.
drop index if exists library.local_track_musicbrainz_corrections_queue_idx;
drop index if exists library.local_track_musicbrainz_corrections_flat_idx;
alter table library.local_track_musicbrainz_corrections
  add column if not exists state_key text collate "C" generated always as (
    left(state, 1) || coalesce(left(decision, 1), '-')
      || case when written_at is null then '-' else 'w' end
      || case when write_failed_at is null then '-' else 'f' end
      || case when leaves_at = '-infinity' then 'l' else '-' end) stored;
create index if not exists local_track_musicbrainz_corrections_state_idx
  on library.local_track_musicbrainz_corrections (library_id, queue_section, state_key, sort_title, track_id, field);
create index if not exists local_track_musicbrainz_corrections_flat_state_idx
  on library.local_track_musicbrainz_corrections
  (library_id, state_key, flat_artist, flat_title, (('loose-track:' || track_id::text) collate "C"), track_id, leaves_at);
-- The changes whose hour to leave the queue has come and that the refresh has still to mark: empty between refreshes.
create index if not exists local_track_musicbrainz_corrections_leaving_idx
  on library.local_track_musicbrainz_corrections (leaves_at)
  where leaves_at > '-infinity' and leaves_at < 'infinity';

-- The section the states' totals count a key under: the same states as an album's changes; for one that left the queue
-- its state's section of those still to be written, or 'state_gone' where nothing lists it any more. It takes no
-- settings of its own, so that a statement takes it in instead of calling it for each row.
create or replace function library.loose_track_state(state_key text)
returns text language sql immutable parallel safe as $$
  select case
    when substr(state_key, 5, 1) = 'l' then
      case when substr(state_key, 2, 1) = 'u' or substr(state_key, 3, 1) = 'w' or left(state_key, 2) = 'r-' then 'state_gone'
           else 'state_left_' || case when substr(state_key, 4, 1) = 'f' then 'failed_' else '' end
             || case when substr(state_key, 2, 1) = '-' then 'applied' when left(state_key, 1) = 'c' then 'chosen'
                     else 'approved' end end
    when substr(state_key, 2, 1) = 'u' then 'state_undone'
    when substr(state_key, 3, 1) = 'w' then 'state_written'
    when left(state_key, 2) = 'r-' then 'state_pending'
    else 'state_' || case when substr(state_key, 4, 1) = 'f' then 'failed_' else '' end
      || case when substr(state_key, 2, 1) = '-' then 'applied' when left(state_key, 1) = 'c' then 'chosen'
              else 'approved' end end
$$;

-- Their totals stand in the states' totals, as the kind 'loose_track'. Each change that comes, goes or moves to another
-- state or leaving hour adds its rows there, whatever statement did it (a cascade from its track or its match too), and
-- two writers of one change can never leave a total wrong: each row tells of itself. The triggers' WHEN is the whole
-- gate: a row that keeps its state and its hour (a save that finds the same match, a change of its sort names) calls
-- no function.
-- A statement that decides many changes counts them itself, once, and says so in its transaction's setting: only then
-- do its updates pass this trigger. One that forgets the setting is counted here, a row at a time.
create or replace function library.count_loose_track_correction_states()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_state_counts
    (library_id, section, grouping, leaves_at, album_count, row_count)
  select changed.library_id, library.loose_track_state(changed.state_key), 'loose_track', changed.leaves_at,
         changed.moved, changed.moved
  from (values (old.library_id, old.state_key, old.leaves_at, -1), (new.library_id, new.state_key, new.leaves_at, 1))
    as changed(library_id, state_key, leaves_at, moved)
  -- An inserted row has no old one, a deleted one no new one.
  where changed.library_id is not null and library.loose_track_state(changed.state_key) <> 'state_gone';
  return null;
end;
$$;
revoke all on function library.count_loose_track_correction_states() from public;
drop trigger if exists loose_track_correction_states_insert on library.local_track_musicbrainz_corrections;
create trigger loose_track_correction_states_insert after insert on library.local_track_musicbrainz_corrections
  for each row execute function library.count_loose_track_correction_states();
drop trigger if exists loose_track_correction_states_delete on library.local_track_musicbrainz_corrections;
create trigger loose_track_correction_states_delete after delete on library.local_track_musicbrainz_corrections
  for each row execute function library.count_loose_track_correction_states();
drop trigger if exists loose_track_correction_states_update on library.local_track_musicbrainz_corrections;
create trigger loose_track_correction_states_update after update on library.local_track_musicbrainz_corrections
  for each row when ((old.state_key is distinct from new.state_key or old.leaves_at is distinct from new.leaves_at)
                     and current_setting('album_haven.loose_counts', true) is distinct from 'statement')
  execute function library.count_loose_track_correction_states();

-- The totals of the changes stored before, from the table this migration has just rewritten and in its transaction, so
-- that no change is counted twice or missed: one pass over that table, never repeated.
insert into library.musicbrainz_correction_state_counts (library_id, section, grouping, leaves_at, album_count, row_count)
select library_id, library.loose_track_state(state_key), 'loose_track', leaves_at, count(*), count(*)
from library.local_track_musicbrainz_corrections
where library.loose_track_state(state_key) <> 'state_gone'
  and not exists (select 1 from library.musicbrainz_correction_state_counts where grouping = 'loose_track')
group by library_id, library.loose_track_state(state_key), leaves_at;

-- An Approve all or Undo all of a filtered queue: the stored states and the kinds it covers, null for all of them, and
-- the states whose changes it covers also after they left the queue.
alter table library.musicbrainz_correction_decision_runs
  add column if not exists states text[],
  add column if not exists states_left text[] not null default '{}',
  add column if not exists kinds text[];

revoke all on table library.local_album_musicbrainz_correction_failures,
  library.musicbrainz_correction_state_counts from public;
revoke all on sequence library.musicbrainz_correction_state_counts_id_seq from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.local_album_musicbrainz_correction_failures to album_haven_app;
    grant select, insert, delete on table library.musicbrainz_correction_state_counts to album_haven_app;
    grant usage, select on sequence library.musicbrainz_correction_state_counts_id_seq to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.local_album_musicbrainz_correction_failures,
      library.musicbrainz_correction_state_counts to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.local_album_musicbrainz_correction_failures,
      library.musicbrainz_correction_state_counts to album_haven_migrator;
    grant usage, select on sequence library.musicbrainz_correction_state_counts_id_seq to album_haven_migrator;
  end if;
end
$privileges$;
