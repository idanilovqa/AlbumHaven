-- depends on: 0600_create_local_album_types.sql
-- MusicBrainz Delivery 6: an artist's custom subsections inside the fixed album sections, one layout per library and
-- artist, shared by everyone who browses the library.
--
-- An assignment names a release (0600's release_key), not a file, folder or local album row, so it survives a rescan,
-- a move or another copy. An album's place in a subsection is not stored: it follows the release order. Whether an
-- assignment still fits is derived where it is read: an album whose fixed section is no longer the subsection's
-- leaves it until the user decides. Everything here is written by the user's own saves; nothing is inferred.
create table if not exists library.artist_section_layouts (
  library_id bigint not null,
  local_artist_id bigint not null,
  -- Grows with every save: a save names the revision it started from.
  revision bigint not null default 0 check (revision >= 0),
  updated_by bigint references app.accounts(id) on delete set null,
  updated_at timestamptz not null default now(),
  primary key (library_id, local_artist_id),
  foreign key (library_id, local_artist_id) references library.local_artists(library_id, id) on delete cascade
);

create table if not exists library.artist_subsections (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  local_artist_id bigint not null,
  parent_section text not null check (parent_section in (
    'studio_ep', 'live', 'compilation', 'boxset', 'split', 'demo', 'single', 'soundtrack', 'remix', 'dj_mix',
    'mixtape_street', 'spokenword', 'interview', 'audiobook', 'broadcast', 'other')),
  name text not null check (name = btrim(name) and char_length(name) between 1 and 80),
  created_by bigint references app.accounts(id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (library_id, local_artist_id, id),
  foreign key (library_id, local_artist_id)
    references library.artist_section_layouts(library_id, local_artist_id) on delete cascade
);

-- One name once in a section, and the layout's own read.
create unique index if not exists artist_subsections_name_idx
  on library.artist_subsections (library_id, local_artist_id, parent_section, lower(name));

create table if not exists library.artist_subsection_albums (
  library_id bigint not null,
  local_artist_id bigint not null,
  release_key text not null check (char_length(release_key) between 3 and 80),
  subsection_id bigint not null,
  assigned_by bigint references app.accounts(id) on delete set null,
  assigned_at timestamptz not null default now(),
  primary key (library_id, local_artist_id, release_key),
  foreign key (library_id, local_artist_id, subsection_id)
    references library.artist_subsections(library_id, local_artist_id, id) on delete cascade
);

create index if not exists artist_subsection_albums_subsection_idx
  on library.artist_subsection_albums (library_id, local_artist_id, subsection_id);
create index if not exists artist_subsection_albums_release_key_idx
  on library.artist_subsection_albums (library_id, release_key);

-- An album whose stored release changes (found later, or decided anew over the old one) takes its assignments along,
-- unless another album still is the release they name or the artist's layout already places the new one. A decision
-- the user takes away first leaves them with the old release.
create or replace function library.carry_artist_subsection_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  update library.artist_subsection_albums placed set release_key = new.release_key
  where placed.library_id = new.library_id and placed.release_key = old.release_key
    and not exists (select 1 from library.local_album_types others
                    where others.library_id = new.library_id and others.release_key = old.release_key)
    and not exists (select 1 from library.artist_subsection_albums taken
                    where taken.library_id = placed.library_id and taken.local_artist_id = placed.local_artist_id
                      and taken.release_key = new.release_key);
  return null;
end $$;
revoke all on function library.carry_artist_subsection_albums() from public;

drop trigger if exists local_album_types_carry_subsections on library.local_album_types;
create trigger local_album_types_carry_subsections after update on library.local_album_types
  for each row when (old.release_key is distinct from new.release_key)
  execute function library.carry_artist_subsection_albums();

revoke all on table library.artist_section_layouts, library.artist_subsections, library.artist_subsection_albums
  from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.artist_section_layouts, library.artist_subsections, library.artist_subsection_albums
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.artist_section_layouts, library.artist_subsections,
      library.artist_subsection_albums to album_haven_app;
    grant usage, select on sequence library.artist_subsections_id_seq to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.artist_section_layouts, library.artist_subsections,
      library.artist_subsection_albums to album_haven_migrator;
    grant usage, select on sequence library.artist_subsections_id_seq to album_haven_migrator;
  end if;
end $$;
