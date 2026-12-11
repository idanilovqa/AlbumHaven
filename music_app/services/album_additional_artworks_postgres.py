"""Postgres authority for user-chosen additional album artboxes (slot 1 only), up to three ordered covers."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from music_app.services.postgres_connections import pooled_connection as _pooled_connection


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
ADDITIONAL_ARTWORK_SLOTS = frozenset({1})
# Owner 2026-12-11: each artbox holds up to three ordered covers, like the album cover.
MAX_ARTBOX_COVERS = 3
_SOURCE_KINDS = frozenset({"local", "remote"})


class AlbumAdditionalArtworkRepository:
    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        # Requests lease the shared pool; ``connect`` is a test's own connection.
        self._connect = connect

    def list_for_album(self, *, album_id: int) -> list[dict[str, object]]:
        with self._connect_to_database() as connection:
            rows = connection.execute(_LIST_SQL, {"album_id": album_id}).fetchall()
        return [artwork_payload(row) for row in rows]

    def save(
        self,
        *,
        album_id: int,
        slot: int,
        covers: Sequence[Mapping[str, object]],
        account_id: int | None,
        prepare: Callable[[Any], object] | None = None,
        commit_guard: Callable[[Callable[[], object]], object] | None = None,
    ) -> list[dict[str, object]]:
        """Replace the artbox's ordered covers: each a source_kind with its cover_path or remote_url."""
        if slot not in ADDITIONAL_ARTWORK_SLOTS:
            raise ValueError("Only one additional artbox is allowed")
        if not 1 <= len(covers) <= MAX_ARTBOX_COVERS:
            raise ValueError("Select up to three covers")
        rows = [_cover_row(cover) for cover in covers]
        if len({(row["source_kind"], row["cover_path"], row["remote_url"]) for row in rows}) != len(rows):
            raise ValueError("Select up to three distinct covers")
        with self._connect_to_database() as connection:
            if prepare is not None:
                prepare(connection)
            connection.execute(_DELETE_SQL, {"album_id": album_id, "slot": slot})
            for position, row in enumerate(rows, start=1):
                connection.execute(_INSERT_SQL, {
                    **row, "album_id": album_id, "slot": slot, "position": position, "account_id": account_id,
                })
            saved = connection.execute(_LIST_SQL, {"album_id": album_id}).fetchall()
            if commit_guard is not None:
                commit_guard(connection.commit)
            else:
                connection.commit()
        return [artwork_payload(row) for row in saved]

    def remove(self, *, album_id: int, slot: int) -> list[dict[str, object]]:
        with self._connect_to_database() as connection:
            with connection.transaction():
                connection.execute(_DELETE_SQL, {"album_id": album_id, "slot": slot})
                rows = connection.execute(_LIST_SQL, {"album_id": album_id}).fetchall()
        return [artwork_payload(row) for row in rows]

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for additional artworks.")
        if self._connect is None:
            return _pooled_connection(self._database_url, workload="default")
        return self._connect(self._database_url)


def _cover_row(cover: Mapping[str, object]) -> dict[str, object]:
    source_kind = str(cover.get("source_kind") or "")
    if source_kind not in _SOURCE_KINDS:
        raise ValueError("Unsupported artwork source")
    return {
        "source_kind": source_kind,
        "cover_path": cover.get("cover_path") if source_kind == "local" else None,
        "remote_url": cover.get("remote_url") if source_kind == "remote" else None,
    }


def artwork_payload(row: Mapping[str, object]) -> dict[str, object]:
    """Client contract: one entry per cover of an extra artbox, in order, shaped like an album cover source."""
    source_kind = str(row.get("source_kind") or "")
    payload: dict[str, object] = {
        "slot": int(row.get("slot") or 0), "position": int(row.get("position") or 1), "source_kind": source_kind,
    }
    if source_kind == "local":
        payload["cover_path"] = str(row.get("cover_path") or "")
    else:
        payload["remote_cover_url"] = str(row.get("remote_url") or "")
    return payload


_LIST_SQL = """
select slot, position, source_kind, cover_path, remote_url
from library.local_album_additional_artworks
where album_id = %(album_id)s
order by slot, position
"""

_INSERT_SQL = """
insert into library.local_album_additional_artworks
  (album_id, slot, position, source_kind, cover_path, remote_url, selected_by_account_id, selected_at)
values
  (%(album_id)s, %(slot)s, %(position)s, %(source_kind)s, %(cover_path)s, %(remote_url)s, %(account_id)s, now())
"""

_DELETE_SQL = """
delete from library.local_album_additional_artworks
where album_id = %(album_id)s and slot = %(slot)s
"""
