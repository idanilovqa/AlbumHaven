-- depends on: 0502_create_web_facts.sql
-- MusicBrainz Delivery 3: research asks about unmatched albums first. Doubtful matches stay in the queue (priority 2),
-- with why they are doubtful (library.research_doubt), and are asked about once the setting below says so. An artist
-- MusicBrainz lacks is asked about only within the question about one of its unmatched albums. Additive only.

-- No row: only albums that are not matched.
create table if not exists app.album_research_settings (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  doubtful_matches boolean not null,
  updated_at timestamptz not null default now()
);

-- Why an automatic match is doubtful, for a list of them; null for every other decision.
create or replace function library.research_doubt(decision library.local_album_musicbrainz_releases)
returns text language sql stable set search_path = pg_catalog as $$
  select case when library.research_priority(decision) = 2 then
    case when decision.state = 'release_group' then 'no_edition_known'
         when decision.no_matching_edition then 'no_matching_edition'
         when decision.match_quality = 'ambiguous' then 'tracks_not_placed'
         else 'incomplete_evidence' end end
$$;
revoke all on function library.research_doubt(library.local_album_musicbrainz_releases) from public;

-- 0500's function without the artist's own entry: its albums carry the question.
create or replace function library.queue_research_of_artist()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.queue_album_research(albums.library_id, albums.album_key, 1::smallint)
  from library.local_albums albums
  where albums.library_id = new.library_id and albums.artist_id = new.local_artist_id
    and not exists (select 1 from library.local_album_musicbrainz_releases decision
                    where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  return null;
end $$;
delete from library.research_queue where subject_kind = 'artist' and priority = 1;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table app.album_research_settings to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table app.album_research_settings to album_haven_app;
    grant execute on function library.research_doubt(library.local_album_musicbrainz_releases) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table app.album_research_settings to album_haven_migrator;
  end if;
end $$;
