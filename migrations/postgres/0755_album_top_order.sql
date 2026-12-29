-- depends on: 0754_album_top_playing_time.sql
-- An Album Top's own order, its position numbers, and loading new albums of its artists. Existing tops keep the
-- order they have ('original'); no entry is added, removed or moved.
-- Rollback: drop table if exists app.saved_list_left_out; drop index if exists app.saved_list_items_place_idx;
--   alter table app.saved_list_items drop column if exists place; alter table app.saved_lists drop column if exists
--   album_order, drop column if exists show_positions, drop column if exists load_new_albums, drop column if exists
--   loads_since; delete from ops.background_jobs where kind = 'album_tops.follow_library';

-- album_order: 'original' is the order albums were added in, 'custom' the owner's own arrangement.
-- loads_since: albums first seen after this are loaded; set when loading is turned on.
alter table app.saved_lists
  add column if not exists album_order text not null default 'original'
    check (album_order in ('original', 'year', 'artist', 'custom')),
  add column if not exists show_positions boolean not null default true,
  add column if not exists load_new_albums boolean not null default false,
  add column if not exists loads_since timestamptz;

-- Where an Album Top's entry stands in the order shown; `position` keeps the order it was added in. Places may have
-- gaps: the number a reader sees is counted. A playlist's entries have none.
alter table app.saved_list_items add column if not exists place integer;

update app.saved_list_items items set place = items.position
from app.saved_lists lists where lists.id = items.list_id and lists.kind = 'album_top' and items.place is null;

create index if not exists saved_list_items_place_idx on app.saved_list_items (list_id, place) where place is not null;

-- Albums the owner took out of a top, by name: they are not loaded back on their own.
create table if not exists app.saved_list_left_out (
  list_id bigint not null references app.saved_lists(id) on delete cascade,
  artist text not null,
  album text not null,
  primary key (list_id, artist, album)
);

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on app.saved_list_left_out to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    revoke all on app.saved_list_left_out from album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on app.saved_list_left_out to album_haven_migrator;
  end if;
end
$$;
