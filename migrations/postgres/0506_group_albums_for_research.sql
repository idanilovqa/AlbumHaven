-- depends on: 0505_create_album_research_rounds.sql
-- MusicBrainz Delivery 3: which albums research asks about, and pages that fit with a named difference.
--
-- An album without a match is asked about only once Discogs, which costs nothing, has been asked and lacks it. One
-- Discogs has is compared with that release instead. A match whose album holds tracks no release lists is a group of
-- its own, asked about its extra tracks alone. Additive only; stored decisions do not change.

alter table app.album_research_settings add column if not exists extra_tracks boolean not null default false;

alter table library.research_queue drop constraint if exists research_queue_priority_check;
-- 0: asks no provider (web facts compared again, or a Discogs release checked); 1: not found; 2: a match that is less than
-- perfect; 3: a match with extra local tracks; 4: not found, and Discogs is still to be asked.
alter table library.research_queue add constraint research_queue_priority_check check (priority between 0 and 4);

-- What the answer is about: the album, or only the tracks its matched release lacks.
alter table library.research_answers add column if not exists about text not null default 'album'
  check (about in ('album', 'extra_tracks'));
-- Before rounds were counted, an open answer that was kept had its second opinion; 'not_found' never got one.
update library.research_answers set round = 2
where round = 1 and not second_opinion_due and verdict = 'not_sure' and subject_kind = 'album';

-- How a proving page fits: 'missing' and 'longer' (it lists more tracks), 'extra' (there are more files), 'joined' (a
-- file holds several of its tracks).
alter table library.web_release_pages add column if not exists match_kind text
  check (match_kind in ('exact', 'missing', 'longer', 'extra', 'joined'));
alter table library.web_release_pages add column if not exists difference smallint not null default 0 check (difference >= 0);
-- What differs, or why the page proves nothing.
alter table library.web_release_pages add column if not exists match_note text check (char_length(match_note) between 1 and 200);
-- jsonb-bound: per web page, at most 200 tracks, each {disc, number, start}: where a file that holds several would be cut
alter table library.web_release_pages add column if not exists cuts jsonb not null default '[]'::jsonb
  check (jsonb_typeof(cuts) = 'array' and jsonb_array_length(cuts) <= 200);
-- The album's tracks when the page was compared: with another count the proof is no longer about these files.
alter table library.web_release_pages add column if not exists file_count integer check (file_count > 0);
-- The library owner refused the page for this album: it is never proposed again.
alter table library.web_release_pages add column if not exists rejected_at timestamptz;
update library.web_release_pages set match_kind = 'exact', file_count = jsonb_array_length(tracks)
where proves_album and match_kind is null and jsonb_array_length(tracks) > 0;
create index if not exists web_release_pages_discogs_idx on library.web_release_pages (library_id, proves_album)
  where site = 'discogs.com' and rejected_at is null;

-- The group of an album MusicBrainz lacks, by what Discogs answered: 0, it has the album (a release the library owner
-- refused does not count); 1, it was asked and lacks it, or never will be asked; 4, it is still to be asked: the matchers'
-- lookup of the album is due by the rules of musicbrainz_album_discogs_lookup_postgres. All reads are by key.
create or replace function library.unmatched_research_priority(wanted_library_id bigint, wanted_album_key text)
returns smallint language sql stable set search_path = pg_catalog as $$
  select case
    when exists (
      select 1 from (
        select kept.discogs_release_id from library.local_album_discogs_releases kept
        where kept.library_id = wanted_library_id and kept.album_key = wanted_album_key
        union all
        select lookups.discogs_release_id from library.local_album_discogs_lookups lookups
        where lookups.library_id = wanted_library_id and lookups.album_key = wanted_album_key and lookups.state = 'found') found
      where not exists (select 1 from library.web_release_pages pages
                        where pages.library_id = wanted_library_id and pages.album_key = wanted_album_key
                          and pages.url = 'https://www.discogs.com/release/' || found.discogs_release_id
                          and pages.rejected_at is not null)) then 0
    when exists (select 1 from library.local_album_discogs_lookups lookups
                 where lookups.library_id = wanted_library_id and lookups.album_key = wanted_album_key)
      or exists (select 1 from library.local_album_discogs_releases kept
                 where kept.library_id = wanted_library_id and kept.album_key = wanted_album_key)
      or not exists (
        select 1 from library.local_albums albums
        left join library.local_artist_musicbrainz_matches matches
          on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
        where albums.library_id = wanted_library_id and albums.album_key = wanted_album_key
          and (albums.artist_id is not null or albums.metadata ->> 'album_artist' is not null)
          and matches.state is distinct from 'collaboration'
          and (matches.state is distinct from 'not_found' or matches.decision_source = 'automatic'
               or exists (select 1 from library.local_artist_discogs_identities identities
                          where identities.library_id = albums.library_id and identities.local_artist_id = albums.artist_id))
          and exists (select 1 from library.local_tracks tracks
                      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                        and (not exists (select 1 from library.local_track_files files where files.track_id = tracks.id)
                             or exists (select 1 from library.local_track_files files
                                        where files.track_id = tracks.id and files.scan_cache_stale is false)))
          and not exists (select 1 from library.local_album_release_unlinks unlinks
                          where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key)
          and not exists (select 1 from library.web_release_pages pages
                          where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                            and pages.chosen_at is not null)) then 1
    else 4 end::smallint
$$;

-- 0500's function with the groups.
create or replace function library.research_priority(decision library.local_album_musicbrainz_releases)
returns smallint language sql stable set search_path = pg_catalog as $$
  select case
    when decision.decision_source <> 'automatic' then null
    when decision.state = 'unresolved' then case
      when decision.diagnostic in ('duplicate', 'budget_exhausted') then null
      else library.unmatched_research_priority(decision.library_id, decision.album_key) end
    when decision.state = 'release_group' or decision.certainty_tier is not null or decision.no_matching_edition
      or decision.match_quality = 'ambiguous' then 2
    when exists (select 1 from library.local_album_musicbrainz_leftovers leftovers
                 where leftovers.library_id = decision.library_id and leftovers.album_key = decision.album_key
                   and leftovers.outcome = 'none') then 3
  end::smallint
$$;

-- The album's entry as its decision, Discogs answers and extra tracks now say. Answers about an album that is no longer
-- open for research are history.
create or replace function library.sort_album_for_research(changed_library_id bigint, changed_album_key text)
returns void language plpgsql set search_path = pg_catalog as $$
declare wanted smallint; decided library.local_album_musicbrainz_releases;
begin
  select * into decided from library.local_album_musicbrainz_releases decision
  where decision.library_id = changed_library_id and decision.album_key = changed_album_key;
  if found then
    wanted := library.research_priority(decided);
  elsif exists (select 1 from library.local_albums albums
                join library.local_artist_musicbrainz_matches matches
                  on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
                where albums.library_id = changed_library_id and albums.album_key = changed_album_key
                  and matches.state = 'not_found') then
    -- MusicBrainz lacks the artist, so its albums get no decision.
    wanted := library.unmatched_research_priority(changed_library_id, changed_album_key);
  else
    return;
  end if;
  if wanted is not null then
    perform library.queue_album_research(changed_library_id, changed_album_key, wanted);
  else
    delete from library.research_queue queue
    where queue.library_id = changed_library_id and queue.album_key = changed_album_key and queue.subject_kind = 'album'
      and queue.priority > 0 and queue.lease_owner is null;
  end if;
  update library.research_answers answers set is_current = false
  where answers.library_id = changed_library_id and answers.album_key = changed_album_key and answers.subject_kind = 'album'
    and answers.is_current and (answers.about = 'extra_tracks' and wanted is distinct from 3
      or answers.about = 'album' and coalesce(decided.state, 'unresolved') = 'unresolved' and coalesce(wanted, 0) = 0
         and answers.verdict in ('not_sure', 'not_found'));
end $$;

create or replace function library.queue_research_of_decision()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'DELETE' then
    perform library.retire_album_research(old.library_id, old.album_key, null::library.local_album_musicbrainz_releases);
    return null;
  end if;
  perform library.retire_album_research(new.library_id, new.album_key, new);
  perform library.sort_album_for_research(new.library_id, new.album_key);
  return null;
end $$;

create or replace function library.sort_changed_album_for_research()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'DELETE' then
    perform library.sort_album_for_research(old.library_id, old.album_key);
  else
    perform library.sort_album_for_research(new.library_id, new.album_key);
  end if;
  return null;
end $$;
do $$
declare watched text;
begin
  foreach watched in array array['local_album_discogs_lookups', 'local_album_discogs_releases',
                                 'local_album_musicbrainz_leftovers'] loop
    execute format('drop trigger if exists %I on library.%I', watched || '_research', watched);
    execute format('create trigger %I after insert or update or delete on library.%I'
                   ' for each row execute function library.sort_changed_album_for_research()', watched || '_research', watched);
  end loop;
end $$;

-- 0503's function: the artist's albums without a decision, each in its group.
create or replace function library.queue_research_of_artist()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.sort_album_for_research(albums.library_id, albums.album_key)
  from library.local_albums albums
  where albums.library_id = new.library_id and albums.artist_id = new.local_artist_id
    and not exists (select 1 from library.local_album_musicbrainz_releases decision
                    where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  return null;
end $$;

-- A Discogs release whose track list was read, or read anew: the albums it was found for, by 0404's indexes.
create or replace function library.sort_albums_of_discogs_release_for_research()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.sort_album_for_research(found.library_id, found.album_key)
  from (select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = new.id
        union
        select library_id, album_key from library.local_album_discogs_lookups
        where discogs_release_id = new.id and state = 'found') found;
  return null;
end $$;
drop trigger if exists discogs_releases_research on integration.discogs_releases;
create trigger discogs_releases_research after update of title, tracks, artists on integration.discogs_releases
  for each row when ((old.title, old.tracks, old.artists) is distinct from (new.title, new.tracks, new.artists))
  execute function library.sort_albums_of_discogs_release_for_research();

-- For the app, which may not sort by itself: an album whose page the library owner refused.
create or replace function library.requeue_album_research(changed_library_id bigint, changed_album_key text)
returns void language sql security definer set search_path = pg_catalog as $$
  select library.sort_album_for_research(changed_library_id, changed_album_key)
$$;

revoke all on function library.requeue_album_research(bigint, text), library.unmatched_research_priority(bigint, text), library.sort_album_for_research(bigint, text),
  library.sort_changed_album_for_research(),
  library.sort_albums_of_discogs_release_for_research() from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.unmatched_research_priority(bigint, text),
      library.requeue_album_research(bigint, text) to album_haven_app;
  end if;
end $$;

-- A page that fits with a difference has a label in the Problematic Files index, an exact one takes its place, and a page a
-- person chose is the album's link whether it fits or not; the link is offered only while no page proves the album. Each
-- marks the album for a new look.
create or replace function library.mark_album_of_differing_page()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed library.web_release_pages;
begin
  if tg_op = 'DELETE' then changed := old; else changed := new; end if;
  perform library.mark_problematic_album_dirty(albums.library_id, albums.id) from library.local_albums albums
  where albums.library_id = changed.library_id and albums.album_key = changed.album_key;
  return null;
end $$;
revoke all on function library.mark_album_of_differing_page() from public;
drop trigger if exists web_release_pages_problematic_insert on library.web_release_pages;
create trigger web_release_pages_problematic_insert after insert on library.web_release_pages
  for each row when (new.match_kind is not null or new.chosen_at is not null or new.proves_album) execute function library.mark_album_of_differing_page();
drop trigger if exists web_release_pages_problematic_delete on library.web_release_pages;
create trigger web_release_pages_problematic_delete after delete on library.web_release_pages
  for each row when (old.match_kind is not null or old.chosen_at is not null or old.proves_album) execute function library.mark_album_of_differing_page();
drop trigger if exists web_release_pages_problematic_update on library.web_release_pages;
create trigger web_release_pages_problematic_update after update on library.web_release_pages
  for each row when ((old.match_kind, old.match_note, old.file_count, old.rejected_at, old.chosen_at, old.proves_album)
                     is distinct from (new.match_kind, new.match_note, new.file_count, new.rejected_at, new.chosen_at, new.proves_album))
  execute function library.mark_album_of_differing_page();

-- Once: the albums already decided, each by its new group.
do $$
begin
  perform library.sort_album_for_research(decision.library_id, decision.album_key)
  from library.local_album_musicbrainz_releases decision
  where decision.decision_source = 'automatic'
    and (decision.state = 'unresolved'
         or exists (select 1 from library.local_album_musicbrainz_leftovers leftovers
                    where leftovers.library_id = decision.library_id and leftovers.album_key = decision.album_key
                      and leftovers.outcome = 'none'));
  -- Albums without a decision wait in the queue since 0500.
  perform library.sort_album_for_research(queue.library_id, queue.album_key)
  from library.research_queue queue
  where queue.subject_kind = 'album' and queue.priority = 1
    and not exists (select 1 from library.local_album_musicbrainz_releases decision
                    where decision.library_id = queue.library_id and decision.album_key = queue.album_key);
end $$;
