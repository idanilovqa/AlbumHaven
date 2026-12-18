-- depends on: 0280_add_album_original_years.sql
-- A compilation's or a 2-in-1 release group's first year is not an album's original year.
-- Original years the matcher stored before that rule are recomputed once from the stored
-- release groups and releases, with no MusicBrainz request, by a background pass of keyed
-- batches over the library's automatic album decisions; a library owner's manual decision, and an
-- album the library owner kept an edit against, is never touched. The same pass queues, once, the
-- artists of the automatic decisions the matcher would now decide differently from evidence it
-- never stored: an album titled in another script than Latin matched to a Pseudo-Release or a
-- Latin-script release, a disc matched without track evidence, and an album whose untagged
-- tracks sit beside a tagged disc; the normal paced matcher redoes them. This row is its cursor and progress and, once completed_at is set, the
-- completion marker that keeps it from ever running again. Each batch moves the cursor in its
-- own transaction, so an interrupted pass resumes where it stopped. It holds no user choice;
-- rollback leaves the table unused.
create table if not exists library.musicbrainz_original_year_repair (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  total_decisions bigint not null check (total_decisions >= 0),
  checked_decisions bigint not null default 0 check (checked_decisions >= 0),
  repaired_decisions bigint not null default 0 check (repaired_decisions >= 0),
  requeued_decisions bigint not null default 0 check (requeued_decisions >= 0),
  after_album_key text,
  started_at timestamptz not null,
  completed_at timestamptz
);

comment on table library.musicbrainz_original_year_repair is
  'The one-time recomputation of stored original years: cursor, progress and completion marker.';

revoke all on table library.musicbrainz_original_year_repair from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.musicbrainz_original_year_repair to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_original_year_repair to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_original_year_repair to album_haven_migrator;
  end if;
end
$privileges$;
