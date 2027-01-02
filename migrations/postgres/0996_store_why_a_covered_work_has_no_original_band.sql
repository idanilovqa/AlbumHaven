-- depends on: 0762_store_musicbrainz_cover_credits.sql
-- MusicBrainz Delivery 2: cover credits. A covered work whose original band cannot be told is stored as
-- 'undetermined' (0762) without saying why. The look-up now stores the way it ended, so the works can be counted
-- by it and the rule improved where it fails most. Works looked up before this keep no way until they are read
-- again.
-- The second table is the marker of a one-time pass that reads the undetermined works again after the rule
-- changed: it runs only while its one row exists and is not completed, and nothing here creates that row.
-- Additive only: rollback leaves the column and the table unused; nothing here holds a user choice.

alter table integration.musicbrainz_work_originals
  add column if not exists undetermined_way text;

do $constraints$
begin
  if not exists (select 1 from pg_catalog.pg_constraint
                 where conname = 'musicbrainz_work_originals_undetermined_way_check') then
    alter table integration.musicbrainz_work_originals
      add constraint musicbrainz_work_originals_undetermined_way_check check (
        undetermined_way is null
        or (state is not distinct from 'undetermined'
            and undetermined_way in ('too_many_recordings', 'none_dated', 'all_covers', 'tie', 'no_credit')));
  end if;
end
$constraints$;

comment on column integration.musicbrainz_work_originals.undetermined_way is
  'Why no original band is named: too many recordings to read, none dated, all covers, a tie, or no credit.';

-- The undetermined works, walked in key order by the pass that reads them again.
create index if not exists musicbrainz_work_originals_undetermined_idx
  on integration.musicbrainz_work_originals (work_mbid)
  where state = 'undetermined';

create table if not exists integration.musicbrainz_work_original_rereads (
  only_row boolean primary key default true check (only_row),
  -- The last work the pass made wait again; it goes on after it.
  last_work_mbid uuid,
  total integer not null check (total >= 0),
  done integer not null default 0 check (done >= 0),
  started_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  completed_at timestamptz
);

comment on table integration.musicbrainz_work_original_rereads is
  'How far the one-time pass that reads the undetermined covered works again has come; no row: no pass.';

revoke all on table integration.musicbrainz_work_original_rereads from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update on table integration.musicbrainz_work_original_rereads to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table integration.musicbrainz_work_original_rereads to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table integration.musicbrainz_work_original_rereads
      to album_haven_migrator;
  end if;
end
$privileges$;
