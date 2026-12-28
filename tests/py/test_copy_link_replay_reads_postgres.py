"""A changed album's copy links (copy_folder_links.COPY_LINK_CTES) read the songs of the albums that can link, never
those of every album of the artist."""
from __future__ import annotations

import json

import pytest

from music_app.services import copy_folder_links as links
from tests.e2e.support import isolatedPostgres
from tests.py.test_copy_folder_links_live import _album
from tests.py.test_copy_link_pairing_postgres import _LIBRARY_SQL, _work
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_STATEMENT = f"with {links.COPY_LINK_CTES} select id from copy_linked"
@pytest.fixture
def artist_of_many(watcher_repair_inventory):  # noqa: F811
    """Adds albums of 12 songs of their own by one artist, straight into the tables."""
    fixture = watcher_repair_inventory
    fixture.seed(*_album(fixture, "Changed", "Changed Album", artist="Busy Artist"))

    def add(first, last):
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            connection.execute("""with added as (
                insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
                select library_id, artist_id, 'busy artist::own ' || n, 'Own ' || n, '{}'::jsonb
                from library.local_albums, generate_series(%s::integer, %s::integer) n where title = 'Changed Album'
                returning id, library_id, artist_id, title), songs as (
                insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number, disc_number, duration_seconds)
                select library_id, id, artist_id, 'own-' || id || '-' || t, title || ' song ' || t, t, 1, 100 + t
                from added, generate_series(1, 12) t returning id, track_key)
                insert into library.local_track_files (track_id, library_root_id, private_path, relative_path)
                select songs.id, (select min(id) from library.library_roots), 'Z:/Own/' || track_key || '/song.flac', track_key || '/song.flac'
                from songs""", (first, last))
        isolatedPostgres.settle_maintenance(fixture.setup_url)

    return fixture, add


def test_live_the_artists_other_albums_are_counted_not_read(artist_of_many):
    """Also when the changed album's songs all had another title and number before: each is looked up by index."""
    fixture, add = artist_of_many
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        renamed = connection.execute("""update library.local_tracks set title = title || ' (Live)', track_number = track_number + 10
            where album_id = (select id from library.local_albums where title = 'Changed Album')""").rowcount
        assert connection.execute(
            "select count(*) as songs from library.copy_link_before where track_id > 0").fetchone()["songs"] == renamed > 0

    def rows():
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            library_id = connection.execute(_LIBRARY_SQL).fetchone()["id"]
            changed = connection.execute("select id from library.local_albums where title = 'Changed Album'").fetchone()["id"]
            with connection.transaction(force_rollback=True):
                document = next(iter(connection.execute(
                    "explain (analyze, timing off, format json) " + _STATEMENT,
                    {"library_id": library_id, "copy_album_ids": [changed]}).fetchone().values()))
            return _work((json.loads(document) if isinstance(document, str) else document)[0]["Plan"])[0]

    add(1, 40)
    small = rows()
    add(41, 400)
    large = rows()
    per_album = (large - small) / 360
    print(f"plan rows for one changed album at 40 and 400 albums of its artist: {small:.0f}, {large:.0f}; {per_album:.1f} an album")
    # Each of the artist's albums: its row through a few steps and at most 3 of its 12 songs with their files.
    assert per_album <= 30
