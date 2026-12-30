-- depends on: 0532_record_what_discogs_lacks.sql
-- depends on: 0294_mark_loose_groups_for_problematic_index.sql
-- MusicBrainz Delivery 4: "Discogs: Missing the album" and "Discogs: Missing the edition" in the Problematic Files
-- index. A Discogs check without an edition for the files now says what it asked, the closest it saw, where it goes on
-- until every release of the title was compared, what Discogs then lacks and whether the album was edited since; and it
-- keeps the owner's word that Discogs lacks it. Additive; nothing is inferred for a stored answer, which gives no label
-- until it is made again.
alter table library.local_album_discogs_editions
  -- jsonb-bound: per album, at most a dozen texts and six releases. Null while an edition can hold the files.
  -- {"asked": [text], "seen": [{"id", "title", "artist", "year", "why"}], "compared": number,
  --  "closest": {"id", "title", "artist", "year", "differs": [text]} or null}, the closest release first.
  add column if not exists searched jsonb check (searched is null or jsonb_typeof(searched) = 'object'),
  -- jsonb-bound: per album, the ids of its own editions on Discogs, read or still to read. Null once it ended.
  -- {"tasks": [[kind, ...]], "read": [id], "listed": [master id], "linked": id, "blocked": text}
  add column if not exists search_left jsonb check (search_left is null or jsonb_typeof(search_left) = 'object'),
  -- Once everything was compared: "album", Discogs has no release of it; "edition", none it has fits the files.
  add column if not exists discogs_lacks text check (discogs_lacks in ('album', 'edition')),
  add column if not exists search_outdated boolean not null default false,
  -- The owner's word on it: the edition (so whatever Discogs lacks), or the album only.
  add column if not exists not_on_discogs text check (not_on_discogs in ('album', 'edition')),
  add column if not exists not_on_discogs_at timestamptz,
  add column if not exists not_on_discogs_by_account_id bigint references app.accounts(id) on delete set null;

-- Marks the answer's album in the writer's own transaction. A Discogs release found another way marks it already
-- (0450's triggers on the lookups and the kept releases).
create or replace function library.mark_discogs_lacks_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed record;
begin
  if tg_op = 'DELETE' then changed := old; else changed := new; end if;
  perform library.mark_problematic_album_dirty(albums.library_id, albums.id)
  from library.local_albums albums
  where albums.library_id = changed.library_id and albums.album_key = changed.album_key;
  return null;
end $$;
revoke all on function library.mark_discogs_lacks_album() from public;

drop trigger if exists discogs_lacks_insert on library.local_album_discogs_editions;
create trigger discogs_lacks_insert after insert on library.local_album_discogs_editions
  for each row when (new.discogs_lacks is not null)
  execute function library.mark_discogs_lacks_album();
drop trigger if exists discogs_lacks_update on library.local_album_discogs_editions;
create trigger discogs_lacks_update after update on library.local_album_discogs_editions
  for each row when (
    (old.discogs_lacks is not null or new.discogs_lacks is not null)
    and (old.album_key, old.searched, old.discogs_lacks, old.search_outdated, old.scorer_version, old.not_on_discogs)
        is distinct from
        (new.album_key, new.searched, new.discogs_lacks, new.search_outdated, new.scorer_version, new.not_on_discogs))
  execute function library.mark_discogs_lacks_album();
drop trigger if exists discogs_lacks_delete on library.local_album_discogs_editions;
create trigger discogs_lacks_delete after delete on library.local_album_discogs_editions
  for each row when (old.discogs_lacks is not null)
  execute function library.mark_discogs_lacks_album();
