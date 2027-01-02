"""The spending ledger of the AI requests (migration 0500): what each API key spent this month, in UTC.

A call's highest possible cost is held before it is sent, in the statement that checks the cap, and replaced by its
real cost after. Two processes therefore never pass a cap together, and a call that ends unknown counts in full.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from music_app.services.ai_runs import FITS, SETTLED_BY, WAITS, AiScope, Approval, NoRoom, TryLater, approve_call
from music_app.services.album_research_keys import MONTHLY_CAP_USD, ResearchKey
from music_app.services.postgres_connections import pooled_connection
from music_app.services.waited_connections import write_kept

CAPPED = "capped"
# A key out of credit or refused is tried again after this long: the owner may have fixed it.
BLOCK_FOR = timedelta(hours=24)
# No call runs this long (``ResearchRequest.seconds_allowed``); one still open was lost with its process.
_LOST_AFTER = timedelta(minutes=30)


@dataclass(frozen=True)
class Held:
    call_id: int


@dataclass(frozen=True)
class Unavailable:
    """Why a key rests and when to try it again; ``resets_at``: when it is known to work again by itself."""

    reason: str
    until: datetime
    resets_at: datetime | None = None


def _connect(database_url: str) -> Any:
    return pooled_connection(database_url, workload="background")


def month_of(moment: datetime) -> date:
    return moment.astimezone(timezone.utc).date().replace(day=1)


def next_month(month: date) -> datetime:
    first = (month + timedelta(days=32)).replace(day=1)
    return datetime(first.year, first.month, 1, tzinfo=timezone.utc)


_CLOSE_LOST_SQL = """
    with lost as (
      update ops.research_calls set state = 'lost', cost_usd = reserved_usd, finished_at = %(now)s
      where state = 'reserved' and started_at < %(lost_before)s
      returning provider, key_slot, month, reserved_usd, cost_usd
    ), totals as (
      select provider, key_slot, month, sum(reserved_usd) as held, sum(cost_usd) as cost from lost group by provider, key_slot, month
    )
    update ops.research_key_months months
    set reserved_usd = months.reserved_usd - totals.held, spent_usd = months.spent_usd + totals.cost
    from totals
    where months.provider = totals.provider and months.key_slot = totals.key_slot and months.month = totals.month
"""
_HOLD_SQL = """
    with held as (
      insert into ops.research_key_months as months (provider, key_slot, month, reserved_usd, call_count)
      select %(provider)s, %(slot)s, %(month)s, %(amount)s, 1 where %(amount)s <= %(cap)s
      on conflict (provider, key_slot, month) do update
      set reserved_usd = months.reserved_usd + excluded.reserved_usd, call_count = months.call_count + 1,
          capped_at = null  -- It was full for a dearer call only.
      where months.spent_usd + months.reserved_usd + excluded.reserved_usd <= %(cap)s
      returning provider, key_slot, month
    )
    insert into ops.research_calls (provider, key_slot, month, task, model, reserved_usd, started_at, continues, run_id)
    select provider, key_slot, month, %(task)s, %(model)s, %(amount)s, %(now)s, %(continues)s, %(run_id)s from held
    returning id
"""
_MARK_CAPPED_SQL = """
    insert into ops.research_key_months as months (provider, key_slot, month, capped_at)
    values (%(provider)s, %(slot)s, %(month)s, %(now)s)
    on conflict (provider, key_slot, month) do update set capped_at = coalesce(months.capped_at, excluded.capped_at)
"""
_SETTLE_SQL = """
    with settled as (
      update ops.research_calls
      set state = case when %(cost)s::numeric is null then 'lost' else 'settled' end,
          cost_usd = coalesce(%(cost)s::numeric, reserved_usd), finished_at = %(now)s
      where id = %(call_id)s and state = 'reserved'
      returning provider, key_slot, month, reserved_usd, cost_usd
    )
    update ops.research_key_months months
    set reserved_usd = months.reserved_usd - settled.reserved_usd, spent_usd = months.spent_usd + settled.cost_usd
    from settled
    where months.provider = settled.provider and months.key_slot = settled.key_slot and months.month = settled.month
"""
_BLOCKED_SQL = """
    select reason, blocked_until, resets_at from ops.research_key_blocks
    where provider = %(provider)s and key_slot = %(slot)s and blocked_until > %(now)s
"""
_BLOCK_SQL = """
    insert into ops.research_key_blocks (provider, key_slot, reason, blocked_at, blocked_until, resets_at)
    values (%(provider)s, %(slot)s, %(reason)s, %(now)s, %(until)s, %(resets_at)s)
    on conflict (provider, key_slot) do update
    set reason = excluded.reason, blocked_at = excluded.blocked_at, blocked_until = excluded.blocked_until,
        resets_at = excluded.resets_at
"""
_AVERAGE_COSTS_SQL = """
    select wanted.task, (select sum(recent.cost_usd) / nullif(count(*) filter (where not recent.continues), 0)
                         from (select calls.cost_usd, calls.continues from ops.research_calls calls
                               where calls.task = wanted.task and calls.state = 'settled' and calls.cost_usd > 0
                               order by calls.id desc limit 200) recent) as average_usd
    from unnest(%(tasks)s::text[]) as wanted(task)
"""
_MONTH_SQL = """
    select wanted.provider, wanted.key_slot, coalesce(months.spent_usd, 0) as spent_usd,
           coalesce(months.call_count, 0) as call_count, months.capped_at is not null as capped,
           blocks.reason as block_reason, blocks.blocked_until, blocks.resets_at
    from unnest(%(providers)s::text[], %(slots)s::smallint[]) as wanted(provider, key_slot)
    left join ops.research_key_months months
      on months.provider = wanted.provider and months.key_slot = wanted.key_slot and months.month = %(month)s
    left join ops.research_key_blocks blocks
      on blocks.provider = wanted.provider and blocks.key_slot = wanted.key_slot and blocks.blocked_until > %(now)s
"""


class ResearchLedger:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None,
                 cap: Decimal = MONTHLY_CAP_USD) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for AI requests.")
        self._connect = connect or _connect
        self.cap = cap

    def hold(self, key: ResearchKey, *, task: str, model: str, amount: Decimal, now: datetime,
             scope: AiScope | None = None, continues: bool = False, may_end_run: bool = True) -> Held | Unavailable:
        """Hold ``amount`` for one call, or say why the key may not be used and until when. ``scope``: the approved run
        it belongs to; without one, or while AI is off, ``NotApproved`` is raised first. ``continues``: the call goes on
        with the answer of the one before. Raises ``TryLater`` where only what running calls hold is in the way of the
        approved limit, and ``NoRoom`` where what was spent is, which ends the run unless ``may_end_run`` is False."""
        month = month_of(now)
        params = {"provider": key.provider, "slot": key.slot, "month": month, "amount": amount, "cap": self.cap,
                  "task": task, "model": model, "now": now, "lost_before": now - _LOST_AFTER,
                  "continues": continues}
        with self._connect(self._database_url) as connection:
            # One that is lost must be waited for no longer. On its own: below, the run is locked before the month.
            with connection.transaction():
                connection.execute(_CLOSE_LOST_SQL, params)
            with connection.transaction():
                approval = self._approve(connection, scope, amount, may_end_run)
                if approval.room == FITS:
                    params["run_id"] = approval.run_id
                    params["now"] = now = max(now, approval.since or now)
                    blocked = connection.execute(_BLOCKED_SQL, params).fetchone()
                    if blocked is not None:
                        return Unavailable(str(blocked["reason"]), blocked["blocked_until"], blocked["resets_at"])
                    held = connection.execute(_HOLD_SQL, params).fetchone()
                    if held is not None:
                        return Held(int(held["id"]))
                    connection.execute(_MARK_CAPPED_SQL, params)
        if approval.room == WAITS:
            raise TryLater(SETTLED_BY)
        if approval.room != FITS:
            raise NoRoom("The approved cost limit is reached.")
        return Unavailable(CAPPED, next_month(month), next_month(month))

    def _approve(self, connection: Any, scope: AiScope | None, amount: Decimal, may_end_run: bool) -> Approval:
        return approve_call(connection, scope, amount, may_end_run=may_end_run)

    def average_costs(self, tasks: Sequence[str]) -> dict[str, Decimal]:
        """What one question of each task cost lately; a task never asked is left out."""
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_AVERAGE_COSTS_SQL, {"tasks": list(tasks)}).fetchall()
        return {str(row["task"]): row["average_usd"] for row in rows if row["average_usd"] is not None}

    def settle(self, held: Held, *, cost: Decimal | None, now: datetime) -> None:
        """The call's real cost; None when it cannot be known, which counts as all that was held."""
        write_kept(self._connect, self._database_url, [(_SETTLE_SQL, {"call_id": held.call_id, "cost": cost, "now": now})])

    def block(self, key: ResearchKey, *, reason: str, now: datetime, resets_at: datetime | None = None) -> Unavailable:
        """Tried again after a day even where a later reset was named: the owner may have raised that limit."""
        until = min(now + BLOCK_FOR, resets_at) if resets_at and resets_at > now else now + BLOCK_FOR
        with self._connect(self._database_url) as connection, connection.transaction():
            connection.execute(_BLOCK_SQL, {"provider": key.provider, "slot": key.slot, "reason": reason, "now": now,
                                            "until": until, "resets_at": resets_at})
        return Unavailable(reason, until, resets_at)

    def month(self, keys: tuple[ResearchKey, ...], *, now: datetime) -> list[dict[str, object]]:
        """Each key's spending this month and why it rests, in the given order. One row per key."""
        if not keys:
            return []
        month = month_of(now)
        with self._connect(self._database_url) as connection:
            rows = {(row["provider"], row["key_slot"]): row for row in connection.execute(_MONTH_SQL, {
                "providers": [key.provider for key in keys], "slots": [key.slot for key in keys], "month": month,
                "now": now}).fetchall()}
        found = []
        for key in keys:
            row = rows[(key.provider, key.slot)]
            reason = row["block_reason"] or (CAPPED if row["capped"] else None)
            until = (row["resets_at"] or row["blocked_until"]) if row["block_reason"] else next_month(month) if row["capped"] else None
            found.append({"provider": key.provider, "slot": key.slot, "spent_usd": row["spent_usd"],
                          "call_count": int(row["call_count"]), "paused_reason": reason, "paused_until": until})
        return found
