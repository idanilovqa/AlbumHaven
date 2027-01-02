"""What Last.fm's public pages say: an artist's totals, tracks, albums, similar artists and tags, the top chart and
a genre's top artists. Read with the server's key; no account is involved. Names come back exactly as Last.fm
spells them (no autocorrection), and nothing but names and numbers is kept."""
from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from music_app.services.lastfm import LastfmError, _post_lastfm
from music_app.services.lastfm_song_search import RemoteSong

# Last.fm's own answer for a page it does not have.
_NOT_FOUND_CODE = 6
ITEMS_PER_PAGE = 200
SEARCH_ITEMS = 100


@dataclass(frozen=True)
class ArtistTotals:
    name: str
    mbid: str = ""
    plays: int | None = None
    listeners: int | None = None


@dataclass(frozen=True)
class PageItem:
    name: str
    plays: int
    listeners: int | None = None
    # MusicBrainz's id as Last.fm gives it; empty when it gives none or not an id.
    mbid: str = ""


@dataclass(frozen=True)
class SimilarArtist:
    name: str
    score: float
    mbid: str = ""


def _number(element: ET.Element | None, path: str) -> int | None:
    text = (element.findtext(path) or "").strip() if element is not None else ""
    return int(text) if text.isdigit() else None


def _text(element: ET.Element, path: str) -> str:
    return (element.findtext(path) or "").strip()


def _sent(name: str) -> str:
    """A name in a request that reads: Last.fm decodes those twice, so "Band + Friends" would be "Band   Friends"."""
    return name.replace("%", "%25").replace("+", "%2B")


def get_artist_totals(config: dict[str, Any], name: str) -> ArtistTotals | None:
    """The artist page's plays and listeners; None when Last.fm has no such page."""
    try:
        root = _post_lastfm(config, "artist.getInfo", {"artist": _sent(name), "autocorrect": 0})
    except LastfmError as error:
        if error.code == _NOT_FOUND_CODE:
            return None
        raise
    artist = root.find("artist")
    if artist is None:
        raise LastfmError("Last.fm artist response held no artist.", retryable=True, error_kind="malformed_response")
    return ArtistTotals(_text(artist, "name") or name, _text(artist, "mbid"),
                        _number(artist, "stats/playcount"), _number(artist, "stats/listeners"))


def get_song(config: dict[str, Any], artist: str, title: str) -> RemoteSong | None:
    """The song's numbers under these names; None when Last.fm has no such song."""
    track = _track(config, artist, title)
    return None if track is None else RemoteSong(_text(track, "artist/name") or artist, _text(track, "name") or title,
                      _number(track, "playcount") or 0, _number(track, "listeners"))


def search_songs(config: dict[str, Any], words: str, artist: str = "") -> list[RemoteSong]:
    """The songs Last.fm finds for some words, near an artist's name when given; a search gives listeners, no plays."""
    root = _post_lastfm(config, "track.search", {"track": words, "artist": artist or None, "limit": SEARCH_ITEMS})
    return [RemoteSong(_text(entry, "artist"), _text(entry, "name"), 0, _number(entry, "listeners"))
            for entry in root.iterfind(".//trackmatches/track") if _text(entry, "name")]


def get_track_length(config: dict[str, Any], artist: str, title: str) -> int:
    """The song's length in seconds as Last.fm has it; 0 when it has none, or no such song."""
    track = _track(config, artist, title)
    return 0 if track is None else (_number(track, "duration") or 0) // 1000


def _track(config: dict[str, Any], artist: str, title: str) -> Any | None:
    try:
        root = _post_lastfm(config, "track.getInfo", {"artist": _sent(artist), "track": _sent(title), "autocorrect": 0})
    except LastfmError as error:
        if error.code == _NOT_FOUND_CODE:
            return None
        raise
    track = root.find("track")
    if track is None:
        raise LastfmError("Last.fm track response held no track.", retryable=True, error_kind="malformed_response")
    return track


def _mbid(entry: Any) -> str:
    try:
        return str(uuid.UUID(_text(entry, "mbid")))
    except ValueError:
        return ""


def _items(config: dict[str, Any], method: str, holder: str, item: str, name: str, page: int,
           ) -> tuple[list[PageItem], int]:
    root = _post_lastfm(config, method, {
        "artist": _sent(name), "autocorrect": 0, "limit": ITEMS_PER_PAGE, "page": page})
    listed = root.find(holder)
    pages = (listed.get("totalPages") or "").strip() if listed is not None else ""
    if not pages.isdigit():
        raise LastfmError(f"Last.fm {holder} response did not include its page count.", retryable=True,
                          error_kind="malformed_response")
    found = [PageItem(_text(entry, "name"), _number(entry, "playcount") or 0, _number(entry, "listeners"),
                      _mbid(entry))
             for entry in listed.findall(item)]
    return [entry for entry in found if entry.name], int(pages)


def get_artist_tracks(config: dict[str, Any], name: str, page: int = 1) -> tuple[list[PageItem], int]:
    """One page of the artist's tracks, most played first, and how many pages there are."""
    return _items(config, "artist.getTopTracks", "toptracks", "track", name, page)


def get_artist_albums(config: dict[str, Any], name: str, page: int = 1) -> tuple[list[PageItem], int]:
    return _items(config, "artist.getTopAlbums", "topalbums", "album", name, page)


def get_similar_artists(config: dict[str, Any], name: str, limit: int) -> list[SimilarArtist]:
    root = _post_lastfm(config, "artist.getSimilar", {"artist": _sent(name), "autocorrect": 0, "limit": int(limit)})
    found = []
    for entry in root.findall("similarartists/artist"):
        try:
            score = float(_text(entry, "match") or 0)
        except ValueError:
            score = 0.0
        if _text(entry, "name"):
            found.append(SimilarArtist(_text(entry, "name"), score, _text(entry, "mbid")))
    return found


def get_artist_tags(config: dict[str, Any], name: str) -> list[tuple[str, int]]:
    root = _post_lastfm(config, "artist.getTopTags", {"artist": _sent(name), "autocorrect": 0})
    return [(_text(entry, "name"), _number(entry, "count") or 0)
            for entry in root.findall("toptags/tag") if _text(entry, "name")]


def get_chart_artists(config: dict[str, Any], limit: int) -> list[ArtistTotals]:
    root = _post_lastfm(config, "chart.getTopArtists", {"limit": int(limit)})
    return [ArtistTotals(_text(entry, "name"), _text(entry, "mbid"), _number(entry, "playcount"),
                         _number(entry, "listeners"))
            for entry in root.findall("artists/artist") if _text(entry, "name")]


def get_tag_artists(config: dict[str, Any], tag: str, limit: int) -> list[str]:
    root = _post_lastfm(config, "tag.getTopArtists", {"tag": tag, "limit": int(limit)})
    return [_text(entry, "name") for entry in root.findall("topartists/artist") if _text(entry, "name")]
