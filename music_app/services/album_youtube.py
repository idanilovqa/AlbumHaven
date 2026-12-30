"""The last look, after the paid question left an album open: whether YouTube has it, as a playlist or as one video with
its tracks' times in the description. Only the official Data API is asked, never a page of the site.

A playlist or video counts only where its own title or description presents it as this album: artist, album title and a
year. The tracks must be the files', as many, every title in its place and every length close. What was read is compared
and dropped; the link and our own verdict are all that is kept.
"""
from __future__ import annotations

import html
import http.client
import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from music_app.services.album_asked_names import asked_names
from music_app.services.album_linked_pages import Look
from music_app.services.album_page_text import CLOCK, seconds_of
from music_app.services.album_page_match import EXACT, TRACK_LIMIT, is_another_take, versions_named
from music_app.services.album_research_check import _same_address, named_page
from music_app.services.album_research_questions import public_text
from music_app.services.album_title_prefix import without_prefix
from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_track_order import same_track_title

KEY_SETTING = "ALBUM_HAVEN_YOUTUBE_API_KEY"
LENGTH_SECONDS = 15
_HOST = "www.googleapis.com"
_FOUND, _PLAYLISTS_READ, _A_PAGE = 15, 3, 50
_REPLY_BYTES = 4_000_000
_QUOTA = frozenset({"quotaExceeded", "dailyLimitExceeded"})
_TOO_FAST = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
_BUSY_FOR, _KEY_FAILED_FOR = timedelta(hours=1), timedelta(days=1)
_RESETS_IN = ZoneInfo("America/Los_Angeles")  # The day's quota starts anew at midnight there.
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
# Somebody's own choice of songs, unless the album or its artist is called so.
_CHOSEN = re.compile(r"\b(?:best of|greatest hits|mix(?:es|ed|tape)?|megamix|compilation|collection|anthology|favou?rites?|top \d+|playlist|hits|"
                     + "|".join(map(fold, ("сборник", "лучшее", "лучшие", "избранное", "микс"))) + r")\b")
_DURATION = re.compile(r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")
# What an upload's title says beside the song's.
_BESIDE = frozenset("official audio video music lyric lyrics visualizer visualiser hd hq 4k full album track and feat ft the".split())


class YouTubePause(Exception):
    """It cannot be asked before ``until``."""

    def __init__(self, until: datetime, reason: str) -> None:
        super().__init__(reason)
        self.until = until


Ask = Callable[[str, Mapping[str, str]], tuple[int, object]]


def ask_youtube(key: str, *, connect: Callable[..., http.client.HTTPConnection] = http.client.HTTPSConnection) -> Ask:
    """The API's answer to one request as (status, JSON); status 0 when it did not answer. The key goes in a header, to this
    one host alone: no redirect is followed."""
    def ask(kind: str, params: Mapping[str, str]) -> tuple[int, object]:
        connection = connect(_HOST, timeout=20)
        try:
            connection.request("GET", f"/youtube/v3/{kind}?{urlencode(params)}", headers={"X-Goog-Api-Key": key, "Accept": "application/json"})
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


class YouTubeLook:
    def __init__(self, ask: Ask, *, now: Callable[[], datetime]) -> None:
        self._ask, self._now = ask, now

    def look(self, album: Mapping[str, object]) -> Look:
        """``album``: artist, title, tracks and ``rejected``. One search, which is what the daily limit counts."""
        files = album.get("tracks") or []
        if not 2 <= len(files) <= TRACK_LIMIT or not fold(album.get("artist")) or not fold(album.get("title")) \
                or not all(file.get("title") and file.get("duration_seconds") for file in files):
            return Look()
        # No folder or file name leaves in a search.
        names = [public_text(name, 200) for name in asked_names(album)[0]]
        if not all(names):  # By the artist alone, a search finds no album.
            return Look()
        asked = " ".join(names)
        refused = {_same_address(url) for url in album.get("rejected") or []}
        ids: dict[str, list[str]] = {"playlistId": [], "videoId": []}
        for item in self._items("search", part="snippet", q=asked, type="playlist,video", maxResults=str(_FOUND)):
            for kind, found in ids.items():
                number = (item.get("id") or {}).get(kind)
                if number and number not in found and _same_address(_address(kind, number)) not in refused:
                    found.append(number)
        presented = [item for item in self._listed("playlists", ids["playlistId"], "snippet,contentDetails") if _presents(album, item)
                     and (item.get("contentDetails") or {}).get("itemCount") == len(files)]
        for playlist in presented[:_PLAYLISTS_READ]:
            if (off := _farthest(album, self._playlist(playlist["id"], len(files)))) is not None:
                return Look(proven=_page(_address("playlistId", playlist["id"]), "playlist", album, off))
        for video in self._listed("videos", ids["videoId"], "snippet,contentDetails"):
            if _presents(album, video) and (off := _farthest(album, _chapters(video))) is not None:
                return Look(proven=_page(_address("videoId", video["id"]), "video", album, off))
        return Look()

    def _playlist(self, number: str, count: int) -> list[dict[str, object]]:
        entries: list[dict[str, object]] = []
        page: dict[str, str] = {}
        while len(entries) < count:
            reply = self._reply("playlistItems", part="snippet", playlistId=number, maxResults=str(_A_PAGE), **page)
            entries += reply.get("items") or []
            if not reply.get("nextPageToken"):
                break
            page = {"pageToken": reply["nextPageToken"]}
        videos = [((entry.get("snippet") or {}).get("resourceId") or {}).get("videoId") for entry in entries]
        lengths = {video["id"]: _seconds((video.get("contentDetails") or {}).get("duration"))
                   for start in range(0, len(videos), _A_PAGE)
                   for video in self._listed("videos", [video for video in videos[start:start + _A_PAGE] if video], "contentDetails")}
        return [{"title": html.unescape(str(entry["snippet"].get("title") or "")), "seconds": lengths.get(video)}
                for entry, video in zip(entries, videos)]

    def _listed(self, kind: str, numbers: Sequence[str], part: str) -> list[dict[str, object]]:
        found = {item["id"]: item for item in self._items(kind, part=part, id=",".join(numbers), maxResults=str(_A_PAGE))} if numbers else {}
        return [found[number] for number in numbers if number in found]

    def _items(self, kind: str, **params: str) -> list[dict[str, object]]:
        return self._reply(kind, **params).get("items") or []

    def _reply(self, kind: str, **params: str) -> dict[str, object]:
        status, reply = self._ask(kind, params)
        if status == 200 and isinstance(reply, dict):
            return reply
        error = reply.get("error") if isinstance(reply, dict) else None
        reasons = {part.get("reason") for part in error.get("errors") or [] if isinstance(part, dict)} if isinstance(error, dict) else set()
        # The key served the search just before, so what is refused now is the one list or video: private, or taken down.
        if status == 404 or status in (400, 403) and kind != "search" and not reasons & (_QUOTA | _TOO_FAST):
            return {}
        now = self._now()
        if reasons & _QUOTA:
            day = now.astimezone(_RESETS_IN).date() + timedelta(days=1)
            raise YouTubePause(datetime.combine(day, time(0, 5), _RESETS_IN).astimezone(now.tzinfo), "the daily limit is reached")
        if status in (400, 401, 403) and not reasons & _TOO_FAST:
            raise YouTubePause(now + _KEY_FAILED_FOR, "the request was refused")
        raise YouTubePause(now + _BUSY_FOR, "no answer")


def _address(kind: str, number: str) -> str:
    return f"https://www.youtube.com/playlist?list={number}" if kind == "playlistId" else f"https://www.youtube.com/watch?v={number}"


def _presents(album: Mapping[str, object], item: Mapping[str, object]) -> bool:
    """Whether its own words say that it is this album, and not somebody's choice of songs."""
    snippet = item.get("snippet") or {}
    words = f" {fold(html.unescape(str(snippet.get('title') or '')))} \n {fold(html.unescape(str(snippet.get('description') or '')))} "
    if is_another_take(album, [{} for _file in album["tracks"]], snippet.get("title")):
        return False
    chosen = _CHOSEN.findall(words.split("\n")[0])
    # Under either name: its songs are held against the files' own titles and lengths.
    return any(f" {by} " in words and f" {own} " in words and all(word in f"{by} {own}" for word in chosen)
               and bool(_YEAR.search(words.replace(f" {own} ", " ")))
               for by, own in ((fold(artist), fold(title)) for artist, title in asked_names(album)))


def _farthest(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]]) -> int | None:
    """By how many seconds the worst length differs, where the tracks are the album's; else None."""
    files = album["tracks"]
    if len(tracks) != len(files):
        return None
    listed = [{"disc": 1, "title": track["title"]} for track in tracks]
    listed = without_prefix(listed, album["artist"], album["title"]) or listed
    off = 0.0
    for file, track, named in zip(files, tracks, listed):
        if not track["seconds"] or not _same_song(album, str(file["title"]), str(named["title"])):
            return None
        off = max(off, abs(float(file["duration_seconds"]) - float(track["seconds"])))
    return round(off) if off <= LENGTH_SECONDS else None


def _same_song(album: Mapping[str, object], own: str, listed: str) -> bool:
    if versions_named(own) != versions_named(listed):
        return False
    if same_track_title(own, listed):
        return True
    song, words = fold(own), f" {fold(listed)} "
    return bool(song) and f" {song} " in words and all(
        word in _BESIDE or word in fold(album["artist"]).split() or word in fold(album["title"]).split() or word.isdigit()
        for word in words.replace(f" {song} ", " ", 1).split())


def _chapters(video: Mapping[str, object]) -> list[dict[str, object]]:
    """The tracks a description gives times for: each lasts until the next one starts."""
    starts = []
    for line in html.unescape(str((video.get("snippet") or {}).get("description") or "")).splitlines():
        if clock := CLOCK.search(line):
            title = CLOCK.sub(" ", line).strip(" \t-–—―·•|:;,()[]")
            starts.append((seconds_of(clock), title))
    ends = [start for start, _title in starts[1:]] + [_seconds((video.get("contentDetails") or {}).get("duration"))]
    if not starts or starts[0][0] or any(end is None or end <= start for (start, _title), end in zip(starts, ends)):
        return []
    return [{"title": title, "seconds": end - start} for (start, title), end in zip(starts, ends)]


def _seconds(duration: object) -> int | None:
    found = _DURATION.fullmatch(str(duration or ""))
    return sum(int(part or 0) * size for part, size in zip(found.groups(), (86_400, 3_600, 60, 1))) if found else None


def _page(url: str, kind: str, album: Mapping[str, object], off: int) -> dict[str, object]:
    return {**named_page(url, f"A YouTube {kind} presents this album: {len(album['tracks'])} tracks in the same order, each length within {off} seconds."),
            "date": None, "catalogue_number": None, "credits": [], "names_album": True, "problem": None, "places": {},
            "proves_album": True, "match_kind": EXACT, "file_count": album.get("file_count") or len(album["tracks"])}


__all__ = ["KEY_SETTING", "YouTubeLook", "YouTubePause", "ask_youtube"]
