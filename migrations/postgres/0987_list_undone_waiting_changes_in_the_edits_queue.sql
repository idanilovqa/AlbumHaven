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
where left(undone.section, 6) = 'state_' and undone.section = 'state_undone_waited'
  and undone.leaves_at > now() and undone.leaves_at < 'infinity'
on conflict (library_id, album_key, section, grouping, leaves_at) do nothing;
