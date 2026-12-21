-- depends on: 0455_compare_richer_discogs_titles.sql
-- MusicBrainz Delivery 2: a refresh of every compared album shows how far it is.
--
-- Compare rules version 11 (0455) reaches any compared album, so each album with a MusicBrainz decision or a
-- Discogs match is marked once, here, as one run per library. A run row holds how many albums it marked and how
-- many of those the background refresh has checked: the refresh counts a run's marks in the transaction that
-- clears them, and the Edits Queue reads the library's open run by key, "Updating suggestions: N of M albums".
-- Marks keep no foreign key (0260), so recording one never waits on a run.

create table if not exists library.musicbrainz_correction_refresh_runs (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  reason text not null,
  total_albums bigint not null default 0 check (total_albums >= 0),
  checked_albums bigint not null default 0 check (checked_albums >= 0),
  started_at timestamptz not null default now(),
  completed_at timestamptz
);

create index if not exists musicbrainz_correction_refresh_runs_open_idx
  on library.musicbrainz_correction_refresh_runs (library_id, id) where completed_at is null;

comment on table library.musicbrainz_correction_refresh_runs is
  'A refresh of every compared album of a library: albums marked, albums checked, and completion.';

alter table library.musicbrainz_correction_refresh_marks add column if not exists run_id bigint;

revoke all on table library.musicbrainz_correction_refresh_runs from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table library.musicbrainz_correction_refresh_runs to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_correction_refresh_runs to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_correction_refresh_runs to album_haven_migrator;
  end if;
end
$privileges$;

-- One run per library, its albums marked once (insert-only), its total the marks it inserted.
do $runs$
declare
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-11') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, run
    from library.local_albums albums
    where albums.library_id = library
      and (exists (select 1 from library.local_album_musicbrainz_releases decision
                   where decision.library_id = albums.library_id and decision.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_releases fallback
                      where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
           or exists (select 1 from library.local_album_discogs_lookups lookup
                      where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                        and lookup.state = 'found'));
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
