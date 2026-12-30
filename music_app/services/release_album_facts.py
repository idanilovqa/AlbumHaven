"""An album known only from a shop or a review: its tracks, date and label from MusicBrainz, else Discogs, and a
cover that is good enough to show.

A cover is square and at least MINIMUM_COVER_EDGE on each side. The picture the site itself shows is taken when it
passes, because that costs one read; otherwise the app's regular cover search is asked by name, and its answer is
used only when it names the same album.
"""
from __future__ import annotations

import io
import re
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from types import SimpleNamespace

from PIL import Image

from music_app.services import musicbrainz_http
from music_app.services.cover_provider_discogs import discogs_api_get_json
from music_app.services.release_genres import genre_for_tags
from music_app.services.release_identity import artist_identity, core_title, date_precision, release_identity_key

COVER_ART_ARCHIVE = "https://coverartarchive.org"
MINIMUM_COVER_EDGE = 300
SEARCHED_COVER_EDGE = 500
_PICTURES_TRIED = 3
_ARTIST_NUMBER = re.compile(r"\*|\s\(\d+\)")  # Discogs numbers namesakes: "Other (3)"


class SourceBusy(Exception):
    """The database refused or did not answer: the album is asked about again later."""


def release_tracks(payload: Mapping[str, object]) -> tuple[list[dict[str, object]], str]:
    """The track list and the label of a MusicBrainz release."""
    tracks = []
    for medium in payload.get("media") or []:
        for track in medium.get("tracks") or []:
            length = track.get("length") or (track.get("recording") or {}).get("length")
            tracks.append({
                "disc": int(medium.get("position") or 1), "position": int(track.get("position") or len(tracks) + 1),
                "title": str(track.get("title") or ""), "length_seconds": round(length / 1000) if length else None,
            })
    labels = [((info.get("label") or {}).get("name") or "") for info in payload.get("label-info") or []]
    return tracks, next((label for label in labels if label), "")


def _quoted(value: str) -> str:
    return value.replace("\\", " ").replace('"', " ")


def musicbrainz_facts(artist: str, title: str, read: Callable[[str], Mapping[str, object] | None]) -> dict[str, object] | None:
    """`read(path)` answers a MusicBrainz address below its base, None when nothing is there."""
    query = urllib.parse.urlencode({
        "query": f'releasegroup:"{_quoted(title)}" AND artist:"{_quoted(artist)}"', "limit": 10, "fmt": "json"})
    for group in (read(f"release-group?{query}") or {}).get("release-groups") or []:
        credited = "".join(str(part.get("name") or "") + str(part.get("joinphrase") or "")
                           for part in group.get("artist-credit") or [])
        if artist_identity(credited) != artist_identity(artist) or core_title(str(group.get("title") or "")) != core_title(title):
            continue
        editions = group.get("releases") or []
        if not editions:
            continue
        # The first edition is the album as it came out; a later one may carry bonus tracks.
        tracks, label = release_tracks(read(f"release/{editions[0]['id']}?inc=recordings+labels&fmt=json") or {})
        dated = date_precision(str(group.get("first-release-date") or ""))
        front = f"{COVER_ART_ARCHIVE}/release-group/{group['id']}/front"
        return {
            "release_mbid": editions[0]["id"], "release_type": "EP" if group.get("primary-type") == "EP" else "Album",
            "release_date": dated[0] if dated else None, "date_precision": dated[1] if dated else None,
            "label": label, "tracks": tracks, "archive_cover": front,
            "tags": [str(tag.get("name") or "") for tag in
                     sorted(group.get("tags") or [], key=lambda tag: int(tag.get("count") or 0), reverse=True)],
        }
    return None


def _seconds(duration: str) -> int | None:
    parts = duration.split(":")
    if not 2 <= len(parts) <= 3 or not all(part.isdigit() for part in parts):
        return None
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def discogs_facts(artist: str, title: str, read: Callable[..., Mapping[str, object] | None]) -> dict[str, object] | None:
    """`read(path, params)` answers a Discogs address, None when it refuses."""
    found = read("/database/search", {"type": "release", "artist": artist, "release_title": title, "per_page": 25}) or {}
    for result in found.get("results") or []:
        credited, _, name = str(result.get("title") or "").partition(" - ")
        if artist_identity(_ARTIST_NUMBER.sub("", credited)) != artist_identity(artist) or core_title(name) != core_title(title):
            continue
        release = read(f"/releases/{int(result['id'])}", None) or {}
        tracks = [track for track in release.get("tracklist") or [] if track.get("type_") in {None, "", "track"}]
        year = str(release.get("year") or result.get("year") or "")
        dated = date_precision(year) if year.isdigit() and int(year) > 1900 else None
        labels = [str(label.get("name") or "") for label in release.get("labels") or []]
        return {
            "release_type": "EP" if "EP" in (result.get("format") or ()) else "Album",
            "release_date": dated[0] if dated else None, "date_precision": dated[1] if dated else None,
            "label": _ARTIST_NUMBER.sub("", labels[0]) if labels else "",
            "tags": [str(tag) for tag in [*(result.get("style") or []), *(result.get("genre") or [])]],
            "tracks": [{"disc": 1, "position": number, "title": str(track.get("title") or ""),
                        "length_seconds": _seconds(str(track.get("duration") or ""))}
                       for number, track in enumerate(tracks, start=1)],
        }
    return None


def album_facts(
    config: Mapping[str, object], artist: str, title: str, *, fetch: Callable[[str], bytes | None],
) -> dict[str, object] | None:
    """What the databases list about the album, with the Cover Art Archive's front cover when it is good enough;
    None when neither knows it. SourceBusy when that could not be found out."""
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "AlbumHaven")
    base = str(config.get("MUSICBRAINZ_BASE_URL") or "https://musicbrainz.org/ws/2").rstrip("/")

    def musicbrainz(path: str) -> Mapping[str, object] | None:
        payload, metadata = musicbrainz_http.get_json(f"{base}/{path}", user_agent, context="release-catalog")
        if payload is None and metadata.get("status") not in {"not_found", "cached_miss"}:
            raise SourceBusy("musicbrainz")
        return payload

    def discogs(path: str, params: Mapping[str, object] | None) -> Mapping[str, object] | None:
        payload = discogs_api_get_json(
            path, user_agent, params=dict(params or {}), context="release-catalog", config=SimpleNamespace(**config))
        if payload is None:
            raise SourceBusy("discogs")
        return payload

    busy = None
    try:
        facts = musicbrainz_facts(artist, title, musicbrainz)
    except SourceBusy as error:
        facts, busy = None, error
    if (facts is None or not facts["tracks"]) and config.get("DISCOGS_AUTH_ENABLED"):
        listed = discogs_facts(artist, title, discogs)
        if facts is None:
            facts = listed
        elif listed and listed["tracks"]:
            facts = {**facts, "tracks": listed["tracks"], "label": facts["label"] or listed["label"],
                     "tags": facts["tags"] or listed["tags"]}
    if facts is None and busy is not None:
        raise busy
    if facts is not None:
        facts["genre"] = genre_for_tags(facts.pop("tags"))
    front = (facts or {}).get("archive_cover")
    if front and is_good_cover(fetch(f"{front}-500")):
        facts.update(cover_url=front, cover_thumbnail_url=f"{front}-500")
    return facts


# --- covers ------------------------------------------------------------------------------------------------------

def larger_picture(url: str) -> str:
    """The full-size address behind a blog's thumbnail."""
    if "blogspot" in url or "googleusercontent" in url:
        return re.sub(r"/s\d+(?:-[a-z0-9]+)*/", "/s1200/", url)
    return re.sub(r"-\d{2,4}x\d{2,4}(?=\.(?:jpe?g|png|webp)(?:$|\?))", "", url)


def is_good_cover(payload: bytes | None) -> bool:
    if not payload:
        return False
    try:
        with Image.open(io.BytesIO(payload)) as image:
            width, height = image.size
    except Exception:  # not a picture Pillow reads: not one to show either
        return False
    return min(width, height) >= MINIMUM_COVER_EDGE and 0.92 <= width / height <= 1.08


def find_cover(
    artist: str, title: str, pictures: Iterable[str], *, fetch: Callable[[str], bytes | None],
    search: Callable[[str, str], object | None],
) -> str:
    """The address of a cover worth showing, or ''."""
    for picture in list(dict.fromkeys(pictures))[:_PICTURES_TRIED]:
        for url in dict.fromkeys((larger_picture(picture), picture)):
            if url.startswith("https://") and is_good_cover(fetch(url)):
                return url
    found = search(artist, title)
    if found is None or not str(found.url).startswith("https://"):
        return ""
    same = release_identity_key(found.matched_artist, found.matched_album) == release_identity_key(artist, title)
    return str(found.url) if same and is_good_cover(found.raw_bytes or fetch(found.url)) else ""
