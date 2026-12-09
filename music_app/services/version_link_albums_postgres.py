"""The albums a manual version link names, read by key from Postgres (audit 2026-12-09, H7).

Marking a version reads only its two albums and the aliases of their artists, never the in-memory library.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import SimpleNamespace

from music_app.services.library_browse_postgres import load_keyed_alias_maps
from music_app.services.postgres_connections import leased_connection
from music_app.services.search_alias_maps import include_alias_names

_ALBUMS_BY_KEY_SQL = """
    select albums.album_key, albums.metadata ->> 'album_artist' as album_artist,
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
) -> tuple[dict[str, SimpleNamespace], dict[str, object]]:
    """The stored albums with these keys (their owner and member artists), and the aliases of those artists."""
    keys = sorted({str(key) for key in album_keys if str(key or "").strip()})
    with _connect(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        albums = {}
        for row in connection.execute(_ALBUMS_BY_KEY_SQL, {"album_keys": keys}).fetchall():
            row = row if isinstance(row, Mapping) else dict(zip(("album_key", "album_artist", "artists"), row))
            artists = row["artists"] if isinstance(row["artists"], list) else []
            albums[str(row["album_key"])] = SimpleNamespace(
                album_artist=str(row["album_artist"] or ""), artists=[str(name) for name in artists],
            )
        alias_maps = load_keyed_alias_maps(connection)
        include_alias_names(alias_maps, {
            name for album in albums.values() for name in (album.album_artist, *album.artists) if name.strip()
        })
    return albums, dict(alias_maps.get("alias_to_canonical") or {})
