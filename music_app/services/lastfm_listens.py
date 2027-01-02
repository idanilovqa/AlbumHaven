"""Everyone's listens on Last.fm for the album cards and artist headers a gallery shows, read by key.

A read of its own: the gallery's queries and its shared, cached answers never carry a number that changes daily."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from music_app.services.lastfm_catalogue_refresh import catalogue_refresh_enabled
from music_app.services.library_inventory_postgres import local_inventory_identity_key

# More than a screen with its overscan shows; a longer list is asked for in parts.
MOST_KEYS = 100


def read_gallery_listens(config: Any, library_id: int, album_ids: Sequence[int],
                         artists: Sequence[str]) -> dict[str, Any]:
    """`albums` by album id and `artists` by the name asked for, each {plays, estimated}, an artist
    also `pages`: the names its plays are read from on Last.fm, the most played first; one without a stored
    number is left out: unknown, never zero. `available` is false on a server that reads nothing from Last.fm."""
    if not catalogue_refresh_enabled(config):
        return {"available": False, "albums": {}, "artists": {}}
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    names = {name: local_inventory_identity_key(name) for name in artists}
    with leased_connection(database_url(config)) as connection:
        rows = connection.execute(
            """select 'album' as kind, album.id::text as key, everyone.plays, everyone.estimated, null::text[] as pages
               from unnest(%(album_ids)s::bigint[]) as asked(id)
               join library.local_albums album on album.id = asked.id and album.library_id = %(library_id)s
               join integration.lastfm_popularity everyone on everyone.kind = 'album' and everyone.local_id = album.id
               union all
               select 'artist', artist.artist_key, everyone.plays, everyone.estimated,
                      array(select page.name from integration.lastfm_artist_page_links link
                            join integration.lastfm_artist_pages page on page.id = link.page_id
                            where link.artist_id = artist.id and link.counted and not page.missing
                            order by page.plays desc nulls last, page.name)
               from unnest(%(artist_keys)s::text[]) as asked(artist_key)
               join library.local_artists artist
                 on artist.library_id = %(library_id)s and artist.artist_key = asked.artist_key
               join integration.lastfm_popularity everyone
                 on everyone.kind = 'artist' and everyone.local_id = artist.id""",
            {"album_ids": sorted(set(album_ids)), "library_id": library_id,
             "artist_keys": sorted(set(names.values()))}).fetchall()
    found = {(row["kind"], row["key"]): {"plays": row["plays"], "estimated": row["estimated"],
                                         **({"pages": row["pages"]} if row["kind"] == "artist" else {})} for row in rows}
    return {
        "available": True,
        "albums": {str(album_id): found["album", str(album_id)] for album_id in album_ids
                   if ("album", str(album_id)) in found},
        "artists": {name: found["artist", key] for name, key in names.items() if ("artist", key) in found},
    }
