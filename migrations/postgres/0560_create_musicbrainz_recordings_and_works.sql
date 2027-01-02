-- depends on: 0415_create_copy_container_folders.sql
-- MusicBrainz Delivery 5: the recording each local track is, the work each recording performs, and the
-- work hierarchy. Additive only; nothing here writes media tags.
--
-- 1. integration.*: what MusicBrainz says about recordings, works and their relations, one row per entity.
-- 2. library.local_track_identities: one row per local track. The row follows the track row, which keeps its
--    id when its tags change or its file moves, so an identity survives both. A manual row is the owner's.
-- 3. library.inferred_recording_works: work links MusicBrainz lacks, derived and always shown as inferred.
-- 4. A keyed queue: triggers append a mark for the album that changed, and the enrichment worker looks up one
--    album at a time. The existing albums are queued once below; library.track_identity_backfill counts them.
-- Rollback leaves the tables unused; drop the triggers to stop the marks.

create table if not exists integration.musicbrainz_recordings (
  mbid uuid primary key,
  title text not null,
  -- The title without version words in brackets, folded: what inference compares.
  title_key text not null,
  length_ms integer check (length_ms is null or length_ms > 0),
  disambiguation text,
  first_release_date text,
  artist_credit text not null default '',
  -- The first credited artist.
  artist_mbid uuid,
  -- When its works were read (a release or recording lookup with work relations); null when only its
  -- name is known. No row in musicbrainz_recording_works then means MusicBrainz links none.
  works_checked_at timestamptz,
  releases_requested_at timestamptz,
  releases_checked_at timestamptz,
  release_count integer,
  next_attempt_at timestamptz,
  failure_count integer not null default 0,
  refreshed_at timestamptz not null
);
create index if not exists musicbrainz_recordings_artist_title_idx
  on integration.musicbrainz_recordings (artist_mbid, title_key);
create index if not exists musicbrainz_recordings_releases_due_idx
  on integration.musicbrainz_recordings (releases_requested_at)
  where releases_requested_at is not null;

create table if not exists integration.musicbrainz_works (
  mbid uuid primary key,
  title text not null,
  work_type text,
  languages text[] not null default '{}'::text[],
  disambiguation text,
  -- MusicBrainz's own English name for a work titled in another language.
  english_title text,
  -- Set when its details (names, parents, performances) are wanted; cleared once they are read.
  details_requested_at timestamptz,
  details_priority smallint not null default 0,
  details_checked_at timestamptz,
  performance_count integer,
  next_attempt_at timestamptz,
  failure_count integer not null default 0,
  refreshed_at timestamptz not null
);
create index if not exists musicbrainz_works_details_due_idx
  on integration.musicbrainz_works (details_priority desc, details_requested_at, mbid)
  where details_requested_at is not null;

create table if not exists integration.musicbrainz_recording_works (
  recording_mbid uuid not null references integration.musicbrainz_recordings(mbid) on delete cascade,
  work_mbid uuid not null references integration.musicbrainz_works(mbid) on delete cascade,
  -- "live", "cover", "instrumental", "partial", "medley", ... as MusicBrainz states them.
  attributes text[] not null default '{}'::text[],
  begin_date text,
  end_date text,
  primary key (recording_mbid, work_mbid)
);
create index if not exists musicbrainz_recording_works_work_idx
  on integration.musicbrainz_recording_works (work_mbid, recording_mbid);

-- work_mbid is a part of / based on / an arrangement of / a medley of related_mbid.
create table if not exists integration.musicbrainz_work_relations (
  work_mbid uuid not null references integration.musicbrainz_works(mbid) on delete cascade,
  related_mbid uuid not null references integration.musicbrainz_works(mbid) on delete cascade,
  relation text not null check (relation in ('part_of', 'based_on', 'arrangement_of', 'medley_of')),
  position integer,
  primary key (work_mbid, related_mbid, relation),
  check (work_mbid <> related_mbid)
);
create index if not exists musicbrainz_work_relations_related_idx
  on integration.musicbrainz_work_relations (related_mbid, relation, position);

create table if not exists integration.musicbrainz_work_credits (
  work_mbid uuid not null references integration.musicbrainz_works(mbid) on delete cascade,
  artist_mbid uuid not null,
  role text not null,
  artist_name text not null,
  primary key (work_mbid, artist_mbid, role)
);

-- recording_mbid is a remix of / samples / ... related_mbid (relation as MusicBrainz names it).
create table if not exists integration.musicbrainz_recording_relations (
  recording_mbid uuid not null references integration.musicbrainz_recordings(mbid) on delete cascade,
  related_mbid uuid not null,
  relation text not null,
  direction text not null check (direction in ('forward', 'backward')),
  title text not null,
  artist_credit text not null default '',
  primary key (recording_mbid, relation, direction, related_mbid)
);

-- A release's tracklist by recording. Positions count audio tracks, as musicbrainz_releases.media does.
create table if not exists integration.musicbrainz_release_recordings (
  release_mbid uuid not null,
  medium_position integer not null,
  track_position integer not null,
  recording_mbid uuid not null references integration.musicbrainz_recordings(mbid) on delete cascade,
  title text not null,
  length_ms integer,
  primary key (release_mbid, medium_position, track_position)
);
create index if not exists musicbrainz_release_recordings_recording_idx
  on integration.musicbrainz_release_recordings (recording_mbid);
create table if not exists integration.musicbrainz_release_recording_reads (
  release_mbid uuid primary key,
  checked_at timestamptz not null
);

-- The releases MusicBrainz lists for a recording, read when its song page asks (at most one page).
create table if not exists integration.musicbrainz_recording_releases (
  recording_mbid uuid not null references integration.musicbrainz_recordings(mbid) on delete cascade,
  release_mbid uuid not null,
  release_group_mbid uuid,
  title text not null,
  artist_credit text not null default '',
  release_date text,
  country text,
  primary_type text,
  secondary_types text[] not null default '{}'::text[],
  primary key (recording_mbid, release_mbid)
);

create table if not exists library.local_track_identities (
  track_id bigint primary key references library.local_tracks(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  state text not null check (state in ('matched', 'unresolved')),
  recording_mbid uuid references integration.musicbrainz_recordings(mbid) on delete restrict,
  release_mbid uuid,
  release_disc integer,
  release_position integer,
  -- Why there is no recording, in words safe to show: never a path or a provider message.
  reason text check (reason is null or reason in (
    'album_undecided', 'edition_undecided', 'not_on_release', 'position_unclear', 'joined_track',
    'length_conflict', 'title_conflict', 'recording_missing', 'release_missing', 'provider_unavailable')),
  evidence text[] not null default '{}'::text[],
  decision_source text not null default 'automatic' check (decision_source in ('automatic', 'manual')),
  -- The file's length when it was matched: another length is another file at the same path.
  matched_seconds numeric(12, 3),
  translated_title text,
  work_section text,
  matcher_version integer not null check (matcher_version >= 1),
  observed_at timestamptz not null,
  updated_at timestamptz not null default now(),
  check ((state = 'matched') = (recording_mbid is not null)),
  check ((state = 'unresolved') = (reason is not null))
);
create index if not exists local_track_identities_recording_idx
  on library.local_track_identities (recording_mbid, track_id) where recording_mbid is not null;
create index if not exists local_track_identities_unresolved_idx
  on library.local_track_identities (library_id, reason, track_id) where state = 'unresolved';

create table if not exists library.inferred_recording_works (
  library_id bigint not null references library.libraries(id) on delete cascade,
  recording_mbid uuid not null references integration.musicbrainz_recordings(mbid) on delete cascade,
  work_mbid uuid not null references integration.musicbrainz_works(mbid) on delete cascade,
  -- What agrees: "same_artist", "same_title", "length_agrees".
  basis text[] not null,
  -- One of the recordings MusicBrainz already links to the work, and how many there are.
  evidence_recording_mbid uuid not null,
  evidence_count integer not null check (evidence_count > 0),
  inferred_at timestamptz not null,
  primary key (library_id, recording_mbid)
);
create index if not exists inferred_recording_works_work_idx
  on library.inferred_recording_works (work_mbid, library_id);

-- Marks have no unique key and no foreign key, so recording one never waits for the worker.
create table if not exists library.track_identity_marks (
  id bigint generated always as identity primary key,
  album_id bigint not null
);
create table if not exists library.track_identity_albums (
  album_id bigint primary key references library.local_albums(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  -- Null once the album is done; a new mark sets it again.
  due_at timestamptz,
  -- Raised by every request, so a result never closes a request made while it was worked out.
  request_number bigint not null default 1,
  failure_count integer not null default 0,
  in_backfill boolean not null default false,
  checked_at timestamptz
);
create index if not exists track_identity_albums_due_idx
  on library.track_identity_albums (in_backfill, due_at, album_id) where due_at is not null;

create table if not exists library.track_identity_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total integer not null check (total >= 0),
  checked integer not null default 0 check (checked >= 0),
  started_at timestamptz not null default now(),
  completed_at timestamptz
);

-- Security definer: every writer of tracks and decisions records marks, without a grant on the marks.
create or replace function library.mark_track_identity_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_tracks' then
    if TG_OP = 'UPDATE' then
      insert into library.track_identity_marks (album_id)
      select distinct changed.album_id from (values (old.album_id), (new.album_id)) changed(album_id)
      where changed.album_id is not null;
    else
      insert into library.track_identity_marks (album_id)
      select distinct added.album_id from track_identity_added added where added.album_id is not null;
    end if;
  else
    insert into library.track_identity_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = new.library_id and albums.album_key = new.album_key;
  end if;
  return null;
end;
$$;
revoke all on function library.mark_track_identity_album() from public;

drop trigger if exists track_identity_track_insert on library.local_tracks;
create trigger track_identity_track_insert
  after insert on library.local_tracks
  referencing new table as track_identity_added
  for each statement execute function library.mark_track_identity_album();
drop trigger if exists track_identity_track_update on library.local_tracks;
create trigger track_identity_track_update
  after update of title, album_id, disc_number, track_number, duration_seconds on library.local_tracks
  for each row when ((old.title, old.album_id, old.disc_number, old.track_number, old.duration_seconds)
    is distinct from (new.title, new.album_id, new.disc_number, new.track_number, new.duration_seconds))
  execute function library.mark_track_identity_album();
drop trigger if exists track_identity_decision_insert on library.local_album_musicbrainz_releases;
create trigger track_identity_decision_insert
  after insert on library.local_album_musicbrainz_releases
  for each row execute function library.mark_track_identity_album();
drop trigger if exists track_identity_decision_update on library.local_album_musicbrainz_releases;
create trigger track_identity_decision_update
  after update of state, release_mbid, release_group_mbid, disc_position, match_quality, track_pairing
  on library.local_album_musicbrainz_releases
  for each row when ((old.state, old.release_mbid, old.release_group_mbid, old.disc_position, old.match_quality,
                      old.track_pairing)
    is distinct from (new.state, new.release_mbid, new.release_group_mbid, new.disc_position, new.match_quality,
                      new.track_pairing))
  execute function library.mark_track_identity_album();

-- Every album already here is worked out once, in the background, after new and changed ones.
insert into library.track_identity_albums (album_id, library_id, due_at, in_backfill)
select albums.id, albums.library_id, now(), true
from library.local_albums albums
where exists (select 1 from library.local_tracks tracks where tracks.album_id = albums.id)
on conflict (album_id) do nothing;
insert into library.track_identity_backfill (library_id, total, completed_at)
select libraries.id, count(albums.album_id), case when count(albums.album_id) = 0 then now() end
from library.libraries libraries
left join library.track_identity_albums albums on albums.library_id = libraries.id and albums.in_backfill
group by libraries.id
on conflict (library_id) do nothing;

-- A new reason for the "remote info update needed" flags. The list grows in several changes at once, so
-- the present list is kept whatever it is.
do $$
declare
  present text;
begin
  select pg_get_expr(conbin, conrelid) into present from pg_constraint
  where conrelid = 'library.musicbrainz_contribution_flags'::regclass
    and conname = 'musicbrainz_contribution_flags_reason_check';
  if present is null then
    raise exception 'musicbrainz_contribution_flags_reason_check is missing';
  elsif position('musicbrainz_work_link_missing' in present) = 0 then
    alter table library.musicbrainz_contribution_flags drop constraint musicbrainz_contribution_flags_reason_check;
    execute format('alter table library.musicbrainz_contribution_flags add constraint'
      ' musicbrainz_contribution_flags_reason_check check ((%s) or reason = ''musicbrainz_work_link_missing'')', present);
  end if;
end $$;

do $$
declare
  written text := 'integration.musicbrainz_recordings, integration.musicbrainz_works,
    integration.musicbrainz_recording_works, integration.musicbrainz_work_relations,
    integration.musicbrainz_work_credits, integration.musicbrainz_recording_relations,
    integration.musicbrainz_release_recordings, integration.musicbrainz_release_recording_reads,
    integration.musicbrainz_recording_releases, library.local_track_identities,
    library.inferred_recording_works, library.track_identity_marks, library.track_identity_albums,
    library.track_identity_backfill';
begin
  execute 'revoke all on ' || written || ' from public';
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    execute 'grant select on ' || written || ' to album_haven_readonly';
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    execute 'grant select, insert, update, delete on ' || written || ' to album_haven_app';
    grant usage, select on sequence library.track_identity_marks_id_seq to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    execute 'grant all privileges on ' || written || ' to album_haven_migrator';
    grant usage, select on sequence library.track_identity_marks_id_seq to album_haven_migrator;
  end if;
end $$;
