"""Artist families of the generated test libraries: links made by hand, the family source that needs no provider."""
from __future__ import annotations

from collections.abc import Iterable, Sequence


def link_artist_families(database_url: str, families: Iterable[Sequence[str]]) -> None:
    """Links every artist of each family to each of its others, both ways."""
    import psycopg

    from music_app.services.library_inventory_postgres import local_inventory_identity_key

    with psycopg.connect(database_url) as connection:
        for family in families:
            keys = list(dict.fromkeys(map(local_inventory_identity_key, family)))
            linked = connection.execute(
                """
                insert into library.local_artist_family_links
                  (library_id, artist_id, related_artist_id, source_family)
                select artist.library_id, artist.id, related.id, 'manual'
                from library.local_artists artist
                join library.local_artists related
                  on related.library_id = artist.library_id and related.id <> artist.id
                where artist.artist_key = any(%(keys)s) and related.artist_key = any(%(keys)s)
                """,
                {"keys": keys},
            ).rowcount
            if linked != len(keys) * (len(keys) - 1):
                raise RuntimeError(f"The generated library does not hold each artist of the family {keys!r} once.")
