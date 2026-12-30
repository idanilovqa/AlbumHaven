-- depends on: 0428_keep_discogs_artist_header_details.sql
-- MusicBrainz Delivery 4: every album is compared with Discogs' editions, and every Discogs artist keeps its
-- members and bands. Additive only.
--
-- local_album_discogs_editions: the Discogs edition that fits an album best, with its score and why, and a few
-- more that fit. It is shown beside the album's MusicBrainz match and never decides anything: tag proposals,
-- genres and Problematic Files keep reading the certain release of 0191 and 0272.
-- A row is an answer. No row, another signature or an older scorer means the album still waits.
create table if not exists library.local_album_discogs_editions (
  library_id bigint not null,
  album_key text not null,
  -- 'matched': the album is this release; 'partial': the closest one, some tracks differ.
  state text not null check (state in ('matched', 'partial', 'not_found')),
  discogs_release_id bigint references integration.discogs_releases(id) on delete restrict,
  score smallint check (score between 0 and 100),
  fit text check (fit in ('exact', 'strong', 'partial')),
  -- jsonb-bound: per album, at most a dozen. [{"key", "agrees", "text"}]; "agrees" null when neither for nor against.
  -- For 'not_found': why that does not mean Discogs lacks the album; empty when it does.
  reasons jsonb not null default '[]'::jsonb check (jsonb_typeof(reasons) = 'array'),
  -- Null when the whole release matched, else its one disc that did.
  disc_position integer check (disc_position > 0),
  -- jsonb-bound: per album, at most four. Other editions that fit, best first:
  -- [{"id", "title", "year", "country", "formats", "label", "catno", "score", "fit"}].
  others jsonb not null default '[]'::jsonb
    check (jsonb_typeof(others) = 'array' and jsonb_array_length(others) <= 4),
  searched_signature text not null check (char_length(searched_signature) between 1 and 64),
  scorer_version smallint not null check (scorer_version > 0),
  observed_at timestamptz not null,
  primary key (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  check ((state = 'not_found') = (discogs_release_id is null)),
  check ((discogs_release_id is null) = (score is null) and (score is null) = (fit is null))
);

-- A Discogs artist's members and the bands it is or was in. Its aliases and name variations stay in
-- integration.discogs_artists (0191). The related artist may have no row of its own there.
create table if not exists integration.discogs_artist_relationships (
  discogs_artist_id bigint not null references integration.discogs_artists(id) on delete cascade,
  kind text not null check (kind in ('member', 'group')),
  related_discogs_artist_id bigint not null check (related_discogs_artist_id > 0),
  name text not null check (char_length(name) between 1 and 512),
  -- False for a former member or band; null when Discogs does not say.
  active boolean,
  position smallint not null check (position > 0),
  primary key (discogs_artist_id, kind, related_discogs_artist_id)
);
-- The same relationship from the other side: the bands that list an artist, the members that name a band.
create index if not exists discogs_artist_relationships_related_idx
  on integration.discogs_artist_relationships (related_discogs_artist_id, kind);

-- When the artist's members and bands were read; null before this migration, so each is read once more.
alter table integration.discogs_artists add column if not exists relationships_read_at timestamptz;

-- The library's own artists a related Discogs artist is.
create index if not exists local_artist_discogs_identities_artist_idx
  on library.local_artist_discogs_identities (library_id, discogs_artist_id) where state = 'found';

-- Each background step claims its own kind of job; the edition checks waiting never slow the others' claims.
create index if not exists metadata_enrichment_jobs_kind_due_idx
  on ops.metadata_enrichment_jobs (library_id, job_kind, priority desc, next_attempt_at, id)
  where state in ('queued', 'retry_wait', 'leased');

revoke all on table library.local_album_discogs_editions, integration.discogs_artist_relationships from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.local_album_discogs_editions, integration.discogs_artist_relationships
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.local_album_discogs_editions,
      integration.discogs_artist_relationships to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.local_album_discogs_editions,
      integration.discogs_artist_relationships to album_haven_migrator;
  end if;
end $$;
