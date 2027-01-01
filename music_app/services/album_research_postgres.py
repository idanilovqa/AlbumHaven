"""PostgreSQL authority for album research (migrations 0500, 0502, 0503, 0505 to 0507, 0526): its queue, settings, answers, page
evidence, web facts and site pool.

Every statement names one queue entry, album, artist or tag, or a bounded number of them; none reads the library.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from hashlib import md5
from types import SimpleNamespace
from typing import Any

from music_app.services import ai_first_runs
from music_app.services.ai_runs import ENABLED_SQL, END_FINISHED_SQL, FINISH_ITEMS_SQL, starts_by_itself
from music_app.services.album_genre_gaps import album_has_genre_sql, artist_has_genre_sql
from music_app.services.album_one_copy_postgres import read_one_copy
from music_app.services.album_page_fit import supported_replacements
from music_app.services.album_research_check import UNREAD_LINK, Checked
from music_app.services.album_research_facts import GENRE, HIGH, MEDIUM, album_facts, told_fact
from music_app.services.album_research_questions import STATED
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_answers import load_album_discogs_answers, load_artist_discogs_answers
from music_app.services.discogs_metadata import has_discogs_key
from music_app.services.library_watch_recovery_postgres import _BOOTSTRAP_LIBRARY_SQL
from music_app.services.loose_album_scope import out_of_scope_decision_sql
from music_app.services.album_research_links import site_of
from music_app.services.music_sites import site_badge
from music_app.services.musicbrainz_album_discogs_lookup_postgres import SEARCH_VERSION, _asked_again_sql
from music_app.services.musicbrainz_enrichment_postgres import MATCHER_VERSION
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL, last_scoped, older_matcher_sql
from music_app.services.postgres_connections import pooled_connection
from music_app.services.release_suggestion_rule import songs_support_sql
from music_app.services.waited_connections import once_more, write_kept

# Several times what four rounds can do.
STEPS_SHOWN = 500
# Longer than any one answer takes; a lease left by a stopped process ends by itself.
_LEASE_FOR = timedelta(hours=2)


# The runs about albums, and the last round an album that stays unproven goes on to in each.
FIRST_RUNS = {"albums": 2, "new_albums": 2, "first_unmatched": 2, "first_doubtful_matches": 2, "first_extra_tracks": 2}
AGAIN_RUNS = {"again_unmatched": 2, "again_doubtful_matches": 2, "again_extra_tracks": 2}
DEEPEST_ROUND = {**FIRST_RUNS, "deep_search": 3, "independent_look": 4, **AGAIN_RUNS}
# The groups by their settings, as the queue and 0526 number them.
GROUPS = {"unmatched": 1, "doubtful_matches": 2, "extra_tracks": 3}


def _connect(database_url: str) -> Any:
    return pooled_connection(database_url, workload="background")


# The matchers go first: nothing is asked while one of their jobs is due or running.
_MATCHING_SQL = """
    select exists (select 1 from ops.metadata_enrichment_jobs jobs
                   where jobs.state in ('queued', 'retry_wait') and jobs.next_attempt_at <= %(now)s)
        or exists (select 1 from ops.metadata_enrichment_jobs jobs
                   where jobs.state = 'leased' and jobs.lease_expires_at > %(now)s) as matching
"""
# First what costs nothing: priority 0, and every other entry once since it was queued (``compared_at``), for its stored
# answer or a free step may settle it. Then what an approved run covers: its open items, never the queue itself, and of them
# only those every free step has answered for (0509). While AI is off, or
# without a run, only the first is claimed.
_LEASE_SQL = f"""
    update library.research_queue queue
    set lease_owner = %(worker_id)s, lease_expires_at = %(lease_expires_at)s, requeued = false,
        attempt_count = queue.attempt_count + 1
    from due where queue.id = due.id
    returning queue.id, queue.library_id, queue.subject_kind, queue.album_key, queue.local_artist_id, queue.attempt_count,
              queue.priority, due.run_id, due.run_kind,
              queue.waits_for,  -- The free step that did not answer at its last look.
              -- Since when its owner has it searched again, in whatever run of theirs it still is.
              (select max(runs.approved_at) from ops.ai_runs runs join ops.ai_run_items items on items.run_id = runs.id
               where runs.library_id = queue.library_id and runs.state = 'running' and runs.kind in {tuple(AGAIN_RUNS)}
                 and items.item_key = queue.album_key and items.finished_at is null) as again_since
"""
# The one group a run that starts by itself is about; null: any.
_RUN_GROUP_SQL = "case runs.kind when 'new_albums' then 1 when 'first_unmatched' then 1 when 'first_doubtful_matches' then 2 when 'first_extra_tracks' then 3 end"
_CLAIM_FREE_SQL = """
    with due as (
      select queue.id, null::bigint as run_id, null::text as run_kind from library.research_queue queue
      where (queue.priority = 0 or queue.compared_at is null) and queue.priority <> 4
        and queue.next_attempt_at <= %(now)s and (queue.lease_expires_at is null or queue.lease_expires_at <= %(now)s)
      order by queue.id limit 1 for update skip locked
    )""" + _LEASE_SQL
_CLAIM_PAID_SQL = f"""
    with due as (
      select queue.id, runs.id as run_id, runs.kind as run_kind
      from ops.ai_runs runs
      join ops.ai_run_items items on items.run_id = runs.id and items.finished_at is null
      join library.research_queue queue
        on queue.library_id = runs.library_id and queue.album_key = items.item_key and queue.subject_kind = 'album'
      where runs.state = 'running' and runs.kind = any(%(kinds)s) and {ENABLED_SQL}
        and queue.priority > 0 and queue.next_attempt_at <= %(now)s and coalesce({_RUN_GROUP_SQL} = queue.priority, true)
        -- An album Discogs was not asked about yet (4) waits until it was.
        and queue.priority <> 4 and queue.compared_at is not null
        and (queue.lease_expires_at is null or queue.lease_expires_at <= %(now)s)
      order by queue.priority, queue.id
      limit 1 for update of queue skip locked
    )""" + _LEASE_SQL
_RESEARCH_RUNS_SQL = "select id as run_id from ops.ai_runs where state = 'running' and kind = any(%(kinds)s) order by id"
# Matched, deleted, renamed or, for a run about one group, in another since the run was approved: there is nothing left to
# ask about it. One that Discogs is asked about first (4) is still unmatched.
_CLOSE_GONE_SQL = f"""
    update ops.ai_run_items items set finished_at = now()
    from ops.ai_runs runs
    where runs.id = %(run_id)s and items.run_id = runs.id and items.finished_at is null and not exists (
      select 1 from library.research_queue queue
      where queue.library_id = runs.library_id and queue.album_key = items.item_key and queue.subject_kind = 'album'
        and queue.priority > 0 and coalesce({_RUN_GROUP_SQL} = case queue.priority when 4 then 1 else queue.priority end, true))
"""
# Another run is about it already, so none that is approved now takes it as well.
_IN_NO_RUN_SQL = """not exists (
        select 1 from ops.ai_runs others join ops.ai_run_items taken on taken.run_id = others.id and taken.finished_at is null
        where others.library_id = {of}.library_id and others.state = 'running' and others.kind = any(array[{kinds}]) and taken.item_key = {of}.album_key)"""
_IN_NO_ALBUM_RUN_SQL = _IN_NO_RUN_SQL.format(of="states", kinds=", ".join(f"'{kind}'" for kind in FIRST_RUNS))
_IN_NO_GENRE_RUN_SQL = _IN_NO_RUN_SQL.format(of="gaps", kinds="'genres', 'first_genres'")
_GROUP_IS_ON_SQL = """case states.research_group when 1 then coalesce(settings.unmatched, true) when 2 then coalesce(settings.doubtful_matches, false)
              when 3 then coalesce(settings.extra_tracks, false) else false end"""
# The albums of the switched groups that no free step settled and nobody was asked about yet, or whose first answer waits for
# its second opinion. One that was answered never waits again, whatever changed (0526).
_WAITING_SQL = f"""
      from library.album_research_states states
      join bootstrap_library using (library_id)
      join library.research_queue queue on queue.library_id = states.library_id and queue.album_key = states.album_key
        and queue.subject_kind = 'album' and queue.priority = states.research_group and queue.compared_at is not null
      left join app.album_research_settings settings on settings.library_id = states.library_id
      where states.state in ('waiting', 'unfinished') and {_GROUP_IS_ON_SQL} and {_IN_NO_ALBUM_RUN_SQL}
"""
_ADD_WAITING_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    insert into ops.ai_run_items (run_id, item_key)
    select %(run_id)s, queue.album_key """ + _WAITING_SQL + """
      and (%(group)s::int is null or states.research_group = %(group)s::int)
    order by queue.priority, queue.id limit %(item_limit)s
    on conflict do nothing
"""
# What is left to search again of an answered album: it changed since, or no page proves what it is. ``states`` and
# ``answers``: its rows, the second its current answer, which another decision may have made history.
_AGAIN_SQL = """(states.state = 'changed' or states.state = 'searched' and coalesce(answers.verdict, 'not_found') in ('not_sure', 'not_found'))"""
# Read by its album's key, never from the whole table of answers.
_CURRENT_ANSWER_SQL = """left join lateral (
      select given.verdict from library.research_answers given
      where given.library_id = states.library_id and given.album_key = states.album_key and given.subject_kind = 'album'
        and given.is_current limit 1) answers on true"""
# The owner's run to search again: they are queued once more, and each has its free look first.
_ADD_AGAIN_SQL = _BOOTSTRAP_LIBRARY_SQL + f"""
    , added as (
      insert into ops.ai_run_items (run_id, item_key)
      select %(run_id)s, states.album_key
      from library.album_research_states states
      join bootstrap_library using (library_id)
      left join app.album_research_settings settings on settings.library_id = states.library_id
      {_CURRENT_ANSWER_SQL}
      where states.research_group = %(group)s and {_GROUP_IS_ON_SQL} and {_AGAIN_SQL}
      -- The changed ones first: about them nothing was asked yet as they are now.
      order by states.state, states.album_key limit %(item_limit)s
      returning item_key
    )
    insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
    select bootstrap_library.library_id, 'album', added.item_key, %(group)s from added cross join bootstrap_library
    on conflict (library_id, album_key) where subject_kind = 'album' do update
    set priority = case when queue.priority = 0 then excluded.priority else queue.priority end, requeued = queue.lease_owner is not null
"""
# Of the group each album is in: how many there are, were asked about and wait, and of the unmatched ones the artists
# MusicBrainz lacks, who are asked about with an album of theirs. By 0526's index, and by key from there.
_GROUP_COUNTS_SQL = f"""
    select states.research_group, count(*) as albums, count(*) filter (where states.state = 'searched') as albums_searched,
           count(*) filter (where states.state in ('waiting', 'unfinished') and queue.compared_at is not null) as albums_waiting,
           count(*) filter (where states.state in ('waiting', 'unfinished') and queue.compared_at is null) as free,
           count(*) filter (where states.state = 'changed') as changed, count(*) filter (where {_AGAIN_SQL}) as again,
           count(distinct lacked.artist_id) as artists,
           count(distinct lacked.artist_id) filter (where states.state <> 'waiting') as artists_searched
    from library.album_research_states states
    join bootstrap_library using (library_id)
    left join library.research_queue queue on queue.library_id = states.library_id and queue.album_key = states.album_key
      and queue.subject_kind = 'album' and queue.priority > 0
    left join lateral (
      select albums.artist_id from library.local_albums albums
      join library.local_artist_musicbrainz_matches matches on matches.library_id = albums.library_id
        and matches.local_artist_id = albums.artist_id and matches.state = 'not_found' and matches.decision_source = 'automatic'
      where albums.library_id = states.library_id and albums.album_key = states.album_key limit 1) lacked on states.research_group = 1
    {_CURRENT_ANSWER_SQL}
    where states.research_group is not null and states.state <> 'found'
    group by states.research_group
"""
# An answer about genres that found none for what the album or its artist lacks.
_NO_GENRE_FOUND_SQL = """('album' = any(gaps.lacks) and not exists (
          select 1 from library.web_facts facts where facts.library_id = gaps.library_id and facts.album_key = gaps.album_key and facts.field = 'genre')
        or 'artist' = any(gaps.lacks) and not exists (
          select 1 from library.web_facts facts where facts.library_id = gaps.library_id and facts.told_by_album_key = gaps.album_key and facts.field = 'genre'))"""
_GENRE_COUNTS_SQL = f"""
    select count(*) filter (where 'album' = any(gaps.lacks)) as albums, count(*) filter (where 'artist' = any(gaps.lacks)) as artists,
           count(*) filter (where 'album' = any(gaps.lacks) and gaps.asked_at is not null) as albums_searched,
           count(*) filter (where 'artist' = any(gaps.lacks) and gaps.asked_at is not null) as artists_searched,
           count(*) filter (where 'album' = any(gaps.lacks) and gaps.asked_at is null) as albums_waiting,
           count(*) filter (where gaps.asked_at is not null and {_NO_GENRE_FOUND_SQL}) as again
    from library.genre_gaps gaps join bootstrap_library using (library_id)
"""
# Albums first seen after the run was approved, by the queue's own entries: only those that every free step has answered
# about and none matched, whatever switches are on. One whose title or artist was changed outside
# the app is another album to the library: its free look finds that its files were asked about (0526), and it does not wait.
_ADD_NEW_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    , run as (
      select runs.id, runs.approved_at, runs.item_limit - (select count(*) from ops.ai_run_items items where items.run_id = runs.id) as room
      from ops.ai_runs runs where runs.kind = 'new_albums' and runs.state = 'running'
    )
    insert into ops.ai_run_items (run_id, item_key)
    select run.id, waiting.album_key from run cross join lateral (
      select queue.album_key from library.album_research_states states
      join bootstrap_library using (library_id)
      join library.research_queue queue on queue.library_id = states.library_id and queue.album_key = states.album_key
        and queue.subject_kind = 'album' and queue.priority = 1 and queue.compared_at is not null
      where states.research_group = 1 and states.state = 'waiting' and queue.queued_at >= run.approved_at and exists (
          select 1 from library.local_albums albums where albums.library_id = queue.library_id
            and albums.album_key = queue.album_key and albums.first_seen_at >= run.approved_at)
        and not exists (select 1 from ops.ai_run_items items where items.run_id = run.id and items.item_key = queue.album_key)
      order by queue.id limit greatest(run.room, 0)) waiting
    on conflict do nothing
"""
_TAG_IS_UNKNOWN_SQL = """classes.tag_class = 'unclassified'
        and not exists (select 1 from integration.tag_research_answers answers
                        where answers.tag_normalized = classes.tag_normalized)"""
_UNKNOWN_TAGS_SQL = f"""
      from integration.musicbrainz_tag_classes classes where {_TAG_IS_UNKNOWN_SQL}
"""
_ADD_TAGS_SQL = """
    insert into ops.ai_run_items (run_id, item_key)
    select %(run_id)s, classes.tag_normalized """ + _UNKNOWN_TAGS_SQL + """
    order by classes.tag_normalized limit %(item_limit)s on conflict do nothing
"""
# An album without a match that no page proved yet: the condition of 0505's index.
_OPEN_SQL = """answers.is_current and answers.subject_kind = 'album' and answers.verdict in ('not_sure', 'not_found')
      and coalesce(answers.asked_state, 'unresolved') = 'unresolved'"""
_SETTINGS_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    select coalesce((select settings.unmatched from app.album_research_settings settings
                     join bootstrap_library using (library_id)), true) as unmatched,
           coalesce((select settings.doubtful_matches from app.album_research_settings settings
                     join bootstrap_library using (library_id)), false) as doubtful_matches,
           coalesce((select settings.extra_tracks from app.album_research_settings settings
                     join bootstrap_library using (library_id)), false) as extra_tracks,
           coalesce((select settings.second_search from app.album_research_settings settings
                     join bootstrap_library using (library_id)), false) as second_search,
           (select coalesce(jsonb_object_agg(counted.research_group, to_jsonb(counted) - 'research_group'), '{}'::jsonb) from ({groups}) counted) as album_groups,
           (select to_jsonb(counted) from ({genres}) counted) as genre_group,
           (select coalesce(jsonb_agg(jsonb_build_object('site', site, 'state', state, 'files_total', files_total, 'files_read', files_read,
                                                         'rests_until', case when rests_until > now() then rests_until end)
                                      order by site), '[]'::jsonb) from integration.album_page_lists where state <> 'off') as page_lists,
           (select coalesce(jsonb_object_agg(waiting.step, waiting.albums), '{}'::jsonb)
            from (select case when priority = 4 then 'discogs' else coalesce(waits_for, 'in_line') end as step, count(*) as albums
                  from library.research_queue where subject_kind = 'album' and priority > 0 and compared_at is null
                  group by 1) waiting) as free_waiting,
           (select count(*) from (
              select answers.album_key from library.research_answers answers join bootstrap_library using (library_id)
              where answers.lacks_lengths and answers.is_current and answers.subject_kind = 'album'
              union
              select pages.album_key from library.web_release_pages pages join bootstrap_library using (library_id)
              where pages.lacks_lengths and pages.proves_album and pages.rejected_at is null) without) as without_lengths,
           (select count(*) from library.web_release_pages pages join bootstrap_library using (library_id)
            where pages.site = 'discogs.com' and pages.rejected_at is null and pages.proves_album
              and {unmatched}) as discogs_matched,
           (select count(*) from library.web_release_pages pages join bootstrap_library using (library_id)
            where pages.site = 'discogs.com' and pages.rejected_at is null and not pages.proves_album and pages.tracks <> '[]'::jsonb
              and {unmatched}) as discogs_open,
           (select count(*) {waiting}) as albums_waiting,
           (select count(*) {tags}) as tags_waiting,
           coalesce((select settings.genres from app.album_research_settings settings
                     join bootstrap_library using (library_id)), false) as genres,
           coalesce((select settings.genres and settings.genres_checked_at is null from app.album_research_settings settings
                     join bootstrap_library using (library_id)), false) as genres_checking,
           coalesce((select settings.genres_checked from app.album_research_settings settings
                     join bootstrap_library using (library_id)), 0) as genres_checked,
           (select count(*) from library.genre_gaps gaps join bootstrap_library using (library_id)
            where gaps.asked_at is null and {untaken}) as genres_waiting,
           (select coalesce(jsonb_object_agg(done.round, done.albums), '{}'::jsonb)
            from (select round, count(*) as albums from library.research_answers answers
                  join bootstrap_library using (library_id)
                  where {open} and not answers.second_opinion_due group by round) done) as open_after
""".replace("{groups}", _GROUP_COUNTS_SQL).replace("{genres}", _GENRE_COUNTS_SQL).replace("{open}", _OPEN_SQL).replace("{untaken}", _IN_NO_GENRE_RUN_SQL).replace("{waiting}", _WAITING_SQL).replace("{tags}", _UNKNOWN_TAGS_SQL).replace("{unmatched}", """not exists (
                select 1 from library.local_album_musicbrainz_releases decision
                where decision.library_id = pages.library_id and decision.album_key = pages.album_key
                  and decision.state <> 'unresolved')""")
# Another album of the run that has no answer yet.
_FIRST_LOOK_SQL = """
    select exists (select 1 from ops.ai_run_items items join ops.ai_runs runs on runs.id = items.run_id
                   where items.run_id = %(run_id)s and items.finished_at is null and items.item_key <> %(album_key)s
                     and not exists (
                       select 1 from library.research_answers answers
                       where answers.library_id = runs.library_id and answers.album_key = items.item_key
                         and answers.subject_kind = 'album' and answers.is_current)) as waits
"""
# A deeper run: the albums still open after round ``after``, by 0505's index on open answers. They are queued again.
_ADD_OPEN_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    , added as (
      insert into ops.ai_run_items (run_id, item_key)
      select %(run_id)s, answers.album_key
      from library.research_answers answers join bootstrap_library using (library_id)
      where {open} and answers.round = %(after)s and not answers.second_opinion_due
        and library.unmatched_research_priority(answers.library_id, answers.album_key) > 0
      order by answers.id limit %(item_limit)s
      returning item_key
    )
    insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
    select bootstrap_library.library_id, 'album', added.item_key,
           library.unmatched_research_priority(bootstrap_library.library_id, added.item_key)
    from added cross join bootstrap_library
    on conflict (library_id, album_key) where subject_kind = 'album' do update
    set priority = excluded.priority, requeued = queue.lease_owner is not null
""".replace("{open}", _OPEN_SQL)
# By 0510's index.
_LATER_LOOK_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    select answers.id as answer_id, answers.library_id, answers.subject_kind, answers.album_key, answers.local_artist_id, answers.evidence_signature
    from library.research_answers answers join bootstrap_library using (library_id)
    where answers.is_current and answers.subject_kind = 'album' and answers.round >= 2 and not answers.second_opinion_due
      and answers.verdict in ('not_sure', 'not_found') and answers.later_looked_at is null
    order by answers.id limit 1
"""
# The same for an album that waits for a run, which may never come: the condition of the index made with these columns.
_LATER_LOOK_UNASKED_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    select null::bigint as answer_id, states.library_id, 'album' as subject_kind, states.album_key, null::bigint as local_artist_id,
           states.free_signature as evidence_signature
    from library.album_research_states states
    join bootstrap_library using (library_id)
    join library.research_queue queue on queue.library_id = states.library_id and queue.album_key = states.album_key
      and queue.subject_kind = 'album' and queue.priority = 1 and queue.compared_at is not null and queue.lease_owner is null
    where states.research_group = 1 and states.free_signature is not null and not states.free_steps @> array['youtube']
    order by states.album_key limit 1
"""
_LATER_LOOKED_SQL = """
    update library.album_research_states set free_steps = array_append(free_steps, 'youtube')
    where library_id = %(library_id)s and album_key = %(album_key)s and free_signature = %(evidence_signature)s
      and not free_steps @> array['youtube']
"""
_FREE_STEPS_SQL = """
    select free_steps from library.album_research_states
    where library_id = %(library_id)s and album_key = %(album_key)s and free_signature = %(signature)s
"""
# No signature: what was found is forgotten, and so is that it was looked for.
_KEEP_FREE_STEPS_SQL = """
    update library.album_research_states set free_signature = %(signature)s::text, free_steps = %(steps)s::text[]
    where library_id = %(library_id)s and album_key = %(album_key)s
      and (free_signature, free_steps) is distinct from (%(signature)s::text, %(steps)s::text[])
"""
# The user has the free steps repeated for every album without a match.
_FREE_AGAIN_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    , again as (
      update library.album_research_states states set free_signature = null, free_steps = '{}'
      from bootstrap_library where states.library_id = bootstrap_library.library_id and states.research_group = 1
      returning states.library_id, states.album_key
    ), queued as (
      insert into library.research_queue as queue (library_id, subject_kind, album_key, priority)
      select again.library_id, 'album', again.album_key, 1 from again
      on conflict (library_id, album_key) where subject_kind = 'album' do update
      set requeued = queue.lease_owner is not null, compared_at = null, waits_for = null,
          next_attempt_at = least(queue.next_attempt_at, now())
      where queue.priority = 1
      returning 1
    )
    select count(*) as albums from queued
"""
_SAVE_SETTINGS_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    insert into app.album_research_settings as settings (library_id, unmatched, doubtful_matches, extra_tracks, second_search, genres)
    select library_id, coalesce(%(unmatched)s, true), coalesce(%(doubtful_matches)s, false), coalesce(%(extra_tracks)s, false), coalesce(%(second_search)s, false),
           coalesce(%(genres)s, false)
    from bootstrap_library
    on conflict (library_id) do update set unmatched = coalesce(%(unmatched)s, settings.unmatched), doubtful_matches = coalesce(%(doubtful_matches)s, settings.doubtful_matches),
      extra_tracks = coalesce(%(extra_tracks)s, settings.extra_tracks), second_search = coalesce(%(second_search)s, settings.second_search),
      genres = coalesce(%(genres)s, settings.genres),
      -- Switched on: the look for albums without a genre starts from the first album again.
      genres_checked_to = case when %(genres)s::boolean and not settings.genres then 0 else settings.genres_checked_to end,
      genres_checked = case when %(genres)s::boolean and not settings.genres then 0 else settings.genres_checked end,
      genres_checked_at = case when %(genres)s::boolean and not settings.genres then null else settings.genres_checked_at end,
      updated_at = now()
    returning library_id
"""
_VARIOUS_ARTISTS_SQL = "array['various artists', 'various', 'va', 'разные исполнители']"
# --- Albums without a genre (0522) ---
GENRE_SWEEP_BATCH = 200
# The next albums by id, while the switch is on: those whose album has no genre, and of each artist without one the first
# album, are kept; one asked about before stays as it is. Albums added after the look reached the end are the next ones, so it
# goes on from there; with none left it reads one index range and writes nothing.
# Whether there is anything to look at: asked before the look itself, so that an idle pass reads two rows and no album.
_GENRES_DUE_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    select 1 from app.album_research_settings settings join bootstrap_library using (library_id)
    where settings.genres and (settings.genres_checked_at is null or exists (
      select 1 from library.local_albums albums where albums.library_id = settings.library_id and albums.id > settings.genres_checked_to))
"""
_SWEEP_GENRES_SQL = _BOOTSTRAP_LIBRARY_SQL + f""", due as (
      select settings.library_id, settings.genres_checked_to from app.album_research_settings settings
      join bootstrap_library using (library_id) where settings.genres),
    -- The batch's albums alone, before anything is asked of them.
    next as materialized (
      select albums.* from due cross join lateral (
        select * from library.local_albums listed where listed.library_id = due.library_id and listed.id > due.genres_checked_to
        order by listed.id limit %(limit)s) albums),
    batch as (
      select albums.id, albums.library_id, albums.album_key,
             array_remove(array[
               case when not {album_has_genre_sql("albums")} then 'album' end,
               case when artists.id is not null and lower(btrim(artists.name)) <> all({_VARIOUS_ARTISTS_SQL})
                      and not exists (select 1 from library.local_albums earlier
                                      where earlier.library_id = albums.library_id and earlier.artist_id = albums.artist_id
                                        and earlier.id < albums.id)
                      and not {artist_has_genre_sql("artists")} then 'artist' end], null) as lacks
      from next albums
      left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id),
    kept as (
      insert into library.genre_gaps as gaps (library_id, album_key, lacks, asked_at)
      -- Renamed since it was asked about: another row, whose files were (0526).
      select batch.library_id, batch.album_key, batch.lacks, (
        select case when 2 * count(asked.genre_asked_at) > count(*) then max(asked.genre_asked_at) end
        from library.local_tracks tracks left join library.research_asked_tracks asked on asked.track_id = tracks.id
        where tracks.album_id = batch.id)
      from batch where cardinality(batch.lacks) > 0
      on conflict (library_id, album_key) do update set lacks = excluded.lacks where gaps.asked_at is null
      returning 1)
    update app.album_research_settings settings
    set genres_checked_to = coalesce((select max(batch.id) from batch), settings.genres_checked_to),
        genres_checked = settings.genres_checked + (select count(*) from batch),
        genres_checked_at = case when (select count(*) from batch) < %(limit)s then now() end
    from due where settings.library_id = due.library_id and (settings.genres_checked_at is null or exists (select 1 from batch))
    returning (select count(*) from batch) as checked, (select count(*) from kept) as kept
"""
_ADD_GENRES_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    insert into ops.ai_run_items (run_id, item_key)
    select %(run_id)s, gaps.album_key from library.genre_gaps gaps join bootstrap_library using (library_id)
    join app.album_research_settings settings using (library_id)
    where {which} and settings.genres and """ + _IN_NO_GENRE_RUN_SQL + """ order by gaps.album_key limit %(item_limit)s on conflict do nothing
"""
# Asked about in another run since: this one is done with it. Only the owner's run to search again asks once more.
_CLOSE_ASKED_GENRES_SQL = """
    update ops.ai_run_items items set finished_at = now()
    from ops.ai_runs runs join library.genre_gaps gaps on gaps.library_id = runs.library_id and gaps.asked_at is not null
    where runs.id = %(run_id)s and runs.kind <> 'again_genres' and items.run_id = runs.id and items.item_key = gaps.album_key and items.finished_at is null
"""
# What a question about tags or genres is taken for (0528): longer than its answer takes, and not much longer, for a
# question that could not be asked just now is asked again only after it.
_TAKEN_FOR = "interval '30 minutes'"
_UNTAKEN_SQL = "(items.taken_until is null or items.taken_until <= now())"
_RUN_GENRE_SQL = f"""
    with next as (
      select runs.id as run_id, runs.library_id, items.item_key
      from ops.ai_runs runs join ops.ai_run_items items on items.run_id = runs.id and items.finished_at is null
      where runs.kind = any(%(kinds)s) and runs.state = 'running' and {ENABLED_SQL} and {_UNTAKEN_SQL}
        and exists (select 1 from app.album_research_settings settings where settings.library_id = runs.library_id and settings.genres)
        and (runs.kind = 'again_genres' or not exists (
          select 1 from library.genre_gaps gaps where gaps.library_id = runs.library_id and gaps.album_key = items.item_key and gaps.asked_at is not null))
      order by items.item_key limit 1 for update of items skip locked
    )
    update ops.ai_run_items items set taken_until = now() + {_TAKEN_FOR}
    from next where items.run_id = next.run_id and items.item_key = next.item_key
    returning next.run_id, next.library_id, items.item_key as album_key,
              (select gaps.lacks from library.genre_gaps gaps where gaps.library_id = next.library_id and gaps.album_key = items.item_key) as lacks
"""
_GENRE_ASKED_SQL = """
    with asked as (
      insert into library.research_asked_tracks as asked (track_id, genre_asked_at)
      select tracks.id, %(now)s from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
      where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
      on conflict (track_id) do update set genre_asked_at = excluded.genre_asked_at
    )
    update library.genre_gaps set asked_at = %(now)s where library_id = %(library_id)s and album_key = %(album_key)s
"""
GENRE_RUNS = ("genres", "again_genres", "first_genres")
# --- Whether an album was asked about (0526) ---
# Its present question was answered: one that had changed is as it was again.
_SAME_QUESTION_SQL = """
    update library.album_research_states set state = case when %(due)s then 'unfinished' else 'searched' end
    where library_id = %(library_id)s and album_key = %(album_key)s and state = 'changed'
"""
# Its present question was not: it changed where the album, or most of its files as another album, was asked about before.
_OTHER_QUESTION_SQL = """
    update library.album_research_states states set state = case when states.state in ('unfinished', 'searched', 'changed') or (
        select 2 * count(asked.album_asked_at) > count(*)
        from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
        left join library.research_asked_tracks asked on asked.track_id = tracks.id
        where albums.library_id = states.library_id and albums.album_key = states.album_key) then 'changed' else 'waiting' end
    where states.library_id = %(library_id)s and states.album_key = %(album_key)s
    returning states.state = 'changed' as changed
"""
# Not when it was queued again meanwhile: its next look decides.
_UNGROUP_SQL = """
    update library.album_research_states set research_group = null
    where library_id = %(library_id)s and album_key = %(album_key)s and research_group is not null
      and not exists (select 1 from library.research_queue queue where queue.id = %(id)s and queue.requeued)
"""
# The album or its artist has a genre by now, or the album is gone: nothing is asked, and it is no gap.
_GENRE_KNOWN_SQL = "delete from library.genre_gaps where library_id = %(library_id)s and album_key = %(album_key)s and asked_at is null"
_FINISH_SQL = """
    with done as (
      delete from library.research_queue
      where id = %(id)s and lease_owner = %(worker_id)s and not requeued
    )
    update library.research_queue set lease_owner = null, lease_expires_at = null, requeued = false, attempt_count = 0,
        compared_at = null, copies_waiting_since = null
    where id = %(id)s and lease_owner = %(worker_id)s and requeued
"""
_RELEASE_SQL = """
    update library.research_queue
    set lease_owner = null, lease_expires_at = null, next_attempt_at = case when requeued then least(%(at)s, now()) else %(at)s end,
        -- Queued again meanwhile, or a free step has not answered: the free look is due once more.
        compared_at = case when requeued or %(waits_for)s::text is not null then null when %(compared)s then now() else compared_at end,
        waits_for = case when requeued then null else %(waits_for)s::text end, requeued = false,
        -- Kept until the entry is done, so that an album waits for this once.
        copies_waiting_since = case when %(waits_for)s::text = 'copies' then coalesce(copies_waiting_since, now()) else copies_waiting_since end,
        attempt_count = case when %(fresh)s then 0 when %(counted)s then attempt_count else attempt_count - 1 end
    where id = %(id)s and lease_owner = %(worker_id)s
"""

# One album as it is asked about, by key. ``priority`` is null when nothing is to be asked: matched well, chosen or
# unlinked by the library owner (not from one release alone, 0973), only
# loose tracks, or a copy of another album, whose pages it shows; and 0 when Discogs
# has it, so that its release is checked instead. ``extra``: the tracks its matched release and every other one lack.
_OLDER_DECISION_SQL = older_matcher_sql("albums", "decision", all_before=str(last_scoped("all")),
                                        uncertain_before=str(last_scoped("uncertain")), parts_before=str(last_scoped("parts")))
# The year is no part of the signature: one in the files' tags may be wrong, and a corrected one is no new question. Nor are the
# corrected names: ``album_asked_names.compared`` says where they are compared, and ``corrected_from`` what they came from.
# No artist, so it has no genre to look for, and most of a library's files may be its.
_ALBUM_SQL = f"""
    select albums.id as album_id, albums.artist_id, albums.library_id, albums.album_key, albums.title, albums.release_year as year, albums.cover_path,
           albums.metadata ->> 'remote_cover_source' as cover_source, albums.metadata ->> 'remote_cover_url' as cover_address,
           albums.metadata ->> 'remote_cover_album_url' as cover_page, albums.metadata ->> 'cover_revision' as cover_revision,
           -- Where the cover's file was taken from, when the app put it in: one row by its key.
           cover_file.source as cover_file_source, cover_file.album_url as cover_file_page,
           albums.corrected_title, albums.corrected_album_artist as corrected_artist, albums.corrected_release_year as corrected_year,
           (select jsonb_build_object('url', stored.web_page_url, 'release_mbid', stored.release_mbid, 'discogs_release_id', stored.discogs_release_id)
            from library.local_album_musicbrainz_corrections stored
            where stored.library_id = albums.library_id and stored.album_key = albums.album_key) as corrected_from,
           named.artist, held.file_count, queue.copies_waiting_since, decision.state, decision.release_mbid::text as release_mbid,
           decision.release_group_mbid::text as release_group_mbid,
           library.research_doubt(decision) as doubt, decision.disc_position, decision.signals,
           (select jsonb_build_object('url', cut.url, 'tracks', cut.tracks, 'cuts', cut.cuts) from library.web_release_pages cut
            where cut.library_id = albums.library_id and cut.album_key = albums.album_key and cut.rejected_at is null
              and cut.proves_album and cut.match_kind = 'joined' and cut.file_count = held.file_count order by cut.id limit 1) as cut_page,
           coalesce(decision.track_pairing, '[]'::jsonb) as track_pairing,
           coalesce(releases.title, groups.title) as release_title,
           substring(coalesce(releases.release_date, groups.first_release_date) from '^[0-9]{{4}}')::integer as release_year,
           (select string_agg(coalesce(credit ->> 'name', '') || coalesce(credit ->> 'join_phrase', ''), '' order by place)
            from jsonb_array_elements(coalesce(releases.artist_credit, groups.artist_credit)) with ordinality credits(credit, place)
           ) as release_artist,
           releases.media, coalesce(decision.artist_mbid, identities.artist_mbid, matches.artist_mbid)::text as artist_mbid,
           case when matches.state = 'not_found' and matches.decision_source = 'automatic' then albums.artist_id end
             as unknown_artist_id,
           array(select lower(genres.tag_name) from integration.musicbrainz_artist_display_genres genres
                 where genres.artist_mbid = coalesce(decision.artist_mbid, identities.artist_mbid, matches.artist_mbid)
                   and genres.display_rank <= 3 order by genres.display_rank) as genres,
           array(select countries.country_code from integration.musicbrainz_artist_countries countries
                 where countries.artist_mbid = coalesce(decision.artist_mbid, identities.artist_mbid, matches.artist_mbid)
                 order by countries.country_code limit 3) as countries,
           array_remove(array[case when not {album_has_genre_sql("albums")} then 'album' end,
                              case when artists.id is not null and lower(btrim(artists.name)) <> all({_VARIOUS_ARTISTS_SQL})
                                     and not {artist_has_genre_sql("artists")} then 'artist' end], null) as lacks_genre,
           case when unlinks.only_this_release is false or chosen.id is not null
                  or nullif(albums.metadata -> 'stray_duplicate_of', 'null'::jsonb) is not null or {out_of_scope_decision_sql("decision", "albums")} then null
                when decision.album_key is null then
                  case when matches.state = 'not_found' or library.only_refused_release_found(albums.library_id, albums.album_key)
                    then library.unmatched_research_priority(albums.library_id, albums.album_key) end
                else library.research_priority(decision) end as priority,
           -- What it begins with is fixed: another signature asks nothing by itself, it only counts the album as changed.
           md5(concat_ws(E'\\x1f', '1', albums.title, named.artist,
                         decision.state, decision.release_mbid, decision.release_group_mbid, held.identity,
                         extra.identity, refused.identity)) as signature,
           coalesce((select settings.second_search from app.album_research_settings settings
                     where settings.library_id = albums.library_id), false) as second_search,
           coalesce(extra.tracks, '[]'::jsonb) as extra, coalesce(refused.urls, '{{}}') as rejected,
           -- The one release the album refuses (0973), or its release group.
           case when unlinks.only_this_release then unlinks.unlinked_release_mbid::text end as unlinked_release_mbid,
           case when unlinks.only_this_release then unlinks.unlinked_release_group_mbid::text end as unlinked_release_group_mbid,
           coalesce(refused.still_proven, false) as still_proven,
           -- The free step that has not answered: a decision the newest rules have not made, Discogs asked by older rules where
           -- it is asked again, or still to be asked, or not at all without a key. Matches are not asked about there.
           case when decision.decision_source = 'automatic' and {_OLDER_DECISION_SQL}
                  or decision.album_key is null and matches.decision_source = 'automatic' and matches.matcher_version < %(artist_matcher)s
                  then 'matching'
                when coalesce(decision.state, 'unresolved') <> 'unresolved' then null
                when not %(discogs)s
                  or exists (select 1 from library.local_album_discogs_lookups lookups
                             where lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
                               and lookups.state = 'not_found' and {_asked_again_sql("lookups", "albums")}
                               -- Delivery 2's lookup never asks again about these.
                               and lookups.reason is distinct from 'no_artist_found')
                  or exists (select 1 from ops.metadata_enrichment_jobs jobs
                             where jobs.library_id = albums.library_id
                               and (jobs.local_artist_id = albums.artist_id or jobs.local_album_id = albums.id)
                               and jobs.job_kind = 'album_discogs_lookup' and jobs.state in ('queued', 'leased', 'retry_wait'))
                  then 'discogs'
                when exists (select 1 from integration.album_page_lists lists
                             where lists.state = 'loading' and lists.updated_at > now() - interval '1 hour') then 'page_lists'
           end as waits_for
    from library.local_albums albums
    left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    cross join lateral (select coalesce(artists.name, albums.metadata ->> 'album_artist') as artist) named
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
    left join library.local_album_release_unlinks unlinks
      on unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
    left join library.research_queue queue
      on queue.library_id = albums.library_id and queue.album_key = albums.album_key and queue.subject_kind = 'album'
    left join library.web_release_pages chosen
      on chosen.library_id = albums.library_id and chosen.album_key = albums.album_key and chosen.chosen_at is not null
    cross join lateral (
      select count(*) as file_count,
             string_agg(concat_ws(E'\\x1e', tracks.disc_number, tracks.track_number, tracks.title,
                                  round(tracks.duration_seconds)), E'\\x1d'
                        order by tracks.disc_number, tracks.track_number, tracks.title, tracks.id) as identity
      from library.local_tracks tracks
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id and {COMPARED_TRACK_SQL}
    ) held
    cross join lateral (
      select jsonb_agg(jsonb_build_object('id', tracks.id, 'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
                                          'disc_number', coalesce(nullif(tracks.disc_number, 0), 1), 'track_number', tracks.track_number)
                       order by tracks.disc_number, tracks.track_number, tracks.title) as tracks,
             string_agg(concat_ws(E'\\x1e', tracks.disc_number, tracks.track_number, tracks.title), E'\\x1d'
                        order by tracks.disc_number, tracks.track_number, tracks.title, tracks.id) as identity
      from library.local_album_musicbrainz_leftovers leftovers
      join library.local_tracks tracks on tracks.library_id = leftovers.library_id and tracks.id = any(leftovers.track_ids)
      where leftovers.library_id = albums.library_id and leftovers.album_key = albums.album_key and leftovers.outcome = 'none'
    ) extra
    cross join lateral (
      -- A refused page makes it another question.
      select array_agg(pages.url) filter (where pages.rejected_at is not null) as urls,
             -- A link nobody read was no page that was looked at: taking it off asks nothing again.
             string_agg(md5(pages.url), ',' order by md5(pages.url))
               filter (where pages.rejected_at is not null and pages.origin is distinct from 'unread_link') as identity,
             bool_or(pages.proves_album and pages.rejected_at is null and pages.file_count = held.file_count)
               as still_proven
      from library.web_release_pages pages
      where pages.library_id = albums.library_id and pages.album_key = albums.album_key
    ) refused
    left join library.local_cover_provenance cover_file
      on cover_file.library_id = albums.library_id and cover_file.path = albums.cover_path
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""
_CANDIDATES_SQL = f"""
    select groups.title, substring(groups.first_release_date from '^[0-9]{{4}}')::integer as year,
           'https://musicbrainz.org/release-group/' || groups.mbid as url
    from library.local_album_musicbrainz_release_suggestions suggestions
    join integration.musicbrainz_release_groups groups on groups.mbid = suggestions.release_group_mbid
    where suggestions.library_id = %(library_id)s and suggestions.album_key = %(album_key)s
      and {songs_support_sql("suggestions.tracks_agree", "suggestions.track_count")}
      -- None of a release group the album refuses as a whole.
      and not exists (select 1 from library.local_album_release_unlinks unlinks
                      where unlinks.library_id = suggestions.library_id and unlinks.album_key = suggestions.album_key
                        and unlinks.only_this_release and unlinks.unlinked_release_mbid is null
                        and unlinks.unlinked_release_group_mbid = suggestions.release_group_mbid)
    order by suggestions.rank
"""
_ARTIST_SQL = """
    select artists.name, named.albums,
           case when matches.state = 'matched' then matches.artist_mbid::text end as artist_mbid,
           case when matches.state = 'not_found' and matches.decision_source = 'automatic' then 1 end as priority,
           md5(concat_ws(E'\\x1f', '1', artists.name, named.titles)) as signature
    from library.local_artists artists
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
    cross join lateral (
      select coalesce(jsonb_agg(jsonb_build_object('title', listed.title, 'corrected_title', listed.corrected_title,
                                                   'year', coalesce(listed.corrected_release_year, listed.release_year))
                                order by listed.title), '[]'::jsonb) as albums,
             string_agg(listed.title, E'\\x1e' order by listed.title) as titles
      from (select title, corrected_title, release_year, corrected_release_year from library.local_albums
            where library_id = artists.library_id and artist_id = artists.id order by title, id limit 20) listed
    ) named
    where artists.library_id = %(library_id)s and artists.id = %(local_artist_id)s
"""
_SUBJECT = {
    "album": "library_id = %(library_id)s and album_key = %(album_key)s and subject_kind = 'album'",
    "artist": "library_id = %(library_id)s and local_artist_id = %(local_artist_id)s and subject_kind = 'artist'"}
_ANSWER_FIELDS = """about, asked_state, verdict, reason, check_note, sources, replacements, tried, round, proposed_release_mbid::text as proposed_release_mbid,
           proposed_release_title, provider, model, answered_at"""
_INSERT_ANSWER_SQL = """
    insert into library.research_answers (
      library_id, subject_kind, album_key, local_artist_id, evidence_signature, second_opinion_due, asked_state, asked_release_mbid,
      asked_release_group_mbid, verdict, reason, check_note, sources, replacements, proposed_release_mbid,
      proposed_release_group_mbid, proposed_release_title, provider, model, answered_at, round, rounds, tried, searched, about, lacks_lengths, later_looked_at, evidence, cover_hint)
    values (%(library_id)s, %(subject_kind)s, %(album_key)s, %(local_artist_id)s, %(signature)s, %(second_opinion_due)s, %(asked_state)s,
            %(asked_release_mbid)s, %(asked_release_group_mbid)s, %(verdict)s, %(reason)s, %(note)s, %(sources)s::jsonb,
            %(replacements)s::jsonb, %(proposed_release_mbid)s, %(proposed_release_group_mbid)s, %(proposed_release_title)s, %(provider)s, %(model)s, %(now)s,
            %(round)s, %(rounds)s::jsonb, %(tried)s::jsonb, %(searched)s::jsonb, %(about)s, %(lacks_lengths)s, %(later_looked_at)s, %(evidence)s::jsonb, %(cover_hint)s::jsonb)
"""
_INSERT_STEPS_SQL = """
    insert into library.research_steps (library_id, album_key, asked_at, round, provider, query, links, url, opened)
    select %(library_id)s, %(album_key)s, %(now)s, %(round)s, %(provider)s, step ->> 'query',
           array(select jsonb_array_elements_text(coalesce(step -> 'links', '[]'::jsonb))), step ->> 'url', (step ->> 'opened')::boolean
    from jsonb_array_elements(%(steps)s::jsonb) with ordinality steps(step, place) order by place
"""
_STEPS_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    select steps.asked_at, steps.round, steps.provider, steps.query, steps.links, steps.url, steps.opened
    from library.research_steps steps join bootstrap_library using (library_id)
    where steps.album_key = %(album_key)s order by steps.id desc limit %(limit)s
"""
_INSERT_NEW_PAGES_SQL = """
    insert into library.web_release_pages (
      library_id, album_key, url, site, title, artist, release_year, label, lineup, tracks, proves_album, names_tracks,
      match_kind, difference, match_note, cuts, file_count, observed_at, origin, lacks_lengths, from_search, titles_cleaned,
      file_pairs, decided_by, pairs_wait, artists_own)
    select %(library_id)s, %(album_key)s, page ->> 'url', page ->> 'site', page ->> 'title', page ->> 'artist',
           (page ->> 'year')::integer, page ->> 'label', page -> 'lineup', page -> 'tracks',
           (page ->> 'proves_album')::boolean, (page ->> 'names_tracks')::boolean, page ->> 'match_kind',
           (page ->> 'difference')::smallint, page ->> 'match_note', page -> 'cuts',
           nullif((page ->> 'file_count')::integer, 0), %(now)s, %(origin)s::text, coalesce((page ->> 'lacks_lengths')::boolean, false),
           coalesce((page ->> 'from_search')::boolean, false), coalesce((page ->> 'titles_cleaned')::boolean, false),
           nullif(page -> 'file_pairs', 'null'), page ->> 'decided_by', coalesce((page ->> 'pairs_wait')::boolean, false),
           coalesce((page ->> 'artists_own')::boolean, false)
    from jsonb_array_elements(%(pages)s::jsonb) pages(page)
    on conflict (library_id, album_key, md5(url)) do """
_INSERT_PAGES_SQL = _INSERT_NEW_PAGES_SQL + """update
    set title = excluded.title, artist = excluded.artist, release_year = excluded.release_year, label = excluded.label,
        lineup = excluded.lineup, tracks = excluded.tracks, proves_album = excluded.proves_album,
        names_tracks = excluded.names_tracks, match_kind = excluded.match_kind, difference = excluded.difference,
        match_note = excluded.match_note, cuts = excluded.cuts, file_count = excluded.file_count,
        observed_at = excluded.observed_at, lacks_lengths = excluded.lacks_lengths,
        from_search = excluded.from_search, titles_cleaned = excluded.titles_cleaned, file_pairs = excluded.file_pairs,
        decided_by = excluded.decided_by, pairs_wait = excluded.pairs_wait,
        artists_own = excluded.artists_own
    -- What the library owner pasted of a page stays as they gave it.
    where web_release_pages.added_by is distinct from 'pasted'
"""
# Links and pages the app's own look keeps: a page an answer or the owner has already is left as it is.
_FORGET_FOUND_SQL = """
    delete from library.web_release_pages
    where library_id = %(library_id)s and album_key = %(album_key)s and origin is not null and origin <> 'unread_link'
      and chosen_at is null and rejected_at is null and added_by is null
"""
_FOUND_PAGES_SQL = """
    select url, site, match_note as problem, names_tracks, title, artist, tracks from library.web_release_pages
    where library_id = %(library_id)s and album_key = %(album_key)s and origin = 'own_look' and not proves_album
      and rejected_at is null order by id limit 20
"""
_FORGET_DISCOGS_PAGE_SQL = """
    delete from library.web_release_pages
    where library_id = %(library_id)s and album_key = %(album_key)s and site = 'discogs.com' and url <> %(url)s
      and origin is null and chosen_at is null and rejected_at is null and added_by is null
"""
_RETIRE_OPEN_ANSWER_SQL = """
    update library.research_answers set is_current = false
    where library_id = %(library_id)s and album_key = %(album_key)s and subject_kind = 'album' and is_current
      and verdict in ('not_sure', 'not_found')
"""
# An album's or an artist's own rows, by the key its index has: "is not distinct from" alone reads the whole table.
_ITS_OWN = {
    "album": "album_key = %(album_key)s and local_artist_id is not distinct from %(local_artist_id)s",
    "artist": "local_artist_id = %(local_artist_id)s and album_key is not distinct from %(album_key)s"}
# Rows a provider has since taken over are history and stay; the rest are what this reading says.
_FORGET_FACTS_SQL = """
    delete from library.web_facts
    where library_id = %(library_id)s and {subject} and musicbrainz_has_at is null and told_by_album_key is null
      and provider <> 'owner'
"""
_FORGET_TOLD_SQL = """
    delete from library.web_facts
    where library_id = %(library_id)s and told_by_album_key = %(album_key)s and musicbrainz_has_at is null
"""
# What an album's answer told of its artist is compared with MusicBrainz as an artist's facts are.
_QUEUE_ARTIST_SQL = """
    insert into library.research_queue as queue (library_id, subject_kind, local_artist_id, priority)
    select %(library_id)s, 'artist', %(local_artist_id)s, 0
    on conflict (library_id, local_artist_id) where subject_kind = 'artist' do update
    set requeued = queue.lease_owner is not null
"""
_INSERT_FACTS_SQL = """
    insert into library.web_facts as facts (
      library_id, subject_kind, local_artist_id, album_key, disc_number, track_number, field, value, role, url, site,
      page_title, read_at, confidence, provider, model, basis, told_by_album_key, written)
    select %(library_id)s, fact ->> 'subject', %(local_artist_id)s, %(album_key)s, (fact ->> 'disc')::integer,
           (fact ->> 'track')::integer, fact ->> 'field', fact ->> 'value', fact ->> 'role', fact ->> 'url',
           fact ->> 'site', fact ->> 'page_title', %(now)s, fact ->> 'confidence', %(provider)s, %(model)s,
           fact ->> 'basis', %(told_by)s, fact ->> 'written'
    from jsonb_array_elements(%(facts)s::jsonb) facts(fact)
    on conflict {key} do update
    set page_title = excluded.page_title, read_at = excluded.read_at, confidence = excluded.confidence,
        provider = excluded.provider, model = excluded.model, basis = excluded.basis, written = excluded.written
    -- What a page states is no longer only somebody's judgement of it.
    where facts.basis is distinct from 'stated' or excluded.basis is distinct from 'judged'
"""
OWNER = "owner"  # In place of a provider and its model: the library owner pasted the text and says which page it is from.
_FORGET_OWNER_FACTS_SQL = """
    delete from library.web_facts
    where library_id = %(library_id)s and album_key = %(album_key)s and provider = 'owner' and url = %(url)s and musicbrainz_has_at is null
"""
# The unique indexes of 0502 and 0515, by what the facts are about.
_FACT_KEY = {
    "album": """(library_id, album_key, coalesce(disc_number, 0), coalesce(track_number, 0), field, md5(value),
                 md5(coalesce(role, '')), md5(url)) where album_key is not null""",
    "artist": """(library_id, local_artist_id, field, md5(value), md5(coalesce(role, '')), md5(url), coalesce(told_by_album_key, ''))
                 where local_artist_id is not null"""}
_FACT_FIELDS = """id, subject_kind, disc_number, track_number, field, value, role, written, url, site, page_title, read_at, confidence,
           provider, model"""
_FACTS_SQL = """
    select {fields}, musicbrainz_has_at from library.web_facts
    where library_id = %(library_id)s and {subject}
    order by id
"""
# A fact MusicBrainz no longer has, as when the album is decided on another release, is shown again.
_SETTLE_FACTS_SQL = """
    update library.web_facts
    set musicbrainz_has_at = case when id = any(%(has)s::bigint[]) then %(now)s end
    where library_id = %(library_id)s and {subject}
      and (musicbrainz_has_at is not null) <> (id = any(%(has)s::bigint[]))
"""
_RAISE_FLAGS_SQL = """
    insert into library.musicbrainz_contribution_flags (
      library_id, target_kind, album_key, local_artist_id, source, reason, provider)
    select %(library_id)s, %(subject_kind)s, %(album_key)s, %(local_artist_id)s, 'automatic', reason,
           case when reason in ('missing_from_discogs', 'discogs_lacks_web_facts') then 'discogs' else 'musicbrainz' end
    from unnest(%(raised)s::text[]) as wanted(reason)
    on conflict do nothing
"""
_CLEAR_FLAGS_SQL = """
    delete from library.musicbrainz_contribution_flags
    where library_id = %(library_id)s and target_kind = %(subject_kind)s and source = 'automatic'
      and {subject}
      and reason = any(%(cleared)s::text[])
"""
# The Discogs release an album is, once stored whole (0405): the matched one (discogs_release_id_sql), else its edition's.
_ALBUM_DISCOGS_SQL = f"""
    select coalesce(releases.released, releases.release_year) as released, releases.labels, releases.tracks,
           releases.extraartists
    from library.local_albums albums
    left join library.local_album_discogs_editions edition
      on edition.library_id = albums.library_id and edition.album_key = albums.album_key and edition.state = 'matched'
    join integration.discogs_releases releases
      on releases.id = coalesce({discogs_release_id_sql("albums")}, edition.discogs_release_id)
     and releases.details_version > 0
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""
# Research has found the album on Discogs since Discogs was asked: it does not lack it.
_FOUND_ON_DISCOGS_SQL = """
    select 1 from library.web_release_pages pages
    where pages.library_id = %(library_id)s and pages.album_key = %(album_key)s and pages.site = 'discogs.com'
      and (pages.proves_album or pages.names_tracks) and pages.rejected_at is null limit 1
"""
# The release Discogs has for an album MusicBrainz lacks, as ``check_discogs_release`` compares it; read before its
# credits are, so whatever its details' version.
_DISCOGS_RELEASE_SQL = """
    select releases.id as release_id, releases.title, releases.artists, releases.tracks,
           coalesce(releases.released, releases.release_year) as released
    from (select discogs_release_id, 1 as place from library.local_album_discogs_releases
          where library_id = %(library_id)s and album_key = %(album_key)s
          union all
          select discogs_release_id, 2 from library.local_album_discogs_lookups
          where library_id = %(library_id)s and album_key = %(album_key)s and state = 'found') found
    join integration.discogs_releases releases on releases.id = found.discogs_release_id
    where not exists (select 1 from library.web_release_pages pages
                      where pages.library_id = %(library_id)s and pages.album_key = %(album_key)s
                        and pages.url = 'https://www.discogs.com/release/' || releases.id and pages.rejected_at is not null)
    order by found.place limit 1
"""
_RECORD_SITES_SQL = """
    insert into integration.music_sites as sites (host, link_count, first_seen_at, last_seen_at)
    select host, count(*), %(now)s, %(now)s from unnest(%(hosts)s::text[]) as named(host) group by host order by host
    on conflict (host) do update
    set link_count = sites.link_count + excluded.link_count, last_seen_at = excluded.last_seen_at
"""
# The sites that proved albums of this one's styles, countries or script, two different albums at least, those with the most
# first; and those a search has often taken in for nothing.
_LEARNED_SITES_SQL = """
    select array(
      select best.host from unnest(library.album_site_traits(%(library_id)s, %(album_key)s)) as own(trait)
      cross join lateral (
        select traits.host, traits.albums_confirmed from integration.music_site_traits traits
        where traits.trait = own.trait and traits.albums_confirmed > 0 order by traits.albums_confirmed desc, traits.host limit 20) best
      join integration.music_sites sites on sites.host = best.host and sites.albums_confirmed >= 2
      group by best.host order by sum(best.albums_confirmed) desc, best.host limit 20) as learned,
    array(select host from integration.music_sites
          where searched_in_vain >= 20 and searched_in_vain > 10 * albums_confirmed order by searched_in_vain desc limit 50) as in_vain
"""
_SEARCHED_IN_VAIN_SQL = """
    insert into integration.music_sites as sites (host, searched_in_vain)
    select host, 1 from unnest(%(sites_in_vain)s::text[]) as named(host)
    group by host order by host
    on conflict (host) do update set searched_in_vain = sites.searched_in_vain + 1
"""
_NOT_OPENED_SQL = """
    insert into integration.music_sites as sites (host, refused_count, refused_at)
    select host, count(*), %(now)s from unnest(%(not_opened)s::text[]) as named(host) group by host order by host
    on conflict (host) do update set refused_count = sites.refused_count + excluded.refused_count, refused_at = excluded.refused_at
"""
_RUN_TAGS_SQL = f"""
    with next as (
      select runs.id as run_id, items.item_key
      from ops.ai_runs runs join ops.ai_run_items items on items.run_id = runs.id and items.finished_at is null
      join integration.musicbrainz_tag_classes classes on classes.tag_normalized = items.item_key
      where runs.kind = 'tags' and runs.state = 'running' and {ENABLED_SQL} and {_TAG_IS_UNKNOWN_SQL} and {_UNTAKEN_SQL}
      order by items.item_key limit %(limit)s for update of items skip locked
    )
    update ops.ai_run_items items set taken_until = now() + {_TAKEN_FOR}
    from next where items.run_id = next.run_id and items.item_key = next.item_key
    returning next.run_id, items.item_key as tag
"""
# The rules or the library owner have classified the rest since the run was approved.
_CLOSE_KNOWN_TAGS_SQL = f"""
    update ops.ai_run_items items set finished_at = now()
    where items.run_id = %(run_id)s and items.finished_at is null and not exists (
      select 1 from integration.musicbrainz_tag_classes classes
      where classes.tag_normalized = items.item_key and {_TAG_IS_UNKNOWN_SQL})
"""
_SAVE_TAGS_SQL = """
    with answered as (
      select tag ->> 'tag' as tag_normalized, tag ->> 'class' as tag_class, tag ->> 'genre' as genre_name,
             tag ->> 'reason' as reason, tag ->> 'url' as source_url
      from jsonb_array_elements(%(tags)s::jsonb) tags(tag)
    ), stored as (
      insert into integration.tag_research_answers (
        tag_normalized, tag_class, genre_name, reason, source_url, provider, model, answered_at)
      select tag_normalized, tag_class, genre_name, reason, source_url, %(provider)s, %(model)s, %(now)s from answered
      on conflict (tag_normalized) do nothing
    )
    -- Only a tag the rules still leave unclassified; the library owner's own class lies beside it and always wins.
    update integration.musicbrainz_tag_classes classes
    set computed_class = answered.tag_class, computed_genre_name = answered.genre_name, rule = 'research',
        classified_at = %(now)s
    from answered
    where classes.tag_normalized = answered.tag_normalized and classes.computed_class = 'unclassified'
      and answered.tag_class <> 'not_sure'
"""
_OFFICIAL_GENRES_SQL = """
    select distinct on (given) given, classified.genre_name as name
    from unnest(%(names)s::text[]) as given
    cross join lateral integration.classify_musicbrainz_tag(given) as classified(tag_class, genre_name, rule)
    where classified.tag_class = 'genre' and classified.genre_name is not null
    order by given
"""
_KNOWN_GENRES_SQL = "select lower(name) as name from integration.musicbrainz_genres where lower(name) = any(%(names)s::text[])"


class AlbumResearchPostgresRepository:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for album research.")
        self._discogs = has_discogs_key(config)
        self._automatic = starts_by_itself(config)
        self._connect = connect or _connect

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        return once_more(self._connect, self._database_url, lambda connection: [dict(row) for row in connection.execute(sql, params).fetchall()])

    def _taken(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        """The rows a statement takes for this process, kept."""
        with self._connect(self._database_url) as connection, connection.transaction():
            return [dict(row) for row in connection.execute(sql, params).fetchall()]

    def _write(self, *statements: tuple[str, Mapping[str, object]]) -> None:
        """All of them or none."""
        write_kept(self._connect, self._database_url, statements)

    # --- The queue ---

    def matching(self, *, now: datetime) -> bool:
        return bool(self._rows(_MATCHING_SQL, {"now": now})[0]["matching"])

    def claim(self, *, worker_id: str, now: datetime, facts_only: bool = False) -> dict[str, object] | None:
        """The next entry; with ``facts_only`` one that asks no provider."""
        params = {"worker_id": worker_id, "now": now, "kinds": list(DEEPEST_ROUND),
                  "lease_expires_at": now + _LEASE_FOR}
        with self._connect(self._database_url) as connection, connection.transaction():
            row = connection.execute(_CLAIM_FREE_SQL, params).fetchone()
            if row is None and not self._automatic:
                ai_first_runs.hold_back(connection)
            elif row is None and not facts_only:
                ai_first_runs.start_due(connection, now=now)
            if row is None and not facts_only and (runs := connection.execute(_RESEARCH_RUNS_SQL, params).fetchall()):
                connection.execute(_ADD_NEW_SQL, params)
                row = connection.execute(_CLAIM_PAID_SQL, params).fetchone()
                if row is None and ai_first_runs.join_albums(connection):
                    row = connection.execute(_CLAIM_PAID_SQL, params).fetchone()
                for run in runs if row is None else ():
                    connection.execute(_CLOSE_GONE_SQL, run)
                    connection.execute(END_FINISHED_SQL, run)
                if row is None:
                    connection.execute(*ai_first_runs.END_FINISHED)
        return {**row, "worker_id": worker_id} if row else None

    def next_later_look(self) -> dict[str, object] | None:
        """The next album the question left open, else one nobody asked about, that the free steps after it have not looked at."""
        rows = self._rows(_LATER_LOOK_SQL, {}) or self._rows(_LATER_LOOK_UNASKED_SQL, {})
        return rows[0] if rows else None

    def later_looked(self, entry: Mapping[str, object], *, now: datetime) -> None:
        self._write(("update library.research_answers set later_looked_at = %(now)s where id = %(answer_id)s", {**entry, "now": now}),
                    (_LATER_LOOKED_SQL, entry))

    def free_steps_done(self, entry: Mapping[str, object], signature: str) -> tuple[str, ...]:
        """The free steps already made for the album as it is now, whatever they found."""
        rows = self._rows(_FREE_STEPS_SQL, {**entry, "signature": signature})
        return tuple(rows[0]["free_steps"]) if rows else ()

    def search_free_again(self) -> int:
        """Every album without a match goes through the free steps once more; how many."""
        return int(self._taken(_FREE_AGAIN_SQL, {})[0]["albums"])

    def finish(self, entry: Mapping[str, object]) -> None:
        """Done with the entry; one queued again meanwhile stays for another look, which this run does not cover."""
        self._write((_FINISH_SQL, entry), *(_finish_items(entry["run_id"], [entry["album_key"]]) if entry["run_id"] else ()))

    def put_back(self, entry: Mapping[str, object], *, at: datetime, counted: bool, fresh: bool = False,
                 compared: bool = False, leaves_run: bool = False, waits_for: str | None = None) -> None:
        """``fresh``: another question follows, so the tries of the one before do not count against it. ``compared``: all
        that costs nothing is done, and the entry waits for a run. ``leaves_run``: for
        another than its own, which is done with it. ``waits_for``: the free step that has not answered."""
        self._write((_RELEASE_SQL, {**entry, "at": at, "counted": counted, "fresh": fresh, "compared": compared, "waits_for": waits_for}),
                    *(_finish_items(entry["run_id"], [entry["album_key"]]) if leaves_run else ()))

    def question_changed(self, entry: Mapping[str, object], earlier: Mapping[str, object] | None) -> bool:
        """Whether the album was asked about before its question became what it is; kept with it. ``earlier``: the answer its
        present question has."""
        if earlier:
            self._write((_SAME_QUESTION_SQL, {**entry, "due": earlier["second_opinion_due"]}))
            return False
        rows = self._rows(_OTHER_QUESTION_SQL, entry)
        return bool(rows and rows[0]["changed"])

    def nothing_to_ask(self, entry: Mapping[str, object]) -> None:
        """The album leaves its group: matched, settled by its owner, or nothing a question could tell."""
        self._write((_UNGROUP_SQL, entry))

    # --- The setting ---

    def sort_again(self, entry: Mapping[str, object]) -> None:
        """The album is in another group by now: its entry follows."""
        self._write(("select library.requeue_album_research(%(library_id)s, %(album_key)s)", entry))

    def add_waiting(self, group: str | None = None) -> tuple[str, dict[str, object]]:
        """The statement that puts what waits in the switched groups, or in one of them, into a run (``AiRuns.start``)."""
        return _ADD_WAITING_SQL, {"group": GROUPS[group] if group else None}

    def add_again(self, group: str) -> tuple[str, dict[str, object]]:
        """The same for the group's albums that were asked about and changed since or that no page proves; it queues them again."""
        return _ADD_AGAIN_SQL, {"group": GROUPS[group]}

    def add_open(self, after: int) -> tuple[str, dict[str, object]]:
        """The same for the albums no page proved by round ``after``; it queues them again."""
        return _ADD_OPEN_SQL, {"after": after}

    def add_tags(self) -> tuple[str, dict[str, object]]:
        return _ADD_TAGS_SQL, {}

    def add_genres(self) -> tuple[str, dict[str, object]]:
        """The same for the albums found without a genre and not asked about yet."""
        return _ADD_GENRES_SQL.format(which="gaps.asked_at is null"), {}

    def add_genres_again(self) -> tuple[str, dict[str, object]]:
        """The same for those asked about without a genre found."""
        return _ADD_GENRES_SQL.format(which=f"gaps.asked_at is not null and {_NO_GENRE_FOUND_SQL}"), {}

    def sweep_genre_gaps(self) -> bool:
        """Looks at the next ``GENRE_SWEEP_BATCH`` albums for a missing genre, while the switch is on and albums are left
        to look at, those added since the last look among them; whether it looked at any. With nothing to look at it reads
        the setting and one index entry; else one statement more for the batch, in the background worker alone."""
        if not self._rows(_GENRES_DUE_SQL, {}):
            return False
        rows = self._rows(_SWEEP_GENRES_SQL, {"limit": GENRE_SWEEP_BATCH})
        return bool(rows and rows[0]["checked"])

    def run_genre(self) -> dict[str, object] | None:
        """The next album of the approved run about genres: ``{run_id, library_id, album_key, lacks}``, ``lacks`` as the look
        for such albums kept it. A run with none left ends, and so does one whose switch was turned off."""
        kinds = {"kinds": list(GENRE_RUNS)}
        rows = self._taken(_RUN_GENRE_SQL, kinds)
        for run in () if rows else self._rows(_RESEARCH_RUNS_SQL, kinds):
            self._write((_CLOSE_ASKED_GENRES_SQL, run), (END_FINISHED_SQL, run), ai_first_runs.END_FINISHED)
        return rows[0] if rows else None

    def save_genres(self, asked: Mapping[str, object], facts: Sequence[Mapping[str, object]] | None, *, artist_id: object,
                    provider: str, model: str, now: datetime) -> None:
        """What a question about genres alone told of the album ``asked`` ({run_id, library_id, album_key}) and its artist, as
        an album's answer keeps it. ``facts`` None: nothing was asked, for a genre is known by now. Either way the run is done
        with the album."""
        scope = {"library_id": asked["library_id"], "album_key": asked["album_key"]}
        if facts is None:
            statements = [(_GENRE_KNOWN_SQL, scope)]
        else:
            params = {**scope, "local_artist_id": None, "told_by": None, "provider": provider, "model": model[:128], "now": now,
                      "facts": json.dumps([fact for fact in facts if fact["subject"] != "artist"])}
            statements = [(_INSERT_FACTS_SQL.format(key=_FACT_KEY["album"]), params), (_GENRE_ASKED_SQL, {**scope, "now": now})]
            about_artist = [fact for fact in facts if fact["subject"] == "artist"]
            if about_artist and artist_id:
                of_artist = {**params, "album_key": None, "local_artist_id": artist_id, "facts": json.dumps(about_artist),
                             "told_by": asked["album_key"]}
                statements += [(_INSERT_FACTS_SQL.format(key=_FACT_KEY["artist"]), of_artist), (_QUEUE_ARTIST_SQL, of_artist)]
        self._write(*statements, *_finish_items(asked["run_id"], [asked["album_key"]]))

    def settings(self) -> dict[str, object]:
        """``unmatched``, ``doubtful_matches`` and ``extra_tracks``: whether a run covers that group; ``groups``: of each and of
        ``genres`` the albums and artists it holds, were asked about (``_searched``) and wait for a run (``_waiting``), and how
        many albums still have a ``free`` step before them, ``changed`` since they were asked about and can be searched
        ``again``; ``albums_waiting`` of the covered groups; ``free_waiting``: how many still wait for a
        free step, by the step that has not answered ("in_line": not looked at yet); ``without_lengths``: how many a release
        without track lengths confirms; how many Discogs has, proven or not; ``tags_waiting``; ``genres``: whether albums without a genre are looked for,
        ``genres_checking`` while that look goes on, ``genres_checked`` albums so far, ``genres_waiting`` found and not asked about; ``page_lists``: how far each kept list is; and
        ``open_after``: how many no page proves, by the last round they had."""
        settings = self._rows(_SETTINGS_SQL, {})[0]
        counted = settings.pop("album_groups")
        groups = {name: {**_NOTHING, **counted.get(str(number), {})} for name, number in GROUPS.items()}
        groups["genres"] = {**_NOTHING, **settings.pop("genre_group")}
        for group in groups.values():
            group["artists_waiting"] = group["artists"] - group["artists_searched"]
        return {**settings, "groups": groups}

    def first_look_waits(self, entry: Mapping[str, object]) -> bool:
        """Whether an album beside ``entry`` waits for its first, cheaper question."""
        return bool(self._rows(_FIRST_LOOK_SQL, entry)[0]["waits"])

    def save_settings(self, *, unmatched: bool | None = None, doubtful_matches: bool | None = None,
                      extra_tracks: bool | None = None, second_search: bool | None = None, genres: bool | None = None,
                      before: Sequence[tuple[str, Mapping[str, object]]] = ()) -> None:
        """Only what is given changes. ``genres`` switched on starts the look for albums without a genre anew. ``before``: what
        goes with it (``ai_first_runs.on_switch``)."""
        with self._connect(self._database_url) as connection, connection.transaction():
            for sql, params in before:
                connection.execute(sql, params)
            saved = connection.execute(_SAVE_SETTINGS_SQL, {"unmatched": unmatched, "doubtful_matches": doubtful_matches, "extra_tracks": extra_tracks,
                                                            "second_search": second_search, "genres": genres}).fetchone()
        if not saved:
            raise RuntimeError("Album research requires the bootstrap local library.")

    # --- What is asked ---

    def album(self, library_id: int, album_key: str, *, waits_for_copies: bool = True) -> dict[str, object] | None:
        """The album as every step compares it: ``tracks`` of one copy of it, however many the library holds, each with its
        file's id; ``copies``: [(a file of another copy, its song's)], as ids; ``file_count``: all of its files. While the
        stored duplicate results are out of date for it, ``waits_for`` is "copies" and it has no tracks; not with
        ``waits_for_copies`` off, when its own files tell its copies apart."""
        from music_app.services.problematic_index import parked_backfill  # Its labels read this module.

        params = {"library_id": library_id, "album_key": album_key, "discogs": self._discogs,
                  "search_version": SEARCH_VERSION, "artist_matcher": MATCHER_VERSION}
        rows = self._rows(_ALBUM_SQL, params)
        if not rows:
            return None
        album = {**rows[0], "candidates": self._rows(_CANDIDATES_SQL, params)}
        since = album.pop("copies_waiting_since")
        one = once_more(self._connect, self._database_url, lambda connection: read_one_copy(
            connection, library_id, [album["album_id"]], now=datetime.now(timezone.utc),
            waiting_since={album["album_id"]: since} if since else {},
            refresh_failed=not waits_for_copies or parked_backfill(SimpleNamespace(_database_url=self._database_url)) is not None,
        ))[album["album_id"]]
        if one["waits"]:
            album["waits_for"] = album.get("waits_for") or "copies"  # A free step it waits for is told first.
        if one["copies"] or one["unpaired"]:
            # Answered before as an album of every copy's files: this is another question.
            album["signature"] = md5(f"{album['signature']} one copy".encode()).hexdigest()
        kept = {track["id"] for track in one["tracks"]}
        return {**album, "tracks": [{"id": track["id"], "title": track["title"], "corrected_title": track["corrected_title"], "corrected_track_number": track.get("corrected_track_number"),
                                     "duration_seconds": track["duration_seconds"],
                                     "disc_number": track["disc_number"] or 1, "track_number": track["track_number"]} for track in one["tracks"]],
                "copies": [(track["id"], song["id"]) for track, song in one["copies"]],
                "extra": [track for track in album["extra"] if track["id"] in kept]}

    def queued_artist(self, library_id: int, local_artist_id: int) -> dict[str, object] | None:
        rows = self._rows(_ARTIST_SQL, {"library_id": library_id, "local_artist_id": local_artist_id})
        return rows[0] if rows else None

    def stored_answer(self, entry: Mapping[str, object], signature: str) -> dict[str, object] | None:
        """The answer this very question got before, which is then the current one."""
        subject = _SUBJECT[str(entry["subject_kind"])]
        params = {**entry, "signature": signature}
        with self._connect(self._database_url) as connection, connection.transaction():
            stored = connection.execute("select id, is_current, verdict, reason, check_note, sources, second_opinion_due,"
                                        " answered_at, round, rounds, tried, searched, later_looked_at, evidence, replacements, cover_hint"
                                        f" from library.research_answers where {subject}"
                                        " and evidence_signature = %(signature)s", params).fetchone()
            if stored is not None and not stored["is_current"]:
                connection.execute(f"update library.research_answers set is_current = false where {subject} and is_current", params)
                connection.execute("update library.research_answers set is_current = true where id = %(answer_id)s",
                                   {"answer_id": stored["id"]})
        return dict(stored) if stored else None

    def keep_answer(self, answer_id: object, *, number: int = 2, due: bool = False) -> None:
        """The answer stands: round ``number`` gave none. ``due``: another round follows at once."""
        self._write(("update library.research_answers set second_opinion_due = %(due)s, round = %(number)s, evidence = null where id = %(id)s",
                     {"id": answer_id, "number": number, "due": due}))

    def save_answer(self, entry: Mapping[str, object], asked: Mapping[str, object], checked: Checked, *, provider: str,
                    model: str, now: datetime, second_opinion_due: bool = False, is_second: bool = False,
                    history: Mapping[str, object] | None = None, evidence: Mapping[str, object] | None = None) -> None:
        """A first answer replaces every page and fact read before but the owner's own page; a later one adds to them.
        ``history``: {round, rounds, tried, searched, later_looked_at, sites_in_vain, cover_hint}, of an
        album's answer. ``evidence``: what the second opinion is to decide from (``album_research_evidence``)."""
        subject = _SUBJECT[str(entry["subject_kind"])]
        release = checked.release or {}
        history = history or {"round": 2 if is_second else 1}
        about_artist = entry["subject_kind"] == "album" and [fact for fact in checked.facts if fact["subject"] == "artist"]
        facts = [fact for fact in checked.facts if not about_artist or fact["subject"] != "artist"]
        params = {**entry, "round": history["round"], "later_looked_at": history.get("later_looked_at"), "about": asked.get("about", "album"),
                  **{name: json.dumps(history.get(name) or []) for name in ("rounds", "tried", "searched")},
                  "signature": asked["signature"], "second_opinion_due": second_opinion_due,
                  "facts": json.dumps(facts), "told_by": None, "raised": ["missing_from_musicbrainz"],
                  "asked_state": asked.get("state"),
                  "asked_release_mbid": asked.get("release_mbid"),
                  "asked_release_group_mbid": asked.get("release_group_mbid"), "verdict": checked.verdict,
                  "reason": checked.reason, "note": checked.note, "sources": json.dumps(checked.sources),
                  "replacements": json.dumps(checked.replacements), "proposed_release_mbid": release.get("mbid"),
                  "proposed_release_group_mbid": release.get("group"),
                  "proposed_release_title": release.get("title"), "provider": provider, "model": model[:128], "now": now,
                  "lacks_lengths": checked.lacks_lengths, "origin": None, "evidence": evidence and json.dumps(evidence),
                  "cover_hint": json.dumps(history["cover_hint"]) if history.get("cover_hint") else None,
                  "pages": json.dumps(checked.pages), "named": json.dumps(checked.named_only)}
        # The library owner chose a page while the question ran: the answer is kept, and shown to nobody.
        chosen = ("update library.research_answers answers set is_current = false where library_id = %(library_id)s"
                  " and album_key = %(album_key)s and is_current and exists (select 1 from library.web_release_pages pages"
                  " where pages.library_id = answers.library_id and pages.album_key = answers.album_key"
                  " and pages.chosen_at is not null)", params)
        statements = [(f"update library.research_answers set is_current = false where {subject} and is_current", params),
                      (f"delete from library.research_answers where {subject} and evidence_signature = %(signature)s", params),
                      (_INSERT_ANSWER_SQL, params)]
        if not is_second:
            statements.append((_FORGET_FACTS_SQL.format(subject=_ITS_OWN[str(entry["subject_kind"])]), params))
        statements.append((_INSERT_FACTS_SQL.format(key=_FACT_KEY[str(entry["subject_kind"])]), params))
        if entry["subject_kind"] == "album":
            if not is_second:
                statements.append((_FORGET_TOLD_SQL, params))
            if about_artist and asked.get("artist_id"):
                of_artist = {**params, "album_key": None, "local_artist_id": asked["artist_id"], "facts": json.dumps(about_artist),
                             "told_by": entry["album_key"]}
                statements += [(_INSERT_FACTS_SQL.format(key=_FACT_KEY["artist"]), of_artist), (_QUEUE_ARTIST_SQL, of_artist)]
            if not is_second:
                statements.append(("delete from library.web_release_pages where library_id = %(library_id)s"
                                   " and album_key = %(album_key)s and chosen_at is null and rejected_at is null"
                                   " and added_by is null and (origin is null or proves_album)", params))
            # A page only named adds nothing to what is known of one kept before.
            # Kept once: a link the library owner took off is not proposed again. Before the pages only named, which it is one of.
            statements += [(_INSERT_NEW_PAGES_SQL + "nothing", {**params, "pages": json.dumps(checked.unread_links), "origin": UNREAD_LINK}),
                           (_INSERT_PAGES_SQL, params), (_INSERT_NEW_PAGES_SQL + "nothing", {**params, "pages": params["named"]}), chosen,
                           (_SEARCHED_IN_VAIN_SQL, {"sites_in_vain": list(history.get("sites_in_vain") or ())})]
        # Proven by a web page and missing on MusicBrainz: the contribution drafts read this flag.
        if checked.verdict == "same" and not second_opinion_due and not checked.names_provider \
                and asked.get("state") in (None, "unresolved"):
            statements.append((_RAISE_FLAGS_SQL, params))
        self._write(*statements)

    def save_steps(self, entry: Mapping[str, object], number: int, provider: str, steps: Sequence[Mapping[str, object]], *,
                   now: datetime) -> None:
        """What one call about an album did on the web: each search with its links, each page with whether it opened."""
        self._write((_INSERT_STEPS_SQL, {**entry, "round": number, "provider": provider, "steps": json.dumps(steps), "now": now}),
                    (_NOT_OPENED_SQL, {"now": now, "not_opened": [
                        site for step in steps if step.get("opened") is False and (site := site_of(step["url"]))]}))

    def steps(self, album_key: str) -> list[dict[str, object]]:
        """The same for one album, in order: of a much-asked album the newest."""
        return self._rows(_STEPS_SQL, {"album_key": album_key, "limit": STEPS_SHOWN})[::-1]

    # --- Facts ---

    def facts(self, entry: Mapping[str, object]) -> list[dict[str, object]]:
        """Every fact kept for the entry's album or artist, history included."""
        return self._rows(_FACTS_SQL.format(fields=_FACT_FIELDS, subject=_ITS_OWN[str(entry["subject_kind"])]), entry)

    def current_verdict(self, entry: Mapping[str, object]) -> str | None:
        rows = self._rows(f"select verdict from library.research_answers where {_SUBJECT[str(entry['subject_kind'])]}"
                          " and is_current and not second_opinion_due", entry)
        return str(rows[0]["verdict"]) if rows else None

    def discogs(self, entry: Mapping[str, object]) -> dict[str, object] | None:
        """What Discogs has of the album or artist: ``state`` 'found' (an album's release with it) or 'not_found';
        None while neither is certain: only the answer ``absent`` says that Discogs lacks it."""
        is_album, library_id = entry["subject_kind"] == "album", int(entry["library_id"])
        with self._connect(self._database_url) as connection:
            if is_album and (release := connection.execute(_ALBUM_DISCOGS_SQL, entry).fetchone()):
                return {"state": "found", **release}
            if is_album and connection.execute(_FOUND_ON_DISCOGS_SQL, entry).fetchone():
                return None
            answers = (load_album_discogs_answers(connection, library_id=library_id, album_keys=[entry["album_key"]])
                       if is_album else
                       load_artist_discogs_answers(connection, library_id=library_id,
                                                   local_artist_ids=[entry["local_artist_id"]]))
        return {"state": "not_found"} if any(answer["state"] == "absent" for answer in answers.values()) else None

    def discogs_release(self, entry: Mapping[str, object]) -> dict[str, object] | None:
        rows = self._rows(_DISCOGS_RELEASE_SQL, entry)
        return rows[0] if rows else None

    def save_discogs_page(self, entry: Mapping[str, object], page: Mapping[str, object], *, now: datetime) -> None:
        """The album's Discogs release as a page of the web, proven or not (``check_discogs_release``)."""
        self._write((_FORGET_DISCOGS_PAGE_SQL, {**entry, "url": page["url"]}),
                    (_INSERT_PAGES_SQL, {**entry, "pages": json.dumps([page]), "now": now, "origin": None}))

    def save_found(self, entry: Mapping[str, object], pages: Mapping[str, Sequence[Mapping[str, object]]], *, now: datetime,
                   signature: str | None = None, steps: Sequence[str] = (), adds: bool = False) -> None:
        """What the free look found and could not take as proof, by origin (0509): it stays beside every answer. A page two
        steps found is kept once, as the first found it: one statement cannot write a row twice. ``steps``: those made by now for
        the album with this ``signature``. ``adds``: to what the steps made earlier found."""
        def once(found: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
            first: dict[str, Mapping[str, object]] = {}
            for page in found:
                first.setdefault(str(page["url"]), page)
            return list(first.values())

        self._write(*(() if adds else ((_FORGET_FOUND_SQL, entry),)),
                    (_KEEP_FREE_STEPS_SQL, {**entry, "signature": signature, "steps": list(steps)}), *(
            (_INSERT_PAGES_SQL if origin == "own_look" else _INSERT_NEW_PAGES_SQL + "nothing",
             {**entry, "pages": json.dumps(once(found)), "now": now, "origin": origin}) for origin, found in pages.items() if found))

    def found_pages(self, entry: Mapping[str, object]) -> list[dict[str, object]]:
        """The pages of the free look that name the album: {url, site, problem, names_tracks, title, artist, tracks}."""
        return self._rows(_FOUND_PAGES_SQL, entry)

    def retire_open_answer(self, entry: Mapping[str, object]) -> None:
        """Nothing is to be asked about the album any more, so an answer that left it open is history."""
        self._write((_RETIRE_OPEN_ANSWER_SQL, entry))

    def settle_facts(self, entry: Mapping[str, object], *, has: Sequence[object], raised: Sequence[str],
                     cleared: Sequence[str], now: datetime) -> None:
        """The facts MusicBrainz ``has`` become history; the flags follow."""
        params = {**entry, "has": list(has), "raised": list(raised), "cleared": list(cleared), "now": now}
        own = _ITS_OWN[str(entry["subject_kind"])]
        self._write((_SETTLE_FACTS_SQL.format(subject=own), params), (_RAISE_FLAGS_SQL, params), (_CLEAR_FLAGS_SQL.format(subject=own), params))

    # --- Sites and tags ---

    def record_sites(self, hosts: Sequence[str], *, now: datetime) -> None:
        if hosts:
            self._write((_RECORD_SITES_SQL, {"hosts": list(hosts), "now": now}))

    def top_sites(self, limit: int = 15) -> list[str]:
        return [str(row["host"]) for row in self._rows(
            "select host from integration.music_sites order by link_count desc, host limit %(limit)s",
            {"limit": limit})]

    def learned_sites(self, entry: Mapping[str, object]) -> tuple[list[str], list[str]]:
        """The sites that proved albums like the entry's, the best first, and those searched often for nothing."""
        (row,) = self._rows(_LEARNED_SITES_SQL, entry)
        return list(row["learned"]), list(row["in_vain"])

    def run_tags(self, limit: int) -> tuple[int, list[str]] | None:
        """The next tags of the approved run about tags, with that run."""
        rows = sorted(self._taken(_RUN_TAGS_SQL, {"limit": limit}), key=lambda row: str(row["tag"]))
        for run in () if rows else self._rows(_RESEARCH_RUNS_SQL, {"kinds": ["tags"]}):
            self._write((_CLOSE_KNOWN_TAGS_SQL, run), (END_FINISHED_SQL, run))
        return (int(rows[0]["run_id"]), [str(row["tag"]) for row in rows]) if rows else None

    def known_genres(self, names: list[str]) -> set[str]:
        return {str(row["name"]) for row in self._rows(_KNOWN_GENRES_SQL, {"names": names})} if names else set()

    def official_genres(self, names: list[str]) -> dict[str, str]:
        """Each name to the MusicBrainz genre it is, by its own name or an alias; one it does not have is left out."""
        return {str(row["given"]): str(row["name"]) for row in self._rows(_OFFICIAL_GENRES_SQL, {"names": names})} if names else {}

    def save_tags(self, run_id: int | None, tags: Sequence[Mapping[str, object]], *, provider: str, model: str, now: datetime) -> None:
        self._write((_SAVE_TAGS_SQL, {"tags": json.dumps(tags), "provider": provider, "model": model[:128], "now": now}),
                    *_finish_items(run_id, [str(tag["tag"]) for tag in tags]))


def keep_pasted_facts(connection: Any, *, library_id: object, album_key: str, page: Mapping[str, object] | None, url: str,
                      now: datetime) -> None:
    """What the library owner pasted of the page at ``url`` says of the album, in place of what an earlier paste of that page
    said; with ``page`` None nothing of it is left. A genre is kept by MusicBrainz's own name, one it does not have is left out."""
    params = {"library_id": library_id, "album_key": album_key, "url": url, "local_artist_id": None, "now": now, "provider": OWNER,
              "model": OWNER, "told_by": None}
    connection.execute(_FORGET_OWNER_FACTS_SQL, params)
    if page is None:
        return
    sure = HIGH if page["proves_album"] else MEDIUM
    official = {str(row["given"]): str(row["name"]) for row in connection.execute(_OFFICIAL_GENRES_SQL, {"names": list(page["genres"])}).fetchall()} \
        if page["genres"] else {}
    facts = [*album_facts([{**page, "names_album": True, "places": {}, "credits": [], "from_search": False}]),
             *(told_fact("album", GENRE, official[name], page, sure, basis=STATED, written=name) for name in page["genres"] if name in official)]
    if facts:
        connection.execute(_INSERT_FACTS_SQL.format(key=_FACT_KEY["album"]), {**params, "facts": json.dumps(facts)})


_NOTHING = dict.fromkeys(("albums", "albums_searched", "albums_waiting", "free", "changed", "again", "artists", "artists_searched"), 0)


def _finish_items(run_id: object, items: Sequence[object]) -> tuple[tuple[str, dict[str, object]], ...]:
    params = {"run_id": run_id, "items": list(items)}
    return (FINISH_ITEMS_SQL, params), (END_FINISHED_SQL, params)


def current_answer(connection: Any, library_id: object, album_key: str) -> dict[str, object] | None:
    """The album's current answer, for a page that shows it, with what could replace the album only where its songs are
    there. One keyed read."""
    row = connection.execute(f"select {_ANSWER_FIELDS} from library.research_answers where {_SUBJECT['album']} and is_current",
                             {"library_id": library_id, "album_key": album_key}).fetchone()
    return {**row, "replacements": supported_replacements(row["replacements"] or [], row["tried"] or [])} if row else None


def shown_page(connection: Any, library_id: object, album_key: str) -> dict[str, object] | None:
    """The web page that stands for the album: the library owner's choice, else the best that proves it, with ``chosen``,
    ``proves_album`` and ``match_note``, what differs. One keyed read."""
    row = connection.execute(f"""
        select shown.url, shown.site, shown.chosen, shown.proves as proves_album, shown.match_note
        from library.local_albums albums cross join lateral ({SHOWN_PAGE_SQL}) shown
        where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s""",
                             {"library_id": library_id, "album_key": album_key}).fetchone()
    return dict(row) if row else None


def current_artist_answer(connection: Any, library_id: object, album_key: str) -> dict[str, object] | None:
    """The current answer about the album's artist, while MusicBrainz still has no match for it. One keyed read."""
    row = connection.execute(f"""
        select {_ANSWER_FIELDS} from library.research_answers
        where library_id = %(library_id)s and subject_kind = 'artist' and is_current
          and local_artist_id = (
            select albums.artist_id from library.local_albums albums
            join library.local_artist_musicbrainz_matches matches
              on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
            where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
              and matches.state = 'not_found')""",
                             {"library_id": library_id, "album_key": album_key}).fetchone()
    return dict(row) if row else None


def web_facts(connection: Any, library_id: object, album_key: str) -> list[dict[str, object]]:
    """What web pages say about the album, its tracks and its artist that MusicBrainz lacks: ``{subject_kind,
    disc_number, track_number, field, value, role, written, url, site, page_title, read_at, confidence, provider, model}``, the
    surest and newest first within a field; no genres, which nothing shows yet, and
    of what albums told of the artist only this one's. Ranks below the library owner, MusicBrainz and Discogs; the one way for
    another feature to read these facts. Two keyed reads."""
    params = {"library_id": library_id, "album_key": album_key}
    order = "order by field, disc_number, track_number, array_position(array['high', 'medium', 'low'], confidence), read_at desc, id"
    return [dict(row) for sql in (
        f"select {_FACT_FIELDS} from library.web_facts where library_id = %(library_id)s and album_key = %(album_key)s"
        f" and musicbrainz_has_at is null and field <> 'genre' {order}",
        f"""select {_FACT_FIELDS} from library.web_facts
            where library_id = %(library_id)s and musicbrainz_has_at is null and field <> 'genre' and local_artist_id = (
              select artist_id from library.local_albums where library_id = %(library_id)s and album_key = %(album_key)s)
              and (told_by_album_key is null or told_by_album_key = %(album_key)s)
            {order}""") for row in connection.execute(sql, params).fetchall()]


def web_genres(connection: Any, library_id: object, album_key: str) -> list[dict[str, object]]:
    """The genres web pages give for the album and for its artist: the fields of ``web_facts`` with ``basis`` ("stated" on
    the page, or "judged" from it), the album's first. At most a few rows; two keyed reads. They change no tag and no
    genre shown elsewhere."""
    params = {"library_id": library_id, "album_key": album_key}
    order = "order by array_position(array['high', 'medium', 'low'], confidence), read_at desc, id limit 6"
    return [dict(row) for sql in (
        f"select {_FACT_FIELDS}, basis from library.web_facts where library_id = %(library_id)s and album_key = %(album_key)s"
        f" and field = 'genre' {order}",
        f"""select {_FACT_FIELDS}, basis from library.web_facts
            where library_id = %(library_id)s and field = 'genre' and local_artist_id = (
              select artist_id from library.local_albums where library_id = %(library_id)s and album_key = %(album_key)s)
            {order}""") for row in connection.execute(sql, params).fetchall()]


def release_pages(connection: Any, library_id: object, album_key: str) -> list[dict[str, object]]:
    """The web pages that list this album's release, the proving ones first: ``{url, site, title, artist,
    release_year, label, lineup: [{name, role, written}], tracks: [{disc, title, length in milliseconds}], proves_album, match_kind,
    difference, match_note, cuts, observed_at, from_search, titles_cleaned}``. A list ``from_search`` was copied from a search
    result that nobody could check, so nothing of it changes a tag without the library owner's approval. One with
    ``titles_cleaned`` is a weaker source for titles and comes after the others. One the library owner refused is left out. With a ``match_kind`` other
    than 'exact' the list is not the files' one for one (``album_page_match``), and ``cuts`` says where a file that holds
    several would be cut. The one way for another feature to read page evidence; it ranks below the library owner,
    MusicBrainz and Discogs."""
    return [dict(row) for row in connection.execute("""
        select url, site, title, artist, release_year, label, lineup, tracks, proves_album, match_kind, difference, match_note,
               cuts, observed_at, from_search, titles_cleaned
        from library.web_release_pages
        where library_id = %(library_id)s and album_key = %(album_key)s and rejected_at is null
        order by proves_album desc, titles_cleaned, match_kind is distinct from 'exact', difference, not artists_own, release_year, id""",
        {"library_id": library_id, "album_key": album_key}).fetchall()]


# The web pages that prove ``album`` (an alias of library.local_albums), for Album Details' one statement: ``[{url,
# site, own, chosen}]``, the owner's own choice first, then the artist's own sites, then the closest and the fuller page; null when there are none. A copy of another album shows
# that one's. A page counts only while the album has as many tracks as it had when the page proved it, a chosen one always.
ALBUM_WEB_PAGES_COLUMN = f"""(
    select jsonb_agg(jsonb_build_object('url', pages.url, 'site', pages.site, 'own', pages.artists_own,
                                        'chosen', pages.chosen_at is not null)
                     order by pages.chosen_at is null, not pages.artists_own, pages.titles_cleaned, pages.match_kind is distinct from 'exact', pages.difference,
                              num_nonnulls(pages.title, pages.release_year, pages.label) desc, pages.release_year, pages.id)
    from (select album.id, album.album_key
          union all
          select original.id, original.album_key from library.local_albums original
          where original.library_id = album.library_id
            and original.id = (album.metadata #>> '{{stray_duplicate_of,album_id}}')::bigint) shown
    join library.web_release_pages pages on pages.library_id = album.library_id and pages.album_key = shown.album_key
    where pages.rejected_at is null and (pages.chosen_at is not null or pages.proves_album and pages.file_count = (
        select count(*) from library.local_tracks tracks
        where tracks.library_id = album.library_id and tracks.album_id = shown.id and {COMPARED_TRACK_SQL})))"""
# The one page that stands for ``albums`` (an alias of library.local_albums) by the same rule, for a lateral join.
# ``proves`` and with it the way it fits hold only while it is still about these files.
SHOWN_PAGE_SQL = f"""
    select pages.url, pages.site, pages.chosen_at is not null as chosen, now_held.proves, pages.tracks, pages.cuts,
           case when now_held.proves then pages.match_kind end as match_kind,
           case when now_held.proves then pages.match_note end as match_note
    from library.web_release_pages pages
    cross join lateral (select pages.proves_album and pages.file_count = (
        select count(*) from library.local_tracks tracks
        where tracks.library_id = albums.library_id and tracks.album_id = albums.id and {COMPARED_TRACK_SQL}) as proves) now_held
    where pages.library_id = albums.library_id and pages.album_key = albums.album_key and pages.rejected_at is null
      and (pages.chosen_at is not null or now_held.proves)
    order by pages.chosen_at is null, pages.titles_cleaned, pages.match_kind is distinct from 'exact', pages.difference, not pages.artists_own, pages.release_year, pages.id
    limit 1
"""
_WEB_LINK_LIMIT = 3


def web_page_links(pages: Sequence[Mapping[str, object]], links: Sequence[Mapping[str, str]]) -> list[dict[str, str]]:
    """The album's proven web pages beside its MusicBrainz and Discogs ``links``: the best three, one for each site, the
    library owner's choice first, then the artist's own, then the sites with a badge of their own."""
    badges = [{"provider": "web", "url": str(page["url"]), **site_badge(str(page["site"]))}
              for page in sorted(pages, key=lambda page: (not page.get("chosen"), not page.get("own"), "icon" not in site_badge(str(page["site"]))))]
    shown = {str(link["provider"]) for link in links}
    found: list[dict[str, str]] = []
    for badge in badges:
        site = badge["name"].casefold()
        if site not in shown and len(found) < _WEB_LINK_LIMIT:
            shown.add(site)
            found.append(badge)
    return found
