"""The administrator's approval of paid cover checks (migration 0700): a number of albums and a cost limit, both shown
before they are approved. Nothing is asked without it, whatever keys are set. It ends when either is used up, or when AI
is switched off (``ai_runs``; migration 0705), and none is given while AI is off."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any

from music_app.services.ai_runs import ENABLED_SQL, USED_UP, AiScope, Approval, NotApproved, room_for
from music_app.services.album_research_keys import CLAUDE, ResearchKey, task_model
from music_app.services.album_research_ledger_postgres import Held, ResearchLedger, Unavailable
from music_app.services.album_research_providers import ResearchStopped
from music_app.services.cover_judgment import COVER_CHECK_AGAIN, SECOND_MODEL, AlbumNames, check_request
from music_app.services.cover_judgment_cost import ExistingCovers, waiting_cost

# Room for albums the user asks for with "Check cover" when few or none wait.
_FEWEST_ALBUMS = 10
ALBUMS, COST = "albums", "cost"


@dataclass(frozen=True)
class Scope:
    """One kind of paid work with an approval of its own: the tables that hold it, and its tasks as in their index."""

    settings: str
    albums: str
    tasks: tuple[str, ...]


# "cover_search": the web search of an earlier version, which nothing starts any more. What it cost still counts.
COVER_CHECKS = Scope("app.cover_check_settings", "library.album_cover_states",
                     ("cover_check", "cover_check_again", "cover_pair", "cover_search"))
EDITION_COVERS = Scope("app.edition_cover_settings", "library.album_edition_checks", ("edition_pair", "edition_pair_again"))


def _open_sql(scope: Scope) -> str:
    return f"select approved_at, album_limit, album_count, cost_limit_usd from {scope.settings} where enabled and {ENABLED_SQL} for update"


def offered_scope(config: Mapping[str, object], missing: int, unsettled: int, existing: ExistingCovers = ExistingCovers()) -> tuple[int, int]:
    """The albums and the cost limit offered for approval: what waits now, and room above its expected cost for the most
    one question to the second model holds until its real cost is known. A lower limit would stop the first one."""
    more = max(0, _FEWEST_ALBUMS - missing - unsettled - existing.albums)
    expected = waiting_cost(missing + more, unsettled, existing)
    question = check_request(AlbumNames("A" * 60, "B" * 60, 2000), b"", (b"", b""), again=True)
    room = question.highest_cost(task_model(config, COVER_CHECK_AGAIN, CLAUDE, SECOND_MODEL))
    return missing + unsettled + existing.albums + more, int(max(expected * Decimal("1.5"), expected + room).to_integral_value(ROUND_CEILING))


def approve(connection: Any, *, albums: int, cost_limit_usd: Decimal, scope: Scope = COVER_CHECKS) -> None:
    """A new approval counts from zero: of an earlier one nothing is left over. Raises ``NotApproved`` while AI is off."""
    # Held until the approval is in place, so that switching AI off at the same moment also ends it.
    if connection.execute("select 1 from app.ai_settings where enabled for share").fetchone() is None:
        raise NotApproved("AI is switched off.")
    connection.execute(f"""
        insert into {scope.settings} as settings (enabled, approved_at, album_limit, album_count, cost_limit_usd)
        values (true, clock_timestamp(), %(albums)s, 0, %(usd)s)
        on conflict (singleton) do update set enabled = true, approved_at = excluded.approved_at,
          album_limit = excluded.album_limit, album_count = 0, cost_limit_usd = excluded.cost_limit_usd,
          used_up = null, updated_at = now()
    """, {"albums": albums, "usd": cost_limit_usd})


def stop(connection: Any, used_up: str | None = None, scope: Scope = COVER_CHECKS) -> None:
    connection.execute(f"update {scope.settings} set enabled = false, used_up = %(used_up)s, updated_at = now() where enabled",
                       {"used_up": used_up})


def used_usd(connection: Any, approved_at: datetime, scope: Scope = COVER_CHECKS) -> tuple[Decimal, Decimal]:
    """What the ended calls cost, and the most the running ones can."""
    tasks = ", ".join(f"'{task}'" for task in scope.tasks)
    row = connection.execute(f"""
        select coalesce(sum(cost_usd), 0) as spent, coalesce(sum(reserved_usd) filter (where cost_usd is null), 0) as held
        from ops.research_calls where task in ({tasks}) and started_at >= %(approved_at)s
    """, {"approved_at": approved_at}).fetchone()
    return row["spent"], row["held"]


def count_album(connection: Any, entry: Mapping[str, object], scope: Scope = COVER_CHECKS) -> bool:
    """Whether the album may be asked about. It counts once for an approval, however many questions it takes.
    Only while it is still this worker's: the user chose its cover meanwhile, or another worker took it over, and
    nothing more is paid for. Each question keeps the album for another hour."""
    approval = connection.execute(_open_sql(scope)).fetchone()
    if approval is None:
        return False
    album_id = entry["album_id"]
    album = connection.execute(
        f"update {scope.albums} set lease_expires_at = greatest(lease_expires_at, now() + interval '1 hour')"
        # An album that changed since it was taken up (requeued) is begun anew: no more is asked under its old names.
        " where album_id = %(album_id)s and lease_owner = %(worker_id)s and not requeued returning checked_under",
        {"album_id": album_id, "worker_id": entry["worker_id"]}).fetchone()
    if album is None:
        return False
    if album["checked_under"] == approval["approved_at"]:
        return True
    if approval["album_count"] >= approval["album_limit"]:
        stop(connection, ALBUMS, scope)
        return False
    connection.execute(f"update {scope.albums} set checked_under = %(at)s where album_id = %(album_id)s",
                       {"album_id": album_id, "at": approval["approved_at"]})
    connection.execute(f"update {scope.settings} set album_count = album_count + 1")
    return True


class ApprovedCoverLedger(ResearchLedger):
    """The spending ledger for cover checks: each paid call, a question's later rounds too, needs this approval in place of
    an AI run's."""

    def __init__(self, config: Mapping[str, object], *, scope: Scope = COVER_CHECKS, **how: Any) -> None:
        super().__init__(config, **how)
        self._scope = scope

    def hold(self, key: ResearchKey, **call: Any) -> Held | Unavailable:
        try:
            return super().hold(key, **call)
        except NotApproved:
            raise ResearchStopped() from None

    def _approve(self, connection: Any, scope: AiScope | None, amount: Decimal, may_end_run: bool) -> Approval:
        # The settings row stays locked until the call is on the ledger, so two calls never pass the limit together.
        approval = connection.execute(_open_sql(self._scope)).fetchone()
        if approval is None:
            raise NotApproved("No approval of cover checks covers this call.")
        spent, held = used_usd(connection, approval["approved_at"], self._scope)
        room = room_for(amount, limit=approval["cost_limit_usd"], spent=spent, held=held)
        if room == USED_UP and may_end_run:
            stop(connection, COST, self._scope)
        # Never earlier than the approval, whichever clock is behind: what is spent must count.
        return Approval(room, since=approval["approved_at"])


def approval_of(connection: Any, scope: Scope = COVER_CHECKS) -> Mapping[str, object] | None:
    """The last approval and what of it is used; None before the first."""
    row = connection.execute("select approved_at, album_limit, album_count, cost_limit_usd, used_up"
                             f" from {scope.settings}"
                             " where approved_at is not null").fetchone()
    return row and {"albums": row["album_limit"], "albums_used": row["album_count"], "cost_limit_usd": float(row["cost_limit_usd"]),
                    "spent_usd": round(float(sum(used_usd(connection, row["approved_at"], scope))), 2),
                    "used_up": row["used_up"]}
