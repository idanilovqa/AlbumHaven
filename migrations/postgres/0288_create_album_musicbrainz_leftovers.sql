-- MusicBrainz Delivery 2: an album's songs that are not on its matched release, one row per set (a
-- folder's songs). The matcher searches the artist's other releases for each set and stores where it
-- belongs: a disc of another edition of the album (edition_disc), a release of its own (own_release),
-- nowhere (none: shown under "LOCAL EXTRAS" and labelled "MBID: Extra local tracks"), or not yet
-- known (waiting). Display data only: nothing is written to files or tags. Additive, no backfill;
-- the matcher's queue fills it album by album.
create table if not exists library.local_album_musicbrainz_leftovers (
  library_id bigint not null,
  album_key text not null,
  -- The set's physical folder, relative to its library root (never a full path).
  folder text not null check (char_length(folder) between 1 and 1024),
  outcome text not null check (outcome in ('edition_disc', 'own_release', 'none', 'waiting')),
  track_ids bigint[] not null check (cardinality(track_ids) between 1 and 500),
  release_mbid uuid,
  release_group_mbid uuid,
  disc_position integer check (disc_position is null or disc_position > 0),
  signals jsonb not null default '[]'::jsonb check (jsonb_typeof(signals) = 'array'),
  diagnostic text check (diagnostic is null or char_length(diagnostic) <= 128),
  observed_at timestamptz not null,
  updated_at timestamptz not null default now(),
  primary key (library_id, album_key, folder),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  check (outcome not in ('edition_disc', 'own_release') or release_mbid is not null),
  check ((outcome = 'edition_disc') = (disc_position is not null))
);

-- Problematic Files reads the albums with a set found nowhere.
create index if not exists local_album_musicbrainz_leftovers_none_idx
  on library.local_album_musicbrainz_leftovers (library_id, album_key)
  where outcome = 'none';

comment on table library.local_album_musicbrainz_leftovers is
  'Song sets of an album that its matched release lacks, and where MusicBrainz has them; display data only.';

revoke all on table library.local_album_musicbrainz_leftovers from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.local_album_musicbrainz_leftovers to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.local_album_musicbrainz_leftovers to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.local_album_musicbrainz_leftovers to album_haven_migrator;
  end if;
end $$;
