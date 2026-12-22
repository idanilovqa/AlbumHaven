-- Additive: albums of one folder that the app shows as the discs of one album while their tags
-- still say otherwise (MusicBrainz Delivery 2, album grouping). One row per album of such a set;
-- target_album_key names the set by the album shown as disc 1. Rows are written only by the
-- grouping refresh that Edits Queue calls in the transaction changing a disc-split item, and the
-- several-albums-in-one-folder rule reads them per album key. No rows are written at migration
-- time and nothing is inferred from existing data. Rollback leaves the table unused.
create table if not exists library.album_disc_split_displays (
  library_id bigint not null,
  album_key text not null,
  target_album_key text not null,
  -- The Edits Queue item that shows this set; a plain value, so this table depends on no queue table.
  item_id bigint not null,
  disc_number integer not null,
  disc_total integer not null,
  display_title text not null,
  display_album_artist text,
  updated_at timestamptz not null default now(),
  primary key (library_id, album_key),
  constraint album_disc_split_displays_album_fkey foreign key (library_id, album_key)
    references library.local_albums (library_id, album_key) on update cascade on delete cascade,
  constraint album_disc_split_displays_target_fkey foreign key (library_id, target_album_key)
    references library.local_albums (library_id, album_key) on update cascade on delete cascade,
  constraint album_disc_split_displays_disc_check check (disc_number > 0 and disc_total >= disc_number),
  constraint album_disc_split_displays_title_check check (btrim(display_title) <> '')
);

create index if not exists album_disc_split_displays_target_idx
  on library.album_disc_split_displays (library_id, target_album_key);

comment on table library.album_disc_split_displays is
  'Albums shown as discs of one album before their tags say so; display data only, never written to media.';

revoke all on table library.album_disc_split_displays from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.album_disc_split_displays to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.album_disc_split_displays to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.album_disc_split_displays to album_haven_migrator;
  end if;
end $$;
