-- depends on: 0522_fill_missing_genres.sql
-- depends on: 0525_compare_certain_pages_beside_uncertain_releases.sql
-- MusicBrainz Delivery 3: research asks about each album once. Which group an album is in, and whether it was asked about, is
-- kept beside its answers, which a later free step or another decision replaces. An album whose question changed since is
-- told apart and waits for its owner to search again. A switch's first run starts by itself, once, an hour after the switch
-- was turned on: only a switch turned on after this migration, so a server or copy that had AI on schedules nothing here.
-- No answer changes and nothing is asked.
-- Rollback: delete the runs without limits, drop the triggers, functions, tables and the check made here, and restore 0500's and
-- 0506's functions and 0507's not null.

create table if not exists library.album_research_states (
  library_id bigint not null,
  album_key text not null,
  -- 1: not found; 2: a doubtful match; 3: a match with extra tracks; null: in none of them, or settled by the library owner.
  research_group smallint check (research_group between 1 and 3),
  -- 'waiting': never asked about; 'unfinished': its first answer waits for a second opinion; 'searched': answered;
  -- 'changed': answered, and another question now; 'found': a step that costs nothing settled it before it was asked about.
  state text not null default 'waiting' check (state in ('waiting', 'unfinished', 'searched', 'changed', 'found')),
  primary key (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create index if not exists album_research_states_group_idx on library.album_research_states (library_id, research_group, state)
  where research_group is not null;

-- The files that were asked about, for an album renamed since is another row with the same files.
create table if not exists library.research_asked_tracks (
  track_id bigint primary key references library.local_tracks(id) on delete cascade,
  album_asked_at timestamptz,
  genre_asked_at timestamptz,
  check (num_nonnulls(album_asked_at, genre_asked_at) > 0)
);

-- Whether the library owner decided what the album is: a page they chose, or that it is none of MusicBrainz' releases.
create or replace function library.album_settled_by_owner(wanted_library_id bigint, wanted_album_key text)
returns boolean language sql stable set search_path = pg_catalog as $$
  select exists (select 1 from library.local_album_release_unlinks unlinks
                 where unlinks.library_id = wanted_library_id and unlinks.album_key = wanted_album_key)
      or exists (select 1 from library.web_release_pages pages
                 where pages.library_id = wanted_library_id and pages.album_key = wanted_album_key and pages.chosen_at is not null)
$$;

-- ``wanted``: the album's research priority. An album in no group gets no row, and none that is just being deleted.
create or replace function library.group_album_for_research(changed_library_id bigint, changed_album_key text, wanted smallint)
returns void language sql set search_path = pg_catalog as $$
  insert into library.album_research_states as states (library_id, album_key, research_group)
  select albums.library_id, albums.album_key, sorted.research_group
  from library.local_albums albums
  cross join lateral (select case when not library.album_settled_by_owner(albums.library_id, albums.album_key)
    then case wanted when 4 then 1 when 0 then null else wanted end end as research_group) sorted
  where albums.library_id = changed_library_id and albums.album_key = changed_album_key
    and (sorted.research_group is not null or exists (
      select 1 from library.album_research_states kept
      where kept.library_id = albums.library_id and kept.album_key = albums.album_key))
  on conflict (library_id, album_key) do update set research_group = excluded.research_group
  where states.research_group is distinct from excluded.research_group
$$;

-- 0506's function, which keeps the group as well.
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

-- 0500's function, which takes the album out of its group as well.
create or replace function library.retire_research_of_unlinked_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.retire_album_research(new.library_id, new.album_key, null::library.local_album_musicbrainz_releases);
  perform library.group_album_for_research(new.library_id, new.album_key, null);
  return null;
end $$;

create or replace function library.ungroup_album_of_chosen_page()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.group_album_for_research(new.library_id, new.album_key, null);
  return null;
end $$;
drop trigger if exists web_release_pages_chosen_insert on library.web_release_pages;
create trigger web_release_pages_chosen_insert after insert on library.web_release_pages
  for each row when (new.chosen_at is not null) execute function library.ungroup_album_of_chosen_page();
drop trigger if exists web_release_pages_chosen_update on library.web_release_pages;
create trigger web_release_pages_chosen_update after update of chosen_at on library.web_release_pages
  for each row when (old.chosen_at is null and new.chosen_at is not null) execute function library.ungroup_album_of_chosen_page();

-- An album was answered. 'app' (0507) is no provider: it asked nobody.
create or replace function library.keep_album_was_asked_about()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if new.provider = 'app' then
    update library.album_research_states states set state = case states.state when 'waiting' then 'found' else 'searched' end
    where states.library_id = new.library_id and states.album_key = new.album_key and states.state in ('waiting', 'unfinished', 'changed');
    return null;
  end if;
  insert into library.album_research_states as states (library_id, album_key, state)
  values (new.library_id, new.album_key, case when new.second_opinion_due then 'unfinished' else 'searched' end)
  on conflict (library_id, album_key) do update set state = excluded.state where states.state <> excluded.state;
  insert into library.research_asked_tracks as asked (track_id, album_asked_at)
  select tracks.id, new.answered_at
  from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
  where albums.library_id = new.library_id and albums.album_key = new.album_key
  on conflict (track_id) do update set album_asked_at = excluded.album_asked_at;
  return null;
end $$;
drop trigger if exists research_answers_asked_insert on library.research_answers;
create trigger research_answers_asked_insert after insert on library.research_answers
  for each row when (new.subject_kind = 'album') execute function library.keep_album_was_asked_about();
drop trigger if exists research_answers_asked_update on library.research_answers;
create trigger research_answers_asked_update after update of second_opinion_due on library.research_answers
  for each row when (new.subject_kind = 'album' and old.second_opinion_due and not new.second_opinion_due)
  execute function library.keep_album_was_asked_about();

-- The first run of each switch: when it was turned on (or 'Start now' pressed), by whom, and when the run starts. ``run_id``:
-- the run it became; null: it is still to start. Whether it finished is the run's own state.
create table if not exists ops.ai_first_runs (
  library_id bigint not null references library.libraries(id) on delete cascade,
  research_group text not null check (research_group in ('unmatched', 'doubtful_matches', 'extra_tracks', 'genres')),
  approved_at timestamptz not null,
  approved_by_account_id bigint references app.accounts(id) on delete set null,
  starts_at timestamptz not null,
  run_id bigint references ops.ai_runs(id) on delete cascade,
  primary key (library_id, research_group)
);
create index if not exists ai_first_runs_account_idx on ops.ai_first_runs (approved_by_account_id);
create index if not exists ai_first_runs_run_idx on ops.ai_first_runs (run_id);
-- Such a run has no limits of its own; every other one still needs both.
alter table ops.ai_runs alter column item_limit drop not null;
alter table ops.ai_runs alter column cost_limit_usd drop not null;
alter table ops.ai_runs drop constraint if exists ai_runs_limits_check;
alter table ops.ai_runs add constraint ai_runs_limits_check
  check (case when kind like 'first\_%' then num_nonnulls(item_limit, cost_limit_usd) = 0 else num_nonnulls(item_limit, cost_limit_usd) = 2 end);

revoke all on table library.album_research_states, library.research_asked_tracks, ops.ai_first_runs from public;
revoke all on function library.album_settled_by_owner(bigint, text), library.group_album_for_research(bigint, text, smallint),
  library.ungroup_album_of_chosen_page(), library.keep_album_was_asked_about() from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.album_research_states, library.research_asked_tracks, ops.ai_first_runs to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.album_research_states, library.research_asked_tracks, ops.ai_first_runs to album_haven_app;
  end if;
end $$;

-- Once: the albums that wait or were answered, by their present group, and the files that were asked about. An answer
-- that is no longer the album's was about another question.
insert into library.album_research_states (library_id, album_key, state)
select answers.library_id, answers.album_key,
       case when bool_and(answers.provider = 'app') then 'found'
            when bool_or(answers.is_current and answers.second_opinion_due) then 'unfinished'
            when bool_or(answers.is_current) then 'searched' else 'changed' end
from library.research_answers answers where answers.subject_kind = 'album'
group by answers.library_id, answers.album_key
on conflict do nothing;
do $$
begin
  perform library.group_album_for_research(listed.library_id, listed.album_key, listed.priority)
  from (select queue.library_id, queue.album_key, queue.priority from library.research_queue queue
        where queue.subject_kind = 'album' and queue.priority > 0
        union all
        select states.library_id, states.album_key, case
          when decision.album_key is not null then library.research_priority(decision)
          when matches.state = 'not_found' then library.unmatched_research_priority(states.library_id, states.album_key) end
        from library.album_research_states states
        join library.local_albums albums on albums.library_id = states.library_id and albums.album_key = states.album_key
        left join library.local_album_musicbrainz_releases decision
          on decision.library_id = states.library_id and decision.album_key = states.album_key
        left join library.local_artist_musicbrainz_matches matches
          on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
        where not exists (select 1 from library.research_queue queue
                          where queue.library_id = states.library_id and queue.album_key = states.album_key
                            and queue.subject_kind = 'album' and queue.priority > 0)) listed;
end $$;
insert into library.research_asked_tracks (track_id, album_asked_at, genre_asked_at)
select tracks.id, max(asked.album_at), max(asked.genre_at)
from (select library_id, album_key, answered_at as album_at, null::timestamptz as genre_at
      from library.research_answers where subject_kind = 'album' and provider <> 'app'
      union all
      select library_id, album_key, null, asked_at from library.genre_gaps where asked_at is not null) asked
join library.local_albums albums on albums.library_id = asked.library_id and albums.album_key = asked.album_key
join library.local_tracks tracks on tracks.album_id = albums.id
group by tracks.id
on conflict do nothing;
