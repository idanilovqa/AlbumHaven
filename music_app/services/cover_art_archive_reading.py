"""Reads many pictures of the Cover Art Archive in the background without being a burden to it.

The archive keeps them at archive.org, whose rules for automated tools (https://archive.org/developers/bots.html, read
2026-12-25) name no limit. They ask for a user agent that says who asks, for delays between requests, and that 429 and its
Retry-After are honored; their example is four downloads at a time, one started each second. That example is kept here.
coverartarchive.org itself has no rate limit (https://musicbrainz.org/doc/Cover_Art_Archive/API)."""
from __future__ import annotations

import threading
import time
import urllib.parse
from collections.abc import Callable

from music_app.services.album_research_providers import ResearchStopped
from music_app.services.cover_provider_musicbrainz_caa import CoverArtUnavailable
from music_app.services.cover_remote_image_downloads import RemoteImageFetchResult, fetch_remote_image

READERS = 4
_STARTS_APART = 1.0
# One picture that fails says nothing about the next; so many in a row do.
_FAILURES_IN_A_ROW = 5


class ArchiveReading:
    """One pace for all readers. ``wait`` sleeps so many seconds and is true when the app stops."""

    def __init__(self, *, user_agent: str, wait: Callable[[float], bool], clock: Callable[[], float] = time.monotonic,
                 fetch: Callable[..., RemoteImageFetchResult] = fetch_remote_image) -> None:
        self._user_agent = user_agent
        self._wait = wait
        self._clock = clock
        self._fetch = fetch
        self._lock = threading.Lock()
        self._next_start = 0.0
        self._failures = 0

    def take_turn(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next_start)
            self._next_start = start + _STARTS_APART
        if self._wait(start - now):
            raise ResearchStopped()

    def picture(self, url: str) -> bytes | None:
        """Its bytes, empty when it is not there or too large to be read, and None when it could not be read now.
        Any other host's is just read."""
        archive = urllib.parse.urlsplit(url).hostname == "coverartarchive.org"
        if archive:
            self.take_turn()
        read = self._fetch(url, user_agent=self._user_agent, service="background-cover")
        if not archive:
            return read.payload
        gone = read.status in (404, 410) or read.reason == "remote_image_too_large"
        with self._lock:
            self._failures = 0 if read.payload or gone else self._failures + 1
            outage = read.status in (429, 503) or self._failures >= _FAILURES_IN_A_ROW
            if outage:
                self._failures = 0
        if outage:
            raise CoverArtUnavailable(read.retry_after)
        return b"" if gone else read.payload


def direct_front(release_mbid: object) -> dict[str, str]:
    """The front of a release that MusicBrainz says has one: its address needs no listing, which would be a request more."""
    url = f"https://coverartarchive.org/release/{release_mbid}/front"
    return {"url": url, "thumbnail_url": f"{url}-500"}
