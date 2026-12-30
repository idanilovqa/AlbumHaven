-- depends on: 0541_read_the_original_year_of_discogs_masters.sql
-- MusicBrainz Delivery 4: 0541 and 0777 each made integration.discogs_masters, for a different answer: 0541 the
-- original year of a master, 0777 its main release. A row says that Discogs was asked, so one table cannot hold both.
-- The years move to a table of their own, and integration.discogs_masters is left as 0777 makes it, whichever of the
-- two ran first. The years read so far are kept; no album is compared again for the move.
-- Rollback: copy the years back into 0541's columns, put its two triggers back on integration.discogs_masters and drop
-- the new table.
create table if not exists integration.discogs_master_years (
  id bigint primary key check (id > 0),
  -- Null: Discogs names none, and is not asked again.
  original_year smallint check (original_year between 1000 and 9999),
  read_at timestamptz not null
);
comment on table integration.discogs_master_years is
  'The original year of each Discogs master an album with no MusicBrainz release was matched to, asked for once.';
revoke all on table integration.discogs_master_years from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.discogs_master_years to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table integration.discogs_master_years to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update on table integration.discogs_master_years to album_haven_migrator;
  end if;
end;
$$;

do $$
begin
  if exists (select 1 from information_schema.columns
             where table_schema = 'integration' and table_name = 'discogs_masters' and column_name = 'original_year') then
    insert into integration.discogs_master_years (id, original_year, read_at)
    select id, original_year, read_at from integration.discogs_masters where read_at is not null
    on conflict (id) do nothing;
    drop trigger if exists discogs_correction_master_insert on integration.discogs_masters;
    drop trigger if exists discogs_correction_master_update on integration.discogs_masters;
    alter table integration.discogs_masters
      add column if not exists main_release_id bigint references integration.discogs_releases(id) on delete restrict,
      add column if not exists refreshed_at timestamptz;
    -- A row without it was asked for its year alone.
    delete from integration.discogs_masters where refreshed_at is null;
    alter table integration.discogs_masters
      alter column refreshed_at set not null,
      drop column original_year,
      drop column read_at;
  end if;
end;
$$;

-- After the move, which marks no album.
drop trigger if exists discogs_correction_master_insert on integration.discogs_master_years;
create trigger discogs_correction_master_insert after insert on integration.discogs_master_years
  for each row when (new.original_year is not null) execute function library.mark_discogs_master_albums();
drop trigger if exists discogs_correction_master_update on integration.discogs_master_years;
create trigger discogs_correction_master_update after update on integration.discogs_master_years
  for each row when (old.original_year is distinct from new.original_year)
  execute function library.mark_discogs_master_albums();
