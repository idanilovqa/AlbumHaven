-- A song keeps the names its Last.fm numbers were found under: an edited title or artist no longer loses its
-- plays or its public count. Written by the edit itself, for songs that have a number at that moment; read by the
-- song (primary key). The artists an edit touched are also counted again soon (recount_due), not at their next
-- refresh. Additive only. Rollback:
--   drop table if exists integration.lastfm_earlier_song_names;
--   alter table integration.lastfm_changed_artists drop column if exists recount_due;
--   and the three functions as 0733 has them.
create table if not exists integration.lastfm_earlier_song_names (
  track_id bigint not null references library.local_tracks (id) on delete cascade,
  title text not null,
  artist text not null default '',
  noted_at timestamptz not null default now(),
  primary key (track_id, title, artist)
);

alter table integration.lastfm_changed_artists add column if not exists recount_due boolean not null default false;
create index if not exists lastfm_changed_artists_recount_due
  on integration.lastfm_changed_artists (changed_at) where recount_due;

-- One pass over the changed rows serves both writes. The earlier name is the one a song had while it had plays or
-- a public count; names are cut to what an index row holds.
create or replace function integration.lastfm_note_changed_tracks() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  execute $sql$
  with changed as materialized (
    select old_rows.id, new_rows.library_id, old_rows.title as old_title,
           old_rows.artist_id as old_artist_id, new_rows.artist_id,
           old_rows.album_id as old_album_id, new_rows.album_id,
           (old_rows.title, old_rows.artist_id) is distinct from (new_rows.title, new_rows.artist_id) as renamed
    from old_rows join new_rows on new_rows.id = old_rows.id
    where (old_rows.title, old_rows.artist_id, old_rows.album_id, old_rows.track_number, old_rows.duration_seconds)
      is distinct from
      (new_rows.title, new_rows.artist_id, new_rows.album_id, new_rows.track_number, new_rows.duration_seconds)
  ), earlier as (
    insert into integration.lastfm_earlier_song_names (track_id, title, artist)
    select changed.id, left(changed.old_title, 400), coalesce(left(artist.name, 400), '')
    from changed left join library.local_artists artist on artist.id = changed.old_artist_id
    where changed.renamed and changed.old_title <> ''
      and (exists (select 1 from integration.lastfm_popularity counted
                   where counted.kind = 'track' and counted.local_id = changed.id)
           or exists (select 1 from integration.lastfm_track_plays played where played.track_id = changed.id))
    on conflict do nothing
  )
  insert into integration.lastfm_changed_artists (library_id, artist_id, recount_due)
  select distinct changed.library_id, noted.artist_id, true
  from changed
  cross join lateral (
    select changed.old_artist_id as artist_id
    union all select changed.artist_id
    union all select album.artist_id from library.local_albums album
              where album.id in (changed.old_album_id, changed.album_id)
  ) noted
  where noted.artist_id is not null
  on conflict (library_id, artist_id) do update set changed_at = now(), recount_due = true;
  $sql$;
  return null;
end
$$;

create or replace function integration.lastfm_note_changed_albums() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  execute $sql$
  insert into integration.lastfm_changed_artists (library_id, artist_id, recount_due)
  select distinct changed.library_id, noted.artist_id, true
  from (
    select new_rows.id, new_rows.library_id, old_rows.artist_id as old_artist_id, new_rows.artist_id
    from old_rows join new_rows on new_rows.id = old_rows.id
    where (old_rows.title, old_rows.artist_id) is distinct from (new_rows.title, new_rows.artist_id)
  ) changed
  cross join lateral (
    select changed.old_artist_id as artist_id
    union all select changed.artist_id
    union all select track.artist_id from library.local_tracks track where track.album_id = changed.id
  ) noted
  where noted.artist_id is not null
  on conflict (library_id, artist_id) do update set changed_at = now(), recount_due = true;
  $sql$;
  return null;
end
$$;

create or replace function integration.lastfm_note_changed_artists() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  execute $sql$
  insert into integration.lastfm_changed_artists (library_id, artist_id, recount_due)
  select distinct new_rows.library_id, new_rows.id, true
  from old_rows join new_rows on new_rows.id = old_rows.id
  where old_rows.name is distinct from new_rows.name
  on conflict (library_id, artist_id) do update set changed_at = now(), recount_due = true;
  $sql$;
  return null;
end
$$;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_earlier_song_names to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_earlier_song_names to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_earlier_song_names to album_haven_migrator;
  end if;
end
$$;
