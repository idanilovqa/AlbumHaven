-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2: cover credits. A track whose recording is a cover of a work shows the band of the
-- work's original recording after its title, "(Ironvale cover)". Each recording the album-release worker reads
-- names the work it covers, keyed by recording; each covered work names its original band, keyed by work; each
-- certainly matched album names the recording of each of its tracks. Album Details reads them by key.
-- Decisions stored before this have no track recordings (null): the worker's idle step fills them a keyed batch
-- at a time, and does so again whenever a decision's release or pairing changes. The first pass over the albums
-- already decided keeps its counts in library.musicbrainz_cover_credit_backfills (one row, shown on /status).
-- Additive only: rollback leaves the tables and column unused; nothing here holds a user choice.

create table if not exists integration.musicbrainz_recording_covers (
  recording_mbid uuid primary key,
  -- The work the recording is a cover of ("performance" with the "cover" attribute); null for none.
  cover_of_work_mbid uuid,
  refreshed_at timestamptz not null
);

comment on table integration.musicbrainz_recording_covers is
  'The work each MusicBrainz recording the worker read is a cover of, or none.';

create table if not exists integration.musicbrainz_work_originals (
  work_mbid uuid primary key,
  -- found: the earliest released recording that is no cover names the band; undetermined: it cannot be told.
  -- Null: waiting, stored with the first recording that covers it; failed_at rests a claimed or failed one a day.
  state text check (state is null or state in ('found', 'undetermined')),
  original_recording_mbid uuid,
  original_artist_credit text check (original_artist_credit is null or char_length(original_artist_credit) between 1 and 1024),
  checked_at timestamptz,
  failed_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check ((state = 'found') = (original_artist_credit is not null))
);

comment on table integration.musicbrainz_work_originals is
  'The band of each covered MusicBrainz work''s original recording, or that it cannot be told.';

-- The works waiting for their original band, claimed a batch at a time.
create index if not exists musicbrainz_work_originals_due_idx
  on integration.musicbrainz_work_originals (work_mbid)
  where state is null;

-- jsonb-bound: per album, one entry per paired track: [{"disc_number", "track_number", "recording_mbid"}].
-- Null: not computed yet for the decision's release and pairing.
alter table library.local_album_musicbrainz_releases
  add column if not exists track_recordings jsonb
    check (track_recordings is null or jsonb_typeof(track_recordings) = 'array');

-- The first pass over the albums decided before this: counted once when it starts, moved with each batch.
create table if not exists library.musicbrainz_cover_credit_backfills (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total integer not null check (total >= 0),
  done integer not null default 0 check (done >= 0),
  updated_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.musicbrainz_cover_credit_backfills is
  'How far the first pass that names each decided album''s track recordings has come; one row per library.';

-- The decisions waiting for their track recordings, walked a batch at a time.
create index if not exists local_album_musicbrainz_releases_track_recordings_due_idx
  on library.local_album_musicbrainz_releases (library_id, album_key)
  where state = 'release' and track_recordings is null;

-- Another release or pairing makes the stored track recordings stale unless the same write names new ones.
create or replace function library.reset_musicbrainz_track_recordings()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  if (new.state, new.release_mbid, new.track_pairing) is distinct from (old.state, old.release_mbid, old.track_pairing)
     and new.track_recordings is not distinct from old.track_recordings then
    new.track_recordings := null;
  end if;
  return new;
end;
$$;
revoke all on function library.reset_musicbrainz_track_recordings() from public;

drop trigger if exists musicbrainz_track_recordings_reset on library.local_album_musicbrainz_releases;
create trigger musicbrainz_track_recordings_reset
  before update of state, release_mbid, track_pairing on library.local_album_musicbrainz_releases
  for each row execute function library.reset_musicbrainz_track_recordings();

revoke all on table integration.musicbrainz_recording_covers, integration.musicbrainz_work_originals,
  library.musicbrainz_cover_credit_backfills from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table integration.musicbrainz_recording_covers,
      integration.musicbrainz_work_originals, library.musicbrainz_cover_credit_backfills to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table integration.musicbrainz_recording_covers,
      integration.musicbrainz_work_originals, library.musicbrainz_cover_credit_backfills to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table integration.musicbrainz_recording_covers,
      integration.musicbrainz_work_originals, library.musicbrainz_cover_credit_backfills to album_haven_migrator;
  end if;
end
$privileges$;
