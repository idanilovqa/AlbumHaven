-- depends on: 0711_keep_cover_answers_of_a_corrected_album.sql
-- MusicBrainz Delivery 9: a cover the check finds clearly wrong gives way to a right one, unless it was chosen in the
-- app: then another one is only suggested. Kept here: which album was searched for another cover under which names,
-- the picture that was replaced, for Undo, what was suggested, and what the cost estimate counts. Additive only;
-- nothing stored is changed, and nothing is put in a queue.
-- Rollback: restore wait_for_cover of 0701 and keep_album_cover_state of 0700, then drop the columns and the function.

-- Which cover an album shows: its file and content, or its linked address.
create or replace function library.shown_cover_key(cover_path text, metadata jsonb)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select md5(coalesce(cover_path, '') || '|' || coalesce(metadata ->> 'cover_revision', '') || '|'
             || case when coalesce(cover_path, '') = '' then coalesce(metadata ->> 'remote_cover_url', '') else '' end)
$$;

alter table library.album_cover_states
  -- The cover the last finished look was at (shown_cover_key): the check of existing covers looks once at each.
  add column if not exists looked_at_cover text check (looked_at_cover ~ '^[0-9a-f]{32}$'),
  -- AlbumNames.signature of the one free search made for a cover in place of a wrong one.
  add column if not exists searched_for_another text check (searched_for_another ~ '^[0-9a-f]{32}$'),
  -- The file that keeps the wrong cover the app's was put in place of: Undo brings it back.
  add column if not exists replaced_cover_path text check (char_length(replaced_cover_path) between 1 and 4096),
  -- The found cover suggested in place of a wrong one, which one that was (shown_cover_key), and why it looks wrong.
  add column if not exists suggested_candidate_id text check (char_length(suggested_candidate_id) between 1 and 256),
  add column if not exists suggested_over text check (suggested_over ~ '^[0-9a-f]{32}$'),
  add column if not exists suggested_because text check (char_length(suggested_because) between 1 and 600),
  -- One key for each wrong picture with the one suggested, the last eight: each is told once, also after it was dismissed.
  add column if not exists suggestions_told text[] not null default '{}' check (cardinality(suggestions_told) <= 8),
  -- For the cost estimate of the check of existing covers: the last answer about the cover the album came with, null while
  -- there is none, and whether its certain release has a cover of its own, which replaces a wrong one without a question.
  add column if not exists shown_cover_said text check (shown_cover_said in ('right', 'wrong', 'not_sure')),
  add column if not exists own_cover_proven boolean not null default false;
create index if not exists album_cover_states_existing_idx
  on library.album_cover_states (by_id_done, shown_cover_said, own_cover_proven) where state = 'waiting' and priority = 3;
create index if not exists album_cover_states_said_idx
  on library.album_cover_states (shown_cover_said) where shown_cover_said is not null;

-- 0701's, except that a linked cover, which has no file, goes on waiting as an existing cover too.
create or replace function library.wait_for_cover(wanted_album_ids bigint[], from_states text[])
returns void language sql set search_path = pg_catalog as $$
  with locked as (
    select states.album_id, nullif(albums.cover_path, '') is null as missing,
           coalesce(albums.metadata ->> 'remote_cover_url', '') <> '' as linked
    from library.album_cover_states states
    join library.local_albums albums on albums.id = states.album_id
    where states.album_id = any(wanted_album_ids) and states.state = any(from_states)
      and (states.state = 'waiting' or not library.cover_is_settled(albums.metadata)
           and (nullif(albums.cover_path, '') is null or library.cover_is_the_apps(albums.id, albums.metadata)))
    order by states.album_id for update of states
  )
  update library.album_cover_states states
  set state = 'waiting', by_id_done = false, attempt_count = 0, next_attempt_at = now(),
      priority = case when states.state = 'waiting' and states.priority = 0 then 0
                      when states.state = 'waiting' and states.priority = 3 and (locked.linked or not locked.missing) then 3
                      when locked.missing then 1 else 2 end,
      requeued = states.lease_owner is not null,
      waiting_since = case when states.state = 'waiting' then states.waiting_since else now() end
  from locked where states.album_id = locked.album_id
$$;

-- 0700's, except for what it says of a chosen cover that waits for a look.
create or replace function library.keep_album_cover_state()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  had_cover constant boolean := nullif(old.cover_path, '') is not null;
  has_cover constant boolean := nullif(new.cover_path, '') is not null;
  musicbrainz_year integer;
begin
  if library.cover_is_chosen(new.metadata) then
    update library.album_cover_states
    set state = 'chosen', reason = null, places = '[]'::jsonb, page_url = null, marked = false, web_search = null,
        lease_owner = null, lease_expires_at = null, requeued = false, replaced_cover_path = null
    where album_id = new.id and state <> 'chosen'
      -- It waits for a look an administrator or the user asked for, and is still the cover it waits with.
      and not (state = 'waiting' and library.cover_is_chosen(old.metadata)
               and library.shown_cover_key(old.cover_path, old.metadata) = library.shown_cover_key(new.cover_path, new.metadata));
    return null;
  end if;
  if library.cover_is_settled(new.metadata) then
    -- Perhaps the owner's: left alone. While leased it is the two covers the check itself just put in.
    update library.album_cover_states set state = 'not_checked', marked = false
    where album_id = new.id and lease_owner is null and (state in ('not_found', 'released_without_cover', 'chosen')
                                                         or state = 'waiting' and priority > 0);
    return null;
  end if;
  if not has_cover then
    if had_cover or library.cover_is_settled(old.metadata) then
      perform library.wait_for_cover(array[new.id], array['not_checked', 'waiting', 'confirmed', 'not_sure', 'chosen']);
    end if;
  elsif library.cover_is_chosen(old.metadata) then
    update library.album_cover_states set state = 'not_checked' where album_id = new.id and state = 'chosen';
  elsif not had_cover or (old.cover_path, old.metadata ->> 'cover_revision') is distinct from (new.cover_path, new.metadata ->> 'cover_revision') then
    if not library.cover_is_the_apps(new.id, new.metadata) then
      -- A file the app did not write: left alone, unless the user asked for this album.
      update library.album_cover_states
      set state = 'not_checked', reason = null, places = '[]'::jsonb, page_url = null, marked = false, web_search = null,
          lease_owner = null, lease_expires_at = null, requeued = false
      where album_id = new.id and state <> 'not_checked' and not (state = 'waiting' and priority = 0);
    -- Another cover than the one looked at. While leased it is the one the check itself just wrote. An album that is
    -- 'not_checked' stays so: a better picture the cover search puts in for its old cover is no reason to ask Claude.
    elsif not exists (select 1 from library.album_cover_states where album_id = new.id and lease_owner is not null) then
      perform library.wait_for_cover(array[new.id], array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover']);
    end if;
  end if;
  if (old.title, old.artist_id, old.corrected_title, old.corrected_album_artist, old.corrected_release_year)
      is distinct from (new.title, new.artist_id, new.corrected_title, new.corrected_album_artist, new.corrected_release_year) then
    select substring(groups.first_release_date from '^[0-9]{4}')::integer into musicbrainz_year
    from library.local_album_musicbrainz_releases decision
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    join integration.musicbrainz_release_groups groups on groups.mbid = coalesce(decision.release_group_mbid, releases.release_group_mbid)
    where decision.library_id = new.library_id and decision.album_key = new.album_key and decision.state <> 'unresolved';
    -- The names the album is asked about by: made or undone, a correction changes them; written into the files, it does not.
    if (coalesce(old.corrected_title, old.title), coalesce(old.corrected_release_year, musicbrainz_year),
        coalesce(old.corrected_album_artist, (select name from library.local_artists where id = old.artist_id)))
        is distinct from (coalesce(new.corrected_title, new.title), coalesce(new.corrected_release_year, musicbrainz_year),
        coalesce(new.corrected_album_artist, (select name from library.local_artists where id = new.artist_id))) then
      perform library.wait_for_cover(array[new.id], array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover']);
      -- A free search under the old name no longer counts: a paid web search waits a day for one under the new name.
      update library.album_cover_states
      set names_changed_at = now(), waiting_since = case when state = 'waiting' then now() else waiting_since end
      where album_id = new.id;
    end if;
  end if;
  return null;
end $$;

revoke all on function library.shown_cover_key(text, jsonb), library.wait_for_cover(bigint[], text[]),
  library.keep_album_cover_state() from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant execute on function library.shown_cover_key(text, jsonb) to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.shown_cover_key(text, jsonb) to album_haven_app;
  end if;
end $$;
