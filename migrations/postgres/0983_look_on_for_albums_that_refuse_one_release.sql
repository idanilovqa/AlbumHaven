-- depends on: 0446_add_discogs_release_musicbrainz_releases.sql
-- depends on: 0526_ask_about_each_album_once.sql
-- depends on: 0726_look_further_for_albums_discogs_cannot_prove.sql
-- depends on: 0794_ask_who_settled_an_album_only_for_a_group.sql
-- depends on: 0797_keep_a_proven_release_beside_its_own_group.sql
-- depends on: 0973_let_an_unlink_refuse_one_release_only.sql
-- MusicBrainz Delivery 3: an album that refuses one release only (0973) is not settled by its owner. The free steps look
-- for it and it counts among the albums still open, but that release, and the Discogs release that is the same one
-- (0446), settles nothing for it. An unlink of every release settles an album as before.
-- Four functions are replaced whole, each with this one change: 0526's album_settled_by_owner, sort_album_for_research and
-- retire_research_of_unlinked_album, and 0726's unmatched_research_priority. 0794's function asks the first and stays.
-- Rollback: restore those four functions and 0500's trigger, and drop the trigger on the suggestions.

-- Whether the album refuses the release that this page is: a Discogs release known to be the refused MusicBrainz release,
-- or one of the refused release group where the unlink names no release. By key; an album without an unlink is one read.
create or replace function library.album_refuses_page(wanted_library_id bigint, wanted_album_key text, wanted_url text)
returns boolean language sql stable set search_path = pg_catalog as $$
  select exists (
    select 1 from library.local_album_release_unlinks unlinks
    where unlinks.library_id = wanted_library_id and unlinks.album_key = wanted_album_key and unlinks.only_this_release
      and exists (
        select 1 from integration.discogs_release_musicbrainz_releases links
        where links.release_mbid = any(case when unlinks.unlinked_release_mbid is not null then array[unlinks.unlinked_release_mbid]
                else array(select releases.mbid from integration.musicbrainz_releases releases
                           where releases.release_group_mbid = unlinks.unlinked_release_group_mbid) end)
          and wanted_url = 'https://www.discogs.com/release/' || links.discogs_release_id))
$$;

-- Whether the look-up found nothing for the album but the one release it refuses: it then has suggestions and no decision.
create or replace function library.only_refused_release_found(wanted_library_id bigint, wanted_album_key text)
returns boolean language sql stable set search_path = pg_catalog as $$
  select exists (select 1 from library.local_album_release_unlinks unlinks
                 where unlinks.library_id = wanted_library_id and unlinks.album_key = wanted_album_key and unlinks.only_this_release)
     and exists (select 1 from library.local_album_musicbrainz_release_suggestions suggestions
                 where suggestions.library_id = wanted_library_id and suggestions.album_key = wanted_album_key)
     and not exists (select 1 from library.local_album_musicbrainz_releases decision
                     where decision.library_id = wanted_library_id and decision.album_key = wanted_album_key)
$$;

-- Whether the library owner decided what the album is: a page they chose, or that it is none of MusicBrainz' releases.
create or replace function library.album_settled_by_owner(wanted_library_id bigint, wanted_album_key text)
returns boolean language sql stable set search_path = pg_catalog as $$
  select exists (select 1 from library.local_album_release_unlinks unlinks
                 where unlinks.library_id = wanted_library_id and unlinks.album_key = wanted_album_key and not unlinks.only_this_release)
      or exists (select 1 from library.web_release_pages pages
                 where pages.library_id = wanted_library_id and pages.album_key = wanted_album_key and pages.chosen_at is not null)
$$;

-- 0726's function: the refused release on Discogs is no release Discogs has for the album.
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
      where not library.album_refuses_page(wanted_library_id, wanted_album_key, 'https://www.discogs.com/release/' || found.discogs_release_id)
        and not exists (select 1 from library.web_release_pages pages
                        where pages.library_id = wanted_library_id and pages.album_key = wanted_album_key
                          and pages.url = 'https://www.discogs.com/release/' || found.discogs_release_id
                          and (pages.rejected_at is not null or not pages.proves_album))) then 0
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
                          where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
                            and not unlinks.only_this_release)
          and not exists (select 1 from library.web_release_pages pages
                          where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                            and pages.chosen_at is not null)) then 1
    else 4 end::smallint
$$;

-- 0526's function: an album whose look-up found only the release it refuses is open for research, too.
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
                  and matches.state = 'not_found')
     or library.only_refused_release_found(changed_library_id, changed_album_key) then
    -- MusicBrainz lacks the artist, so its albums get no decision; or the look-up found only the release the album refuses.
    wanted := library.unmatched_research_priority(changed_library_id, changed_album_key);
  else
    return;
  end if;
  perform library.group_album_for_research(changed_library_id, changed_album_key, wanted);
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

-- An answer that names the refused release is history. An album that refuses every release leaves its group as well, also
-- when it refused only one before.
create or replace function library.retire_research_of_unlinked_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if new.only_this_release then
    update library.research_answers answers set is_current = false
    where answers.library_id = new.library_id and answers.album_key = new.album_key and answers.subject_kind = 'album'
      and answers.is_current
      and case when new.unlinked_release_mbid is not null then answers.proposed_release_mbid = new.unlinked_release_mbid
               else answers.proposed_release_group_mbid = new.unlinked_release_group_mbid end;
    perform library.sort_album_for_research(new.library_id, new.album_key);
  else
    perform library.retire_album_research(new.library_id, new.album_key, null::library.local_album_musicbrainz_releases);
    perform library.group_album_for_research(new.library_id, new.album_key, null);
  end if;
  return null;
end $$;

drop trigger if exists local_album_release_unlinks_research on library.local_album_release_unlinks;
create trigger local_album_release_unlinks_research
  after insert or update of only_this_release, unlinked_release_mbid, unlinked_release_group_mbid
  on library.local_album_release_unlinks
  for each row execute function library.retire_research_of_unlinked_album();

-- The look-up found only the refused release: the album is sorted, and compared without that release's Discogs page. At
-- the end of the look-up's transaction, which stores what the Discogs release is after the suggestions.
create or replace function library.sort_album_left_without_a_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if library.only_refused_release_found(new.library_id, new.album_key) then
    perform library.sort_album_for_research(new.library_id, new.album_key);
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = new.library_id and albums.album_key = new.album_key;
  end if;
  return null;
end $$;

drop trigger if exists local_album_release_suggestions_research on library.local_album_musicbrainz_release_suggestions;
create constraint trigger local_album_release_suggestions_research
  after insert on library.local_album_musicbrainz_release_suggestions
  deferrable initially deferred
  for each row when (new.rank = 1) execute function library.sort_album_left_without_a_release();

revoke all on function library.album_refuses_page(bigint, text, text), library.only_refused_release_found(bigint, text),
  library.sort_album_left_without_a_release() from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.album_refuses_page(bigint, text, text),
      library.only_refused_release_found(bigint, text) to album_haven_app;
  end if;
end $$;

-- The few albums that refuse one release already: only parts of a split unlinked album do.
select library.sort_album_for_research(unlinks.library_id, unlinks.album_key)
from library.local_album_release_unlinks unlinks where unlinks.only_this_release;
