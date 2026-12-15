-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2: each release group's releases, stored once per group. The matcher
-- writes a group's row whenever it reads the group (one browse per group). Groups decided before
-- this get theirs once, by a background pass of keyed batches over the library's decided groups:
-- one browse per group, shared by every album of it. The pass changes no decision; where the
-- release choice would now pick another release for an automatic decision, it inserts one album
-- release job for that artist (reason release_choice, never over an active job). Rollback leaves
-- both tables unused; neither holds a user choice.

-- jsonb-bound: per release group, at most the 100 releases one browse returns:
-- [{"release_mbid", "title", "artist_credit": [{"name", "artist_mbid", "join_phrase"}],
--   "tracks": {"<medium>:<position>": [recording_mbid, title]}}]; positions count audio tracks.
create table if not exists integration.musicbrainz_release_group_editions (
  release_group_mbid uuid primary key,
  releases jsonb not null check (jsonb_typeof(releases) = 'array'),
  refreshed_at timestamptz not null
);

comment on table integration.musicbrainz_release_group_editions is
  'Each MusicBrainz release group''s releases: titles, credits and track titles by recording, once per group.';

-- The pass walks the decided groups in order, a batch at a time, and a stored group's albums are
-- found by it.
create index if not exists local_album_musicbrainz_releases_release_group_idx
  on library.local_album_musicbrainz_releases (release_group_mbid, library_id)
  where state = 'release' and release_group_mbid is not null;

-- A group's stored or changed editions mark its decided albums for the corrections refresh (0260),
-- as a changed release does: Edits Queue compares the tags with every release of the group.
create or replace function library.mark_musicbrainz_correction_group_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  where decision.release_group_mbid = new.release_group_mbid and decision.state = 'release';
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_correction_group_albums() from public;

drop trigger if exists musicbrainz_correction_group_editions_insert on integration.musicbrainz_release_group_editions;
create trigger musicbrainz_correction_group_editions_insert
  after insert on integration.musicbrainz_release_group_editions
  for each row execute function library.mark_musicbrainz_correction_group_albums();

drop trigger if exists musicbrainz_correction_group_editions_update on integration.musicbrainz_release_group_editions;
create trigger musicbrainz_correction_group_editions_update
  after update of releases on integration.musicbrainz_release_group_editions
  for each row when (old.releases is distinct from new.releases)
  execute function library.mark_musicbrainz_correction_group_albums();

-- The one-time pass: cursor, progress and, once completed_at is set, the completion marker.
create table if not exists library.musicbrainz_release_group_editions_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_groups bigint not null check (total_groups >= 0),
  checked_groups bigint not null default 0 check (checked_groups >= 0),
  requeued_artists bigint not null default 0 check (requeued_artists >= 0),
  after_release_group_mbid uuid,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.musicbrainz_release_group_editions_backfill is
  'The one-time release-group editions pass for groups decided before 0408: cursor, progress and completion marker.';

revoke all on table integration.musicbrainz_release_group_editions,
  library.musicbrainz_release_group_editions_backfill from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table integration.musicbrainz_release_group_editions,
      library.musicbrainz_release_group_editions_backfill to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table integration.musicbrainz_release_group_editions,
      library.musicbrainz_release_group_editions_backfill to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table integration.musicbrainz_release_group_editions,
      library.musicbrainz_release_group_editions_backfill to album_haven_migrator;
  end if;
end
$privileges$;
