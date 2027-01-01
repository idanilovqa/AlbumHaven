"""A free look before the paid question: whether Deezer's catalogue has the album. Only its public API is asked, which
needs no key, and never a page of the site.

An album counts only where Deezer names it by this artist and title and its track list fits the files by the rules any
page is held to. What was read is compared and dropped: the link and our own verdict are all that is kept.
"""
from __future__ import annotations

import http.client
import json
from collections.abc import Callable, Mapping
from urllib.parse import quote, urlencode

from music_app.services.album_asked_names import asked_names
from music_app.services.album_linked_pages import Look
from music_app.services.album_page_match import TRACK_LIMIT
from music_app.services.album_research_check import _same_address, check_catalogue_album
from music_app.services.album_research_pages import USER_AGENT
from music_app.services.album_research_questions import public_text
from music_app.services.musicbrainz_evidence import fold

_HOST = "api.deezer.com"
_FOUND, _READ, _NAMES = 10, 3, 2
_REPLY_BYTES = 2_000_000
# Its own errors, sent with status 200: too many requests in a few seconds, and a service that is busy.
_TOO_FAST, _BUSY = 4, 700
_SOON, _LATER = 60.0, 3600.0

Ask = Callable[[str, Mapping[str, str]], tuple[int, object]]


def ask_deezer(*, connect: Callable[..., http.client.HTTPConnection] = http.client.HTTPSConnection) -> Ask:
    """The API's answer to one request as (status, JSON); status 0 when it did not answer. This one host alone is asked:
    no redirect is followed, and nothing is sent but the artist and the title."""
    def ask(path: str, params: Mapping[str, str]) -> tuple[int, object]:
        connection = connect(_HOST, timeout=20)
        try:
            connection.request("GET", f"/{quote(path)}?{urlencode(params)}", headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            response = connection.getresponse()
            body = response.read(_REPLY_BYTES)
        except (OSError, http.client.HTTPException):
            return 0, None
        finally:
            connection.close()
        try:
            return response.status, json.loads(body)
        except ValueError:
            return response.status, None
    return ask


class _NoAnswer(Exception):
    def __init__(self, again: float) -> None:
        super().__init__()
        self.again = again


class DeezerLook:
    def __init__(self, ask: Ask) -> None:
        self._ask = ask

    def look(self, album: Mapping[str, object]) -> Look:
        """``album``: artist, title, tracks and ``rejected``. At most two searches and three track lists. ``again`` where
        Deezer did not answer: that is no answer about the album."""
        files = album.get("tracks") or []
        if not 0 < len(files) <= TRACK_LIMIT or not all(file.get("title") and file.get("duration_seconds") for file in files):
            return Look()
        refused = {_same_address(url) for url in album.get("rejected") or []}
        read: set[str] = set()
        try:
            for artist, title in asked_names(album)[:_NAMES]:
                artist, title = public_text(artist, 200), public_text(title, 200)  # No folder or file name leaves in a search.
                if not fold(artist) or not fold(title):
                    continue
                found = self._data("search/album", q=f'artist:"{_plain(artist)}" album:"{_plain(title)}"', limit=str(_FOUND))
                for item in found:
                    number = str(item.get("id") or "")
                    url = f"https://www.deezer.com/album/{number}"
                    if not number.isdigit() or number in read or len(read) == _READ or _same_address(url) in refused:
                        continue
                    read.add(number)
                    tracks = [{"disc": track.get("disk_number") or 1, "title": str(track.get("title") or "")[:512], "length": _milliseconds(track.get("duration"))}
                              for track in self._data(f"album/{number}/tracks", limit=str(TRACK_LIMIT))]
                    page = check_catalogue_album(album, url, "Deezer", title=item.get("title"), artist=by.get("name") if isinstance(by := item.get("artist"), dict) else None, tracks=tracks)
                    if page is not None:
                        return Look(proven=page)
        except _NoAnswer as none:
            return Look(again=none.again)
        return Look()

    def _data(self, path: str, **params: str) -> list[Mapping[str, object]]:
        status, reply = self._ask(path, params)
        error = reply.get("error") if isinstance(reply, dict) else None
        if isinstance(error, dict):
            if error.get("code") in (_TOO_FAST, _BUSY):
                raise _NoAnswer(_SOON)
            return []  # It has no such album, or does not take the request: an answer.
        if status == 200 and isinstance(reply, dict):
            return [item for item in reply.get("data") or [] if isinstance(item, dict)]
        if 400 <= status < 500 and status not in (408, 429):
            return []  # A refusal is an answer: the album is not held up for it.
        raise _NoAnswer(_SOON if status == 429 else _LATER)


def _plain(name: object) -> str:
    return " ".join(str(name).replace('"', " ").split())[:200]


def _milliseconds(seconds: object) -> int | None:
    return int(seconds) * 1000 if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0 else None


__all__ = ["DeezerLook", "ask_deezer"]
