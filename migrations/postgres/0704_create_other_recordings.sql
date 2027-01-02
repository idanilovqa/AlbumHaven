-- depends on: 0703_create_edition_covers.sql
-- MusicBrainz Delivery 9: a re-recording has the original's artist and title, and a cover of its own. What is known of the
-- other release groups an album's one could be mistaken for, so a cover of one of them is never taken for the album's.
-- Additive only. Nothing here changes a cover.

create table if not exists integration.release_group_namesakes (
  release_group_mbid uuid primary key,
  -- jsonb-bound: per release group, at most 6 others: {id, title, year, signature of its front cover}.
  others jsonb not null check (jsonb_typeof(others) = 'array' and jsonb_array_length(others) <= 6),
  looked_at timestamptz not null
);

-- jsonb-bound: per album, one finding: the recording whose cover it shows, and the pages of both release groups.
alter table library.album_cover_states add column if not exists other_recording jsonb
  check (other_recording is null or jsonb_typeof(other_recording) = 'object');

revoke all on table integration.release_group_namesakes from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.release_group_namesakes to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table integration.release_group_namesakes to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table integration.release_group_namesakes to album_haven_migrator;
  end if;
end $$;
