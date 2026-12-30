-- depends on: 0521_list_connected_resources.sql
-- MusicBrainz Delivery 3: albums whose album or artist has no genre from MusicBrainz, Discogs or the files' own tags, found
-- by the research worker a batch at a time once the server's owner switches the genre search on. Off by default; nothing is
-- asked without an approved run. Additive only.

alter table app.album_research_settings add column if not exists genres boolean not null default false;
-- How far the look for such albums has come: the last album id checked, how many were checked, and when it reached the end.
alter table app.album_research_settings add column if not exists genres_checked_to bigint not null default 0;
alter table app.album_research_settings add column if not exists genres_checked integer not null default 0;
alter table app.album_research_settings add column if not exists genres_checked_at timestamptz;

create table if not exists library.genre_gaps (
  library_id bigint not null,
  album_key text not null,
  -- 'artist' only on one album of the artist: one question tells of both.
  lacks text[] not null check (lacks <@ array['album', 'artist'] and cardinality(lacks) between 1 and 2),
  found_at timestamptz not null default now(),
  -- Asked once, whatever came of it.
  asked_at timestamptz,
  primary key (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create index if not exists genre_gaps_waiting_idx on library.genre_gaps (library_id, album_key) where asked_at is null;

revoke all on table library.genre_gaps from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.genre_gaps to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.genre_gaps to album_haven_app;
  end if;
end $$;
