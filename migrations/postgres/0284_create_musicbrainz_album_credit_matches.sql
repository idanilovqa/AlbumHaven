-- depends on: 0175_add_musicbrainz_match_album_evidence.sql
-- An artist without a confident MusicBrainz match whose albums, matched to releases by their
-- tracklists, all credit one MusicBrainz artist is matched to that artist automatically. Each
-- such match is recorded here until the library owner reviews it: 'unconfirmed' keeps the artist under
-- "MBID: Unconfirmed match" in Problematic Files; Keep (the library owner's own assignment of the same
-- MBID) makes it 'kept'; Undo restores the match row as it was (prior_match, null when the
-- artist had none) and makes it 'undone', so that match is never made again. Writes nothing
-- to files or tags. No rows change at migration time.
create table if not exists library.local_artist_musicbrainz_album_credit_matches (
  library_id bigint not null,
  local_artist_id bigint not null,
  artist_mbid uuid not null,
  album_evidence jsonb not null check (jsonb_typeof(album_evidence) = 'array'),
  status text not null check (status in ('unconfirmed', 'kept', 'undone')),
  prior_match jsonb check (prior_match is null or jsonb_typeof(prior_match) = 'object'),
  matched_at timestamptz not null,
  reviewed_at timestamptz,
  primary key (library_id, local_artist_id),
  foreign key (library_id, local_artist_id)
    references library.local_artists (library_id, id) on delete cascade
);

comment on table library.local_artist_musicbrainz_album_credit_matches is
  'Artist matches made from album release credits, kept for the library owner''s review and Undo.';

create index if not exists local_artist_musicbrainz_album_credit_matches_unconfirmed_idx
  on library.local_artist_musicbrainz_album_credit_matches (library_id, matched_at, local_artist_id)
  where status = 'unconfirmed';

revoke all on table library.local_artist_musicbrainz_album_credit_matches from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.local_artist_musicbrainz_album_credit_matches
      to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.local_artist_musicbrainz_album_credit_matches to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.local_artist_musicbrainz_album_credit_matches
      to album_haven_migrator;
  end if;
end
$privileges$;
