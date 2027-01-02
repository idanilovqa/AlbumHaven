-- depends on: 0395_allow_musicbrainz_track_order_kind.sql
-- MusicBrainz Delivery 2: the matcher proposes an album's track order when it decides the album
-- (kind 'track_order', 0395). Decisions stored before that get their proposals once, from the stored
-- decisions with no MusicBrainz request, by a background pass of keyed batches over the library's
-- album decisions, after the original-year repair (0289) has completed. This row is its cursor and
-- progress and, once completed_at is set, the completion marker that keeps it from ever running
-- again. Each batch moves the cursor in its own transaction, so an interrupted pass resumes where it
-- stopped. It holds no user choice; rollback leaves the table unused.
create table if not exists library.musicbrainz_track_order_backfill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_decisions bigint not null check (total_decisions >= 0),
  checked_decisions bigint not null default 0 check (checked_decisions >= 0),
  proposed_albums bigint not null default 0 check (proposed_albums >= 0),
  after_album_key text,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.musicbrainz_track_order_backfill is
  'The one-time track-order proposals for decisions stored before them: cursor, progress and completion marker.';

revoke all on table library.musicbrainz_track_order_backfill from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.musicbrainz_track_order_backfill to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_track_order_backfill to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_track_order_backfill to album_haven_migrator;
  end if;
end
$privileges$;
