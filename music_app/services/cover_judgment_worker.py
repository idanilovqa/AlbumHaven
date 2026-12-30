"""Starts and stops the cover check with the application. Without a Claude key and an approval it only fetches covers by release id."""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Mapping
from functools import partial

from music_app.services.cover_judgment import AlbumNames, as_read, covers_are_judged
from music_app.services.cover_known_album import KnownAlbum
from music_app.services.cover_provider_candidates import normalize_remote_image_url
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker

_POLL_SECONDS = 60.0
# The rest after a batch of the walk over existing covers that had no album to look at, so the walk never spins.
EXISTING_COVER_PAUSE_SECONDS = 1.0
_LOGGER = logging.getLogger(__name__)


class _InOrder:
    """One queue after the other: an album's own cover comes before the covers of its other editions."""

    def __init__(self, *processors) -> None:
        self._processors = processors

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        result: dict[str, object] = {"processed": False}
        for processor in self._processors:
            result = processor.process_next(worker_id=worker_id)
            if result["processed"]:
                break
        return result


class _ExistingCovers:
    """The free look at the covers albums came with, begun by nobody: after the other queues, so only while no album
    waits, the next batch of the library is let wait for it (``queue_next_existing_covers``). Its albums are then looked
    at one by one, as any other, before the batch after it. Done for this run of the app once the walk says so."""

    def __init__(self, take_batch, wait) -> None:
        self._take_batch, self._wait, self._done = take_batch, wait, False

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        if self._done:
            return {"processed": False}
        try:
            taken = self._take_batch()
        except Exception:
            _LOGGER.exception("The walk over existing covers could not take its next batch.")
            return {"processed": False}  # The worker waits its usual time, and tries again.
        self._done = taken is None
        if taken == 0:
            self._wait(EXISTING_COVER_PAUSE_SECONDS)
        return {"processed": not self._done}


def start_cover_judgment_worker(app):
    """After ``start_musicbrainz_enrichment_worker``, and only where that worker runs: covers by id follow matching."""
    config = app.state.config
    if getattr(app.state, "cover_judgment_worker", None) is not None \
            or getattr(app.state, "musicbrainz_enrichment_worker", None) is None \
            or config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
        return getattr(app.state, "cover_judgment_worker", None)
    from music_app.services import cover_judgment_postgres

    try:
        missing = cover_judgment_postgres.missing_cover_check_migration(config)
    except Exception:
        missing = None  # The database does not answer now: the worker says so itself, as it does for any outage.
    # Kept for "Check cover", which says so instead of asking the database with every request.
    app.state.cover_check_needs_migration = missing
    if missing is not None:
        # Said once, here: each album the worker claimed would fail for it otherwise.
        _LOGGER.error("Covers are not checked: this database needs migration %s. Apply it and start the app again.", missing)
        return None
    from music_app.services.album_linked_pages import LinkedPages
    from music_app.services.album_page_lists_postgres import AlbumPageListStore
    from music_app.services.album_research_calls import ResearchCalls
    from music_app.services.cover_art_archive_reading import READERS, ArchiveReading
    from music_app.services.cover_check_approval import COVER_CHECKS, EDITION_COVERS, ApprovedCoverLedger, Scope
    from music_app.services.cover_judgment_apply import CoverWriter
    from music_app.services.cover_judgment_postgres import CoverJudgmentPostgresRepository
    from music_app.services.cover_judgment_processor import CoverJudgmentProcessor, pages_by_their_rules
    from music_app.services.cover_remote_image_downloads import fetch_remote_image
    from music_app.services.cover_provider_musicbrainz_caa import cover_art_archive_fronts
    from music_app.services.cover_refresh_provider import covers_found, largest_copy
    from music_app.services.cover_suggestion_notice import tell_of_suggestion
    from music_app.services.cover_release_fit import release_tracks
    from music_app.services.edition_covers import EditionCoverProcessor, discogs_versions
    from music_app.services.edition_covers_postgres import EditionCoverPostgresRepository
    from music_app.services.musicbrainz_client import MusicBrainzClient
    from music_app.services.musicbrainz_enrichment_worker import discogs_client

    stopping = threading.Event()
    turns = AlbumPageListStore(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))  # One pace for each site, whoever reads it.
    discogs = discogs_client(config)
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven")
    asking_musicbrainz = threading.Lock()  # One of these readers at a time: a page that asks waits behind no more than one.
    musicbrainz = MusicBrainzClient(base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""), user_agent=user_agent)

    def calls(scope: Scope) -> ResearchCalls | None:
        """Each kind of paid work spends under its own approval."""
        return ResearchCalls(config, ledger=ApprovedCoverLedger(config, scope=scope), should_stop=stopping.is_set) \
            if covers_are_judged(config) else None

    def editions(group: object) -> list | None:
        with asking_musicbrainz:
            found = musicbrainz.release_group_fronts(group)
        return found["releases"] if found["classification"] == "complete" else [] if found["classification"] == "not_found" else None

    def groups(title: str, artist: str) -> list | None:
        with asking_musicbrainz:
            found = musicbrainz.search_release_groups(title, artist, limit=25)
        return found["release_groups"] if found["classification"] in ("complete", "not_found", "invalid_request") else None

    def by_name(search, album: Mapping[str, object], *signature: str):
        """The free search under the album's names."""
        names = AlbumNames.of(album)
        return search(
            *signature, names.artist, names.title, album["corrected_year"] or album["release_year"] or album["group_year"], user_agent,
            enabled_provider_groups=config.get("COVER_PROVIDER_GROUPS"),
            known=KnownAlbum(album["release_mbid"], album["release_group_mbid"], tuple(album["release_artist_mbids"]),
                             tuple(album["tracks"]), tuple(album["web_pages"])))

    def download(url: str) -> bytes | None:
        """The picture, marked by the address that answered as well: an address may lead on to another site."""
        got = fetch_remote_image(normalize_remote_image_url(url), user_agent=user_agent, service="manual-remote",
                                 context="cover-check")
        return as_read(got.payload, got.final_url)

    parts = dict(
        read_groups=groups,
        writer=CoverWriter(config, app.state.library_state), should_stop=stopping.is_set,
        read_fronts=lambda entity, mbid: cover_art_archive_fronts(entity, mbid, user_agent=user_agent),
        download=download)
    covers = CoverJudgmentProcessor(
        repository=CoverJudgmentPostgresRepository(config), calls=calls(COVER_CHECKS),
        find_copy=partial(by_name, largest_copy), find_covers=partial(by_name, covers_found),
        replace_when_both_agree=config.get("ALBUM_HAVEN_REPLACE_COVERS_TWO_ANSWERS_CALL_WRONG") is True, tell=partial(tell_of_suggestion, config),
        read_page=pages_by_their_rules(LinkedPages(wait=stopping.wait, should_stop=stopping.is_set, take_turn=turns.take_turn)),
        read_tracks=lambda source, release_id: release_tracks(source, release_id, musicbrainz=musicbrainz, discogs=discogs),
        **parts)
    # The free reading of a whole library has readers of its own: neither a missing cover nor an approved question waits
    # for it. An open page does not either: each reader holds a database connection only for a keyed statement.
    archive = ArchiveReading(user_agent=user_agent, wait=stopping.wait)
    parts["download"] = archive.picture
    second_covers = EditionCoverProcessor(
        repository=EditionCoverPostgresRepository(config), calls=calls(EDITION_COVERS), read_editions=None, read_versions=None, **parts)
    readers = EditionCoverProcessor(
        repository=EditionCoverPostgresRepository(config), calls=None, read_editions=editions,
        read_versions=(lambda master: discogs_versions(discogs, master)) if discogs else None, **parts)
    app.state.edition_reading_worker = MusicBrainzEnrichmentWorker(
        processor=readers, worker_id=f"cover-editions-{uuid.uuid4()}", batch_size=50, poll_seconds=_POLL_SECONDS,
        concurrency=READERS)  # The readers wait for each other after each batch.
    existing = _ExistingCovers(partial(cover_judgment_postgres.queue_next_existing_covers, config), stopping.wait)
    worker = MusicBrainzEnrichmentWorker(processor=_InOrder(covers, second_covers, existing), worker_id=f"cover-check-{uuid.uuid4()}",
                                         batch_size=1, poll_seconds=_POLL_SECONDS)
    app.state.cover_judgment_worker = worker
    app.state.cover_judgment_stopping = stopping
    worker.start()
    app.state.edition_reading_worker.start()
    return worker


async def stop_cover_judgment_worker(app) -> bool:
    worker = getattr(app.state, "cover_judgment_worker", None)
    if worker is None:
        return False
    app.state.cover_judgment_stopping.set()
    try:
        await asyncio.gather(worker.stop(), app.state.edition_reading_worker.stop())
    finally:
        app.state.cover_judgment_worker = app.state.edition_reading_worker = None
    return True
