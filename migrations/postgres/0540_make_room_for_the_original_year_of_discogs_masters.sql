-- depends on: 0539_store_bonus_tracks_of_other_discogs_editions.sql
-- MusicBrainz Delivery 4: 0541 keeps the original year of a Discogs master in integration.discogs_masters. Where 0777
-- ran first, that table is already there for the main releases, without the columns 0541's triggers name: they are
-- added here, empty, and 0546 gives the years a table of their own. Nothing to do where the table is not there yet.
-- Additive; no row changes. Rollback: drop the two columns.
do $$
begin
  if to_regclass('integration.discogs_masters') is not null then
    alter table integration.discogs_masters
      add column if not exists original_year smallint check (original_year between 1000 and 9999),
      add column if not exists read_at timestamptz;
  end if;
end;
$$;
