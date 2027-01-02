"""The first run of each switch of the AI research (migration 0526): turning the switch on is its approval, and it starts by
itself an hour later. It covers the albums of that group that were there when it started and were never asked about, those
still in a free step as soon as that has answered. Finished, it never starts again.

It has no limits of its own: each key's monthly limit is the ceiling, and it goes on in the next month. Behind the server
setting for runs that start by themselves (``ai_runs.starts_by_itself``): while that is off, none is scheduled or started,
and one from before it was turned off ends.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from music_app.services.ai_runs import ENABLED_SQL, starts_by_itself
from music_app.services.library_watch_health import _BOOTSTRAP_LIBRARY_SQL
from music_app.services.postgres_connections import pooled_connection

DELAY = timedelta(hours=1)
# The run of each switch, by the switch's name.
FIRST_KINDS = {name: f"first_{name}" for name in ("unmatched", "doubtful_matches", "extra_tracks", "genres")}
_KINDS = {"kinds": list(FIRST_KINDS.values())}
_IS_ON_SQL = """case wanted.research_group when 'unmatched' then coalesce(settings.unmatched, true)
        when 'doubtful_matches' then coalesce(settings.doubtful_matches, false)
        when 'extra_tracks' then coalesce(settings.extra_tracks, false) else coalesce(settings.genres, false) end"""
# One that finished is never scheduled again, and one that runs goes on.
_SCHEDULE_SQL = _BOOTSTRAP_LIBRARY_SQL + f"""
    insert into ops.ai_first_runs as firsts (library_id, research_group, approved_at, approved_by_account_id, starts_at)
    select bootstrap_library.id, wanted.research_group, %(now)s, %(account_id)s, %(starts_at)s
    from bootstrap_library cross join unnest(%(groups)s::text[]) as wanted(research_group)
    left join app.album_research_settings settings on settings.library_id = bootstrap_library.id
    where {{when}} and not exists (
      select 1 from ops.ai_runs runs where runs.library_id = bootstrap_library.id and runs.kind = 'first_' || wanted.research_group
        and runs.state in ('running', 'done'))
    on conflict (library_id, research_group) do update set approved_at = excluded.approved_at,
      approved_by_account_id = excluded.approved_by_account_id, starts_at = excluded.starts_at, run_id = null
    returning research_group
"""
# Run before the switch is saved, so that saving what is stored already schedules nothing.
_TURNED_ON_SQL = {
    True: _SCHEDULE_SQL.format(when=f"not {ENABLED_SQL} and {_IS_ON_SQL}"),
    False: _SCHEDULE_SQL.format(when=f"{ENABLED_SQL} and not {_IS_ON_SQL}"),
}
_START_NOW_SQL = _SCHEDULE_SQL.format(when=f"{ENABLED_SQL} and {_IS_ON_SQL}")
# In this order: a run the worker is just starting holds the row, and is seen by the second.
_FORGET_SQL = "delete from ops.ai_first_runs where research_group = any(%(groups)s::text[]) and run_id is null"
_STOP_SQL = "update ops.ai_runs set state = 'stopped', ended_at = now() where state = 'running' and kind = any(%(kinds)s::text[])"
# A run the owner approved goes on without the albums of a group that was switched off since.
_LEAVE_RUNS_SQL = """
    update ops.ai_run_items items set finished_at = now()
    from ops.ai_runs runs, library.album_research_states states
    where runs.state = 'running' and items.run_id = runs.id and items.finished_at is null
      and states.library_id = runs.library_id and states.album_key = items.item_key
      and states.research_group = %(priority)s and runs.kind <> all(%(others)s::text[])
"""
_GROUP_NUMBERS = {"unmatched": 1, "doubtful_matches": 2, "extra_tracks": 3}  # As an album's research state numbers them.
# Genres: once the look for albums without one is through.
_DUE_SQL = _BOOTSTRAP_LIBRARY_SQL + f"""
    select firsts.library_id, firsts.research_group, firsts.approved_by_account_id
    from ops.ai_first_runs firsts join bootstrap_library on bootstrap_library.id = firsts.library_id
    left join app.album_research_settings settings on settings.library_id = firsts.library_id
    where firsts.run_id is null and firsts.starts_at <= %(now)s and {ENABLED_SQL}
      and (firsts.research_group <> 'genres' or settings.genres_checked_at is not null)
    order by firsts.research_group for update of firsts skip locked
"""
_START_SQL = """
    with started as (
      insert into ops.ai_runs (library_id, kind, approved_at, approved_by_account_id)
      values (%(library_id)s, 'first_' || %(research_group)s, %(now)s, %(approved_by_account_id)s)
      on conflict (library_id, kind) where state = 'running' do nothing
      returning id
    )
    update ops.ai_first_runs firsts set run_id = started.id from started
    where firsts.library_id = %(library_id)s and firsts.research_group = %(research_group)s
"""
# The group's albums that were in the library when the run started and were never asked about, whatever free step they are
# in; those a matcher sorted into the group since, too.
_JOIN_ALBUMS_SQL = """
    insert into ops.ai_run_items (run_id, item_key)
    select runs.id, states.album_key
    from ops.ai_runs runs
    join library.album_research_states states on states.library_id = runs.library_id and states.state in ('waiting', 'unfinished')
      and states.research_group = case runs.kind when 'first_unmatched' then 1 when 'first_doubtful_matches' then 2 when 'first_extra_tracks' then 3 end
    join library.local_albums albums on albums.library_id = states.library_id and albums.album_key = states.album_key
    where runs.state = 'running' and runs.kind = any(%(kinds)s::text[]) and albums.first_seen_at <= runs.approved_at
      and not exists (select 1 from ops.ai_run_items items where items.run_id = runs.id and items.item_key = states.album_key)
    on conflict do nothing
"""
_JOIN_GENRES_SQL = """
    insert into ops.ai_run_items (run_id, item_key)
    select runs.id, gaps.album_key from ops.ai_runs runs join library.genre_gaps gaps on gaps.library_id = runs.library_id
    where runs.state = 'running' and runs.kind = 'first_genres' and gaps.asked_at is null
    on conflict do nothing
"""
# Not while an album that was there can still be sorted into the group: MusicBrainz or Discogs has not answered about it.
_END_SQL = """
    update ops.ai_runs runs set state = 'done', ended_at = now()
    where runs.state = 'running' and runs.kind = any(%(kinds)s::text[])
      and not exists (select 1 from ops.ai_run_items items where items.run_id = runs.id and items.finished_at is null)
      and not exists (select 1 from ops.metadata_enrichment_jobs jobs where jobs.state in ('queued', 'retry_wait', 'leased')
                        and jobs.library_id = runs.library_id and jobs.created_at <= runs.approved_at)
"""
# The statement that ends every first run with nothing left.
END_FINISHED = (_END_SQL, _KINDS)
_STATES_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    select wanted.research_group, firsts.starts_at, firsts.run_id is null and firsts.starts_at is not null as scheduled,
           last.state, coalesce(items.items, 0) as items, coalesce(items.finished, 0) as finished, coalesce(calls.used_usd, 0) as used_usd
    from bootstrap_library cross join unnest(%(groups)s::text[]) as wanted(research_group)
    left join ops.ai_first_runs firsts on firsts.library_id = bootstrap_library.id and firsts.research_group = wanted.research_group
    left join lateral (
      select runs.id, runs.state from ops.ai_runs runs
      where runs.library_id = bootstrap_library.id and runs.kind = 'first_' || wanted.research_group order by runs.id desc limit 1) last on true
    left join lateral (
      select count(*) as items, count(items.finished_at) as finished from ops.ai_run_items items where items.run_id = last.id) items on true
    left join lateral (
      select sum(coalesce(calls.cost_usd, 0)) as used_usd from ops.research_calls calls where calls.run_id = last.id) calls on true
"""


def on_switch(name: str, on: bool, config: Mapping[str, object], *, payable: Sequence[str], account_id: object,
              now: datetime) -> list[tuple[str, Mapping[str, object]]]:
    """What goes before saving the switch ``name`` ("enabled": the main one) in its transaction. On: the first run is an hour
    away, for every switched group where it is the main one. Off: what is scheduled is forgotten, what runs ends after the
    question being asked, and a run the owner approved loses the group's albums. ``payable``: the groups a key can pay for."""
    groups = list(FIRST_KINDS) if name == "enabled" else [name]
    if not on:
        # A run about genres asks about nothing else: with their switch off it would stay open and ask nobody.
        kinds = [FIRST_KINDS[group] for group in groups] + (["genres", "again_genres"] if name == "genres" else [])
        stopped = [(_FORGET_SQL, {"groups": groups}), (_STOP_SQL, {"kinds": kinds})]
        # The main switch stops every run by itself; a run about genres or tags asks about no group, one about new albums
        # or about a page the owner gave goes by no switch.
        about_none = ["genres", "again_genres", "first_genres", "tags", "new_albums", "given_page"]
        return stopped + ([(_LEAVE_RUNS_SQL, {"priority": _GROUP_NUMBERS[name], "others": about_none})] if name in _GROUP_NUMBERS else [])
    if not starts_by_itself(config):
        return []
    return [(_TURNED_ON_SQL[name == "enabled"], {"groups": [group for group in groups if group in payable], "account_id": account_id,
                                                 "now": now, "starts_at": now + DELAY})]


def start_due(connection: Any, *, now: datetime) -> None:
    """In the worker's transaction: the first runs whose hour is over start, with what waits in their groups now."""
    for due in connection.execute(_DUE_SQL, {"now": now}).fetchall():
        connection.execute(_START_SQL, {**due, "now": now})
        if due["research_group"] == "genres":
            connection.execute(_JOIN_GENRES_SQL)
        else:
            join_albums(connection)


def join_albums(connection: Any) -> bool:
    """Whether albums joined the first runs that go on: a matcher sorted them into the group since."""
    return connection.execute(_JOIN_ALBUMS_SQL, _KINDS).rowcount > 0


def hold_back(connection: Any) -> None:
    """The server setting is off: what was scheduled or runs from before it was turned off ends, so that turning it on again
    starts nothing."""
    connection.execute(_FORGET_SQL, {"groups": list(FIRST_KINDS)})
    connection.execute(_STOP_SQL, {"kinds": [*FIRST_KINDS.values(), "new_albums"]})


class FirstRuns:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> None:
        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect

    def start_now(self, group: str, *, account_id: object, now: datetime) -> bool:
        """The group's first run, or what is left of it, starts at the worker's next look instead of in an hour. False: such
        runs are off on this server, AI or the group is, or it runs or finished."""
        if not starts_by_itself(self._config):
            return False
        with self._connect(self._database_url) as connection, connection.transaction():
            return connection.execute(_START_NOW_SQL, {"groups": [group], "account_id": account_id, "now": now, "starts_at": now}).fetchone() is not None

    def states(self) -> dict[str, dict[str, object]]:
        """Of each group ``{state, starts_at, items, finished, used_usd}``; ``state``: 'none', 'scheduled', 'running', 'stopped' or
        'finished'; the numbers are the last run's."""
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_STATES_SQL, {"groups": list(FIRST_KINDS)}).fetchall()
        return {row["research_group"]: {
            "state": "scheduled" if row["scheduled"] else {"done": "finished", None: "none"}.get(row["state"], row["state"]),
            "starts_at": row["starts_at"].isoformat() if row["scheduled"] else None,
            "items": row["items"], "finished": row["finished"], "used_usd": float(row["used_usd"])} for row in rows}
