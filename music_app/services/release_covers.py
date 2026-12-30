"""Finds a cover for every listed album and stores its card picture before anyone opens Home.

A card must never wait for the site its cover lives on: the Cover Art Archive can take many seconds. One job works
through the albums in small rounds, the listed ones first, and comes back at once while there is more to do.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor

from music_app.services.cover_lookup_runtime import fetch_remote_cover_bytes, remote_cover_card_preview
from music_app.services.cover_refresh_provider import AutomaticCoverSearchRun, search_primary_remote_cover
from music_app.services.release_album_facts import SEARCHED_COVER_EDGE, find_cover
from music_app.services.release_catalog import PostgresReleaseCatalog

RELEASE_COVERS_JOB_KIND = "releases.covers"
SEARCHES_PER_ROUND = 24
PICTURES_PER_ROUND = 48
AT_ONCE = 6
NEXT_ROUND_SECONDS = 5
IDLE_SECONDS = 15 * 60


def store_release_covers(
    config: Mapping[str, object], catalog, *, connect=None, checkpoint: Callable[[], None] = lambda: None,
) -> int:
    """One round; returns how many albums it worked on, 0 when nothing waits."""
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "AlbumHaven")
    run = AutomaticCoverSearchRun()
    run.disable_spotify(quota_response=False)  # its quota belongs to the library's own covers

    def fetch(url: str) -> bytes | None:
        return fetch_remote_cover_bytes(url, user_agent=user_agent)[0]

    def search(artist: str, title: str):
        return search_primary_remote_cover(
            artist, title, None, None, user_agent, allow_apple_web_fallback=False, has_local_cover=False,
            search_run=run, minimum_cover_edge=SEARCHED_COVER_EDGE)[0]

    def find(album: Mapping[str, object]) -> str:
        return find_cover(album["artist"], album["title"], album["pictures"], fetch=fetch, search=search)

    def store(url: str) -> bool:
        return remote_cover_card_preview(url, config={**config, "MUSICBRAINZ_USER_AGENT": user_agent}, connect=connect)[0] is not None

    def picture(album: Mapping[str, object]) -> tuple[bool, str]:
        if store(album["url"]):
            return True, ""
        # Its site does not answer: the regular search may know the same cover elsewhere.
        other = find_cover(album["artist"], album["title"], (), fetch=fetch, search=search)
        return (True, other) if other and other != album["url"] and store(other) else (False, "")

    worked = 0
    with ThreadPoolExecutor(AT_ONCE, thread_name_prefix="release-cover") as pool:
        def batches(albums):
            for start in range(0, len(albums), AT_ONCE):
                checkpoint()
                yield albums[start:start + AT_ONCE]

        for batch in batches(catalog.pictures_to_store(PICTURES_PER_ROUND)):
            for album, (stored, other) in zip(batch, pool.map(picture, batch)):
                catalog.save_picture_stored(album["id"], stored=stored, other_url=other)
                worked += 1
        for batch in batches(catalog.shop_pictures_to_store(PICTURES_PER_ROUND)):
            for link, stored in zip(batch, pool.map(lambda link: store(link["url"]), batch)):
                catalog.save_shop_picture_stored(link["id"], stored=stored)
                worked += 1
        for batch in batches(catalog.releases_needing_covers(SEARCHES_PER_ROUND)):
            for album, url in zip(batch, pool.map(find, batch)):
                catalog.save_cover(album["id"], url)
                worked += 1
    return worked


def run_release_covers_job(context) -> None:
    """One round, then the next: at once while albums wait, else in a quarter of an hour."""
    from music_app.worker import connection_factory, enqueue

    connect, worked = connection_factory(context.config), 0
    try:
        catalog = PostgresReleaseCatalog(context.config, connect=lambda _url: connect())
        worked = store_release_covers(
            context.config, catalog, connect=lambda _url: connect(), checkpoint=context.checkpoint)
    finally:
        enqueue(context.config, RELEASE_COVERS_JOB_KIND, dedupe_key="next",
                delay_seconds=NEXT_ROUND_SECONDS if worked else IDLE_SECONDS)


def ensure_release_covers_queued(config: Mapping[str, object]) -> None:
    """Called once at startup: one waiting job exists from then on, where the releases are read at all."""
    from music_app.worker import enqueue

    if config.get("ALBUM_HAVEN_RELEASE_REFRESH_ENABLED") is True:
        enqueue(config, RELEASE_COVERS_JOB_KIND, dedupe_key="next", delay_seconds=15.0)
