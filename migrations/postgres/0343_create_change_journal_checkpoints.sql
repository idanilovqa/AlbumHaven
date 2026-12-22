-- Additive: where the library watcher's catch-up last read each NTFS volume's change journal,
-- and the owner's switch for automatic watcher recovery. A checkpoint row is written by one upsert
-- after the changes up to it were reconciled; a missing row means the catch-up has not read that
-- volume yet. The settings row is absent until the owner saves the switch, and absent means on.
-- Rows hold no derived library data. Rollback leaves both tables unused.
create table if not exists library.change_journal_checkpoints (
  library_id bigint not null references library.libraries(id) on delete cascade,
  volume_key text not null,
  journal_id numeric(20, 0) not null,
  next_usn bigint not null,
  updated_at timestamptz not null default now(),
  primary key (library_id, volume_key),
  constraint change_journal_checkpoints_volume_check check (volume_key ~ '^[A-Z]:$'),
  constraint change_journal_checkpoints_usn_check check (journal_id >= 0 and next_usn >= 0)
);

create table if not exists app.library_watch_recovery_settings (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  automatic_recovery boolean not null,
  updated_at timestamptz not null default now()
);

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.change_journal_checkpoints to album_haven_app;
    grant select, insert, update, delete on app.library_watch_recovery_settings to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.change_journal_checkpoints to album_haven_readonly;
    grant select on app.library_watch_recovery_settings to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.change_journal_checkpoints to album_haven_migrator;
    grant all privileges on app.library_watch_recovery_settings to album_haven_migrator;
  end if;
end $$;
