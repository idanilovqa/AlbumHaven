-- depends on: 0566_keep_machine_translations_of_titles.sql
-- Languages the server's owner leaves out of title translations (one row each, read by library), and the languages
-- each kept title can be in, so that what is left out is neither counted as waiting nor asked about. A changed list
-- is read by the next count and the next question; no title row is rewritten for it, and answers stay.
-- Additive; rollback: drop the table, the two columns and the trigger.
create table if not exists library.title_translation_excluded_languages (
  library_id bigint not null references library.libraries(id) on delete cascade,
  language text not null check (language ~ '^[a-z]{3}$'),
  created_at timestamptz not null default now(),
  primary key (library_id, language)
);

-- Sorted. Null: not told yet, which the track identity step does for the titles kept before this, and such a title is
-- never asked about. 'language_settled': the matched release's own language, not only what the letters allow.
alter table library.title_translations add column if not exists languages text[];
alter table library.title_translations add column if not exists language_settled boolean not null default false;
create index if not exists title_translations_untold_idx on library.title_translations (library_id, title_key)
  where languages is null;
-- The waiting titles by their languages: the few distinct sets are walked, and those left out are skipped whole.
create index if not exists title_translations_waiting_languages_idx
  on library.title_translations (library_id, languages, created_at, title_key) where state = 'waiting';
drop index if exists library.title_translations_waiting_idx;

-- A release whose language becomes known has its albums described again.
create or replace function library.mark_track_identity_release_language()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.track_identity_marks (album_id)
  select albums.id from library.local_album_musicbrainz_releases decision
  join library.local_albums albums on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  where decision.release_mbid = new.release_mbid and decision.state = 'release';
  return null;
end;
$$;
revoke all on function library.mark_track_identity_release_language() from public;
drop trigger if exists track_identity_release_language on integration.musicbrainz_release_transliterations;
create trigger track_identity_release_language
  after update of language on integration.musicbrainz_release_transliterations
  for each row when (new.language is distinct from old.language and new.language <> '')
  execute function library.mark_track_identity_release_language();

do $$
begin
  revoke all on library.title_translation_excluded_languages from public;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.title_translation_excluded_languages to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, delete on library.title_translation_excluded_languages to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.title_translation_excluded_languages to album_haven_migrator;
  end if;
end $$;
