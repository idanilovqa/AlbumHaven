-- depends on: 0191_create_discogs_fallback_identity.sql
-- depends on: 0415_create_copy_container_folders.sql
-- depends on: 0501_show_album_research_answers.sql
-- MusicBrainz Delivery 3: the library's own store of what web pages say about its artists, releases and tracks, for
-- what MusicBrainz lacks. Additive only; nothing is written into MusicBrainz's own data and no media tag changes.
--
-- A fact is one value on one page. It keeps the page's address, when it was read and how sure it is. Once MusicBrainz
-- has the fact, musicbrainz_has_at says since when: MusicBrainz's value is shown from then on and the row is history.
create table if not exists library.web_facts (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  subject_kind text not null check (subject_kind in ('artist', 'release', 'track')),
  local_artist_id bigint,
  album_key text,
  -- A track's place among the album's files.
  disc_number integer check (disc_number > 0),
  track_number integer check (track_number > 0),
  field text not null check (field in ('date', 'label', 'catalogue_number', 'length', 'person', 'note',
                                       'country', 'begin', 'end', 'member')),
  -- A date as YYYY, YYYY-MM or YYYY-MM-DD; a length in milliseconds; a note in our own words, never the page's text.
  value text not null check (char_length(value) between 1 and 500),
  -- What a person did: "vocals", "producer".
  role text check (role is null or char_length(role) between 1 and 120),
  url text not null check (char_length(url) between 9 and 2048 and url ~ '^https://'),
  site text not null check (char_length(site) between 1 and 253),
  page_title text check (page_title is null or char_length(page_title) <= 512),
  read_at timestamptz not null,
  -- 'high': the page writes it and lists this very album by its titles and lengths; 'medium': the page writes it and
  -- names the album (or, for an artist, the artist with one of its albums); 'low': a summary no text check can prove.
  confidence text not null check (confidence in ('high', 'medium', 'low')),
  provider text not null check (provider in ('claude', 'openai')),
  model text not null check (char_length(model) between 1 and 128),
  musicbrainz_has_at timestamptz,
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  foreign key (library_id, local_artist_id) references library.local_artists(library_id, id) on delete cascade,
  check ((subject_kind = 'artist') = (local_artist_id is not null)),
  check ((subject_kind = 'artist') = (album_key is null)),
  check ((subject_kind = 'track') = (disc_number is not null and track_number is not null)),
  check ((disc_number is null) = (track_number is null))
);
create unique index if not exists web_facts_album_idx on library.web_facts (
  library_id, album_key, coalesce(disc_number, 0), coalesce(track_number, 0), field, md5(value), md5(coalesce(role, '')),
  md5(url)) where album_key is not null;
create unique index if not exists web_facts_artist_idx on library.web_facts (
  library_id, local_artist_id, field, md5(value), md5(coalesce(role, '')), md5(url)) where local_artist_id is not null;

-- The "remote info update needed" flags say which provider lacks it. A row written before, or by a writer that names
-- none, is MusicBrainz's.
alter table library.musicbrainz_contribution_flags
  add column if not exists provider text not null default 'musicbrainz';
do $$
declare present text;
begin
  select pg_get_expr(conbin, conrelid) into present from pg_constraint
  where conrelid = 'library.musicbrainz_contribution_flags'::regclass
    and conname = 'musicbrainz_contribution_flags_reason_check';
  if present is null then
    raise exception 'musicbrainz_contribution_flags_reason_check is missing';
  elsif position('musicbrainz_lacks_web_facts' in present) = 0 then
    -- The present list is kept whatever it is: other changes add reasons of their own.
    alter table library.musicbrainz_contribution_flags drop constraint musicbrainz_contribution_flags_reason_check;
    execute format('alter table library.musicbrainz_contribution_flags add constraint'
      ' musicbrainz_contribution_flags_reason_check check ((%s) or reason in'
      ' (''musicbrainz_lacks_web_facts'', ''missing_from_discogs'', ''discogs_lacks_web_facts''))', present);
  end if;
end $$;
-- Each reason is one provider's, so the album index by reason (0410) already keeps the providers apart.
alter table library.musicbrainz_contribution_flags
  drop constraint if exists musicbrainz_contribution_flags_provider_check;
alter table library.musicbrainz_contribution_flags
  add constraint musicbrainz_contribution_flags_provider_check
  check (provider = case when reason in ('missing_from_discogs', 'discogs_lacks_web_facts') then 'discogs'
                         else 'musicbrainz' end);
-- An artist has one flag for each reason too, as an album has.
drop index if exists library.musicbrainz_contribution_flags_artist_idx;
create unique index if not exists musicbrainz_contribution_flags_artist_reason_idx
  on library.musicbrainz_contribution_flags (library_id, local_artist_id, source, reason) where target_kind = 'artist';

-- The labels' detail names what the open facts hold (0501's musicbrainz_label_input).
do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.web_facts', 'web_facts_problematic_' || operation);
    execute format(
      'create trigger %I after %s on library.web_facts referencing %s for each statement'
      ' execute function library.mark_musicbrainz_label_albums()',
      'web_facts_problematic_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows'
                     when 'delete' then 'old table as old_rows'
                     else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;

-- What a provider now has is compared by the research worker: the entry asks no provider. An entry already waiting,
-- or being looked at, compares the facts as well.
create or replace function library.queue_web_fact_check(wanted_library_id bigint, wanted_album_key text)
returns void language sql set search_path = pg_catalog as $$
  insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
  select albums.library_id, 'album', albums.album_key, 0
  from library.local_albums albums
  where albums.library_id = wanted_library_id and albums.album_key = wanted_album_key
    and exists (select 1 from library.web_facts facts
                where facts.library_id = albums.library_id and facts.album_key = albums.album_key)
  on conflict (library_id, album_key) where subject_kind = 'album' do update
  set requeued = queue.lease_owner is not null
$$;

create or replace function library.queue_web_fact_check_of_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'DELETE' then
    perform library.queue_web_fact_check(old.library_id, old.album_key);
  else
    perform library.queue_web_fact_check(new.library_id, new.album_key);
  end if;
  return null;
end $$;

do $$
declare watched text;
begin
  foreach watched in array array['local_album_musicbrainz_releases', 'local_album_discogs_lookups',
                                 'local_album_discogs_releases'] loop
    execute format('drop trigger if exists %I on library.%I', watched || '_web_facts', watched);
    execute format('create trigger %I after insert or update or delete on library.%I'
                   ' for each row execute function library.queue_web_fact_check_of_album()', watched || '_web_facts', watched);
  end loop;
end $$;

-- A release read from MusicBrainz again may hold more than before: the albums decided on it, by 0190's index.
create or replace function library.queue_web_fact_check_of_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.queue_web_fact_check(decisions.library_id, decisions.album_key)
  from new_rows join library.local_album_musicbrainz_releases decisions on decisions.release_mbid = new_rows.mbid
  where decisions.state = 'release';
  return null;
end $$;
drop trigger if exists musicbrainz_releases_web_facts on integration.musicbrainz_releases;
create trigger musicbrainz_releases_web_facts after update on integration.musicbrainz_releases
  referencing new table as new_rows
  for each statement execute function library.queue_web_fact_check_of_release();

-- An artist with facts, or with a flag that a provider lacks it, once its match at either provider changes.
create or replace function library.queue_web_fact_check_of_artist()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.research_queue as queue (library_id, subject_kind, local_artist_id, priority)
  select new.library_id, 'artist', new.local_artist_id, 0
  where exists (select 1 from library.web_facts facts
                where facts.library_id = new.library_id and facts.local_artist_id = new.local_artist_id)
     or exists (select 1 from library.musicbrainz_contribution_flags flags
                where flags.library_id = new.library_id and flags.local_artist_id = new.local_artist_id
                  and flags.source = 'automatic')
  on conflict (library_id, local_artist_id) where subject_kind = 'artist' do update
  set requeued = queue.lease_owner is not null;
  return null;
end $$;
drop trigger if exists local_artist_musicbrainz_matches_web_facts on library.local_artist_musicbrainz_matches;
create trigger local_artist_musicbrainz_matches_web_facts
  after insert or update on library.local_artist_musicbrainz_matches
  for each row execute function library.queue_web_fact_check_of_artist();
drop trigger if exists local_artist_discogs_identities_web_facts on library.local_artist_discogs_identities;
create trigger local_artist_discogs_identities_web_facts
  after insert or update on library.local_artist_discogs_identities
  for each row execute function library.queue_web_fact_check_of_artist();

revoke all on function library.queue_web_fact_check(bigint, text), library.queue_web_fact_check_of_album(),
  library.queue_web_fact_check_of_release(), library.queue_web_fact_check_of_artist() from public;
revoke all on table library.web_facts from public;
revoke all on sequence library.web_facts_id_seq from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.web_facts to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.web_facts to album_haven_app;
    grant usage, select on sequence library.web_facts_id_seq to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.web_facts to album_haven_migrator;
    grant usage, select on sequence library.web_facts_id_seq to album_haven_migrator;
  end if;
end $$;
