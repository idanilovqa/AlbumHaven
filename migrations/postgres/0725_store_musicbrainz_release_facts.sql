-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- depends on: 0625_create_album_member_presence.sql
-- What Album Details says of a release below the tracks: its labels and numbers, its (P) and (C) lines, its studios,
-- and who plays, writes, produces, mixes, masters and draws on it, with their tracks. One row per release, read by the
-- release of an album's own decision. The track identity reader (0560) stores it from the release it reads anyway:
-- no request of its own. Nothing here is written into a file.
create table if not exists integration.musicbrainz_release_facts (
  release_mbid uuid primary key,
  read_at timestamptz not null,
  -- What was taken from the answer; a release stored under a lower one is read again.
  facts_version smallint not null check (facts_version > 0),
  -- jsonb-bound: per release, at most 20. [{"name", "number"}]
  labels jsonb not null check (jsonb_typeof(labels) = 'array' and jsonb_array_length(labels) <= 20),
  -- jsonb-bound: per release, at most 40. [{"sign", "year", "name"}]
  rights jsonb not null check (jsonb_typeof(rights) = 'array' and jsonb_array_length(rights) <= 40),
  -- "tracks" is null for the whole release, else [[first, last]], counted through the release from 0.
  -- jsonb-bound: per release, at most 40. [{"kind", "name", "tracks"}]
  places jsonb not null check (jsonb_typeof(places) = 'array' and jsonb_array_length(places) <= 40),
  -- jsonb-bound: per release, at most 500. [{"mbid", "name", "kind", "role", "guest", "tracks"}]
  credits jsonb not null check (jsonb_typeof(credits) = 'array' and jsonb_array_length(credits) <= 500),
  -- jsonb-bound: per release, one entry for each medium. [[position, audio tracks]]
  media_tracks jsonb not null check (jsonb_typeof(media_tracks) = 'array')
);

-- What became of an album's last look for its decided release: a release MusicBrainz does not have was asked for too,
-- and one it kept failing on differs from one it was never asked for. Null: no look since this migration.
alter table library.track_identity_albums
  add column if not exists release_read_mbid uuid,
  add column if not exists release_read_state text
    check (release_read_state is null or release_read_state in ('asked', 'failed') and release_read_mbid is not null);

-- The albums whose release was read before this table: read once more, after new and changed ones, one request each.
-- Where 0560's one-time pass has not come to them yet, that pass stores the facts and nothing is added. The Library
-- status line counts them with it; a library created after 0560 ran has no row there yet.
with again as (
  update library.track_identity_albums queue
  set due_at = now(), in_backfill = true, request_number = queue.request_number + 1, failure_count = 0
  from library.local_albums albums
  join library.local_album_musicbrainz_releases decision
    on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
  join integration.musicbrainz_release_recording_reads reads on reads.release_mbid = decision.release_mbid
  where queue.album_id = albums.id and queue.due_at is null
    and not exists (select 1 from integration.musicbrainz_release_facts facts
                    where facts.release_mbid = decision.release_mbid)
  returning queue.library_id
), counted as (
  select library_id, count(*)::integer as albums from again group by library_id
)
insert into library.track_identity_backfill as backfill (library_id, total)
select library_id, albums from counted
on conflict (library_id) do update
set total = case when backfill.completed_at is null then backfill.total else 0 end + excluded.total,
    checked = case when backfill.completed_at is null then backfill.checked else 0 end,
    started_at = case when backfill.completed_at is null then backfill.started_at else now() end,
    completed_at = null;

revoke all on table integration.musicbrainz_release_facts from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.musicbrainz_release_facts to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table integration.musicbrainz_release_facts to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on table integration.musicbrainz_release_facts to album_haven_migrator;
  end if;
end $$;
