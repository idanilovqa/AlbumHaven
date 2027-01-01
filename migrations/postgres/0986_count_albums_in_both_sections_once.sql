-- depends on: 0961_store_the_edits_queue_by_state.sql
-- MusicBrainz Delivery 2: a kind's heading in the Edits Queue counts each album once.
--
-- An album whose changes of a kind partly wait for approval and partly are applied has a group in each section, and the
-- heading added the two. It now keeps one more group, in the section 'both', counted by the same triggers (0961) into
-- one more stored total, which the heading takes off.
--
-- The allowed sections change here, and the albums stored before take that group from the one statement at the end:
-- from their stored groups alone, it compares nothing, changes no stored group and adds a row only for an album's kind
-- that stands in both sections. It reads the groups of the two sections once (about 0.4 s for 85,000 changes in 5,500
-- albums), in this migration's transaction, so it is neither repeated nor left half done.
alter table library.local_album_musicbrainz_correction_groups
  drop constraint if exists local_album_musicbrainz_correction_groups_section_check,
  add constraint local_album_musicbrainz_correction_groups_section_check
    check (section in ('applied', 'review', 'both', 'needed', 'write',
      'state_pending', 'state_approved', 'state_approved_shown', 'state_applied', 'state_chosen', 'state_applied_shown',
      'state_written', 'state_undone', 'state_undone_waited', 'state_held',
      'state_failed_approved', 'state_failed_applied', 'state_failed_chosen',
      'state_left_approved', 'state_left_chosen', 'state_left_failed_approved', 'state_left_failed_chosen',
      'state_left_applied', 'state_left_failed_applied')) not valid;
-- Reads the stored groups once.
alter table library.local_album_musicbrainz_correction_groups
  validate constraint local_album_musicbrainz_correction_groups_section_check;

-- It leaves as soon as one of the two sections' groups does. The totals follow by the groups' triggers (0961).
-- Under the lock every writer of the groups takes, so that no album stored meanwhile is read half done.
select pg_advisory_xact_lock(hashtextextended('album-haven:musicbrainz-corrections', 0));
insert into library.local_album_musicbrainz_correction_groups
  (library_id, album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, leaves_at, album_count)
select own.library_id, own.album_key, 'both', own.grouping, max(own.sort_title), max(own.flat_artist),
       max(own.flat_title), 1,
       least(max(own.leaves_at) filter (where own.section = 'review'),
             max(own.leaves_at) filter (where own.section = 'applied')), 1
from library.local_album_musicbrainz_correction_groups own
where own.section in ('review', 'applied') and own.leaves_at > now()
group by own.library_id, own.album_key, own.grouping
having min(own.section) <> max(own.section)
on conflict do nothing;
