-- depends on: 0961_store_the_edits_queue_by_state.sql
-- MusicBrainz Delivery 2: a kind's heading in the Edits Queue counts each album once.
--
-- An album whose changes of a kind partly wait for approval and partly are applied has a group in each section, and the
-- heading added the two. It now keeps one more group, in the section 'both', counted by the same triggers (0961) into
-- one more stored total, which the heading takes off.
--
-- Only the allowed sections change here. The albums stored before take that group from the app's one-time fill, a batch
-- at a time; until its run (0456) is complete the heading counts as it did. No stored group is changed here.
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
