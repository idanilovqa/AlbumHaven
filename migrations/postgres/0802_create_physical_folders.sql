-- Folders of the physical collection: one user's named groups of records, mirrored with Discogs folders.
-- A copy with no folder sits in Discogs' "Uncategorized" (folder 1). A folder made in the app gets its
-- Discogs id when the first record is sent into it; a folder read from Discogs has it from the start.
-- app.physical_copies.discogs_folder_id stays the folder the copy is in on Discogs right now.
-- Rollback: alter table app.physical_copies drop column folder_id; drop table app.physical_folders;
--   restore discogs_outbox_action_check without 'move_copy'.
create table if not exists app.physical_folders (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  name text not null,
  discogs_folder_id bigint,
  created_at timestamptz not null default now(),
  constraint physical_folders_name_check check (btrim(name) <> '' and char_length(name) <= 100)
);

create unique index if not exists physical_folders_account_name_idx
  on app.physical_folders (account_id, lower(name));
create unique index if not exists physical_folders_account_discogs_idx
  on app.physical_folders (account_id, discogs_folder_id) where discogs_folder_id is not null;

alter table app.physical_copies
  add column if not exists folder_id bigint references app.physical_folders(id) on delete set null;
create index if not exists physical_copies_account_folder_idx
  on app.physical_copies (account_id, folder_id, added_at desc, id desc) where folder_id is not null;

alter table integration.discogs_outbox drop constraint if exists discogs_outbox_action_check;
alter table integration.discogs_outbox add constraint discogs_outbox_action_check
  check (action in ('add_copy', 'update_copy', 'move_copy', 'remove_copy', 'add_want', 'remove_want'));

do $$
declare
  writer text;
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    execute 'grant select on table app.physical_folders to album_haven_readonly';
  end if;
  foreach writer in array array['album_haven_app', 'album_haven_migrator'] loop
    if exists (select 1 from pg_roles where rolname = writer) then
      execute format('grant select, insert, update, delete on table app.physical_folders to %I', writer);
      execute format('grant usage, select on sequence app.physical_folders_id_seq to %I', writer);
    end if;
  end loop;
end $$;
