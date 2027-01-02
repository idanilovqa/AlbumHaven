-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 3: background web research for albums and artists the matchers did not find or are not sure
-- of. Additive only. Nothing here writes media tags, and no stored decision is changed.
--
-- The queue holds only the albums and artists to look at, kept current by the triggers below; an answer is one row
-- per album (or artist) and signature of what was asked, so an unchanged album is never asked twice.

create table if not exists library.research_queue (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  subject_kind text not null check (subject_kind in ('album', 'artist')),
  album_key text,
  local_artist_id bigint,
  -- 0: only its stored web facts are compared again (0502), which asks no provider; 1: not found; 2: a match that is
  -- less than perfect.
  priority smallint not null default 1 check (priority in (0, 1, 2)),
  attempt_count integer not null default 0 check (attempt_count >= 0),
  next_attempt_at timestamptz not null default now(),
  lease_owner text check (lease_owner is null or char_length(lease_owner) between 1 and 128),
  lease_expires_at timestamptz,
  -- Changed again while leased: the finished lease leaves the entry for another look.
  requeued boolean not null default false,
  queued_at timestamptz not null default now(),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  foreign key (library_id, local_artist_id) references library.local_artists(library_id, id) on delete cascade,
  check ((subject_kind = 'album') = (album_key is not null)),
  check ((subject_kind = 'artist') = (local_artist_id is not null)),
  check ((lease_owner is null) = (lease_expires_at is null))
);
create unique index if not exists research_queue_album_idx
  on library.research_queue (library_id, album_key) where subject_kind = 'album';
create unique index if not exists research_queue_artist_idx
  on library.research_queue (library_id, local_artist_id) where subject_kind = 'artist';
create index if not exists research_queue_due_idx on library.research_queue (priority, id);

create table if not exists library.research_answers (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  subject_kind text not null check (subject_kind in ('album', 'artist')),
  album_key text,
  local_artist_id bigint,
  evidence_signature text not null check (evidence_signature ~ '^[0-9a-f]{32}$'),
  is_current boolean not null default true,
  -- Unsettled by the first model: a stronger one is still to be asked the same question.
  second_opinion_due boolean not null default false,
  -- The decision the question was about; once it is another one, the answer is no longer current.
  asked_state text,
  asked_release_mbid uuid,
  asked_release_group_mbid uuid,
  -- 'same': this is the album (or artist), proven by a page; 'not_same': the match is wrong; 'not_found': nothing
  -- anywhere, with replacements suggested.
  verdict text not null check (verdict in ('same', 'not_same', 'not_sure', 'not_found')),
  reason text not null check (char_length(reason) between 1 and 2000),
  -- What our own check of the pages found.
  check_note text check (check_note is null or char_length(check_note) <= 500),
  -- jsonb-bound: per research answer, at most 12 pages, each {url, site, title}
  sources jsonb not null default '[]'::jsonb check (jsonb_typeof(sources) = 'array' and jsonb_array_length(sources) <= 12),
  -- jsonb-bound: per research answer, at most 5 releases, each {title, artist, year, url, reason}
  replacements jsonb not null default '[]'::jsonb
    check (jsonb_typeof(replacements) = 'array' and jsonb_array_length(replacements) <= 5),
  -- A MusicBrainz release whose own track list and lengths were checked against the files.
  proposed_release_mbid uuid,
  proposed_release_title text check (proposed_release_title is null or char_length(proposed_release_title) between 1 and 512),
  provider text not null check (provider in ('claude', 'openai')),
  model text not null check (char_length(model) between 1 and 128),
  answered_at timestamptz not null,
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  foreign key (library_id, local_artist_id) references library.local_artists(library_id, id) on delete cascade,
  check ((subject_kind = 'album') = (album_key is not null)),
  check ((subject_kind = 'artist') = (local_artist_id is not null)),
  check ((proposed_release_mbid is null) = (proposed_release_title is null))
);
create unique index if not exists research_answers_album_signature_idx
  on library.research_answers (library_id, album_key, evidence_signature) where subject_kind = 'album';
create unique index if not exists research_answers_artist_signature_idx
  on library.research_answers (library_id, local_artist_id, evidence_signature) where subject_kind = 'artist';
create unique index if not exists research_answers_album_current_idx
  on library.research_answers (library_id, album_key) where subject_kind = 'album' and is_current;
create unique index if not exists research_answers_artist_current_idx
  on library.research_answers (library_id, local_artist_id) where subject_kind = 'artist' and is_current;

-- Web pages that list an album's release with its tracks: read by other features through
-- album_research_postgres.release_pages, never from this table.
create table if not exists library.web_release_pages (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  url text not null check (char_length(url) between 9 and 2048 and url ~ '^https://'),
  site text not null check (char_length(site) between 1 and 253),
  title text check (title is null or char_length(title) <= 512),
  artist text check (artist is null or char_length(artist) <= 512),
  release_year integer check (release_year is null or release_year between 1000 and 9999),
  label text check (label is null or char_length(label) <= 256),
  -- jsonb-bound: per web page, at most 40 people, each {name, role}
  lineup jsonb not null default '[]'::jsonb check (jsonb_typeof(lineup) = 'array' and jsonb_array_length(lineup) <= 40),
  -- jsonb-bound: per web page, one release's tracks, at most 500, each {disc, title, length in milliseconds}
  tracks jsonb not null default '[]'::jsonb check (jsonb_typeof(tracks) = 'array' and jsonb_array_length(tracks) <= 500),
  -- The page's track list and lengths are the album's, by our own check.
  proves_album boolean not null default false,
  observed_at timestamptz not null,
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create unique index if not exists web_release_pages_url_idx
  on library.web_release_pages (library_id, album_key, md5(url));

-- The pool of music sites: each site an outside link of a MusicBrainz or Discogs page named, with how often.
create table if not exists integration.music_sites (
  host text primary key check (char_length(host) between 3 and 253 and host = lower(host)),
  link_count integer not null default 0 check (link_count >= 0),
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now()
);
create index if not exists music_sites_rank_idx on integration.music_sites (link_count desc, host);

-- One row per tag the classification rules left unclassified and research was asked about.
create table if not exists integration.tag_research_answers (
  tag_normalized text primary key references integration.musicbrainz_tag_classes(tag_normalized) on delete cascade,
  tag_class text not null check (tag_class in ('genre', 'mood', 'junk', 'not_sure')),
  genre_name text check (genre_name is null or char_length(genre_name) between 1 and 256),
  reason text not null check (char_length(reason) between 1 and 1000),
  source_url text check (source_url is null or (char_length(source_url) between 9 and 2048 and source_url ~ '^https://')),
  provider text not null check (provider in ('claude', 'openai')),
  model text not null check (char_length(model) between 1 and 128),
  answered_at timestamptz not null,
  check (tag_class = 'not_sure' or source_url is not null)
);

-- The spending ledger: one row per key and month (UTC), and one per call. A call's highest possible cost is held
-- before it is sent and replaced by its real cost after, so a month never passes its cap.
create table if not exists ops.research_key_months (
  provider text not null check (provider in ('claude', 'openai')),
  key_slot smallint not null check (key_slot between 1 and 9),
  month date not null check (extract(day from month) = 1),
  spent_usd numeric(12, 6) not null default 0 check (spent_usd >= 0),
  reserved_usd numeric(12, 6) not null default 0 check (reserved_usd >= 0),
  call_count integer not null default 0 check (call_count >= 0),
  -- A call did not fit under the cap: the key rests until the month turns.
  capped_at timestamptz,
  primary key (provider, key_slot, month)
);

create table if not exists ops.research_key_blocks (
  provider text not null check (provider in ('claude', 'openai')),
  key_slot smallint not null check (key_slot between 1 and 9),
  reason text not null check (reason in ('out_of_credit', 'key_refused')),
  blocked_at timestamptz not null,
  blocked_until timestamptz not null,
  primary key (provider, key_slot)
);

create table if not exists ops.research_calls (
  id bigint generated always as identity primary key,
  provider text not null,
  key_slot smallint not null,
  month date not null,
  -- Whatever feature asked: each names its own tasks.
  task text not null check (task ~ '^[a-z][a-z_]{0,63}$'),
  model text not null check (char_length(model) between 1 and 128),
  reserved_usd numeric(12, 6) not null check (reserved_usd > 0),
  -- 'lost': its real cost was never learned, so the held amount counts as spent.
  state text not null default 'reserved' check (state in ('reserved', 'settled', 'lost')),
  cost_usd numeric(12, 6) check (cost_usd is null or cost_usd >= 0),
  started_at timestamptz not null,
  finished_at timestamptz,
  foreign key (provider, key_slot, month) references ops.research_key_months(provider, key_slot, month),
  check ((state = 'reserved') = (cost_usd is null))
);
create index if not exists research_calls_open_idx on ops.research_calls (started_at) where state = 'reserved';

-- Whether an automatic decision needs research, and how soon: 1 not found, 2 less than perfect, null neither.
-- 'duplicate' is a copy of another local album and 'budget_exhausted' waits for the matcher itself.
create or replace function library.research_priority(decision library.local_album_musicbrainz_releases)
returns smallint language sql stable set search_path = pg_catalog as $$
  select case
    when decision.decision_source <> 'automatic' then null
    when decision.state = 'unresolved'
      then case when decision.diagnostic in ('duplicate', 'budget_exhausted') then null else 1 end
    when decision.state = 'release_group' or decision.certainty_tier is not null or decision.no_matching_edition
      or decision.match_quality = 'ambiguous' then 2
  end::smallint
$$;

-- An entry waiting for another try keeps its count and its time: the same decision written again must not have a
-- question that failed asked, and paid for, sooner.
create or replace function library.queue_album_research(wanted_library_id bigint, wanted_album_key text, wanted_priority smallint)
returns void language sql set search_path = pg_catalog as $$
  insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
  values (wanted_library_id, 'album', wanted_album_key, wanted_priority)
  on conflict (library_id, album_key) where subject_kind = 'album' do update
  set priority = excluded.priority, requeued = queue.lease_owner is not null
$$;

-- The answer the album's decision now contradicts: about another release, or where the library owner chose.
-- No default for the row: PostgreSQL 18.7 and later refuse to change a table that a function's default names.
create or replace function library.retire_album_research(changed_library_id bigint, changed_album_key text,
  kept library.local_album_musicbrainz_releases)
returns void language sql set search_path = pg_catalog as $$
  update library.research_answers answers set is_current = false
  where answers.library_id = changed_library_id and answers.album_key = changed_album_key
    and answers.subject_kind = 'album' and answers.is_current
    and ((kept).decision_source is distinct from 'automatic'
         or (kept).state is distinct from answers.asked_state
         or (kept).release_mbid is distinct from answers.asked_release_mbid
         or (kept).release_group_mbid is distinct from answers.asked_release_group_mbid)
$$;

create or replace function library.queue_research_of_decision()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare wanted smallint;
begin
  if tg_op = 'DELETE' then
    perform library.retire_album_research(old.library_id, old.album_key, null::library.local_album_musicbrainz_releases);
    return null;
  end if;
  perform library.retire_album_research(new.library_id, new.album_key, new);
  wanted := library.research_priority(new);
  if wanted is not null then
    perform library.queue_album_research(new.library_id, new.album_key, wanted);
  end if;
  return null;
end $$;

-- Every album check writes its decision again, also an unchanged one: a changed album is recognised by its
-- signature when its turn comes, which costs one keyed read and no call.
drop trigger if exists local_album_musicbrainz_releases_research on library.local_album_musicbrainz_releases;
create trigger local_album_musicbrainz_releases_research
  after insert or update or delete on library.local_album_musicbrainz_releases
  for each row execute function library.queue_research_of_decision();

create or replace function library.retire_research_of_unlinked_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.retire_album_research(new.library_id, new.album_key, null::library.local_album_musicbrainz_releases);
  return null;
end $$;

drop trigger if exists local_album_release_unlinks_research on library.local_album_release_unlinks;
create trigger local_album_release_unlinks_research
  after insert on library.local_album_release_unlinks
  for each row execute function library.retire_research_of_unlinked_album();

-- An artist MusicBrainz does not have: the artist, and its albums, which no matcher then decides.
create or replace function library.queue_research_of_artist()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.research_queue as queue (library_id, subject_kind, local_artist_id, priority)
  values (new.library_id, 'artist', new.local_artist_id, 1)
  on conflict (library_id, local_artist_id) where subject_kind = 'artist' do update
  set priority = 1, requeued = queue.lease_owner is not null;
  perform library.queue_album_research(albums.library_id, albums.album_key, 1::smallint)
  from library.local_albums albums
  where albums.library_id = new.library_id and albums.artist_id = new.local_artist_id
    and not exists (select 1 from library.local_album_musicbrainz_releases decision
                    where decision.library_id = albums.library_id and decision.album_key = albums.album_key);
  return null;
end $$;

drop trigger if exists local_artist_musicbrainz_matches_research on library.local_artist_musicbrainz_matches;
create trigger local_artist_musicbrainz_matches_research
  after insert or update on library.local_artist_musicbrainz_matches
  for each row when (new.state = 'not_found' and new.decision_source = 'automatic')
  execute function library.queue_research_of_artist();

revoke all on function library.research_priority(library.local_album_musicbrainz_releases),
  library.queue_album_research(bigint, text, smallint), library.queue_research_of_decision(),
  library.retire_album_research(bigint, text, library.local_album_musicbrainz_releases),
  library.retire_research_of_unlinked_album(), library.queue_research_of_artist() from public;

-- Once: the albums and artists already decided. One pass over the decisions; nothing is asked here.
insert into library.research_queue (library_id, subject_kind, local_artist_id, priority)
select matches.library_id, 'artist', matches.local_artist_id, 1
from library.local_artist_musicbrainz_matches matches
where matches.state = 'not_found' and matches.decision_source = 'automatic'
on conflict do nothing;
insert into library.research_queue (library_id, subject_kind, album_key, priority)
select decision.library_id, 'album', decision.album_key, library.research_priority(decision)
from library.local_album_musicbrainz_releases decision
where library.research_priority(decision) is not null
on conflict do nothing;
insert into library.research_queue (library_id, subject_kind, album_key, priority)
select albums.library_id, 'album', albums.album_key, 1
from library.local_artist_musicbrainz_matches matches
join library.local_albums albums on albums.library_id = matches.library_id and albums.artist_id = matches.local_artist_id
where matches.state = 'not_found' and matches.decision_source = 'automatic'
  and not exists (select 1 from library.local_album_musicbrainz_releases decision
                  where decision.library_id = albums.library_id and decision.album_key = albums.album_key)
on conflict do nothing;

revoke all on table library.research_queue, library.research_answers, library.web_release_pages,
  integration.music_sites, integration.tag_research_answers,
  ops.research_key_months, ops.research_key_blocks, ops.research_calls from public;
revoke all on sequence library.research_queue_id_seq, library.research_answers_id_seq,
  library.web_release_pages_id_seq, ops.research_calls_id_seq from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.research_queue, library.research_answers, library.web_release_pages,
      integration.music_sites, integration.tag_research_answers,
      ops.research_key_months, ops.research_key_blocks, ops.research_calls to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.research_queue, library.research_answers,
      library.web_release_pages, ops.research_key_blocks to album_haven_app;
    grant select, insert, update on table integration.music_sites, integration.tag_research_answers,
      ops.research_key_months, ops.research_calls to album_haven_app;
    grant usage, select on sequence library.research_queue_id_seq, library.research_answers_id_seq,
      library.web_release_pages_id_seq, ops.research_calls_id_seq to album_haven_app;
    grant execute on function library.research_priority(library.local_album_musicbrainz_releases) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.research_queue, library.research_answers,
      library.web_release_pages, integration.music_sites, integration.tag_research_answers,
      ops.research_key_months, ops.research_key_blocks, ops.research_calls to album_haven_migrator;
    grant usage, select on sequence library.research_queue_id_seq, library.research_answers_id_seq,
      library.web_release_pages_id_seq, ops.research_calls_id_seq to album_haven_migrator;
  end if;
end $$;
