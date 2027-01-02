-- The plays a classical piece has under its composer's name (lastfm_composers). Additive only. Rollback:
--   drop table if exists integration.lastfm_composer_songs;
--   alter table integration.lastfm_popularity drop column if exists composer_plays;
--   alter table integration.lastfm_song_lookups drop column if exists guessed;
--   alter table integration.lastfm_artist_pages drop column if exists tags_read_at;

-- names: who may have composed the song. artist and title: its page under the composer; empty when it has none.
create table if not exists integration.lastfm_composer_songs (
  track_id bigint primary key references library.local_tracks(id) on delete cascade,
  names text[] not null,
  artist text not null default '',
  title text not null default '',
  plays bigint not null default 0,
  listeners bigint,
  looked_at timestamptz,
  due_at timestamptz not null default now()
);

create index if not exists lastfm_composer_songs_due_idx
  on integration.lastfm_composer_songs (due_at, track_id);

-- How many of the plays are the composer's; null when none are.
alter table integration.lastfm_popularity add column if not exists composer_plays bigint;

-- The song was found under the names of its file and folders, not of its tags.
alter table integration.lastfm_song_lookups add column if not exists guessed boolean not null default false;

-- When the page's tags were last read; a page can have none.
alter table integration.lastfm_artist_pages add column if not exists tags_read_at timestamptz;

update integration.lastfm_artist_pages page set tags_read_at = coalesce(page.full_fetched_at, page.created_at)
where page.tags_read_at is null
  and exists (select 1 from integration.lastfm_artist_tags tag where tag.page_id = page.id);

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.lastfm_composer_songs to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.lastfm_composer_songs to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all on integration.lastfm_composer_songs to album_haven_migrator;
  end if;
end
$$;
