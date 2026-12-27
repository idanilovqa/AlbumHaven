"""An artist or album someone opens is brought up to date from Last.fm: its artists' pages, and the album's songs that
no page lists, go to the front of the queue. The page shows what is stored meanwhile and the new numbers on arrival."""
from __future__ import annotations

from typing import Any

from music_app.services import lastfm_catalogue_store as store
from music_app.services.lastfm_catalogue_refresh import (
    FRESH_SECONDS, PLAYED_PRIORITY, REASONS, REFRESH_JOB_KIND, SONG_JOB_KIND, catalogue_refresh_enabled)
from music_app.services.library_inventory_postgres import local_inventory_identity_key

# A compilation asks for the artists of its first songs, not for hundreds.
ALBUM_ARTISTS = 10


def note_visit(config: Any, library_id: int, *, artist: str = "", album_id: int = 0) -> int:
    """How many artists' pages this visit asks for; none for one read within the last hour."""
    if not catalogue_refresh_enabled(config):
        return 0
    from psycopg.errors import LockNotAvailable

    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url, enqueue

    with leased_connection(database_url(config)) as connection:
        artists = (store.album_artists(connection, library_id, album_id, ALBUM_ARTISTS) if album_id
                   else store.artist_of_key(connection, library_id, local_inventory_identity_key(artist)))
        pages = store.not_fully_read_since(connection, store.pages_of_artists(connection, artists), FRESH_SECONDS)
        connection.execute("set local lock_timeout = '200ms'")
        try:
            if pages:
                store.set_reason(connection, "played", pages, *REASONS["played"], replace=False)
            songs = album_id and store.hurry_songs(connection, library_id, album_id, FRESH_SECONDS)
        except LockNotAvailable:
            # The worker is storing these very numbers now.
            connection.rollback()
            return 0
        connection.commit()
    for page_id in pages:
        enqueue(config, REFRESH_JOB_KIND, dedupe_key=str(page_id), payload={"page_id": page_id},
                priority=PLAYED_PRIORITY)
    if songs:
        # After the pages, which may list the songs by now.
        enqueue(config, SONG_JOB_KIND, dedupe_key="all", priority=PLAYED_PRIORITY + 1)
    return len(pages)
