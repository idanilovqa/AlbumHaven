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
from music_app.services import lastfm_composers as composers
from music_app.services import lastfm_history_store as history_store
from music_app.services.lastfm import LastfmError
from music_app.services.lastfm_popularity import recalculate_artist
from music_app.services.lastfm_song_search import (RemoteSong, find_by_album, find_song, is_placeholder_title,
                                                    names_in_path)
from music_app.services.song_identity import stands_for_many
from music_app.services.song_names import artist_key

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
    searched: dict[tuple[str, str], list[RemoteSong]] = {}
    try:
        for song in songs:
            if time.monotonic() >= until:
                break
            _look_up(context, connection, song, read, searched)
    finally:
        # A failed or stopped run leaves its transaction open, or broken.
        connection.rollback()
        if artist_id is not None:
            try:
                recalculate_artist(connection, artist_id)
                connection.commit()
            except Exception:
                connection.rollback()
                context.logger.exception("The plays of artist %s could not be counted anew.", artist_id)
                context.logger.exception("The Last.fm numbers of artist %s could not be counted.", artist_id)


def _look_up(context, connection: Any, song: dict[str, Any], read_songs: dict[int, Any],
             searched: dict[tuple[str, str], list[RemoteSong]]) -> None:
    """Stores what Last.fm has now for the song; an answer that fails leaves the old one and is asked for again.
    `searched` keeps the run's searches: the songs of one album ask for the same titles."""
    from music_app.worker.runner import JobStopped

    by_composer, guessed = song["names"] is not None, False

    def read(artist: str, title: str) -> RemoteSong | None:
        return refresh.request(context, connection, lastfm.get_song, artist, title)

    def search(words: str, artist: str) -> list[RemoteSong]:
        if (words, artist) not in searched:
            searched[words, artist] = refresh.request(context, connection, lastfm.search_songs, words, artist)
        return searched[words, artist]

    try:
        # The page found before is asked first: one request.
        found = read(song["artist"], song["title"]) if song["title"] else None
        if found is None:
            if not read_songs and song["artist_id"] is not None:
                songs, _artists = history_store.read_songs(connection, song["library_id"], [song["artist_id"]])
                read_songs.update({local.id: local for local in songs})
            local = read_songs.get(song["track_id"])
            if local is not None and by_composer:
                found = _find_under_composers(context, connection, local, song["names"], read, search)
            elif local is not None:
                # A file without an artist waits for the library to learn its name.
                known = [name for name in local.artists if not store.is_placeholder(name)]
                artists = [name for name in known if not stands_for_many(name)]
                if artists and not is_placeholder_title(local.title):
                    found = find_song(artists, (local.title, local.tag_title), read, search)
                elif known and not artists:
                    found = _find_by_path(connection, song["track_id"], local.title, read, search)
                    if found is None and local.album_id is not None:
                        found = find_by_album(local.title, [other.title for other in read_songs.values()
                                                            if other.album_id == local.album_id], read, search)
                    guessed = found is not None
    except (refresh.RefreshPaused, JobStopped):
        raise
    except Exception as error:
        # Whatever it was, this song waits, so that it does not hold up those behind it.
        connection.rollback()
        if isinstance(error, LastfmError):
            context.logger.warning("Last.fm could not look a song up: %s", error.error_kind or "error")
        else:
            context.logger.exception("The lookup of song %s failed.", song["track_id"])
        store.postpone_song(connection, song["track_id"], refresh.RETRY_SECONDS, composer=by_composer)
    else:
        store.save_song(connection, song["track_id"], found, FOUND_AGAIN_SECONDS if found else MISSING_AGAIN_SECONDS,
                        composer=by_composer)
        if guessed:
            store.mark_guessed(connection, song["track_id"])
    connection.commit()


def _find_under_composers(context, connection: Any, local: Any, names: list[str], read, search) -> RemoteSong | None:
    """The piece under the composers among the names, after reading the tags of names not known to be one or not."""
    states = composers.composer_states(connection, map(artist_key, names))
    pages = store.page_ids(connection, [name for name in names if states.get(artist_key(name), False) is None])
    for name, page_id in pages.items():
        store.replace_tags(connection, page_id, refresh.request(context, connection, lastfm.get_artist_tags, name))
    if pages:
        states = composers.composer_states(connection, map(artist_key, names))
    known = [name for name in names if states.get(artist_key(name))]
    titles = composers.work_titles(local, known)
    heard = [found for name in known if (found := composers.find_under_composer(name, titles, read, search))]
    return max(heard, key=lambda found: found.plays, default=None)


def _find_by_path(connection: Any, track_id: int, title: str, read, search) -> RemoteSong | None:
    """The song of a file credited only to several artists, under the names its title and then its file's own name and
    folders give, the best first: "Track01" in "Artist - Song.mp3" is that song."""
    *folders, file = store.path_of(connection, track_id).replace("\\", "/").split("/")
    written_names = [name for name in (title, file.rpartition(".")[0] or file)
                     if name and not is_placeholder_title(name)]
    for name in dict.fromkeys(written_names):
        for artist, titles, written in names_in_path(name, folders[:0:-1]):
            if not stands_for_many(artist) and (written or store.is_library_artist(connection, artist)) and (
                    found := find_song((artist,), titles, read, search)):
                return found
    return None
