"""The albums a manual version link names, read by key from Postgres (audit 2026-12-09, H7).

Marking a version reads only its two albums and the published aliases of their artists' exact names, never the
in-memory library and never the search alias maps (whose folded-name read a planner may answer by scanning
every alias).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import SimpleNamespace

from music_app.services.postgres_connections import leased_connection
from music_app.services.scoped_relation_projection import published_aliases

_ALBUMS_BY_KEY_SQL = """
    select albums.library_id, albums.album_key, albums.metadata ->> 'album_artist' as album_artist,
           albums.metadata -> 'artists' as artists
    from library.local_albums albums
    where albums.library_id = (
        select libraries.id
        from app.bootstrap_owners owners
        join library.libraries libraries
          on libraries.owner_account_id = owners.account_id
         and libraries.name = 'Local Library' and libraries.library_kind = 'local'
        where owners.owner_key = 'local-bootstrap-owner'
        limit 1)
      and albums.album_key = any(%(album_keys)s::text[])
"""


def _connect(database_url: str):
    return leased_connection(database_url)


def load_version_link_albums(
    config: Mapping[str, object], album_keys: Iterable[str],
) -> tuple[dict[str, SimpleNamespace], dict[str, str]]:
    """The stored albums with these keys (their owner and member artists), and the canonical name of each of
    those artists that the published relation projection names an alias."""
    keys = sorted({str(key) for key in album_keys if str(key or "").strip()})
    with _connect(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        # Both reads name their rows by key. On a small library the planner would rather scan the whole tables, so
        # sequential scans stay off to the transaction's end.
        connection.execute("SET LOCAL enable_seqscan = off")
        rows = connection.execute(_ALBUMS_BY_KEY_SQL, {"album_keys": keys}).fetchall()
        albums = {}
        for row in rows:
            artists = row["artists"] if isinstance(row["artists"], list) else []
            albums[str(row["album_key"])] = SimpleNamespace(
                album_artist=str(row["album_artist"] or ""), artists=[str(name) for name in artists],
            )
        names = {name for album in albums.values() for name in (album.album_artist, *album.artists) if name.strip()}
        aliases = published_aliases(connection, rows[0]["library_id"], names) if rows else {}
    return albums, {str(alias): str(canonical) for alias, canonical in aliases.items() if canonical}
