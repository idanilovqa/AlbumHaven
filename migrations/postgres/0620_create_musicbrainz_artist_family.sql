-- depends on: 0177_create_local_album_artist_identities.sql
-- MusicBrainz Delivery 7: Artist Family from MusicBrainz relationships. Additive only: the
-- links made by hand stay where they are.
--
-- musicbrainz_family_artists: every MusicBrainz artist a family can name. The library's own artists and their
-- qualifying members are read from MusicBrainz in the background (due_at); an artist only named by them has a
-- name and no due_at. A row is filled by the enrichment worker, never by a page load.
create table if not exists integration.musicbrainz_family_artists (
  mbid uuid primary key,
  name text not null check (char_length(name) between 1 and 512),
  -- The original-script name, by the rule integration.musicbrainz_artists follows.
  native_name text check (char_length(native_name) between 1 and 512),
  disambiguation text check (char_length(disambiguation) <= 1024),
  artist_kind text check (char_length(artist_kind) between 1 and 64),
  country_code text check (country_code ~ '^[A-Z]{2}$'),
  -- As MusicBrainz gives them, often only a year.
  begin_date text check (begin_date ~ '^\d{4}(-\d{2}(-\d{2})?)?$'),
  end_date text check (end_date ~ '^\d{4}(-\d{2}(-\d{2})?)?$'),
  ended boolean not null default false,
  discogs_artist_id bigint check (discogs_artist_id > 0),
  wikipedia_urls text[] not null default '{}'::text[] check (cardinality(wikipedia_urls) <= 20),
  wikidata_item text check (wikidata_item ~ '^Q[1-9][0-9]{0,11}$'),
  -- MusicBrainz merged this artist into another one, whose row holds the facts.
  merged_into uuid references integration.musicbrainz_family_artists(mbid) on delete set null,
  -- When its relationships were read; null: only named by another artist so far.
  read_at timestamptz,
  -- False when its page listed more relationships than are kept.
  complete boolean not null default false,
  due_at timestamptz,
  failure_count integer not null default 0 check (failure_count >= 0),
  check (merged_into is distinct from mbid)
);
create index if not exists musicbrainz_family_artists_due_idx
  on integration.musicbrainz_family_artists (due_at, mbid) where due_at is not null;
create index if not exists musicbrainz_family_artists_merged_idx
  on integration.musicbrainz_family_artists (merged_into) where merged_into is not null;

-- What an artist's own MusicBrainz page says of its bands, members and other names; the page's row says when it
-- was read and whether all of it was kept. Credit-only relationships are not stored; a guest or session membership
-- is, with its attributes, and is left out when the family is worked out.
create table if not exists integration.musicbrainz_artist_relationships (
  artist_mbid uuid not null references integration.musicbrainz_family_artists(mbid) on delete cascade,
  position smallint not null check (position > 0),
  related_mbid uuid not null references integration.musicbrainz_family_artists(mbid) on delete cascade,
  relationship_type text not null
    check (relationship_type in ('member of band', 'collaboration', 'founder', 'is person')),
  -- True: this artist is the member, collaborator or founder of the related one.
  forward boolean not null,
  begin_date text check (begin_date ~ '^\d{4}(-\d{2}(-\d{2})?)?$'),
  end_date text check (end_date ~ '^\d{4}(-\d{2}(-\d{2})?)?$'),
  ended boolean not null,
  -- "original", "founder", "additional", instruments.
  attributes text[] not null default '{}'::text[] check (cardinality(attributes) <= 40),
  source text not null default 'musicbrainz' check (source = 'musicbrainz'),
  primary key (artist_mbid, position),
  check (related_mbid <> artist_mbid)
);
create index if not exists musicbrainz_artist_relationships_related_idx
  on integration.musicbrainz_artist_relationships (related_mbid);

-- An artist of the library is read once MusicBrainz knows it: a matched artist, and each artist the albums of a
-- shared name belong to.
create or replace function library.want_musicbrainz_artist_family()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_artist_musicbrainz_matches' then
    if TG_OP = 'UPDATE' and (old.state, old.artist_mbid) is not distinct from (new.state, new.artist_mbid) then
      return null;
    end if;
    insert into integration.musicbrainz_family_artists (
      mbid, name, native_name, disambiguation, artist_kind, due_at)
    select remote.mbid, remote.canonical_name, remote.preferred_native_name, remote.disambiguation,
           remote.artist_kind, now()
    from integration.musicbrainz_artists remote
    where (new.state = 'matched' and remote.mbid = new.artist_mbid)
       or (new.state = 'per_album' and remote.mbid in (
             select identities.artist_mbid from library.local_albums albums
             join library.local_album_artist_identities identities
               on identities.library_id = albums.library_id and identities.album_key = albums.album_key
             where albums.library_id = new.library_id and albums.artist_id = new.local_artist_id))
    order by remote.mbid
    on conflict (mbid) do update set due_at = excluded.due_at;
  elsif TG_OP = 'INSERT' or old.artist_mbid is distinct from new.artist_mbid then
    insert into integration.musicbrainz_family_artists (
      mbid, name, native_name, disambiguation, artist_kind, due_at)
    select remote.mbid, remote.canonical_name, remote.preferred_native_name, remote.disambiguation,
           remote.artist_kind, now()
    from library.local_albums albums
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
     and matches.state = 'per_album'
    join integration.musicbrainz_artists remote on remote.mbid = new.artist_mbid
    where albums.library_id = new.library_id and albums.album_key = new.album_key
    on conflict (mbid) do update set due_at = coalesce(musicbrainz_family_artists.due_at, excluded.due_at);
  end if;
  return null;
end;
$$;
revoke all on function library.want_musicbrainz_artist_family() from public;

drop trigger if exists musicbrainz_artist_family_match on library.local_artist_musicbrainz_matches;
create trigger musicbrainz_artist_family_match
  after insert or update of state, artist_mbid on library.local_artist_musicbrainz_matches
  for each row when (new.state in ('matched', 'per_album'))
  execute function library.want_musicbrainz_artist_family();
drop trigger if exists musicbrainz_artist_family_identity on library.local_album_artist_identities;
create trigger musicbrainz_artist_family_identity
  after insert or update of artist_mbid on library.local_album_artist_identities
  for each row execute function library.want_musicbrainz_artist_family();

-- The one-time fill: the artists matched before this migration wait for the worker.
insert into integration.musicbrainz_family_artists (
  mbid, name, native_name, disambiguation, artist_kind, due_at)
select remote.mbid, remote.canonical_name, remote.preferred_native_name, remote.disambiguation,
       remote.artist_kind, now()
from integration.musicbrainz_artists remote
where exists (select 1 from library.local_artist_musicbrainz_matches matches
              where matches.artist_mbid = remote.mbid and matches.state = 'matched')
   or exists (select 1 from library.local_album_artist_identities identities
              join library.local_albums albums
                on albums.library_id = identities.library_id and albums.album_key = identities.album_key
              join library.local_artist_musicbrainz_matches matches
                on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
               and matches.state = 'per_album'
              where identities.artist_mbid = remote.mbid)
on conflict (mbid) do nothing;

revoke all on table integration.musicbrainz_family_artists, integration.musicbrainz_artist_relationships from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.musicbrainz_family_artists, integration.musicbrainz_artist_relationships
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.musicbrainz_family_artists,
      integration.musicbrainz_artist_relationships to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table integration.musicbrainz_family_artists,
      integration.musicbrainz_artist_relationships to album_haven_migrator;
  end if;
end $$;
