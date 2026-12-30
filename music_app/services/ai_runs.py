"""Whether AI may be used, and for what: the owner's switch and the runs the owner approved (migration 0507).

Off is the default, and no stored value means off. On allows AI and starts nothing. Every paid call names a run; the
ledger checks switch, run, its items and its cost limit in the transaction that holds the call's money, so neither a
restart, another process nor a feature of its own can ask without them.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from music_app.services.library_watch_health import _BOOTSTRAP_LIBRARY_SQL
from music_app.services.postgres_connections import pooled_connection

# How a run is and ends: 'running', 'done', 'limit_reached', 'stopped'.
LIMIT_REACHED = "limit_reached"
AUTOMATIC_KEY = "ALBUM_HAVEN_AI_AUTOMATIC_RUNS_ENABLED"


def starts_by_itself(config: Mapping[str, object]) -> bool:
    """The server setting, off by default: whether a run may start or take in albums by itself, that is a switch's first run
    (``ai_first_runs``) and the one for new albums. Without it only a run approved with its limits asks anything."""
    return config.get(AUTOMATIC_KEY) is True


@dataclass(frozen=True)
class AiScope:
    """What a call is about: the approved run and its items the question names."""

    run_id: int
    items: tuple[str, ...]


class NotApproved(Exception):
    """AI is off, or no approved run covers this call. Nothing was asked, and nothing held."""


class NoRoom(NotApproved):
    """What was really spent leaves too little of the approved limit for this call."""


class TryLater(Exception):
    def __init__(self, after: timedelta) -> None:
        super().__init__("The research provider is busy or unreachable, or a running question holds the money.")
        self.after = after


# When to ask again where only what running questions hold is in the way.
SETTLED_BY = timedelta(minutes=1)
FITS, WAITS, USED_UP = "fits", "waits", "used_up"


def room_for(amount: Decimal, *, limit: Decimal | None, spent: Decimal, held: Decimal) -> str:
    """Whether an approved limit pays for a call of at most ``amount`` now, once the running ones are settled, or not at
    all. ``spent``: what the ended calls cost; ``held``: the most the running ones can. No ``limit``: always."""
    if limit is None or spent + held + amount <= limit:
        return FITS
    return WAITS if spent + amount <= limit else USED_UP


@dataclass(frozen=True)
class Approval:
    """What an approved limit says to one call. ``since``: the earliest moment the call may count from."""

    room: str
    run_id: int | None = None
    since: datetime | None = None


ENABLED_SQL = "coalesce((select enabled from app.ai_settings), false)"
# The run is locked, so that two processes never pass its limit together.
_LOCK_RUN_SQL = f"""
    select runs.cost_limit_usd from ops.ai_runs runs
    where runs.id = %(run_id)s and runs.state = 'running' and {ENABLED_SQL}
      and cardinality(%(items)s::text[]) > 0 and not exists (
        select 1 from unnest(%(items)s::text[]) as wanted(item_key)
        where not exists (select 1 from ops.ai_run_items items where items.run_id = runs.id
                          and items.item_key = wanted.item_key and items.finished_at is null))
    for update
"""
_USED_SQL = """
    select coalesce(sum(cost_usd), 0) as spent, coalesce(sum(reserved_usd) filter (where cost_usd is null), 0) as held
    from ops.research_calls where run_id = %(run_id)s
"""
_END_SQL = "update ops.ai_runs set state = %(state)s, ended_at = now() where id = %(run_id)s and state = 'running'"
FINISH_ITEMS_SQL = """
    update ops.ai_run_items set finished_at = now()
    where run_id = %(run_id)s and item_key = any(%(items)s::text[]) and finished_at is null
"""
# Without an open item a run is over; one that takes in new albums goes on until its limit, and a first run, which has no
# limits, ends by its own rule.
END_FINISHED_SQL = """
    update ops.ai_runs runs
    set state = case when runs.kind = 'new_albums' then 'limit_reached' else 'done' end, ended_at = now()
    where runs.id = %(run_id)s and runs.state = 'running' and runs.item_limit is not null
      and not exists (select 1 from ops.ai_run_items items where items.run_id = runs.id and items.finished_at is null)
      and (runs.kind <> 'new_albums'
           or (select count(*) from ops.ai_run_items items where items.run_id = runs.id) >= runs.item_limit)
"""
_SWITCH_SQL = """
    insert into app.ai_settings (settings_key, enabled) values (1, %(enabled)s)
    on conflict (settings_key) do update set enabled = excluded.enabled, updated_at = now()
"""
# Switched on again, nothing goes on by itself.
_STOP_ALL_SQL = "update ops.ai_runs set state = 'stopped', ended_at = now() where state = 'running'"
_STOP_SQL = _STOP_ALL_SQL + " and kind = %(kind)s"
# Held until the run is in place, so that switching off at the same moment also ends it.
_ALLOW_START_SQL = "select 1 from app.ai_settings where enabled for share"
_START_SQL = _BOOTSTRAP_LIBRARY_SQL + """
    insert into ops.ai_runs (library_id, kind, item_limit, cost_limit_usd, approved_by_account_id)
    select bootstrap_library.id, %(kind)s, %(item_limit)s, %(cost_limit_usd)s, %(account_id)s from bootstrap_library
    on conflict (library_id, kind) where state = 'running' do nothing
    returning id
"""
_RUNS_SQL = """
    select runs.id, runs.kind, runs.item_limit, runs.cost_limit_usd, runs.state, runs.approved_at, runs.ended_at,
           (select count(*) from ops.ai_run_items items where items.run_id = runs.id) as items,
           (select count(*) from ops.ai_run_items items where items.run_id = runs.id and items.finished_at is not null) as finished,
           calls.used_usd, calls.held_usd
    from ((select * from ops.ai_runs where item_limit is not null and state = 'running')
          union all
          (select * from ops.ai_runs where item_limit is not null and state <> 'running' order by id desc limit 5)) runs
    cross join lateral (
      select coalesce(sum(calls.cost_usd), 0) as used_usd,
             coalesce(sum(calls.reserved_usd) filter (where calls.cost_usd is null), 0) as held_usd
      from ops.research_calls calls where calls.run_id = runs.id) calls
    order by runs.id desc
"""


def approve_call(connection: Any, scope: AiScope | None, amount: Decimal, *, may_end_run: bool = True) -> Approval:
    """The run that pays for the call, locked until the transaction ends, and whether it can. Raises ``NotApproved``. A run
    ends there, which the caller's transaction must keep, once what was spent leaves no room for the next question; a call
    with ``may_end_run`` False only goes on with one."""
    params = {"run_id": scope.run_id, "items": list(scope.items)} if scope else None
    run = connection.execute(_LOCK_RUN_SQL, params).fetchone() if params else None
    if run is None:
        raise NotApproved("No approved AI run covers this call.")
    room = FITS
    if run["cost_limit_usd"] is not None:  # None: a first run, which only the keys' monthly limits end.
        used = connection.execute(_USED_SQL, params).fetchone()
        room = room_for(amount, limit=run["cost_limit_usd"], spent=used["spent"], held=used["held"])
    if room == USED_UP and may_end_run:
        connection.execute(_END_SQL, {**params, "state": LIMIT_REACHED})
    return Approval(room, scope.run_id)


class AiRuns:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._automatic = starts_by_itself(config)
        self._connect = connect

    def enabled(self) -> bool:
        with self._connect(self._database_url) as connection:
            return bool(connection.execute(f"select {ENABLED_SQL} as enabled").fetchone()["enabled"])

    def switch(self, enabled: bool, *, before: Sequence[tuple[str, Mapping[str, object]]] = ()) -> None:
        """Off ends every run: the call that is running is the last. ``before``: what goes with it (``ai_first_runs.on_switch``)."""
        with self._connect(self._database_url) as connection, connection.transaction():
            for sql, params in before:
                connection.execute(sql, params)
            connection.execute(_SWITCH_SQL, {"enabled": enabled})
            if not enabled:
                connection.execute(_STOP_ALL_SQL)

    def start(self, kind: str, *, item_limit: int, cost_limit_usd: Decimal, account_id: object,
              items: Sequence[tuple[str, Mapping[str, object]]] = ()) -> int | None:
        """The approved run, or None: AI is off, one of its kind runs, there is nothing to ask, or the server lets no run
        take in new albums by itself. ``items``: statements
        that put at most ``%(item_limit)s`` items of ``%(run_id)s`` into ``ops.ai_run_items``; none for a run that takes
        in what is added later."""
        if kind == "new_albums" and not self._automatic:
            return None
        with self._connect(self._database_url) as connection, connection.transaction():
            if connection.execute(_ALLOW_START_SQL).fetchone() is None:
                return None
            started = connection.execute(_START_SQL, {"kind": kind, "item_limit": item_limit, "cost_limit_usd": cost_limit_usd,
                                                      "account_id": account_id}).fetchone()
            if started is None:
                return None
            run_id = int(started["id"])
            for sql, params in items:
                connection.execute(sql, {**params, "run_id": run_id, "item_limit": item_limit})
            if items and connection.execute("select 1 from ops.ai_run_items where run_id = %s limit 1", (run_id,)).fetchone() is None:
                connection.execute("delete from ops.ai_runs where id = %s", (run_id,))
                return None
        return run_id

    def stop(self, kind: str) -> None:
        with self._connect(self._database_url) as connection, connection.transaction():
            connection.execute(_STOP_SQL, {"kind": kind})

    def recent(self) -> list[dict[str, object]]:
        """Every approved run that goes on, one of a kind at most, and the last five that ended, newest first. ``held_usd``: the most the
        question being asked can still cost, on top of ``used_usd``."""
        with self._connect(self._database_url) as connection:
            return [dict(row) for row in connection.execute(_RUNS_SQL).fetchall()]
