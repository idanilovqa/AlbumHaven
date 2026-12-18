-- Additive: what file and folder names say when tags are empty or placeholders (MusicBrainz
-- Delivery 2, untagged albums, owner decision 2026-12-13). One row per qualifying album, or per
-- folder of tracks without an album (a Problematic Files loose group). The matcher and the
-- corrections read the parsed values where tags are missing, as derived evidence. Display only:
-- nothing here is written to media. artist_hint comes from a folder name and is a search hint,
-- never evidence on its own. names_signature is a digest of the subject's tags and file names, so
-- a rescan reparses a subject only when they changed. Rows are written per subject by the matcher
-- queue (and its one-time backfill through that queue); none at migration time. Rollback leaves
-- the table unused.
create table if not exists library.local_album_filename_evidence (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  -- An album row ('album'), or a folder of tracks with no album, as Problematic Files lists a loose
  -- group ('loose_folder'): its library root and physical folder.
  subject_kind text not null,
  album_key text,
  root_id bigint references library.library_roots(id) on delete cascade,
  folder text,
  state text not null,
  -- Why nothing usable was parsed, or null when the names parsed.
  reason text,
  parsed_album text,
  parsed_year integer,
  artist_hint text,
  -- [{"track_id", "file_name", "disc", "number", "title", "artist"}] in file order; bounded by the subject's tracks.
  tracks jsonb not null default '[]'::jsonb,
  names_signature text not null,
  updated_at timestamptz not null default now(),
  constraint local_album_filename_evidence_album_fkey foreign key (library_id, album_key)
    references library.local_albums (library_id, album_key) on update cascade on delete cascade,
  constraint local_album_filename_evidence_subject_check check (
    (subject_kind = 'album' and album_key is not null and root_id is null and folder is null)
    or (subject_kind = 'loose_folder' and album_key is null and root_id is not null and folder is not null)),
  constraint local_album_filename_evidence_state_check check (state in ('parsed', 'filename_unparsed')),
  constraint local_album_filename_evidence_reason_check check ((state = 'parsed') = (reason is null)),
  constraint local_album_filename_evidence_tracks_check check (jsonb_typeof(tracks) = 'array'),
  constraint local_album_filename_evidence_year_check check (parsed_year is null or parsed_year between 1000 and 9999)
);

create unique index if not exists local_album_filename_evidence_album_idx
  on library.local_album_filename_evidence (library_id, album_key) where subject_kind = 'album';
create unique index if not exists local_album_filename_evidence_loose_folder_idx
  on library.local_album_filename_evidence (library_id, root_id, folder) where subject_kind = 'loose_folder';

comment on table library.local_album_filename_evidence is
  'Track, album and year parsed from file and folder names where tags are missing; derived evidence, never written to media.';

revoke all on table library.local_album_filename_evidence from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_album_filename_evidence to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_album_filename_evidence to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_album_filename_evidence to album_haven_migrator;
  end if;
end $$;
