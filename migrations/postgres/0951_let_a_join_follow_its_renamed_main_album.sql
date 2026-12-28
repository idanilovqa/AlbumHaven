-- depends on: 0484_apply_album_bonus_joins.sql
-- A bonus-only join follows its main album when that gets another title, edition or artist (album_bonus_join_apply,
-- ``follow``), so its extra disc stays a disc of the album. The record only held a hash of the main album's songs. It
-- now names:
-- - the main album's own songs, so that "all of them are on one other album" is known and not guessed. Null: not known,
--   and such a join ends when its main album is renamed, as before. A decision writes them with the hash;
-- - the main album's title when it was joined: an extra disc without a name of its own ("... (Bonus Disc)") is told by
--   it, also after the album has another title.
alter table library.album_bonus_joins add column if not exists main_track_ids bigint[];
alter table library.album_bonus_joins add column if not exists main_title text;

-- A join applied before stands under its main album's title of now (another title ended it): one album read by its key
-- for each such join. Its songs stay null here, as the hash is not one SQL can compute: the one-time pass 'bonus_joins'
-- (album_bonus_join_queue_pass, version 2) names them, by key and in batches, only where they still give that hash.
update library.album_bonus_joins joins
set main_title = main.title
from library.local_albums main
where joins.state = 'joined' and joins.applied_at is not null
  and main.library_id = joins.library_id and main.album_key = joins.main_album_key;
-- Rollback: drop both columns; a join then ends when its main album gets another title, as before.
