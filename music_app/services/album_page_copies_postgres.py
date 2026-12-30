"""The track lists Claude copied from pages our own reader opened (migration 0520): a few rows an album, by key."""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.postgres_connections import pooled_connection

_READ_SQL = """
    select url, page_hash, answer, model from library.album_page_copies
    where library_id = %(library_id)s and album_key = %(album_key)s
"""
_KEEP_SQL = """
    insert into library.album_page_copies (library_id, album_key, url, page_hash, answer, model, asked_at)
    values (%(library_id)s, %(album_key)s, %(url)s, %(page_hash)s, %(answer)s::jsonb, %(model)s, %(now)s)
    on conflict (library_id, album_key, md5(url)) do update
    set page_hash = excluded.page_hash, answer = excluded.answer, model = excluded.model, asked_at = excluded.asked_at
"""


class AlbumPageCopyStore:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect

    def copies(self, *, library_id: int, album_key: str) -> list[dict[str, object]]:
        """Every page asked about for the album: {url, page_hash, answer, model}."""
        with self._connect(self._database_url) as connection:
            return [dict(row) for row in connection.execute(_READ_SQL, {"library_id": library_id, "album_key": album_key}).fetchall()]

    def keep(self, *, library_id: int, album_key: str, url: str, page_hash: str, answer: Mapping[str, object] | None, model: str,
             now: datetime) -> None:
        with self._connect(self._database_url) as connection:
            connection.execute(_KEEP_SQL, {"library_id": library_id, "album_key": album_key, "url": url, "page_hash": page_hash,
                                           "answer": answer and json.dumps(answer), "model": model[:128], "now": now})
