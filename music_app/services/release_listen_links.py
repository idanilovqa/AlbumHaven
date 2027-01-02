"""Where an album can be listened to (owner, 2027-01-01): its page at each streaming service, found in the background
and kept per album. Album Details reads what is kept; a click never searches.

A link is kept only for an album of the same name by the same artist: a wrong link is worse than none. An album no
service has yet gets the links of its songs that are out on their own, a single before the album.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from urllib.parse import urlencode, urlsplit

from music_app.services.release_identity import artist_identity, core_title, release_identity_key

LISTEN_SERVICES = ("spotify", "apple", "deezer", "bandcamp", "youtube")
TRACKS_ASKED = 12
_DEEZER = "https://api.deezer.com/search/"
_ITUNES = "https://itunes.apple.com/search?"
_HOSTS = {
    "open.spotify.com": "spotify", "music.apple.com": "apple", "www.deezer.com": "deezer", "deezer.com": "deezer",
    "music.youtube.com": "youtube",
}
# Apple names a single and an EP in the album's name.
_APPLE_KIND = re.compile(r"\s+-\s+(?:single|ep)$", re.I)
Read = Callable[[str], Mapping[str, object] | None]


def service_of(url: str) -> str:
    """The service a page belongs to; '' for any other address."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        return ""
    return _HOSTS.get(host) or ("bandcamp" if host.endswith(".bandcamp.com") else "")


def musicbrainz_links(release: Mapping[str, object] | None) -> dict[str, str]:
    """The album's pages MusicBrainz lists for this edition, one per service."""
    links: dict[str, str] = {}
    for relation in (release or {}).get("relations") or ():
        url = str((relation.get("url") or {}).get("resource") or "") if isinstance(relation, Mapping) else ""
        service, path = service_of(url), urlsplit(url).path
        # A service's page of the artist or of one song is not the album's.
        if service and ("/album/" in path or (service == "youtube" and path.startswith(("/playlist", "/browse/")))):
            links.setdefault(service, url)
    return links


def _same_album(artist: str, title: str, other_artist: str, other_title: str) -> bool:
    return release_identity_key(artist, title) == release_identity_key(other_artist, other_title)


def _same_song(artist: str, title: str, other_artist: str, other_title: str) -> bool:
    return artist_identity(artist) == artist_identity(other_artist) and core_title(title) == core_title(other_title)


def deezer_album(artist: str, title: str, read: Read) -> str:
    found = read(_DEEZER + "album?" + urlencode({"q": f'artist:"{artist}" album:"{title}"', "limit": 10})) or {}
    for item in found.get("data") or ():
        link = str(item.get("link") or "")
        if service_of(link) == "deezer" and _same_album(
                artist, title, str((item.get("artist") or {}).get("name") or ""), str(item.get("title") or "")):
            return link
    return ""


def apple_album(artist: str, title: str, read: Read) -> str:
    found = read(_ITUNES + urlencode({"term": f"{artist} {title}", "entity": "album", "limit": 10})) or {}
    for item in found.get("results") or ():
        link = str(item.get("collectionViewUrl") or "").split("?")[0]
        name = _APPLE_KIND.sub("", str(item.get("collectionName") or ""))
        if service_of(link) == "apple" and _same_album(artist, title, str(item.get("artistName") or ""), name):
            return link
    return ""


def album_links(album: Mapping[str, object], *, read: Read, musicbrainz: Read) -> dict[str, str]:
    """The album's page at each service that has it. MusicBrainz is asked first, for the edition it knows."""
    artist, title = str(album["artist"]), str(album["title"])
    links = musicbrainz_links(
        musicbrainz(f"release/{album['release_mbid']}?inc=url-rels&fmt=json")) if album.get("release_mbid") else {}
    for service, find in (("deezer", deezer_album), ("apple", apple_album)):
        if service not in links:
            link = find(artist, title, read)
            if link:
                links[service] = link
    return links


def _deezer_song(artist: str, title: str, read: Read) -> str:
    found = read(_DEEZER + "track?" + urlencode({"q": f'artist:"{artist}" track:"{title}"', "limit": 5})) or {}
    for item in found.get("data") or ():
        link = str(item.get("link") or "")
        if service_of(link) == "deezer" and _same_song(
                artist, title, str((item.get("artist") or {}).get("name") or ""), str(item.get("title") or "")):
            return link
    return ""


def _apple_song(artist: str, title: str, read: Read) -> str:
    found = read(_ITUNES + urlencode({"term": f"{artist} {title}", "entity": "song", "limit": 5})) or {}
    for item in found.get("results") or ():
        link = str(item.get("trackViewUrl") or "").split("&uo=")[0]
        if service_of(link) == "apple" and _same_song(
                artist, title, str(item.get("artistName") or ""), str(item.get("trackName") or "")):
            return link
    return ""


def song_links(artist: str, titles: Iterable[str], *, read: Read) -> dict[str, dict[str, str]]:
    """For an album no service has yet: each of its first songs that is out on its own, by the song's name."""
    found: dict[str, dict[str, str]] = {}
    for title in [title for title in dict.fromkeys(titles) if title][:TRACKS_ASKED]:
        links = {service: link for service, link in (
            ("deezer", _deezer_song(artist, title, read)), ("apple", _apple_song(artist, title, read))) if link}
        if links:
            found[title] = links
    return found
