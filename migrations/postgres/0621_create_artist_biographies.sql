-- depends on: 0620_create_musicbrainz_artist_family.sql
-- depends on: 0420_record_discogs_artist_identity_provenance.sql
-- MusicBrainz Delivery 7: an artist's biography for the Artist info panel, with where it comes from. The
-- introduction of the Wikipedia article MusicBrainz or Wikidata links to, else the artist's Discogs profile.
-- Read by the enrichment worker, never by a page load; nothing here is written by an AI. Additive only.
create table if not exists integration.artist_biographies (
  -- The artist it is about: a MusicBrainz id, or a Discogs id for an artist MusicBrainz lacks.
  subject_kind text not null check (subject_kind in ('musicbrainz', 'discogs')),
  subject_id text not null check (
    (subject_kind = 'musicbrainz' and subject_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$')
    or (subject_kind = 'discogs' and subject_id ~ '^[1-9][0-9]{0,17}$')),
  -- Plain text; null: none was found, or none was looked for yet (checked_at is null).
  body text check (char_length(body) between 1 and 2000),
  source text check (source in ('wikipedia', 'discogs')),
  title text check (char_length(title) between 1 and 512),
  url text check (char_length(url) <= 2048 and url ~ '^https://([a-z0-9-]+\.wikipedia\.org/wiki/.|www\.discogs\.com/artist/[0-9])'),
  -- The article's Wikipedia language; null for Discogs, which does not say.
  language text check (language ~ '^[a-z][a-z0-9]*(-[a-z0-9]+)*$' and char_length(language) <= 32),
  license text check (char_length(license) between 1 and 64),
  license_url text check (license_url ~ '^https://' and char_length(license_url) <= 512),
  read_at timestamptz,
  checked_at timestamptz,
  due_at timestamptz,
  failure_count integer not null default 0 check (failure_count >= 0),
  primary key (subject_kind, subject_id),
  -- A text never stands without its source, link, licence and date.
  check (case when body is null then num_nonnulls(source, title, url, language, license, license_url, read_at) = 0
         else num_nulls(source, title, url, license, license_url, read_at) = 0 end)
);
create index if not exists artist_biographies_due_idx
  on integration.artist_biographies (due_at, subject_kind, subject_id) where due_at is not null;

-- An artist MusicBrainz lacks, with a certain Discogs identity, waits for its Discogs profile. A matched artist
-- waits from the moment its MusicBrainz page is read, which names its Wikipedia links.
create or replace function library.want_discogs_artist_biography()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  insert into integration.artist_biographies (subject_kind, subject_id, due_at)
  select 'discogs', new.discogs_artist_id::text, now()
  where not exists (
    select 1 from library.local_artist_musicbrainz_matches matches
    where matches.library_id = new.library_id and matches.local_artist_id = new.local_artist_id
      and matches.state in ('matched', 'per_album'))
  -- One taken off the list while no artist of the library was it waits again.
  on conflict (subject_kind, subject_id) do update set due_at = excluded.due_at
    where artist_biographies.due_at is null;
  return null;
end;
$$;
revoke all on function library.want_discogs_artist_biography() from public;

drop trigger if exists discogs_artist_biography on library.local_artist_discogs_identities;
create trigger discogs_artist_biography
  after insert or update of state, discogs_artist_id, certainty_tier on library.local_artist_discogs_identities
  for each row when (new.state = 'found' and new.certainty_tier is null)
  execute function library.want_discogs_artist_biography();

insert into integration.artist_biographies (subject_kind, subject_id, due_at)
select distinct 'discogs', identities.discogs_artist_id::text, now()
from library.local_artist_discogs_identities identities
where identities.state = 'found' and identities.certainty_tier is null
  and not exists (
    select 1 from library.local_artist_musicbrainz_matches matches
    where matches.library_id = identities.library_id and matches.local_artist_id = identities.local_artist_id
      and matches.state in ('matched', 'per_album'))
on conflict (subject_kind, subject_id) do nothing;

revoke all on table integration.artist_biographies from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.artist_biographies to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.artist_biographies to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table integration.artist_biographies to album_haven_migrator;
  end if;
end $$;
