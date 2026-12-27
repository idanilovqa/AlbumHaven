"""Looks up, one song at a time, the library songs that no list of their artist's Last.fm pages holds: a list is read
only as far as its most played songs, and some songs stand there under another artist or spelling (lastfm_song_search).
A song Last.fm does not have is known to have no plays, and is asked for again a month later."""
from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

from music_app.services import lastfm_catalogue as lastfm
from music_app.services import lastfm_catalogue_refresh as refresh
from music_app.services import lastfm_catalogue_store as store
from music_app.services import lastfm_history_store as history_store
from music_app.services.lastfm import LastfmError
from music_app.services.lastfm_popularity import recalculate_artist
from music_app.services.lastfm_song_search import RemoteSong, find_song

# One run's time, and the most songs it takes; in the web process one song.
RUN_SECONDS = 60
RUN_SONGS = 200
FOUND_AGAIN_SECONDS = 7 * refresh.DAY
MISSING_AGAIN_SECONDS = 30 * refresh.DAY


def run_song_lookup_job(context) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue

    if not refresh.catalogue_refresh_enabled(context.config):
        return
    in_web = refresh.in_web_process(context.config)
    started = time.monotonic()
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        if refresh.is_held(store.refresh_hold(connection), context.config):
            return
        due = store.due_songs(connection, 1 if in_web else RUN_SONGS)
        of_artist: dict[int | None, list[dict[str, Any]]] = defaultdict(list)
        for song in due:
            of_artist[song["artist_id"]].append(song)
        try:
            for artist_id, songs in of_artist.items():
                if time.monotonic() - started >= RUN_SECONDS:
                    break
                _look_up_artist(context, connection, artist_id, songs, started + RUN_SECONDS)
        except refresh.RefreshPaused:
            due = []
    if due and not in_web:
        enqueue(context.config, refresh.SONG_JOB_KIND, dedupe_key="all", priority=refresh.SONG_PRIORITY)


def _look_up_artist(context, connection: Any, artist_id: int | None, songs: list[dict[str, Any]], until: float) -> None:
    """Looks up songs of one artist and counts its plays anew; also when the run ends among them, for an answer that is
    stored is not asked for again soon."""
    read: dict[int, Any] = {}
    try:
        for song in songs:
            if time.monotonic() >= until:
                break
            _look_up(context, connection, song, read)
    finally:
        # A failed or stopped run leaves its transaction open, or broken.
        connection.rollback()
        if artist_id is not None:
            try:
                recalculate_artist(connection, artist_id)
                connection.commit()
            except Exception:
                connection.rollback()
                context.logger.exception("The Last.fm numbers of artist %s could not be counted.", artist_id)


def _look_up(context, connection: Any, song: dict[str, Any], read_songs: dict[int, Any]) -> None:
    """Stores what Last.fm has now for the song; an answer that fails leaves the old one and is asked for again."""
    from music_app.worker.runner import JobStopped

    def read(artist: str, title: str) -> RemoteSong | None:
        return refresh.request(context, connection, lastfm.get_song, artist, title)

    def search(words: str, artist: str) -> list[RemoteSong]:
        return refresh.request(context, connection, lastfm.search_songs, words, artist)

    try:
        # The page found before is asked first: one request.
        found = read(song["artist"], song["title"]) if song["title"] else None
        if found is None:
            if not read_songs and song["artist_id"] is not None:
                songs, _artists = history_store.read_songs(connection, song["library_id"], [song["artist_id"]])
                read_songs.update({local.id: local for local in songs})
            if (local := read_songs.get(song["track_id"])) is not None:
                found = find_song(local.artists, (local.title, local.tag_title), read, search)
    except (refresh.RefreshPaused, JobStopped):
        raise
    except Exception as error:
        # Whatever it was, this song waits, so that it does not hold up those behind it.
        connection.rollback()
        if isinstance(error, LastfmError):
            context.logger.warning("Last.fm could not look a song up: %s", error.error_kind or "error")
        else:
            context.logger.exception("The lookup of song %s failed.", song["track_id"])
        store.postpone_song(connection, song["track_id"], refresh.RETRY_SECONDS)
    else:
        store.save_song(connection, song["track_id"], found, FOUND_AGAIN_SECONDS if found else MISSING_AGAIN_SECONDS)
    connection.commit()
