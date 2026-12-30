"""PostgreSQL store of the kept lists of album pages (migrations 0509, 0510 and 0793). Every read of an album is by key."""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from music_app.services.album_page_lists import address_of
from music_app.services.postgres_connections import pooled_connection

_STATE_SQL = """
    insert into integration.album_page_lists as lists (site, state) values (%(site)s, %(state)s)
    on conflict (site) do update set state = excluded.state, refusals = least(lists.refusals, 1), rests_until = null, updated_at = now()
"""
# Hours, a day, three days; the refusal after that leaves the site out until the server's owner has it tried again.
_TURNED_AWAY_SQL = """
    update integration.album_page_lists
    set refusals = least(refusals + 1, 4), state = case when refusals < 3 then 'loaded' else 'refused' end, updated_at = now(),
        rests_until = now() + case refusals when 0 then interval '6 hours' when 1 then interval '1 day' when 2 then interval '3 days' end
    where site = %(site)s
    returning extract(epoch from rests_until - now())::double precision as rests
"""
_WHOLE_SQL = """
    select site, state, refusals, case when rests_until > now() then extract(epoch from rests_until - now())::double precision end as rests
    from integration.album_page_lists where state = 'loaded' or state = 'refused' and files_total > 0 and files_read >= files_total order by site
"""
# The next refusal counts as its second. Only the albums that the site was not asked about go through their steps again.
_TRY_AGAIN_SQL = """
    with opened as (
      update integration.album_page_lists set state = 'loaded', refusals = 1, rests_until = null, updated_at = now()
      where site = %(site)s and state = 'refused' and files_total > 0 and files_read >= files_total returning site
    ), due as (
      update library.research_queue queue set compared_at = null, next_attempt_at = least(queue.next_attempt_at, now())
      from library.album_research_states states
      where exists (select 1 from opened) and queue.subject_kind = 'album' and queue.priority = 1 and queue.compared_at is not null
        and states.library_id = queue.library_id and states.album_key = queue.album_key and states.research_group = 1
        and states.free_signature is not null and not states.free_steps @> array['page_lists']
    )
    select count(*) as sites from opened
"""
# No turn is given while a list's site rests, or after it was left out with a whole list.
_TAKE_TURN_SQL = """
    with listed as (
      select state = 'refused' and files_total > 0 and files_read >= files_total as is_out, coalesce(rests_until > now(), false) as rests
      from integration.album_page_lists where site = %(listed)s
    ), turn as (
      insert into integration.site_request_times as times (site, next_at)
      select %(site)s, clock_timestamp() + %(seconds)s * interval '1 second' where not exists (select 1 from listed where is_out or rests)
      on conflict (site) do update set next_at = greatest(times.next_at, clock_timestamp()) + %(seconds)s * interval '1 second'
      returning next_at
    )
    select coalesce((select is_out from listed), false) as is_out,
           (select greatest(extract(epoch from next_at - clock_timestamp())::double precision - %(seconds)s, 0) from turn) as wait
"""
_FORGET_TURNS_SQL = """
    delete from integration.site_request_times where site in (
      select site from integration.site_request_times where next_at < now() - interval '1 day' order by next_at limit 20 for update skip locked)
"""
_NOBODY_WAITS_SQL = "update library.research_queue set next_attempt_at = least(next_attempt_at, now()) where waits_for = 'page_lists'"
_ADDRESSES_SQL = """
    select pages.slug, pages.page_number as number, pages.release_year
    from integration.album_page_addresses pages
    where pages.site = %(site)s and pages.name_key = any(%(keys)s::bigint[])
    order by abs(pages.release_year - %(year)s::integer) nulls last, pages.page_number limit %(limit)s
"""
_SAVE_FILE_SQL = """
    insert into integration.album_page_addresses as pages (site, page_number, name_key, release_year, slug)
    select %(site)s, (page ->> 'number')::bigint, (page ->> 'key')::bigint, (page ->> 'year')::smallint, page ->> 'slug'
    from jsonb_array_elements(%(pages)s::jsonb) listed(page)
    on conflict (site, page_number) do update
    set name_key = excluded.name_key, release_year = excluded.release_year, slug = excluded.slug
    where pages.slug <> excluded.slug or pages.name_key <> excluded.name_key
"""
_FILE_READ_SQL = """
    insert into integration.album_page_list_files as files (site, address, changed, addresses)
    values (%(site)s, %(address)s, %(changed)s, %(count)s)
    on conflict (site, address) do update set changed = excluded.changed, addresses = excluded.addresses, read_at = now()
"""
# Every open album has one more place to be looked for, before it is asked about.
_LOOK_AGAIN_SQL = """
    update library.research_queue
    set compared_at = null, next_attempt_at = case when waits_for = 'page_lists' then least(next_attempt_at, now()) else next_attempt_at end
    where subject_kind = 'album' and priority = 1 and (compared_at is not null and %(gained)s or waits_for = 'page_lists')
"""
# Its addresses are new to them, so this one step is made again.
_LIST_STEP_AGAIN_SQL = """
    update library.album_research_states set free_steps = array_remove(free_steps, 'page_lists')
    where %(gained)s and research_group = 1 and free_steps @> array['page_lists']
"""


class AlbumPageListStore:
    def __init__(self, database_url: str, *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = database_url
        self._connect = connect or (lambda url: pooled_connection(url, workload="background"))

    def _write(self, *statements: tuple[str, Mapping[str, object]]) -> None:
        with self._connect(self._database_url) as connection, connection.transaction():
            for sql, params in statements:
                connection.execute(sql, params)

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        with self._connect(self._database_url) as connection:
            return [dict(row) for row in connection.execute(sql, params).fetchall()]

    def loaded_lists(self) -> list[str]:
        return [str(row["site"]) for row in self._rows("select site from integration.album_page_lists where state = 'loaded' order by site", {})]

    def whole_lists(self) -> list[dict[str, object]]:
        """The lists an album can be looked up in: {site, state, refusals, rests}, ``rests`` in seconds while the site is left alone."""
        return self._rows(_WHOLE_SQL, {})

    def turned_away(self, site: str) -> float | None:
        """The site did not let this program in: for how many seconds it is left alone now. None: until ``try_again``."""
        with self._connect(self._database_url) as connection, connection.transaction():
            rests = connection.execute(_TURNED_AWAY_SQL, {"site": site}).fetchone()["rests"]
            if rests is None:
                connection.execute(_NOBODY_WAITS_SQL)
        return rests

    def take_turn(self, site: str, listed: str | None, seconds: float) -> float | None:
        """One turn at a site, in one line for every program on this database: in how many seconds it comes, the next one ``seconds``
        after it. ``listed``: the site's name among the lists. None while that site rests, endless where it is left out."""
        with self._connect(self._database_url) as connection, connection.transaction():
            row = connection.execute(_TAKE_TURN_SQL, {"site": site, "listed": listed, "seconds": seconds}).fetchone()
            connection.execute(_FORGET_TURNS_SQL)
        return math.inf if row["is_out"] else row["wait"]

    def let_in(self, site: str) -> None:
        self._write(("update integration.album_page_lists set refusals = 0, rests_until = null, updated_at = now() where site = %(site)s", {"site": site}))

    def try_again(self, site: str) -> bool:
        """The server's owner has a site that stayed left out asked once more; whether there was one."""
        with self._connect(self._database_url) as connection, connection.transaction():
            return bool(connection.execute(_TRY_AGAIN_SQL, {"site": site}).fetchone()["sites"])

    def listed_addresses(self, site: str, keys: Sequence[int], year: object, limit: int) -> list[str]:
        """The pages under any of ``keys``, those of the album's year first."""
        rows = self._rows(_ADDRESSES_SQL, {"site": site, "keys": list(keys), "year": year, "limit": limit}) if keys else []
        return [address_of(site, str(row["slug"]), int(row["number"])) for row in rows]

    def leave_out(self, site: str, state: str = "refused") -> None:
        """``refused``: the site turned this program away; ``off``: the server's owner does without it. No album waits for it."""
        self._write((_STATE_SQL, {"site": site, "state": state}), (_NOBODY_WAITS_SQL, {}))

    def start_list(self, site: str) -> None:
        self._write((_STATE_SQL, {"site": site, "state": "loading"}))

    def list_files(self, site: str) -> dict[str, str | None]:
        return {str(row["address"]): row["changed"] for row in self._rows(
            "select address, changed from integration.album_page_list_files where site = %(site)s", {"site": site})}

    def list_progress(self, site: str, *, total: int, read: int) -> None:
        self._write(("update integration.album_page_lists set files_total = %(total)s, files_read = %(read)s, updated_at = now()"
                     " where site = %(site)s", {"site": site, "total": total, "read": read}))

    def save_list_file(self, site: str, address: str, changed: str | None, pages: Sequence[Mapping[str, object]]) -> None:
        self._write((_SAVE_FILE_SQL, {"site": site, "pages": json.dumps(pages)}),
                    (_FILE_READ_SQL, {"site": site, "address": address, "changed": changed, "count": len(pages)}))

    def finish_list(self, site: str, *, gained: bool = True) -> None:
        """``gained``: it holds addresses that no album was looked up in yet; only then are they all looked up again."""
        self._write((_STATE_SQL, {"site": site, "state": "loaded"}), (_LIST_STEP_AGAIN_SQL, {"gained": gained}), (_LOOK_AGAIN_SQL, {"gained": gained}))


__all__ = ["AlbumPageListStore"]
