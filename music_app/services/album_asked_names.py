"""An album's corrected names, title and track numbers, which count from their place in the Edits Queue on, written into
the files or not: what it is searched by, and what a proof compares.

One exception: the source a correction came from is judged by the files' own values, or it would prove itself."""
from __future__ import annotations

import re
from collections.abc import Mapping

from music_app.services.album_songs import album_songs

_DISCOGS_RELEASE = re.compile(r"discogs\.com/(?:[a-z]{2}/)?release/(\d+)")
_MUSICBRAINZ_RELEASE = re.compile(r"musicbrainz\.org/release/([0-9a-f-]{36})")


def asked_names(album: Mapping[str, object]) -> list[tuple[str, str]]:
    """Artist and title: the corrected ones first, and the files' own where they differ."""
    own = str(album.get("artist") or ""), str(album.get("title") or "")
    corrected = str(album.get("corrected_artist") or own[0]), str(album.get("corrected_title") or own[1])
    return list(dict.fromkeys((corrected, own)))


def _address(url: object) -> str:
    return re.sub(r"^https?://(?:www\.)?", "", str(url or "").strip().casefold()).rstrip("/")


def _is_their_source(source: Mapping[str, object], url: str, release_mbid: str, discogs_release_id: str) -> bool:
    address = _address(url)
    release_mbid = release_mbid or (found[1] if (found := _MUSICBRAINZ_RELEASE.search(address)) else "")
    discogs_release_id = discogs_release_id or (found[1] if (found := _DISCOGS_RELEASE.search(address)) else "")
    return bool(address and address == _address(source.get("url"))
                or release_mbid and release_mbid == str(source.get("release_mbid") or "").casefold()
                or discogs_release_id and discogs_release_id == str(source.get("discogs_release_id") or ""))


def compared(album: Mapping[str, object], *, url: object = None, release_mbid: object = None,
             discogs_release_id: object = None) -> Mapping[str, object]:
    """``album`` as it is compared with the page at ``url`` or with a release: its corrected artist and title and each
    track's corrected title and number in place of the files' own. The files' own stay where that page or release is the
    source the corrections came from (``corrected_from``: {url, release_mbid, discogs_release_id}). A track keeps its file's
    number as ``file_track_number``, by which the file is known.

    An album whose files hold several songs each (``album_songs``) is compared by those songs, ``songs_in_files`` saying how
    many files they are in: nothing pairs such a song with a file."""
    judged = str(url or ""), str(release_mbid or "").casefold(), str(discogs_release_id or "")
    if not album.get("songs_in_files") and (found := album_songs(album)) and not _is_their_source(found[1], *judged):
        # Files that hold several songs each are compared by those songs, unless what is judged is what told them.
        album = {**album, "tracks": found[0], "songs_in_files": len(album["tracks"])}
    tracks = album.get("tracks") or []
    if not (album.get("corrected_title") or album.get("corrected_artist")
            or any(track.get("corrected_title") or track.get("corrected_track_number") for track in tracks)) \
            or _is_their_source(album.get("corrected_from") or {}, *judged):
        return album
    return {**album, "title": album.get("corrected_title") or album.get("title"), "artist": album.get("corrected_artist") or album.get("artist"),
            "tracks": [{**track, "title": track.get("corrected_title") or track.get("title"), "file_track_number": track.get("file_track_number", track.get("track_number")),
                        "track_number": track.get("corrected_track_number") or track.get("track_number")} for track in tracks]}
