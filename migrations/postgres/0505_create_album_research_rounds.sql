-- depends on: 0504_create_ai_notices.sql
-- MusicBrainz Delivery 3: an album no page proves goes on to further rounds of research, each told what the ones
-- before tried. Rounds 1 and 2 run by themselves; 3 and 4 only once an admin has opened them, having seen the
-- estimate. The library owner can also choose a page. Additive only.

alter table app.album_research_settings alter column doubtful_matches set default false;
alter table app.album_research_settings add column if not exists deepest_round smallint not null default 2
  check (deepest_round between 2 and 4);

-- The round this answer comes from, and what led to it.
alter table library.research_answers add column if not exists round smallint not null default 1 check (round between 1 and 4);
-- jsonb-bound: per research answer, at most 4 rounds, each {round, provider, model, verdict, reason, note, answered_at}
alter table library.research_answers add column if not exists rounds jsonb not null default '[]'::jsonb
  check (jsonb_typeof(rounds) = 'array' and jsonb_array_length(rounds) <= 4);
-- jsonb-bound: per research answer, at most 40 pages, each {url, site, round, problem, names_tracks}
alter table library.research_answers add column if not exists tried jsonb not null default '[]'::jsonb
  check (jsonb_typeof(tried) = 'array' and jsonb_array_length(tried) <= 40);
-- jsonb-bound: per research answer, at most 40 search texts of at most 200 characters
alter table library.research_answers add column if not exists searched jsonb not null default '[]'::jsonb
  check (jsonb_typeof(searched) = 'array' and jsonb_array_length(searched) <= 40);
-- The albums still open after a round: read to count them and to open the next one.
create index if not exists research_answers_open_idx on library.research_answers (library_id, round)
  where is_current and subject_kind = 'album' and verdict in ('not_sure', 'not_found')
    and coalesce(asked_state, 'unresolved') = 'unresolved';

-- It names the album and its tracks and gives no lengths: shown apart, never counted as proof.
alter table library.web_release_pages add column if not exists names_tracks boolean not null default false;
-- The library owner's own choice, at most one for an album. Research never replaces it.
alter table library.web_release_pages add column if not exists chosen_at timestamptz;
alter table library.web_release_pages add column if not exists chosen_by_account_id bigint
  references app.accounts(id) on delete set null;
create unique index if not exists web_release_pages_chosen_idx on library.web_release_pages (library_id, album_key)
  where chosen_at is not null;

-- Whether the call went on with an answer an earlier call began: together they are one question's cost.
alter table ops.research_calls add column if not exists continues boolean not null default false;
create index if not exists research_calls_task_idx on ops.research_calls (task, id desc) where state <> 'reserved';
