-- depends on: 0601_create_artist_subsections.sql
-- MusicBrainz Delivery 9: covers fetched by release id, what Claude said about each cover found for an album, and the
-- state of every album's cover. Additive only. Nothing here changes a cover, a cover selection or its origin.
--
-- library.album_cover_states has one row per album, kept current by the triggers below. Only 'waiting' rows are looked
-- at. A cover the app did not write itself is 'not_checked' and never waits by itself: it came with the album.

create table if not exists library.album_cover_states (
  album_id bigint primary key references library.local_albums(id) on delete cascade,
  -- 'not_checked': its cover is not the app's; 'waiting': no cover, or one the app took that is not settled;
  -- 'not_found': searched well, which is no proof that none exists; 'released_without_cover': a page says so;
  -- 'chosen': the library owner chose it, so it is never looked at.
  state text not null check (state in ('not_checked', 'waiting', 'confirmed', 'not_sure', 'not_found',
                                       'released_without_cover', 'chosen')),
  reason text check (char_length(reason) between 1 and 600),
  -- jsonb-bound: per album, at most 8 names of the places looked in.
  places jsonb not null default '[]'::jsonb check (jsonb_typeof(places) = 'array' and jsonb_array_length(places) <= 8),
  -- The page that says the album was released without a cover.
  page_url text check (page_url is null or (char_length(page_url) between 9 and 2048 and page_url ~ '^https://')),
  checked_at timestamptz,
  -- The cover shown has edition words, a sticker or a banner: its search stays open, as for a small cover.
  marked boolean not null default false,
  -- jsonb-bound: per album, one web search's answer with at most 6 covers. Kept so it is not paid for twice.
  web_search jsonb check (web_search is null or (jsonb_typeof(web_search) = 'object' and jsonb_array_length(web_search -> 'covers') <= 6)),
  -- While waiting. 0: the user asked for this album; 1: no cover; 2: a cover that is not settled.
  priority smallint not null default 1 check (priority in (0, 1, 2)),
  -- Its release's own covers were fetched, which needs no AI provider: every album's come before any judgment.
  by_id_done boolean not null default false,
  attempt_count integer not null default 0 check (attempt_count >= 0),
  next_attempt_at timestamptz not null default now(),
  lease_owner text check (lease_owner is null or char_length(lease_owner) between 1 and 128),
  lease_expires_at timestamptz,
  -- Changed again while leased: the finished lease leaves it waiting for another look.
  requeued boolean not null default false,
  waiting_since timestamptz not null default now(),
  -- A cover search before this asked for the album by another name.
  names_changed_at timestamptz,
  -- The approval (app.cover_check_settings.approved_at) this album was last counted for.
  checked_under timestamptz,
  check ((lease_owner is null) = (lease_expires_at is null))
);
create index if not exists album_cover_states_due_idx
  on library.album_cover_states ((priority > 0), by_id_done, priority, next_attempt_at, album_id) where state = 'waiting';
create index if not exists album_cover_states_marked_idx on library.album_cover_states (album_id) where marked;

-- The approval of paid cover checks: none without a row. An administrator approves a number of albums and a cost limit;
-- the app reads it before every paid call and turns itself off when either is used up.
create table if not exists app.cover_check_settings (
  singleton boolean primary key default true check (singleton),
  enabled boolean not null default false,
  approved_at timestamptz,
  album_limit integer not null default 0 check (album_limit >= 0),
  album_count integer not null default 0 check (album_count between 0 and album_limit),
  cost_limit_usd numeric(12, 6) not null default 0 check (cost_limit_usd >= 0),
  -- What ended the last approval; null when an administrator did, or while it holds.
  used_up text check (used_up is null or used_up in ('albums', 'cost') and not enabled),
  updated_at timestamptz not null default now(),
  check (not enabled or approved_at is not null and album_limit > 0 and cost_limit_usd > 0)
);
-- What was spent under an approval.
create index if not exists research_calls_cover_idx on ops.research_calls (started_at)
  where task in ('cover_check', 'cover_check_again', 'cover_pair', 'cover_search');

-- What the Cover Art Archive has as the front of a release or release group: one row per release asked about.
create table if not exists integration.cover_art_archive_fronts (
  entity text not null check (entity in ('release', 'release-group')),
  mbid uuid not null,
  -- jsonb-bound: per release, at most 4 pictures, each {url, thumbnail_url}; empty: it has none.
  fronts jsonb not null check (jsonb_typeof(fronts) = 'array' and jsonb_array_length(fronts) <= 4),
  looked_at timestamptz not null,
  primary key (entity, mbid)
);

-- Each online picture looked at for an album, so none is downloaded for a judgment twice.
create table if not exists library.album_cover_pictures (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  url text not null check (char_length(url) between 8 and 4096 and url ~ '^https?://'),
  source text not null check (char_length(source) between 1 and 64),
  -- The release the picture was fetched for by its id; null for one a search found.
  by_id text check (by_id in ('release', 'release_group', 'discogs_release')),
  entity_id text check (entity_id is null or char_length(entity_id) between 1 and 64),
  album_url text check (album_url is null or char_length(album_url) <= 2048),
  width integer check (width is null or width > 0),
  height integer check (height is null or height > 0),
  signature text check (signature is null or char_length(signature) between 1 and 1100),
  -- Why the file cannot be a cover; null for a usable one.
  problem text check (problem in ('unreadable', 'too_small', 'not_square', 'gone')),
  seen_at timestamptz not null default now(),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  check ((by_id is null) = (entity_id is null)),
  check ((signature is null) = (width is null) and (width is null) = (height is null)),
  check (signature is not null or problem is not null)
);
create unique index if not exists album_cover_pictures_url_idx
  on library.album_cover_pictures (library_id, album_key, md5(url));

create table if not exists library.album_cover_verdicts (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  signature text not null check (char_length(signature) between 1 and 1100),
  -- md5 of the names and the release the question gave: an album renamed or matched anew since is another question.
  names_signature text not null check (names_signature ~ '^[0-9a-f]{32}$'),
  verdict text not null check (verdict in ('right', 'wrong', 'not_sure')),
  reason text not null check (char_length(reason) between 1 and 600),
  -- Edition words, a sticker, a banner or a shop overlay: such a cover loses to a clean one.
  marked boolean not null default false,
  -- The first model was not sure, and the stronger one is still to be asked.
  second_opinion_due boolean not null default false,
  provider text not null check (provider in ('claude', 'openai')),
  model text not null check (char_length(model) between 1 and 128),
  judged_at timestamptz not null,
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create unique index if not exists album_cover_verdicts_signature_idx
  on library.album_cover_verdicts (library_id, album_key, md5(signature));

-- Two different right covers of one album: whether the album truly has both, and which came first.
create table if not exists library.album_cover_pair_verdicts (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  first_signature text not null check (char_length(first_signature) between 1 and 1100),
  second_signature text not null check (char_length(second_signature) between 1 and 1100),
  names_signature text not null check (names_signature ~ '^[0-9a-f]{32}$'),
  verdict text not null check (verdict in ('two_covers', 'one_cover', 'not_sure')),
  original text check (original in ('first', 'second')),
  reason text not null check (char_length(reason) between 1 and 600),
  provider text not null check (provider in ('claude', 'openai')),
  model text not null check (char_length(model) between 1 and 128),
  judged_at timestamptz not null,
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create unique index if not exists album_cover_pair_verdicts_signatures_idx
  on library.album_cover_pair_verdicts (library_id, album_key, md5(first_signature), md5(second_signature));

-- A cover the library owner chose, or may have chosen: covers from before origins were kept say 'user' too, and
-- nothing tells them apart. An ordered selection is final, whoever made it.
create or replace function library.cover_is_settled(metadata jsonb)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(metadata ->> 'cover_selection_origin' = 'user', false)
    or coalesce(metadata ->> 'cover_selection_provenance' = 'explicit', false)
    or coalesce(metadata ? 'selected_covers', false)
$$;

-- A choice made in the app, and nothing less. A 'user' origin alone proves none.
create or replace function library.cover_is_chosen(metadata jsonb)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(metadata ->> 'cover_selection_provenance' = 'explicit', false)
    or coalesce(metadata ->> 'cover_selection_origin' = 'user' and metadata ? 'selected_covers', false)
$$;

-- Whether the app itself wrote the cover shown: its writer leaves this proof, bound to the album and the file.
create or replace function library.cover_is_the_apps(album_id bigint, metadata jsonb)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(metadata #>> '{cover_automatic_write,album_id}' = album_id::text
                  and metadata #>> '{cover_automatic_write,revision}' = metadata ->> 'cover_revision', false)
$$;

-- The state of an album that has none yet. A cover it brings along is never taken for a choice, nor checked.
create or replace function library.first_cover_state(cover_path text, metadata jsonb)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select case when library.cover_is_chosen(metadata) then 'chosen'
              when library.cover_is_settled(metadata) or nullif(cover_path, '') is not null then 'not_checked' else 'waiting' end
$$;

-- These albums, where they are in one of these states, are looked at again soon.
create or replace function library.wait_for_cover(wanted_album_ids bigint[], from_states text[])
returns void language sql set search_path = pg_catalog as $$
  with locked as (
    select states.album_id, nullif(albums.cover_path, '') is null as missing
    from library.album_cover_states states
    join library.local_albums albums on albums.id = states.album_id
    where states.album_id = any(wanted_album_ids) and states.state = any(from_states)
      and (states.state = 'waiting' or not library.cover_is_settled(albums.metadata)
           and (nullif(albums.cover_path, '') is null or library.cover_is_the_apps(albums.id, albums.metadata)))
    order by states.album_id for update of states
  )
  update library.album_cover_states states
  set state = 'waiting', by_id_done = false, attempt_count = 0, next_attempt_at = now(),
      priority = case when states.state = 'waiting' and states.priority = 0 then 0 when locked.missing then 1 else 2 end,
      requeued = states.lease_owner is not null,
      waiting_since = case when states.state = 'waiting' then states.waiting_since else now() end
  from locked where states.album_id = locked.album_id
$$;

create or replace function library.add_album_cover_states()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.album_cover_states (album_id, state, priority)
  select added.id, library.first_cover_state(added.cover_path, added.metadata), 1
  from added order by added.id
  on conflict do nothing;
  return null;
end $$;

drop trigger if exists local_albums_cover_state_added on library.local_albums;
create trigger local_albums_cover_state_added
  after insert on library.local_albums referencing new table as added
  for each statement execute function library.add_album_cover_states();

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
        lease_owner = null, lease_expires_at = null, requeued = false
    where album_id = new.id and state <> 'chosen';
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

drop trigger if exists local_albums_cover_state_kept on library.local_albums;
create trigger local_albums_cover_state_kept
  after update of cover_path, metadata, title, artist_id, corrected_title, corrected_album_artist, corrected_release_year
  on library.local_albums
  for each row when (
    (old.cover_path, old.title, old.artist_id, old.corrected_title, old.corrected_album_artist, old.corrected_release_year)
      is distinct from (new.cover_path, new.title, new.artist_id, new.corrected_title, new.corrected_album_artist, new.corrected_release_year)
    or old.metadata ->> 'cover_revision' is distinct from new.metadata ->> 'cover_revision'
    or old.metadata ->> 'cover_selection_origin' is distinct from new.metadata ->> 'cover_selection_origin'
    or old.metadata ->> 'cover_selection_provenance' is distinct from new.metadata ->> 'cover_selection_provenance'
    or (old.metadata ? 'selected_covers') is distinct from (new.metadata ? 'selected_covers'))
  execute function library.keep_album_cover_state();

-- A finished cover search. Each starts as a running one, so a row added already finished is the cover check's own.
-- What it found for an album that was not checked stays unasked about.
create or replace function library.wait_for_cover_of_snapshot()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  update library.album_cover_states
  set next_attempt_at = least(next_attempt_at, now()), requeued = lease_owner is not null
  where album_id = new.album_id and state = 'waiting';
  if not found and jsonb_array_length(new.candidates) > 0 then
    perform library.wait_for_cover(array[new.album_id], array['not_sure', 'not_found', 'released_without_cover']);
    -- A clean cover of a good size is settled: 1200 is the shorter edge the cover search itself wants.
    perform library.wait_for_cover(array[states.album_id], array['confirmed'])
    from library.album_cover_states states join library.local_albums albums on albums.id = states.album_id
    where states.album_id = new.album_id
      and (states.marked or library.album_cover_min_edge(albums.cover_path, albums.metadata) < 1200);
  end if;
  return null;
end $$;

drop trigger if exists local_album_cover_candidate_snapshots_judgment on library.local_album_cover_candidate_snapshots;
create trigger local_album_cover_candidate_snapshots_judgment
  after update of status on library.local_album_cover_candidate_snapshots
  for each row when (new.status <> 'running')
  execute function library.wait_for_cover_of_snapshot();

create or replace function library.wait_for_cover_of_release_change(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_cover(array(select albums.id from library.local_albums albums
                                      where albums.library_id = changed_library_id and albums.album_key = any(changed_album_keys)),
                                array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover'])
$$;

-- Another release: another cover by its id. Every album check writes its decision again; an unchanged one says nothing
-- new, but one the user confirmed does: its cover needs no check then. A match taken away: the cover it brought is in
-- doubt. A first decision, also one that found nothing, lets the web search begin for an album that waits.
create or replace function library.wait_for_cover_of_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'UPDATE' and (old.release_mbid, old.release_group_mbid, old.decision_source <> 'automatic' or old.certainty_tier is null)
      is not distinct from (new.release_mbid, new.release_group_mbid, new.decision_source <> 'automatic' or new.certainty_tier is null) then
    return null;
  end if;
  if tg_op = 'DELETE' then
    perform library.wait_for_cover_of_release_change(old.library_id, array[old.album_key]);
  else
    perform library.wait_for_cover_of_release_change(new.library_id, array[new.album_key]);
  end if;
  return null;
end $$;

drop trigger if exists local_album_musicbrainz_releases_cover on library.local_album_musicbrainz_releases;
create trigger local_album_musicbrainz_releases_cover
  after insert or update or delete on library.local_album_musicbrainz_releases
  for each row execute function library.wait_for_cover_of_release();

create index if not exists local_album_discogs_editions_release_idx
  on library.local_album_discogs_editions (discogs_release_id) where state = 'matched';

-- A Discogs release read with its images: the albums that are this release, by key.
create or replace function library.wait_for_cover_of_discogs_images()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.wait_for_cover_of_release_change(named.library_id, array_agg(named.album_key))
  from (
    select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = new.id
    union
    select library_id, album_key from library.local_album_discogs_lookups where discogs_release_id = new.id and state = 'found'
    union
    select library_id, album_key from library.local_album_discogs_editions where discogs_release_id = new.id and state = 'matched'
  ) named
  group by named.library_id;
  return null;
end $$;

drop trigger if exists discogs_releases_cover_insert on integration.discogs_releases;
create trigger discogs_releases_cover_insert
  after insert on integration.discogs_releases
  for each row when (new.images is not null and new.images <> '[]'::jsonb)
  execute function library.wait_for_cover_of_discogs_images();
drop trigger if exists discogs_releases_cover on integration.discogs_releases;
create trigger discogs_releases_cover
  after update of images on integration.discogs_releases
  for each row when (new.images is distinct from old.images and new.images <> '[]'::jsonb)
  execute function library.wait_for_cover_of_discogs_images();

-- An album matched to a Discogs release stored earlier, or no longer matched to it. One of the three tables has no state.
create or replace function library.wait_for_cover_of_discogs_match()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  before constant jsonb := case when tg_op <> 'INSERT' then to_jsonb(old) end;
  after constant jsonb := case when tg_op <> 'DELETE' then to_jsonb(new) end;
begin
  if (case when coalesce(before ->> 'state', 'matched') in ('matched', 'found') then before ->> 'discogs_release_id' end)
      is distinct from (case when coalesce(after ->> 'state', 'matched') in ('matched', 'found') then after ->> 'discogs_release_id' end) then
    perform library.wait_for_cover_of_release_change((coalesce(after, before) ->> 'library_id')::bigint,
                                                     array[coalesce(after, before) ->> 'album_key']);
  end if;
  return null;
end $$;

drop trigger if exists local_album_discogs_editions_cover on library.local_album_discogs_editions;
create trigger local_album_discogs_editions_cover
  after insert or update or delete on library.local_album_discogs_editions
  for each row execute function library.wait_for_cover_of_discogs_match();
drop trigger if exists local_album_discogs_releases_cover on library.local_album_discogs_releases;
create trigger local_album_discogs_releases_cover
  after insert or update or delete on library.local_album_discogs_releases
  for each row execute function library.wait_for_cover_of_discogs_match();
drop trigger if exists local_album_discogs_lookups_cover on library.local_album_discogs_lookups;
create trigger local_album_discogs_lookups_cover
  after insert or update or delete on library.local_album_discogs_lookups
  for each row execute function library.wait_for_cover_of_discogs_match();

-- Once, in one pass: an album that has a cover is not checked, one without waits, and a proven choice stays the owner's.
insert into library.album_cover_states (album_id, state, priority)
select albums.id, library.first_cover_state(albums.cover_path, albums.metadata), 1
from library.local_albums albums
order by albums.id
on conflict do nothing;

revoke all on function library.cover_is_settled(jsonb), library.cover_is_chosen(jsonb), library.first_cover_state(text, jsonb),
  library.cover_is_the_apps(bigint, jsonb),
  library.wait_for_cover(bigint[], text[]), library.add_album_cover_states(), library.keep_album_cover_state(),
  library.wait_for_cover_of_snapshot(), library.wait_for_cover_of_release_change(bigint, text[]),
  library.wait_for_cover_of_release(), library.wait_for_cover_of_discogs_images(),
  library.wait_for_cover_of_discogs_match() from public;
revoke all on table integration.cover_art_archive_fronts, library.album_cover_states, app.cover_check_settings,
  library.album_cover_pictures, library.album_cover_verdicts, library.album_cover_pair_verdicts from public;
revoke all on sequence library.album_cover_pictures_id_seq, library.album_cover_verdicts_id_seq,
  library.album_cover_pair_verdicts_id_seq from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.cover_art_archive_fronts, library.album_cover_states, app.cover_check_settings,
      library.album_cover_pictures, library.album_cover_verdicts, library.album_cover_pair_verdicts to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table integration.cover_art_archive_fronts, app.cover_check_settings to album_haven_app;
    grant select, insert, update, delete on table library.album_cover_states, library.album_cover_pictures,
      library.album_cover_verdicts, library.album_cover_pair_verdicts to album_haven_app;
    grant usage, select on sequence library.album_cover_pictures_id_seq, library.album_cover_verdicts_id_seq,
      library.album_cover_pair_verdicts_id_seq to album_haven_app;
    grant execute on function library.cover_is_settled(jsonb), library.cover_is_chosen(jsonb),
      library.cover_is_the_apps(bigint, jsonb) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table integration.cover_art_archive_fronts, library.album_cover_states,
      app.cover_check_settings, library.album_cover_pictures, library.album_cover_verdicts,
      library.album_cover_pair_verdicts to album_haven_migrator;
    grant usage, select on sequence library.album_cover_pictures_id_seq, library.album_cover_verdicts_id_seq,
      library.album_cover_pair_verdicts_id_seq to album_haven_migrator;
  end if;
end $$;
