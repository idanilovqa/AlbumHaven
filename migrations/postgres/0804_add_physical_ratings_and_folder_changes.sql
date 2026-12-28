-- Rating of a copy (0 is not rated, 1 to 5 stars), mirrored with the rating Discogs keeps on each collection record,
-- and the queued Discogs changes for it and for renaming and deleting folders. A folder change is about no release.
-- Rollback: delete from integration.discogs_outbox where action in ('rate_copy', 'rename_folder', 'delete_folder');
--   restore discogs_outbox_action_check without them; alter table integration.discogs_outbox alter column release_id set not null;
--   alter table app.physical_copies drop column rating.
alter table app.physical_copies add column if not exists rating smallint not null default 0;
alter table app.physical_copies drop constraint if exists physical_copies_rating_check;
alter table app.physical_copies add constraint physical_copies_rating_check check (rating between 0 and 5);

alter table integration.discogs_outbox alter column release_id drop not null;
alter table integration.discogs_outbox drop constraint if exists discogs_outbox_action_check;
alter table integration.discogs_outbox add constraint discogs_outbox_action_check
  check (action in ('add_copy', 'update_copy', 'rate_copy', 'move_copy', 'remove_copy', 'add_want', 'remove_want', 'rename_folder', 'delete_folder'));
alter table integration.discogs_outbox drop constraint if exists discogs_outbox_release_check;
alter table integration.discogs_outbox add constraint discogs_outbox_release_check
  check (release_id is not null or action in ('rename_folder', 'delete_folder'));
