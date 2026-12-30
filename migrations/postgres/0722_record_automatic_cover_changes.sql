-- depends on: 0713_replace_wrong_covers.sql
-- MusicBrainz Delivery 9: every cover the app changes by itself for a certain problem is recorded: one row per change,
-- written in the transaction that keeps the replaced cover for Undo. Additive only: a new table, a trigger of its own
-- on library.album_cover_states, no change to a cover, a selection or an existing row. Rollback: drop the trigger, its
-- function and the table.
--
-- The rows are history and are not pruned. Each is of bounded width: short texts and paths, no jsonb. Undo is offered
-- for seven days from changed_at (the readers compute it); after that the row is listed as applied, without Undo.
create table if not exists library.album_cover_changes (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null references library.local_albums(id) on delete cascade,
  -- 'own_from_folder': an image file of the album's folder that is its certain release's own front was selected as
  -- it is. 'own_from_release': that front was downloaded and written as the album's cover. 'recorded_later': a cover
  -- the check put in for another one whose change had no row, recorded when the album was next looked at; what it
  -- showed before is the kept file, and changed_at is the time of the record.
  -- 'wrong_by_answer': a cover the paid look called wrong gave way to one that is proven the album's.
  -- 'better_copy': a cover the app put in gave way to a larger copy of the same picture.
  -- 'put_in': the album had no cover and got one. Nothing gave way, so no file is kept: Undo is the choice of no cover.
  kind text not null check (kind in ('own_from_folder', 'own_from_release', 'recorded_later', 'wrong_by_answer', 'better_copy', 'put_in')),
  reason text not null check (char_length(reason) between 1 and 600),
  changed_at timestamptz not null default now(),
  -- The cover the album showed, as its row had it: a linked cover has no path.
  previous_cover_path text check (char_length(previous_cover_path) between 1 and 4096),
  previous_cover_revision text check (char_length(previous_cover_revision) between 1 and 128),
  previous_cover_origin text check (char_length(previous_cover_origin) between 1 and 32),
  -- The file that keeps the old picture: what Undo selects (library.album_cover_states.replaced_cover_path).
  kept_cover_path text check (char_length(kept_cover_path) between 1 and 4096),
  new_cover_path text not null check (char_length(new_cover_path) between 1 and 4096),
  new_cover_width integer check (new_cover_width > 0),
  new_cover_height integer check (new_cover_height > 0),
  -- The user's own choice took the changed cover's place, and how: 'undone', the cover the album had was chosen again
  -- (Undo in Cover Look Up is that choice), or none again where it had none; 'replaced_by_user', another cover was chosen in the app.
  ended_at timestamptz,
  ended_as text check (ended_as in ('undone', 'replaced_by_user')),
  check ((ended_at is null) = (ended_as is null)),
  check ((kind = 'put_in') = (kept_cover_path is null))
);
-- An album's last change, by its key:
create index if not exists album_cover_changes_album_idx on library.album_cover_changes (album_id, id desc);
-- The list of one library's applied changes, newest first, is a keyset page of this index:
create index if not exists album_cover_changes_library_idx on library.album_cover_changes (library_id, id desc);

-- A cover chosen in the app ends what was kept for Undo (0713's keep_album_cover_state): the album's last change is
-- stamped in the same transaction, by what the album shows then (its row, by its key). One keyed update per choice.
-- Paths are compared as the file systems the app runs on name one file: whatever the case and the separator.
-- 'undone' is the kept file with the picture it kept: a cover the user downloads takes the name cover.jpg, which may
-- be the kept file's, so the album's cover revision must be the one the change replaced. A change that recorded no
-- revision ('recorded_later') is told by the path alone. A cover put in where there was none is undone by no cover.
create or replace function library.stamp_ended_cover_change()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  update library.album_cover_changes changes
  set ended_at = now(),
      ended_as = case when exists (
          select 1 from library.local_albums albums
          where albums.id = new.album_id
            and case when changes.kind = 'put_in'
                  then nullif(albums.cover_path, '') is null and nullif(albums.metadata ->> 'remote_cover_url', '') is null
                else lower(replace(albums.cover_path, '\', '/')) = lower(replace(changes.kept_cover_path, '\', '/'))
                  and (changes.previous_cover_revision is null
                       or albums.metadata ->> 'cover_revision' = changes.previous_cover_revision) end)
        then 'undone' else 'replaced_by_user' end
  where changes.id = (select latest.id from library.album_cover_changes latest
                      where latest.album_id = new.album_id order by latest.id desc limit 1)
    and changes.ended_at is null
    and (changes.kept_cover_path = old.replaced_cover_path or changes.kind = 'put_in' and old.replaced_cover_path is null);
  return null;
end $$;

drop trigger if exists album_cover_states_ended_change on library.album_cover_states;
create trigger album_cover_states_ended_change
  after update of state, replaced_cover_path on library.album_cover_states
  for each row when (new.state = 'chosen' and (old.state <> 'chosen' or old.replaced_cover_path is not null and new.replaced_cover_path is null))
  execute function library.stamp_ended_cover_change();

revoke all on function library.stamp_ended_cover_change() from public;
revoke all on table library.album_cover_changes from public;
revoke all on sequence library.album_cover_changes_id_seq from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.album_cover_changes to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table library.album_cover_changes to album_haven_app;
    grant usage, select on sequence library.album_cover_changes_id_seq to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.album_cover_changes to album_haven_migrator;
    grant usage, select on sequence library.album_cover_changes_id_seq to album_haven_migrator;
  end if;
end $$;
