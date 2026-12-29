-- depends on: 0793_album_top_order.sql
-- How an Album Top is shown: its position numbers on the covers, the dark shade behind numbers on covers, and its
-- albums under their artists when it is sorted by artist. Existing tops look as they did.
-- `own_place` keeps an entry's place in the order its owner last arranged by hand, so that order can be taken again
-- after sorting; `arranged` says that there is one. A top that is in its owner's order now keeps it.
-- `plays` is how often its owner played an entry's album, null when that is to be counted.
-- `cover_track_ids` are the entries whose albums its owner has played most, for its square of covers; null when
-- they are to be chosen anew, as the account's Album Tops are next listed.
-- Rollback: alter table app.saved_lists drop column if exists positions_on_cover, drop column if exists shade_positions,
--   drop column if exists group_artists,
--   drop column if exists cover_track_ids, drop column if exists arranged;
--   alter table app.saved_list_items drop column if exists own_place, drop column if exists plays;
alter table app.saved_lists
  add column if not exists positions_on_cover boolean not null default false,
  add column if not exists shade_positions boolean not null default true,
  add column if not exists group_artists boolean not null default false,
  add column if not exists cover_track_ids bigint[],
  add column if not exists arranged boolean not null default false;
alter table app.saved_list_items
  add column if not exists own_place integer,
  add column if not exists plays bigint;

update app.saved_list_items items set own_place = items.place
from app.saved_lists lists where lists.id = items.list_id and lists.album_order = 'custom' and items.own_place is null;
update app.saved_lists set arranged = true where album_order = 'custom' and not arranged;
