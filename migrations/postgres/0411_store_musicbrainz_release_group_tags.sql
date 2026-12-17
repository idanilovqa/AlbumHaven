-- depends on: 0408_store_musicbrainz_release_group_editions.sql
-- MusicBrainz Delivery 2: a release group's tags (name and votes, as its genres), read in the same
-- lookup as its genres and stored with them. Null means never fetched. Groups decided before this
-- get theirs once, by a background pass of keyed batches that runs after 0408's editions pass: one
-- lookup per group, written as a resolve writes it. Rollback leaves the column and table unused.

-- jsonb-bound: per release group, at most 40 tags: [{"name": "fusion", "count": 2}], most votes first.
alter table integration.musicbrainz_release_groups
  add column if not exists tags jsonb check (tags is null or jsonb_typeof(tags) = 'array');

-- The pass walks each library's decided groups in order, a batch at a time.
create index if not exists local_album_musicbrainz_releases_library_group_idx
  on library.local_album_musicbrainz_releases (library_id, release_group_mbid)
  where release_group_mbid is not null;

-- The one-time pass: cursor, progress and, once completed_at is set, the completion marker.
create table if not exists library.musicbrainz_release_group_tags_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_groups bigint not null check (total_groups >= 0),
  checked_groups bigint not null default 0 check (checked_groups >= 0),
  after_release_group_mbid uuid,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.musicbrainz_release_group_tags_backfill is
  'The one-time release-group tags pass for groups decided before 0411: cursor, progress and completion marker.';

revoke all on table library.musicbrainz_release_group_tags_backfill from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.musicbrainz_release_group_tags_backfill to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_release_group_tags_backfill to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_release_group_tags_backfill
      to album_haven_migrator;
  end if;
end
$privileges$;
