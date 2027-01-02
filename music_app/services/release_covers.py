"""Looks up every album the app has met, and stores its card picture before anyone opens Home.

A card must never wait for the site its cover lives on: the Cover Art Archive can take many seconds. One job works
through the albums in small rounds, the listed ones first, and comes back at once while there is more to do.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

from music_app.services import musicbrainz_http
from music_app.services.cover_lookup_runtime import fetch_remote_cover_bytes, remote_cover_card_preview
from music_app.services.cover_provider_runtime import http_get_json
from music_app.services.cover_refresh_provider import AutomaticCoverSearchRun, search_primary_remote_cover
from music_app.services.release_album_facts import SEARCHED_COVER_EDGE, find_covers, is_good_cover
from music_app.services.release_catalog import PostgresReleaseCatalog
from music_app.services.release_cover_choice import loosely_found_cover
from music_app.services.release_feeds import NO_CLAUDE_SOURCES
from music_app.services.release_listen_links import album_links, song_links
from music_app.services.release_met_albums import look_up_album
from music_app.services.release_review_estimates import estimates_client

_LOGGER = logging.getLogger(__name__)
RELEASE_COVERS_JOB_KIND = "releases.covers"
LOOKUPS_PER_ROUND = 24
# "Listen on": a few albums a batch and a minute between batches, for Apple's search allows about twenty questions
# a minute. An album no service has is asked about weekly until it is two months out.
LISTEN_LINKS_PER_BATCH = 6
LISTEN_BATCH_SECONDS = 60.0
LISTEN_AGAIN_DAYS = 60
_LISTEN_BATCH_AT = [float("-inf")]
PICTURES_PER_ROUND = 48
SOURCE_PICTURES_PER_ROUND = 96
AT_ONCE = 12  # the Cover Art Archive answers slowly, so waiting, not work, fills a round
NEXT_ROUND_SECONDS = 5
IDLE_SECONDS = 15 * 60


def store_release_covers(
    config: Mapping[str, object], catalog, met, *, connect=None, checkpoint: Callable[[], None] = lambda: None,
) -> int:
    """One round; returns how many albums it worked on, 0 when nothing waits or no database answers."""
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "AlbumHaven")
    musicbrainz_base = str(config.get("MUSICBRAINZ_BASE_URL") or "https://musicbrainz.org/ws/2").rstrip("/")
    run = AutomaticCoverSearchRun()
    run.disable_spotify(quota_response=False)  # its quota belongs to the library's own covers

    def fetch(url: str) -> bytes | None:
        return fetch_remote_cover_bytes(url, user_agent=user_agent)[0]

    def search(artist: str, title: str):
        return search_primary_remote_cover(
            artist, title, None, None, user_agent, allow_apple_web_fallback=False, has_local_cover=False,
            search_run=run, minimum_cover_edge=SEARCHED_COVER_EDGE)[0]

    def choose(album: Mapping[str, object]) -> tuple[str, str]:
        try:
            return loosely_found_cover(
                album, read=lambda url: http_get_json(url, user_agent, service="deezer", context="loose-album-search"),
                client=None if album["id"] in kept_from_claude else client)
        except Exception as error:  # Claude did not answer: asked again at the album's next lookup
            _LOGGER.warning("A cover could not be judged: %s", type(error).__name__)
            return "", ""

    def store(url: str) -> bool:
        return remote_cover_card_preview(url, config={**config, "MUSICBRAINZ_USER_AGENT": user_agent}, connect=connect)[0] is not None

    def picture(album: Mapping[str, object]) -> tuple[bool, str]:
        if store(album["url"]):
            return True, ""
        # Its site does not answer: another cover already found, else, once, whatever the regular search knows.
        for url in album["others"]:
            if store(url):
                return True, url
        for cover in find_covers(album["artist"], album["title"], fetch=fetch, search=search) if album["untried"] else ():
            if cover["url"] != album["url"] and store(cover["url"]):
                return True, cover["url"]
        return False, ""

    # Each step works on its own thread and returns what to save; saving says whether the album got anywhere.
    def store_album_picture(album: Mapping[str, object]) -> Callable[[], bool]:
        stored, other = picture(album)

        def save() -> bool:
            catalog.save_picture_stored(album["id"], stored=stored, other_url=other)
            return True
        return save

    def store_source_picture(album: Mapping[str, object]) -> Callable[[], bool]:
        shown = next((url for url in album["pictures"]
                      if url.startswith("https://") and is_good_cover(fetch(url)) and store(url)), "")

        def save() -> bool:
            catalog.save_source_picture(album["id"], shown)
            return True
        return save

    def store_shop_picture(link: Mapping[str, object]) -> Callable[[], bool]:
        stored = store(link["url"])

        def save() -> bool:
            catalog.save_shop_picture_stored(link["id"], stored=stored)
            return True
        return save

    def look_up(album: Mapping[str, object]) -> Callable[[], bool]:
        lookup = look_up_album(config, album, fetch=fetch, search=search, choose=choose)

        def save() -> bool:
            met.remember_lookup(album["id"], lookup)
            return not lookup.busy
        return save

    # A review's own picture is known: its album shows it at once, and its cover when that is found (owner, 2027-01-01).
    work = [(store_source_picture, album) for album in catalog.source_pictures_to_try(SOURCE_PICTURES_PER_ROUND)]
    work += [(store_album_picture, album) for album in catalog.pictures_to_store(PICTURES_PER_ROUND)]
    # A lookup takes far longer than a picture: known pictures come first.
    due = met.due(LOOKUPS_PER_ROUND) if len(work) < PICTURES_PER_ROUND else []
    key = str(config.get("ALBUM_HAVEN_ANTHROPIC_API_KEY") or "").strip()
    client = estimates_client(key) if key and any(album.get("needs_cover") for album in due) else None
    kept_from_claude = catalog.albums_reviewed_by(NO_CLAUDE_SOURCES, [album["id"] for album in due]) if client else set()
    work += [(look_up, album) for album in due]

    def find_listen_links(album: Mapping[str, object]) -> Callable[[], bool]:
        """Where the album can be listened to; its songs' pages while no service has the album itself."""
        def read(url: str):
            return http_get_json(url, user_agent, service="apple" if "itunes.apple.com" in url else "deezer", context="listen-links")

        def musicbrainz(path: str):
            return musicbrainz_http.get_json(f"{musicbrainz_base}/{path}", user_agent, context="release-catalog")[0]
        try:
            links = album_links(album, read=read, musicbrainz=musicbrainz)
            tracks = album["tracks"] if isinstance(album.get("tracks"), list) else []
            songs = {} if links else song_links(
                str(album["artist"]), [str(track.get("title") or "") for track in tracks], read=read)
        except Exception as error:  # a service that does not answer is asked again at the next batch
            _LOGGER.warning("Listen links could not be found: %s", type(error).__name__)
            return lambda: False
        released = album.get("release_date")
        # An album long out that no service has is not asked about again.
        again = released is None or released > date.today() - timedelta(days=LISTEN_AGAIN_DAYS)

        def save() -> bool:
            catalog.save_listen_links(album["id"], links, songs, ask_again=again)
            return False  # a batch of these never calls the next round at once: the services allow few questions
        return save

    # The services allow few questions a minute: one small batch, then a pause.
    if time.monotonic() - _LISTEN_BATCH_AT[0] >= LISTEN_BATCH_SECONDS:
        _LISTEN_BATCH_AT[0] = time.monotonic()
        work += [(find_listen_links, album) for album in catalog.listen_links_due(LISTEN_LINKS_PER_BATCH)]
    work += [(store_shop_picture, link) for link in catalog.shop_pictures_to_store(PICTURES_PER_ROUND)]
    worked = 0
    with ThreadPoolExecutor(AT_ONCE, thread_name_prefix="release-cover") as pool:
        waiting = [pool.submit(step, item) for step, item in work]
        try:
            # Each is saved as it arrives, so a slow site holds up only its own picture.
            for done in as_completed(waiting):
                checkpoint()
                worked += done.result()()
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    if 0 < len(due) < LOOKUPS_PER_ROUND:
        catalog.hide_doubles()  # the last new albums: only now are all their tracks known
    return worked


def run_release_covers_job(context) -> None:
    """One round, then the next: at once while albums wait, else in a quarter of an hour."""
    from music_app.worker import connection_factory, enqueue

    connect, worked = connection_factory(context.config), 0
    try:
        catalog = PostgresReleaseCatalog(context.config, connect=lambda _url: connect())
        worked = store_release_covers(
            context.config, catalog, catalog.met_albums(), connect=lambda _url: connect(),
            checkpoint=context.checkpoint)
    finally:
        enqueue(context.config, RELEASE_COVERS_JOB_KIND, dedupe_key="next",
                delay_seconds=NEXT_ROUND_SECONDS if worked else IDLE_SECONDS)


def ensure_release_covers_queued(config: Mapping[str, object]) -> None:
    """Called once at startup: one waiting job exists from then on, where the releases are read at all."""
    from music_app.worker import enqueue

    if config.get("ALBUM_HAVEN_RELEASE_REFRESH_ENABLED") is True:
        enqueue(config, RELEASE_COVERS_JOB_KIND, dedupe_key="next", delay_seconds=15.0)
