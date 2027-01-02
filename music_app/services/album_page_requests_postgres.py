"""The page a person asked to connect an album to, while it is not connected (migration 0519): one row an album, by key.
Pressing the button is the owner's approval for one question: with the request goes its share of the run that pays."""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from music_app.services.ai_runs import ENABLED_SQL, END_FINISHED_SQL, FINISH_ITEMS_SQL
from music_app.services.album_given_page import ASKING, PAGE_COST_LIMIT_USD
from music_app.services.album_research_links import site_of
from music_app.services.music_sites import page_badge
from music_app.services.postgres_connections import pooled_connection

RUN_KIND = "given_page"
# Longer than a question takes: one whose server went away is asked again after it.
_LEASE = timedelta(minutes=20)
_SCOPE = "library_id = %(library_id)s and album_key = %(album_key)s"
_READ_SQL = f"select url, state, page, run_id from library.album_page_requests where {_SCOPE}"
_DROP_SQL = f"delete from library.album_page_requests where {_SCOPE} returning run_id"
# How the album stands with a page its owner gives, for ``albums`` (an alias of library.local_albums): the request that is
# not connected, and the page that is.
LINK_SQL = """
    select requests.state, requests.url, requests.message, requests.page -> 'fit' as fit, requests.pasted, chosen.url as connected_url
    from (select 1) one
    left join library.album_page_requests requests on requests.library_id = albums.library_id and requests.album_key = albums.album_key
    left join library.web_release_pages chosen on chosen.library_id = albums.library_id and chosen.album_key = albums.album_key
      and chosen.chosen_at is not null and chosen.rejected_at is null
"""
# One run at a time (0507): a second page joins the one that waits, with the money for its own question.
_APPROVE_SQL = """
    with run as (
      insert into ops.ai_runs as runs (library_id, kind, item_limit, cost_limit_usd, approved_by_account_id)
      values (%(library_id)s, %(kind)s, 1, %(cost)s, %(account_id)s)
      on conflict (library_id, kind) where state = 'running' do update
      set item_limit = runs.item_limit + 1, cost_limit_usd = runs.cost_limit_usd + excluded.cost_limit_usd
      returning id
    )
    insert into ops.ai_run_items (run_id, item_key) select id, %(album_key)s from run
    on conflict (run_id, item_key) do update set finished_at = null
    returning run_id
"""
_KEEP_SQL = """
    insert into library.album_page_requests as requests (
      library_id, album_key, url, state, message, page, requested_by_account_id, requested_at, run_id, next_attempt_at, pasted)
    values (%(library_id)s, %(album_key)s, %(url)s, %(state)s, %(message)s, %(page)s::jsonb, %(account_id)s, %(now)s, %(run_id)s, %(now)s,
            %(pasted)s)
    on conflict (library_id, album_key) do update
    set pasted = excluded.pasted, url = excluded.url, state = excluded.state, message = excluded.message, page = excluded.page,
        requested_by_account_id = excluded.requested_by_account_id, requested_at = excluded.requested_at, run_id = excluded.run_id,
        attempt_count = 0, next_attempt_at = excluded.next_attempt_at
"""
_CLAIM_SQL = """
    with due as (
      select library_id, album_key from library.album_page_requests
      where state = 'asking' and next_attempt_at <= %(now)s order by next_attempt_at limit 1 for update skip locked
    )
    update library.album_page_requests requests
    set attempt_count = requests.attempt_count + 1, next_attempt_at = %(again)s
    from due where requests.library_id = due.library_id and requests.album_key = due.album_key
    returning requests.library_id, requests.album_key, requests.url, requests.run_id, requests.requested_by_account_id as account_id,
              requests.attempt_count, requests.requested_at, requests.pasted
"""
# Only of the request that was asked about: another page may have been given since.
_SAME = f"where {_SCOPE} and state = 'asking' and requested_at = %(requested_at)s"
_SETTLE_SQL = f"update library.album_page_requests set state = %(state)s, message = %(message)s, page = %(page)s::jsonb {_SAME}"
_LATER_SQL = f"update library.album_page_requests set next_attempt_at = %(at)s {_SAME}"
STILL_ASKED_SQL = f"select run_id from library.album_page_requests {_SAME} for update"


def album_link(row: Mapping[str, object]) -> dict[str, object]:
    """``LINK_SQL``'s row as the panel and the dialog show it: ``{state, url, site, icon, message, fit, pasted, connected: {url, site, icon} | None}``;
    ``state`` is None while no page waits for anything, ``pasted`` true where the request is about text pasted from the page."""
    url, connected = row.get("url"), row.get("connected_url")
    return {**{name: row.get(name) for name in ("state", "url", "message", "fit")}, "pasted": bool(row.get("pasted")), **(page_badge(site_of(str(url))) if url else {}),
            "connected": {"url": connected, **page_badge(site_of(str(connected)))} if connected else None}


def drop_request(connection: Any, library_id: object, album_key: object) -> None:
    """The album has its page: nothing is asked about another."""
    row = connection.execute(_DROP_SQL, {"library_id": library_id, "album_key": album_key}).fetchone()
    if row:
        finish_question(connection, row["run_id"], album_key)


def finish_question(connection: Any, run_id: object, album_key: object) -> None:
    """The run has paid for this album's question; it ends with its last one."""
    if run_id is not None:
        connection.execute(FINISH_ITEMS_SQL, {"run_id": run_id, "items": [album_key]})
        connection.execute(END_FINISHED_SQL, {"run_id": run_id})


class AlbumPageRequests:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for album web pages.")
        self._connect = connect

    def link(self, *, library_id: int, album_key: str) -> dict[str, object]:
        """How the album stands with a given page (``album_link``)."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(f"""select link.* from library.local_albums albums cross join lateral ({LINK_SQL}) link
                                         where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s""",
                                     {"library_id": library_id, "album_key": album_key}).fetchone()
        return album_link(row or {})

    def read_page(self, *, library_id: int, album_key: str, url: str) -> dict[str, object] | None:
        """The page of that address as it was read, while its owner has yet to confirm it."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_READ_SQL, {"library_id": library_id, "album_key": album_key}).fetchone()
        return row["page"] if row and row["url"] == url else None

    def enabled(self) -> bool:
        with self._connect(self._database_url) as connection:
            return bool(connection.execute(f"select {ENABLED_SQL} as enabled").fetchone()["enabled"])

    def ask_claude(self, *, library_id: int, album_key: str, url: str, account_id: int, now: datetime, pasted: bool = False) -> bool:
        """Claude is to read ``url``, or with ``pasted`` the text its owner pasted of it (``PastedTexts``); False while AI is
        off. The same page pressed twice is one question; a paste is asked about as it is now."""
        scope = {"library_id": library_id, "album_key": album_key}
        with self._connect(self._database_url) as connection, connection.transaction():
            # Held until the request is in place, so that switching off at the same moment also ends it.
            if connection.execute("select 1 from app.ai_settings where enabled for share").fetchone() is None:
                return False
            waiting = connection.execute(_READ_SQL + " for update", scope).fetchone()
            if waiting is not None and waiting["state"] == ASKING and waiting["url"] == url and not pasted:
                return True
            run_id = connection.execute(_APPROVE_SQL, {**scope, "kind": RUN_KIND, "cost": PAGE_COST_LIMIT_USD,
                                                       "account_id": account_id}).fetchone()["run_id"]
            connection.execute(_KEEP_SQL, {**scope, "url": url, "state": ASKING, "message": None, "page": None, "account_id": account_id,
                                           "now": now, "run_id": run_id, "pasted": pasted})
        return True

    def keep(self, *, library_id: int, album_key: str, url: str, state: str, message: str | None, page: Mapping[str, object] | None,
             account_id: int, now: datetime) -> None:
        """What our own reader came to, when it did not connect the album."""
        with self._connect(self._database_url) as connection, connection.transaction():
            params = {"library_id": library_id, "album_key": album_key, "url": url, "state": state, "message": message,
                      "page": page and json.dumps(page), "account_id": account_id, "now": now, "run_id": None, "pasted": False}
            before = connection.execute(_READ_SQL + " for update", params).fetchone()
            connection.execute(_KEEP_SQL, params)
            if before is not None:
                finish_question(connection, before["run_id"], album_key)

    def claim(self, *, now: datetime) -> dict[str, object] | None:
        with self._connect(self._database_url) as connection, connection.transaction():
            row = connection.execute(_CLAIM_SQL, {"now": now, "again": now + _LEASE}).fetchone()
        return dict(row) if row else None

    def settle(self, row: Mapping[str, object], *, state: str, message: str | None = None,
               page: Mapping[str, object] | None = None) -> None:
        with self._connect(self._database_url) as connection, connection.transaction():
            if connection.execute(_SETTLE_SQL, {**row, "state": state, "message": message, "page": page and json.dumps(page)}).rowcount:
                finish_question(connection, row["run_id"], row["album_key"])

    def put_back(self, row: Mapping[str, object], *, at: datetime) -> None:
        with self._connect(self._database_url) as connection:
            connection.execute(_LATER_SQL, {**row, "at": at})
