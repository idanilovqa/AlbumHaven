-- depends on: 0752_playlists_and_album_tops.sql
-- Each artist's name in the one spelling the song matcher compares (accents, punctuation, "The" and script aside), so
-- an imported playlist looks its artists up by key instead of reading every artist of the library. The app writes
-- `spelled`; it is null for a new or renamed artist until the next import. A change of the matcher's
-- `artist_key` needs a migration that sets it to null again. No existing row changes.
-- No foreign keys: a first scan would check each new artist by reading the artists saved before it (the plan made
-- while the table was tiny). A trigger takes a deleted artist's row away instead.
-- Rollback: drop trigger if exists local_artists_spelling_insert on library.local_artists; drop trigger if exists
--   local_artists_spelling_update on library.local_artists; drop trigger if exists local_artists_spelling_delete
--   on library.local_artists; drop function if exists library.mark_artist_spelling(), library.drop_artist_spellings();
--   drop table if exists library.local_artist_spellings;
create table if not exists library.local_artist_spellings (
  artist_id bigint primary key,
  library_id bigint not null,
  name text not null,
  spelled text
);

create index if not exists local_artist_spellings_spelled_idx
  on library.local_artist_spellings (library_id, spelled) where spelled is not null;
create index if not exists local_artist_spellings_waiting_idx
  on library.local_artist_spellings (library_id, artist_id) where spelled is null;

create or replace function library.mark_artist_spelling()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
  insert into library.local_artist_spellings (artist_id, library_id, name)
  values (new.id, new.library_id, new.name)
  on conflict (artist_id) do update set library_id = excluded.library_id, name = excluded.name, spelled = null;
  return null;
end;
$$;

drop trigger if exists local_artists_spelling_insert on library.local_artists;
create trigger local_artists_spelling_insert after insert on library.local_artists
  for each row execute function library.mark_artist_spelling();

drop trigger if exists local_artists_spelling_update on library.local_artists;
create trigger local_artists_spelling_update after update of name, library_id on library.local_artists
  for each row when (old.name is distinct from new.name or old.library_id is distinct from new.library_id)
  execute function library.mark_artist_spelling();

create or replace function library.drop_artist_spellings()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
  delete from library.local_artist_spellings kept using gone where kept.artist_id = gone.id;
  return null;
end;
$$;

drop trigger if exists local_artists_spelling_delete on library.local_artists;
create trigger local_artists_spelling_delete after delete on library.local_artists
  referencing old table as gone for each statement execute function library.drop_artist_spellings();

insert into library.local_artist_spellings (artist_id, library_id, name)
select id, library_id, name from library.local_artists
on conflict (artist_id) do nothing;

revoke all on library.local_artist_spellings from public;
revoke all on function library.mark_artist_spelling(), library.drop_artist_spellings() from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_artist_spellings to album_haven_app;
    grant execute on function library.mark_artist_spelling(), library.drop_artist_spellings() to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on library.local_artist_spellings to album_haven_migrator;
    grant execute on function library.mark_artist_spelling(), library.drop_artist_spellings() to album_haven_migrator;
  end if;
end
$$;
