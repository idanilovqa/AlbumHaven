-- depends on: 0961_store_the_edits_queue_by_state.sql
-- MusicBrainz Delivery 2: a change undone while it waited for approval stays listed in the Edits Queue.
--
-- Such a change used to leave the queue's sections at once; only the filter's "Undone" listed it, from its state's
-- group (state_undone_waited, 0961). It now stays where it was, under the waiting changes, as an undone row with its
-- Redo, for the seven days every undone change stays (0768). The app stores that group with each album it stores.
--
-- For the albums stored before, this adds the missing group once: for each stored state_undone_waited group that is
-- still listed, a group of the waiting section with the same kind, names, count and hour to leave. Only those groups
-- are read, by 0961's index of the states, and only their albums get a row; no other album is read or stored anew.
-- The loose tracks' changes follow below, in their own table.
-- The sections' totals follow by their triggers (0768, 0961). An album names its kind once: by a waiting group of that
-- kind where it has one (those never leave, so they are the last), else by the last of its undone ones to leave.
insert into library.local_album_musicbrainz_correction_groups as groups
  (library_id, album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, leaves_at, album_count)
select undone.library_id, undone.album_key, 'review', undone.grouping, undone.sort_title, undone.flat_artist,
       undone.flat_title, undone.row_count, undone.leaves_at,
       (undone.leaves_at = max(undone.leaves_at) over (
          partition by undone.library_id, undone.album_key, undone.grouping)
        and not exists (
          select 1 from library.local_album_musicbrainz_correction_groups waiting
          where waiting.library_id = undone.library_id and waiting.album_key = undone.album_key
            and waiting.section = 'review' and waiting.grouping = undone.grouping
            and waiting.leaves_at > undone.leaves_at))::integer::smallint
from library.local_album_musicbrainz_correction_groups undone
-- The first condition is the one 0961's index of the state groups is built on: with it only those groups are read.
where left(undone.section, 6) = 'state_' and undone.section = 'state_undone_waited'
  and undone.leaves_at > now() and undone.leaves_at < 'infinity'
on conflict (library_id, album_key, section, grouping, leaves_at) do nothing;

-- A loose track's change follows the same rule: undone while it waited (not certain, never written), it stays under
-- the waiting changes. Its section is a stored column worked out from its own values (0939), so the new rule rewrites
-- this one table once and builds its indexes again, under an exclusive lock that holds back its reads and writes until
-- this migration ends: one row for each proposed change of a loose track, as 0961 did.
alter table library.local_track_musicbrainz_corrections
  alter column queue_section set expression as (
    case when written_at is not null or state = 'certain' then 'applied' else 'review' end);

-- The state the totals count such a change under (0961's function, with the one new answer).
create or replace function library.loose_track_state(state_key text)
returns text language sql immutable parallel safe as $$
  select case
    when substr(state_key, 5, 1) = 'l' then
      case when substr(state_key, 2, 1) = 'u' or substr(state_key, 3, 1) = 'w' or left(state_key, 2) = 'r-' then 'state_gone'
           else 'state_left_' || case when substr(state_key, 4, 1) = 'f' then 'failed_' else '' end
             || case when substr(state_key, 2, 1) = '-' then 'applied' when left(state_key, 1) = 'c' then 'chosen'
                     else 'approved' end end
    when left(state_key, 3) = 'ru-' then 'state_undone_waited'
    when substr(state_key, 2, 1) = 'u' then 'state_undone'
    when substr(state_key, 3, 1) = 'w' then 'state_written'
    when left(state_key, 2) = 'r-' then 'state_pending'
    else 'state_' || case when substr(state_key, 4, 1) = 'f' then 'failed_' else '' end
      || case when substr(state_key, 2, 1) = '-' then 'applied' when left(state_key, 1) = 'c' then 'chosen'
              else 'approved' end end
$$;

-- The totals of the changes stored before move with it: what stood under "undone" for such a change stands under its
-- own state. One pass over the loose tracks' changes, in this migration's transaction and so never repeated; the
-- background refresh folds the added rows as it does every change's.
insert into library.musicbrainz_correction_state_counts (library_id, section, grouping, leaves_at, album_count, row_count)
select changes.library_id, moved.section, 'loose_track', changes.leaves_at, moved.sign * count(*), moved.sign * count(*)
from library.local_track_musicbrainz_corrections changes
cross join (values ('state_undone', -1), ('state_undone_waited', 1)) as moved(section, sign)
where left(changes.state_key, 3) = 'ru-' and right(changes.state_key, 1) = '-'
group by changes.library_id, moved.section, moved.sign, changes.leaves_at;
