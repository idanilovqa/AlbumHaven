-- The Last.fm matches screens and the identical-sound check (step 8 of the Last.fm listens design). Additive; no user
-- data changes. Every account's stored plays are matched once more, so the lists fill. Rollback:
--   drop table if exists integration.lastfm_match_choices, integration.lastfm_unmatched_names, integration.lastfm_missing_albums;
--   alter table integration.lastfm_track_fingerprints drop column if exists sound_hash;
--   and integration.lastfm_note_changed_file() as in 0734.

-- What the owner of an account chose for a song as Last.fm names it (artist, title and album): a library song, or
-- none ("not in my library"). It precedes every rule of the matcher. name_id is the lowest id of that name, which
-- never changes. A choice goes with the song it names.
create table if not exists integration.lastfm_match_choices (
  name_id bigint primary key references integration.lastfm_play_names(id) on delete cascade,
  account_id bigint not null references app.accounts(id) on delete cascade,
  track_id bigint references library.local_tracks(id) on delete cascade,
  chosen_at timestamptz not null default now()
);

create index if not exists lastfm_match_choices_account_idx
  on integration.lastfm_match_choices (account_id, chosen_at desc, name_id desc);

create index if not exists lastfm_match_choices_track_idx
  on integration.lastfm_match_choices (track_id) where track_id is not null;

-- The names the matcher has no sure song for, kept by the matching run for the artists it matched. section: need (a
-- song may be it), version (another version is counted), split (several recordings) or none. track_id: the version
-- counted on. candidates: the suggested songs. length_seconds: what Last.fm says (0: nothing; null: not asked yet).
create table if not exists integration.lastfm_unmatched_names (
  name_id bigint primary key references integration.lastfm_play_names(id) on delete cascade,
  account_id bigint not null references app.accounts(id) on delete cascade,
  artist_key text not null,
  section text not null check (section in ('need', 'version', 'split', 'none')),
  reason text not null,
  plays integer not null,
  track_id bigint references library.local_tracks(id) on delete set null,
  candidates bigint[] not null default '{}',
  length_seconds integer
);

create index if not exists lastfm_unmatched_names_list_idx
  on integration.lastfm_unmatched_names (account_id, section, plays desc, name_id);

create index if not exists lastfm_unmatched_names_artist_idx
  on integration.lastfm_unmatched_names (account_id, artist_key);

create index if not exists lastfm_unmatched_names_track_idx
  on integration.lastfm_unmatched_names (track_id) where track_id is not null;

-- Albums with plays that the library lacks. counted: plays that count on another version of their song.
create table if not exists integration.lastfm_missing_albums (
  id bigint generated always as identity primary key,
  account_id bigint not null references app.accounts(id) on delete cascade,
  artist_key text not null,
  album_key text not null,
  artist text not null,
  album text not null,
  songs integer not null,
  plays integer not null,
  counted integer not null
);

create unique index if not exists lastfm_missing_albums_identity_idx
  on integration.lastfm_missing_albums (account_id, md5(artist_key || chr(31) || album_key));

create index if not exists lastfm_missing_albums_artist_idx
  on integration.lastfm_missing_albums (account_id, artist_key);

create index if not exists lastfm_missing_albums_list_idx
  on integration.lastfm_missing_albums (account_id, plays desc, id);

-- A digest of the file's audio data without its tags and covers (audio_digest). Two files with one digest are one
-- recording. Null: still to make; empty: a kind of file without one.
alter table integration.lastfm_track_fingerprints add column if not exists sound_hash bytea;

update integration.lastfm_import_state set matched_at = null where matched_at is not null;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_match_choices, integration.lastfm_unmatched_names,
      integration.lastfm_missing_albums to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_match_choices, integration.lastfm_unmatched_names,
      integration.lastfm_missing_albums to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_match_choices, integration.lastfm_unmatched_names,
      integration.lastfm_missing_albums to album_haven_migrator;
  end if;
end
$$;

-- The digests still to make, and the files that share one.
create index if not exists lastfm_track_fingerprints_unhashed_idx
  on integration.lastfm_track_fingerprints (updated_at, track_file_id) where sound_hash is null;
create index if not exists lastfm_track_fingerprints_hash_idx
  on integration.lastfm_track_fingerprints (sound_hash) where sound_hash is not null and sound_hash <> '';

-- A file whose size or time changed needs both anew (0734 asked for the fingerprint only).
create or replace function integration.lastfm_note_changed_file() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  update integration.lastfm_track_fingerprints set due_at = now(), attempts = 0, sound_hash = null
  where track_file_id = new.id;
  return null;
end
$$;
