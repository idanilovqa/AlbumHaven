-- depends on: 0774_add_edits_queue_search_text.sql
-- MusicBrainz Delivery 2: a tag change that Write to files wrote stays in the Edits Queue as "Written" for the days
-- every finished change stays, with Undo (the file and the app show the old value again) and "Undo write" (the file
-- alone, and the change waits for approval again).
--
-- replaced_file_changes: the finished changes the queue lists beside the compared ones. Until now splits and
-- conversions; from now on also the tag changes a write wrote, each naming that write (undo_ref) and holding what its
-- queue row was found and grouped by. A background pass removes these once they left the queue; the write's own
-- record stays for its Undo in Log History.
--
-- musicbrainz_write_rows: the files (by track) and the tags each change was written into, so that one change goes back
-- alone, and when it did.
--
-- The decision 'held': its write was taken back. The change waits, and nothing writes it until it is approved.
--
-- No stored row changes: a write made before this keeps its Undo in Log History and has no row in the queue.
alter table library.local_album_musicbrainz_correction_decisions
  drop constraint if exists local_album_musicbrainz_correction_decisions_decision_check,
  add constraint local_album_musicbrainz_correction_decisions_decision_check
    check (decision in ('undone', 'skipped', 'approved', 'held')) not valid;
alter table library.local_album_musicbrainz_correction_decisions
  validate constraint local_album_musicbrainz_correction_decisions_decision_check;

alter table library.replaced_file_changes
  drop constraint if exists replaced_file_changes_kind_check,
  add column if not exists undo_ref text,
  add column if not exists mode text,
  add column if not exists extra boolean not null default false,
  add column if not exists joined_kind text,
  add column if not exists local_track_id bigint,
  add constraint replaced_file_changes_kind_check
    check (undo_ref is not null or kind in ('one_file_split', 'files_convert')) not valid;
alter table library.replaced_file_changes validate constraint replaced_file_changes_kind_check;
comment on table library.replaced_file_changes is
  'Finished changes of the Edits Queue: splits and conversions with what became of their old files, and written tags.';
comment on column library.replaced_file_changes.undo_ref is
  'The tag write that wrote the change, as its Log History entry names it; null for a split or conversion.';
create index if not exists replaced_file_changes_written_leaving_idx
  on library.replaced_file_changes (leaves_at) where undo_ref is not null;

alter table library.musicbrainz_write_rows
  add column if not exists track_ids bigint[],
  add column if not exists tags text[],
  add column if not exists undone_at timestamptz;
comment on column library.musicbrainz_write_rows.track_ids is
  'The tracks whose files the change was written into; null for a write recorded before, undone only as a whole.';
