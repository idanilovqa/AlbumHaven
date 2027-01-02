"""A small MusicBrainz mirror for the song tests (Delivery 5): releases, recordings and works in the web
service's own shape, served through ``MusicBrainzClient``'s ``get_json``. Invented data only."""
from __future__ import annotations

import urllib.parse

from music_app.services.musicbrainz_client import MusicBrainzClient

BAND = "0000000b-0000-4000-8000-000000000001"
OTHER_BAND = "0000000b-0000-4000-8000-000000000002"
WRITER = "0000000b-0000-4000-8000-000000000003"


def mbid(kind: str, number: int) -> str:
    return f"0000000{kind}-0000-4000-8000-{number:012d}"


def release_id(number: int) -> str:
    return mbid("a", number)


def recording_id(number: int) -> str:
    return mbid("c", number)


def work_id(number: int) -> str:
    return mbid("d", number)


def credit(artist: str = BAND, name: str = "Amberline") -> list[dict[str, object]]:
    return [{"name": name, "joinphrase": "", "artist": {"id": artist, "name": name}}]


def relation(kind: str, target: str, entity: dict[str, object], *, direction: str = "forward", attributes=(),
             begin=None, end=None, key=None) -> dict[str, object]:
    return {"type": kind, "target-type": target, "direction": direction, "attributes": list(attributes),
            "begin": begin, "end": end, **({"ordering-key": key} if key else {}), target: entity}


def work(number: int, title: str, *, languages=("eng",), relations=(), kind=None, aliases=()) -> dict[str, object]:
    return {"id": work_id(number), "title": title, "languages": list(languages), "type": kind,
            "relations": list(relations), "aliases": list(aliases)}


def recording(number: int, title: str, *, seconds=200, works=(), attributes=(), begin=None, relations=(),
              artist=None) -> dict[str, object]:
    return {"id": recording_id(number), "title": title, "length": seconds * 1000, "disambiguation": "",
            "artist-credit": artist or credit(), "relations": [
                *(relation("performance", "work", item, attributes=attributes, begin=begin) for item in works),
                *relations]}


def release(number: int, recordings, *, title="Glass Harbour", discs=None) -> dict[str, object]:
    media = [[row for row in recordings]] if discs is None else discs
    return {"id": release_id(number), "title": title, "artist-credit": credit(), "media": [
        {"position": position, "track-count": len(tracks), "format": "CD", "tracks": [
            {"position": index, "title": row["title"], "length": row["length"], "recording": row,
             "artist-credit": credit()} for index, row in enumerate(tracks, start=1)]}
        for position, tracks in enumerate(media, start=1)]}


class SongsMirror:
    """Answers by path; ``down`` answers 503; every request is kept in ``requests``."""

    def __init__(self) -> None:
        self.entities: dict[str, dict[str, object]] = {}
        self.releases_of: dict[str, list[dict[str, object]]] = {}
        self.group_releases: dict[str, list[dict[str, object]]] = {}
        self.down = False
        self.requests: list[str] = []
        self.client = MusicBrainzClient(base_url="http://mirror.test/ws/2", user_agent="Test", get_json=self._get)

    def add(self, kind: str, *entities: dict[str, object]) -> None:
        self.entities.update({f"{kind}/{entity['id']}": entity for entity in entities})

    def _get(self, url: str, _agent: str, *_args, **_kwargs):
        parts = urllib.parse.urlsplit(url)
        path, query = parts.path.removeprefix("/ws/2/"), dict(urllib.parse.parse_qsl(parts.query))
        self.requests.append(path if "/" in path else f"{path}?{next(iter(query))}")
        if self.down:
            return None, {"status": "http_error", "http_status": 503}
        if path == "release":
            found = self.releases_of.get(query["recording"], []) if "recording" in query \
                else self.group_releases.get(query["release-group"], [])
            return {"releases": found, "release-count": len(found)}, {"status": "ok"}
        found = self.entities.get(path)
        return (found, {"status": "ok"}) if found else (None, {"status": "http_error", "http_status": 404})
