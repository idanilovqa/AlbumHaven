-- The second artbox holds up to three ordered covers, like the album cover (owner 2026-12-11: "Yes, up to 3
-- covers"). Each cover is one row at its position (1-3) in slot 1. An existing row is the one cover a user chose
-- in the app for that artbox, so it stays exactly that choice, at position 1; nothing is inferred or added.
-- Rollback: delete rows with position > 1, restore the (album_id, slot) primary key, then drop position.
alter table library.local_album_additional_artworks
  add column if not exists position smallint not null default 1;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'local_album_additional_artworks_position_check'
      and conrelid = 'library.local_album_additional_artworks'::regclass
  ) then
    alter table library.local_album_additional_artworks
      add constraint local_album_additional_artworks_position_check check (position between 1 and 3);
  end if;
  if exists (
    select 1 from pg_constraint
    where conrelid = 'library.local_album_additional_artworks'::regclass and contype = 'p'
      and array_length(conkey, 1) = 2
  ) then
    alter table library.local_album_additional_artworks drop constraint local_album_additional_artworks_pkey;
    alter table library.local_album_additional_artworks
      add constraint local_album_additional_artworks_pkey primary key (album_id, slot, position);
  end if;
end $$;
