"""Configured roots that overlap another root by folder identity (design 2026-12-08, section 6; migration 0360).

A root saved before the identity check existed may be another root's folder, or nest in it, under another path
(``\\\\nas\\music`` and ``M:\\``). After an update and after each settings save, the configured root folders are
statted once (a handful of stats) and the result is stored. The later root of each overlapping pair is held: it is
neither scanned nor watched until the roots are fixed, its rows stay as they are (shown as aliases, never deleted
or re-rooted), and Library Settings shows an alert for it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import AbstractContextManager
from typing import Any

from music_app.services.library_roots import overlapping_library_roots

_BOOTSTRAP_LIBRARY = """
    select library.libraries.id as library_id
    from app.bootstrap_owners
    join library.libraries
      on library.libraries.owner_account_id = app.bootstrap_owners.account_id
     and library.libraries.name = 'Local Library'
     and library.libraries.library_kind = 'local'
    where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
    limit 1
"""

# Replace the stored overlaps with what the stat found, in one statement.
_STORE_SQL = f"""
    with bootstrap_context as materialized ({_BOOTSTRAP_LIBRARY}),
    found as (
      select * from jsonb_to_recordset(%(overlaps)s::jsonb)
        as found(root_id text, root_path text, overlaps_root_id text, overlaps_root_path text)
    ),
    cleared as (
      delete from library.library_root_overlaps stored
      using bootstrap_context
      where stored.library_id = bootstrap_context.library_id
        and stored.root_id not in (select root_id from found)
    )
    insert into library.library_root_overlaps
      (library_id, root_id, root_path, overlaps_root_id, overlaps_root_path, detected_at)
    select bootstrap_context.library_id, found.root_id, found.root_path, found.overlaps_root_id,
           found.overlaps_root_path, now()
    from bootstrap_context cross join found
    on conflict (library_id, root_id) do update
      set root_path = excluded.root_path,
          overlaps_root_id = excluded.overlaps_root_id,
          overlaps_root_path = excluded.overlaps_root_path
"""

_LOAD_SQL = f"""
    with bootstrap_context as materialized ({_BOOTSTRAP_LIBRARY})
    select stored.root_id, stored.root_path, stored.overlaps_root_id, stored.overlaps_root_path
    from library.library_root_overlaps stored
    join bootstrap_context on bootstrap_context.library_id = stored.library_id
    order by stored.root_id
"""

Connect = Callable[[], AbstractContextManager[Any]]


def _connect_for(config: Mapping[str, object], connect: Connect | None) -> Connect | None:
    if connect is not None:
        return connect
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url:
        return None
    from music_app.services.postgres_connections import pooled_connection

    return lambda: pooled_connection(database_url)


def _row(raw: object) -> dict[str, str]:
    fields = ("root_id", "root_path", "overlaps_root_id", "overlaps_root_path")
    if isinstance(raw, Mapping):
        return {field: str(raw[field]) for field in fields}
    return {field: str(getattr(raw, field)) for field in fields}


def refresh_root_overlaps(
    config: Mapping[str, object],
    roots: Iterable[Mapping[str, object]],
    *,
    connect: Connect | None = None,
) -> list[dict[str, str]]:
    """Stat the configured root folders, store the overlaps found, and return them (later root first)."""
    found = [
        {
            "root_id": str(later.get("id") or ""), "root_path": str(later.get("path") or ""),
            "overlaps_root_id": str(earlier.get("id") or ""), "overlaps_root_path": str(earlier.get("path") or ""),
        }
        for later, earlier in overlapping_library_roots([dict(root) for root in roots])
    ]
    open_connection = _connect_for(config, connect)
    if open_connection is not None:
        with open_connection() as connection:
            connection.execute(_STORE_SQL, {"overlaps": json.dumps(found)})
            connection.commit()
    return found


def load_root_overlaps(
    config: Mapping[str, object], *, connect: Connect | None = None,
) -> dict[str, dict[str, str]]:
    """The held roots by id: one query, no filesystem call."""
    open_connection = _connect_for(config, connect)
    if open_connection is None:
        return {}
    with open_connection() as connection:
        rows = connection.execute(_LOAD_SQL).fetchall()
    return {row["root_id"]: row for row in map(_row, rows)}


def without_held_roots(
    roots: Iterable[Mapping[str, object]], held: Collection[str],
) -> list[dict[str, object]]:
    return [dict(root) for root in roots if str(root.get("id") or "") not in held]
