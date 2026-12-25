-- depends on: 0411_store_musicbrainz_release_group_tags.sql
-- MusicBrainz Delivery 2: where the songs only its edition has stand in an album, compared with its release group's
-- plain edition. The matcher decides it with the release and stores both together; a release chosen by hand gets it
-- from the group's stored releases (0408).
--
-- edition_placement: 'after' (they follow the main track list, or have discs of their own), 'inside' (one stands before
-- the end of the main list), 'none' (the album holds none). Null: not known, and nothing is guessed.
--
-- Albums matched before this get theirs once, by a background pass of keyed batches over the decided groups, after
-- 0411's: from the stored releases where the choice of the plain edition cannot change the answer, else by one browse
-- of the group. It changes no decision, tag or correction.
-- Rollback: drop the two columns and the table.

-- jsonb-bound: per album, at most one [disc, track] pair per local track.
alter table library.local_album_musicbrainz_releases
  add column if not exists edition_placement text
    constraint local_album_musicbrainz_releases_edition_placement_check
    check (edition_placement in ('after', 'inside', 'none')),
  add column if not exists edition_own_tracks jsonb not null default '[]'::jsonb
    constraint local_album_musicbrainz_releases_edition_own_tracks_check
    check (jsonb_typeof(edition_own_tracks) = 'array');

comment on column library.local_album_musicbrainz_releases.edition_placement is
  'Where the edition''s own songs stand in the album: after the main list, inside it, none; null while not known.';
comment on column library.local_album_musicbrainz_releases.edition_own_tracks is
  'The album''s places that hold the edition''s own songs: [[disc, track]], in order.';

-- The one-time pass: cursor, progress and, once completed_at is set, the completion marker.
create table if not exists library.musicbrainz_edition_placement_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_groups bigint not null check (total_groups >= 0),
  checked_groups bigint not null default 0 check (checked_groups >= 0),
  after_release_group_mbid uuid,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.musicbrainz_edition_placement_backfill is
  'The one-time edition placement pass for albums matched before 0765: cursor, progress and completion marker.';

revoke all on table library.musicbrainz_edition_placement_backfill from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.musicbrainz_edition_placement_backfill to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_edition_placement_backfill to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_edition_placement_backfill
      to album_haven_migrator;
  end if;
end
$privileges$;
