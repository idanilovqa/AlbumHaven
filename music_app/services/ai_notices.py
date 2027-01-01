"""What the server's admins are told when no AI key can answer, or one needs them (migration 0504).

One notice per event: a used-up month once a month, a key's own trouble once until that key works again. It is kept in
the database, so a restart tells nothing twice, and written to Log History in the same transaction. Raising one never
stops the work it is about. Times are written in UTC; the client shows them in the viewer's own time zone.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from music_app.services.ai_runs import ENABLED_SQL
from music_app.services.album_research_keys import CLAUDE, KEY_SETTINGS, PROVIDER_LABELS, ResearchKey, configured_keys
from music_app.services.album_research_ledger_postgres import CAPPED, Unavailable, month_of
from music_app.services.library_watch_health import _BOOTSTRAP_LIBRARY_SQL
from music_app.services.log_history import HistoryScope
from music_app.services.log_history_postgres import APPEND_CTE, append_params
from music_app.services.postgres_connections import pooled_connection

_LOGGER = logging.getLogger(__name__)
PROVIDER_LIMIT = "provider_limit"
_COMPANIES = {CLAUDE: "Anthropic", "openai": "OpenAI"}
_ORDINALS = {1: "first", 2: "second"}
# Every kind of work that waits for an AI key: (one, many, how many wait). A feature that asks through ResearchCalls
# adds its own line. Only what a running approved run still has open waits.
_OPEN_ITEMS_SQL = """
        select count(*) from ops.ai_runs runs join ops.ai_run_items items on items.run_id = runs.id and items.finished_at is null
        where runs.state = 'running' and runs.kind in """
WAITING_WORK = (
    ("album", "albums", _OPEN_ITEMS_SQL + "('albums', 'new_albums', 'deep_search', 'independent_look', "
     "'again_unmatched', 'again_doubtful_matches', 'again_extra_tracks', 'first_unmatched', 'first_doubtful_matches', 'first_extra_tracks')"),
    ("genre lookup", "genre lookups", _OPEN_ITEMS_SQL + "('genres', 'again_genres', 'first_genres')"),
    ("tag lookup", "tag lookups", _OPEN_ITEMS_SQL + "('tags')"),
)
_COLUMNS = "notice_key, reason, key_name, provider, resets_at, work_waits, waiting, raised_at"
_RAISE_SQL = f"""
    insert into ops.ai_notices ({_COLUMNS})
    values (%(notice_key)s, %(reason)s, %(key_name)s, %(provider)s, %(resets_at)s, %(work_waits)s, %(waiting)s::jsonb, %(now)s)
    on conflict (notice_key) do nothing
    returning notice_key
"""
# A limit back within its month is not told again; a key that worked in between is new trouble.
_AGAIN_SQL = """
    with again as (
      update ops.ai_notices set raised_at = %(now)s, resolved_at = null
      where notice_key = %(notice_key)s and resolved_at is not null and reason in ('out_of_credit', 'key_refused')
      returning notice_key
    ), forgotten as (
      delete from ops.ai_notice_views where notice_key in (select notice_key from again)
    )
    select notice_key from again
"""
_REFRESH_SQL = """
    update ops.ai_notices
    set resets_at = %(resets_at)s, work_waits = %(work_waits)s, waiting = %(waiting)s::jsonb, resolved_at = null
    where notice_key = %(notice_key)s
"""
# The cap's own notice ends with its month: a cheaper call may still fit under the cap before.
_RESOLVE_SQL = """
    update ops.ai_notices set resolved_at = %(now)s
    where resolved_at is null and (
      key_name = %(key_name)s or reason = 'provider_limit' and provider = %(provider)s
      or reason = 'capped' and resets_at <= %(now)s)
    returning reason, key_name, provider, work_waits
"""
_OPEN_SQL = f"""
    select {_COLUMNS}, exists (select 1 from ops.ai_notice_views views where views.notice_key = notices.notice_key
                               and views.account_id = %(account_id)s) as seen
    from ops.ai_notices notices
    where {ENABLED_SQL} and resolved_at is null and (resets_at is null or resets_at > %(now)s)
      and (key_name is null or key_name = any(%(keys)s))
    order by raised_at, notice_key limit 10
"""
_SEEN_SQL = """
    insert into ops.ai_notice_views (notice_key, account_id)
    select notice_key, %(account_id)s from ops.ai_notices where notice_key = %(notice_key)s
    on conflict do nothing
"""


def _connect(database_url: str) -> Any:
    return pooled_connection(database_url, workload="background")


class AiNotices:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._keys = [key for key in KEY_SETTINGS if key in configured_keys(config)]
        self._connect = connect or _connect
        self._connect_for_page = connect or pooled_connection

    # --- From the calls: none of these fails the work it is about ---

    def key_stopped(self, key: ResearchKey, reason: str, *, now: datetime) -> None:
        """The provider takes no more calls of ``key`` and waiting does not help. Other work goes on."""
        if reason in ("out_of_credit", "key_refused"):
            self._safely(self._raise, [(f"{reason}:{key.name}", reason, key, None)], False, now)

    def work_waits(self, paused: Sequence[tuple[ResearchKey, Unavailable]], *, now: datetime) -> None:
        """No key can be asked: ``paused`` is each one that would be, and why it rests."""
        reasons = {rest.reason for _key, rest in paused}
        if not paused:
            return
        if reasons <= {CAPPED, PROVIDER_LIMIT}:
            reason = CAPPED if CAPPED in reasons else PROVIDER_LIMIT
            resets = [rest.resets_at for _key, rest in paused if rest.resets_at]
            raised = [(f"{reason}:{month_of(now):%Y-%m}", reason, None, min(resets, default=None))]
        else:
            raised = [(f"{rest.reason}:{key.name}", rest.reason, key, None) for key, rest in paused
                      if rest.reason in ("out_of_credit", "key_refused")]
        self._safely(self._raise, raised, True, now, paused[0][0].provider)

    def answered(self, key: ResearchKey, *, now: datetime) -> None:
        """``key`` gave an answer: what stopped it is over."""
        self._safely(self._resolve, key, now)

    def _safely(self, step: Callable[..., None], *arguments: object) -> None:
        try:
            with self._connect(self._database_url) as connection, connection.transaction():
                step(connection, *arguments)
        except Exception as error:
            _LOGGER.warning("An AI notice could not be stored (%s).", type(error).__name__)

    def _raise(self, connection: Any, notices: Sequence[tuple[str, str, ResearchKey | None, datetime | None]],
               waits: bool, now: datetime, provider: str = "") -> None:
        waiting = _waiting(connection) if waits else []
        for notice_key, reason, key, resets_at in notices:
            notice = {"notice_key": notice_key, "reason": reason, "key_name": key.name if key else None,
                      "provider": key.provider if key else provider, "resets_at": resets_at, "work_waits": waits,
                      "waiting": json.dumps(waiting), "now": now}
            new = connection.execute(_RAISE_SQL, notice).fetchone() or connection.execute(_AGAIN_SQL, notice).fetchone()
            connection.execute(_REFRESH_SQL, notice)
            if new:
                _log(connection, notice_text({**notice, "waiting": waiting}), now)

    def _resolve(self, connection: Any, key: ResearchKey, now: datetime) -> None:
        for ended in connection.execute(_RESOLVE_SQL, {"key_name": key.name, "provider": key.provider, "now": now}).fetchall():
            waiting = _amounts(_waiting(connection)) if ended["work_waits"] else ""
            _log(connection, f"{_subject(ended)} works again.{f' Waiting: {waiting}.' if waiting else ''}", now)

    # --- For the admins ---

    def open(self, account_id: object, *, now: datetime) -> list[dict[str, object]]:
        """The notices that still hold, oldest first; ``seen``: this account's pop-up was shown."""
        if not self._keys or not self._database_url:
            return []
        with self._connect_for_page(self._database_url) as connection:
            rows = connection.execute(_OPEN_SQL, {"account_id": account_id, "now": now, "keys": self._keys}).fetchall()
        return [{"key": row["notice_key"], "title": notice_title(row), "message": notice_text(row),
                 "raised_at": row["raised_at"].isoformat(), "seen": row["seen"]} for row in rows]

    def mark_seen(self, notice_key: str, account_id: object) -> None:
        with self._connect_for_page(self._database_url) as connection, connection.transaction():
            connection.execute(_SEEN_SQL, {"notice_key": notice_key, "account_id": account_id})


def _waiting(connection: Any) -> list[dict[str, object]]:
    counted = connection.execute("select " + ", ".join(
        f"({sql}) as work_{place}" for place, (_one, _many, sql) in enumerate(WAITING_WORK))).fetchone()
    return [{"count": count, "one": one, "many": many} for place, (one, many, _sql) in enumerate(WAITING_WORK)
            if (count := int(counted[f"work_{place}"]))]


def _log(connection: Any, message: str, now: datetime) -> None:
    library = connection.execute(_BOOTSTRAP_LIBRARY_SQL + "select id from bootstrap_library").fetchone()
    if library is not None:
        entry = {"action": "AI service", "event_type": "ai_service", "source": "server", "level": "info",
                 "message": message, "timestamp": now}
        connection.execute(f"with {APPEND_CTE} select revision from logged",
                           append_params(entry, scope=HistoryScope(library_id=int(library["id"]))))


def _amounts(waiting: Sequence[Mapping[str, object]]) -> str:
    parts = [f"{work['count']:,} {work['one'] if work['count'] == 1 else work['many']}" for work in waiting]
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _subject(notice: Mapping[str, object]) -> str:
    """"Claude", or the key by its place: "Claude's second API key"."""
    label = PROVIDER_LABELS[str(notice["provider"])]
    if not notice["key_name"]:
        return label
    place = int(str(notice["key_name"]).split(":")[1])
    several = sum(name.startswith(f"{notice['provider']}:") for name in KEY_SETTINGS) > 1
    return f"{label}'s {_ORDINALS.get(place, f'number {place}') + ' ' if several else ''}API key"


def notice_title(notice: Mapping[str, object]) -> str:
    label = PROVIDER_LABELS[str(notice["provider"])]
    return f"{label} limit reached" if notice["key_name"] is None else f"{label} API key needs attention"


def notice_text(notice: Mapping[str, object]) -> str:
    company, reason, resets_at = _COMPANIES[str(notice["provider"])], notice["reason"], notice["resets_at"]
    amounts = _amounts(notice["waiting"])
    if reason in (CAPPED, PROVIDER_LIMIT):
        limit = "this month's limit" if reason == CAPPED else f"the spending limit set at {company}"
        resets = f"It resets on {resets_at.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC." if resets_at \
            else f"{company} did not say when it resets. The app tries again every day."
        return " ".join(filter(None, (f"{_subject(notice)} has reached {limit}.", resets,
                                      f"{amounts} will continue then." if amounts else "")))
    trouble = f"{_subject(notice)} is out of credit. Add credit in the {company} console." if reason == "out_of_credit" \
        else f"{company} refuses {_subject(notice)}. Check it in the {company} console and in this server's settings."
    onward = f"{amounts} wait for it." if amounts else "" if notice["work_waits"] else "The other AI work goes on."
    return " ".join(filter(None, (trouble, onward)))


__all__ = ["AiNotices", "PROVIDER_LIMIT", "WAITING_WORK", "notice_text", "notice_title"]
