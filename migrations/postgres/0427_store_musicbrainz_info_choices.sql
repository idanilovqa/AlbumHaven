-- depends on: 0424_mark_split_label_albums_not_the_gallery.sql
-- MusicBrainz Delivery 2, MusicBrainz Info (the album menu's manual release choice).
-- Additive only, no backfill and no trigger: existing rows keep their provenance, and nothing here
-- reaches the gallery.
-- - Who made a manual album identity or release choice, and when. Automatic rows leave both null.
-- - A release group's own artist credit, for a choice of a group whose edition is not certain.
-- - Up to five release groups the matcher proposes for an album it could not decide, so opening the
--   modal asks no provider. The matcher replaces an album's rows when it compares that album.

alter table library.local_album_artist_identities add column if not exists decided_by_account_id bigint;
alter table library.local_album_artist_identities add column if not exists decided_at timestamptz;
alter table library.local_album_musicbrainz_releases add column if not exists decided_by_account_id bigint;
alter table library.local_album_musicbrainz_releases add column if not exists decided_at timestamptz;

-- [{"name", "artist_mbid", "artist_name", "joinphrase"}], as MusicBrainz credits the group.
-- jsonb-bound: per release group
alter table integration.musicbrainz_release_groups add column if not exists artist_credit jsonb
  check (artist_credit is null or jsonb_typeof(artist_credit) = 'array');

create table if not exists library.local_album_musicbrainz_release_suggestions (
  library_id bigint not null,
  album_key text not null,
  rank smallint not null check (rank between 1 and 5),
  release_group_mbid uuid not null references integration.musicbrainz_release_groups(mbid) on delete cascade,
  title_agrees boolean not null,
  tracks_agree integer not null check (tracks_agree >= 0),
  track_count integer not null check (track_count >= 0),
  matcher_version integer not null check (matcher_version >= 1),
  observed_at timestamptz not null,
  primary key (library_id, album_key, rank),
  unique (library_id, album_key, release_group_mbid),
  constraint local_album_musicbrainz_release_suggestions_album_fkey foreign key (library_id, album_key)
    references library.local_albums(library_id, album_key) on update cascade on delete cascade,
  check (tracks_agree <= track_count)
);

comment on table library.local_album_musicbrainz_release_suggestions is
  'Release groups proposed for an undecided album, best first; proposed, never applied.';

revoke all on table library.local_album_musicbrainz_release_suggestions from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.local_album_musicbrainz_release_suggestions to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    -- The matcher replaces an album's suggestions.
    grant select, insert, update, delete on table library.local_album_musicbrainz_release_suggestions
      to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.local_album_musicbrainz_release_suggestions
      to album_haven_migrator;
  end if;
end $$;
