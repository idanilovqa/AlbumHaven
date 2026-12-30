"""Starts and stops album research with the application. The free steps need no key and no approval; without a research key the
worker makes only those."""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone

from music_app.services import foreground_requests
from music_app.services.album_research_keys import configured_keys
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker, discogs_client

_POLL_SECONDS = 60.0


class _WaitedForFirst:
    """The page somebody waits for goes before the albums nobody does, also while research rests."""

    def __init__(self, given, research) -> None:
        self._given, self._research = given, research

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        if self._given.next():
            return {"processed": True, "state": "succeeded"}
        foreground_requests.step_aside()  # Nobody waits for the next album: it starts beside no request.
        return self._research.process_next(worker_id=worker_id)


def start_album_research_worker(app):
    """After ``start_musicbrainz_enrichment_worker``, and only where that worker runs: research follows matching."""
    config = app.state.config
    if getattr(app.state, "album_research_worker", None) is not None \
            or getattr(app.state, "musicbrainz_enrichment_worker", None) is None:
        return getattr(app.state, "album_research_worker", None)
    from music_app.services.album_given_page import GivenPages
    from music_app.services.album_linked_pages import LinkedPages
    from music_app.services.album_page_copies import PageCopies
    from music_app.services.album_page_copies_postgres import AlbumPageCopyStore
    from music_app.services.album_page_requests_postgres import AlbumPageRequests
    from music_app.services.album_research import AlbumResearchProcessor
    from music_app.services.ai_notices import AiNotices
    from music_app.services.album_research_calls import ResearchCalls
    from music_app.services.album_research_ledger_postgres import ResearchLedger
    from music_app.services.album_page_lists_postgres import AlbumPageListStore
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository
    from music_app.services.album_web_page import AlbumWebPageRepository
    from music_app.services.album_deezer import DeezerLook, ask_deezer
    from music_app.services.album_wikipedia import WikipediaLook
    from music_app.services.album_youtube import KEY_SETTING, YouTubeLook, ask_youtube
    from music_app.services.musicbrainz_client import MusicBrainzClient
    from music_app.services.waited_connections import waited_connection

    stopping = threading.Event()
    youtube_key = str(config.get(KEY_SETTING) or "").strip()
    # An answer that was paid for is stored when the database is back, however long that takes.
    connect = waited_connection(wait=stopping.wait, should_stop=stopping.is_set)
    repository = AlbumResearchPostgresRepository(config, connect=connect)
    calls = ResearchCalls(config, ledger=ResearchLedger(config, connect=connect), notices=AiNotices(config, connect=connect), should_stop=stopping.is_set)
    lists = AlbumPageListStore(str(config["ALBUM_HAVEN_APP_DATABASE_URL"]), connect=connect)
    linked = LinkedPages(wait=stopping.wait, should_stop=stopping.is_set, take_turn=lists.take_turn)
    copies = PageCopies(calls, AlbumPageCopyStore(config, connect=connect))
    given = GivenPages(requests=AlbumPageRequests(config, connect=connect), pages=AlbumWebPageRepository(config, connect=connect), calls=calls, copies=copies, read_page=linked.given,
                       album=lambda library_id, album_key: repository.album(library_id, album_key, waits_for_copies=False))
    processor = AlbumResearchProcessor(
        repository=repository, calls=calls, linked=linked, copies=copies,
        musicbrainz=MusicBrainzClient(base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""),
                                      user_agent=str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven")),
        discogs=discogs_client(config), lists=lists,
        youtube=YouTubeLook(ask_youtube(youtube_key), now=lambda: datetime.now(timezone.utc)) if youtube_key else None,
        deezer=DeezerLook(ask_deezer()), wikipedia=WikipediaLook(),
        should_stop=stopping.is_set, wait=stopping.wait, asks=bool(configured_keys(config)))
    worker = MusicBrainzEnrichmentWorker(processor=_WaitedForFirst(given, processor), worker_id=f"album-research-{uuid.uuid4()}", batch_size=1,
                                         poll_seconds=_POLL_SECONDS)
    app.state.album_research_worker = worker
    app.state.album_research_stopping = stopping
    worker.start()
    return worker


async def stop_album_research_worker(app) -> bool:
    worker = getattr(app.state, "album_research_worker", None)
    if worker is None:
        return False
    # A running answer ends at its next event instead of being waited for.
    app.state.album_research_stopping.set()
    try:
        await worker.stop()
    finally:
        app.state.album_research_worker = None
    return True
