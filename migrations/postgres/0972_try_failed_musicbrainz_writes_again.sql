-- depends on: 0961_store_the_edits_queue_by_state.sql
-- MusicBrainz Delivery 2: a write of the Edits Queue that was started and left files as they were is tried again by
-- itself (musicbrainz_write_tries.py).
--
-- musicbrainz_write_tries: one row for each album or loose track with changes of a started write still to be written.
-- It is made when the write starts and goes once the changes are written, so a write the app's stop cut short goes on
-- after the next start. The writer's one-minute pass reads the due rows by the index on next_at, never the queue.
-- Rows are made by a started write alone; this migration makes none.
--
-- write_failure: why a loose track's change was left as it was, beside write_failed_at (0961), as an album's says it.
--
-- Rollback: drop the table and the column. Nothing is tried again then; every change stays to be written.
create table if not exists library.musicbrainz_write_tries (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint references library.local_albums(id) on delete cascade,
  track_id bigint references library.local_tracks(id) on delete cascade,
  item text generated always as (coalesce('album:' || album_id::text, 'track:' || track_id::text)) stored primary key,
  account_id bigint not null,
  started_at timestamptz not null,
  -- jsonb-bound: per album or loose track, one entry for each of its changes to write, named by its change.
  rows jsonb check (jsonb_typeof(rows) = 'array'),
  attempts smallint not null default 0 check (attempts between 0 and 6),
  next_at timestamptz not null,
  reason text check (char_length(reason) between 1 and 1024),
  check (num_nonnulls(album_id, track_id) = 1),
  check (attempts = 0 or rows is not null)
);
comment on table library.musicbrainz_write_tries is
  'Changes of a started Edits Queue write that are still to be written, and when they are tried next.';
comment on column library.musicbrainz_write_tries.account_id is
  'Who started the write; it is tried again as this account, while it owns the library.';
comment on column library.musicbrainz_write_tries.rows is
  'The changes to write; null: every change of the album that was to be written when the write started.';
comment on column library.musicbrainz_write_tries.next_at is
  'When it is tried next; infinity after the last try, until Write to files is started again.';
create index if not exists musicbrainz_write_tries_due_idx
  on library.musicbrainz_write_tries (library_id, next_at, item);
create index if not exists musicbrainz_write_tries_album_idx
  on library.musicbrainz_write_tries (album_id) where album_id is not null;
create index if not exists musicbrainz_write_tries_track_idx
  on library.musicbrainz_write_tries (track_id) where track_id is not null;

alter table library.local_track_musicbrainz_corrections
  add column if not exists write_failure text check (char_length(write_failure) between 1 and 1024);

revoke all on table library.musicbrainz_write_tries from public;
do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.musicbrainz_write_tries to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_write_tries to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_write_tries to album_haven_migrator;
  end if;
end
$privileges$;
