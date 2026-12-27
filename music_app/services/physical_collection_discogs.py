"""Discogs edition lookups for the physical collection.

Only a user's own action reaches Discogs here (a search, or adding an edition); no page load does. The shared
Discogs client of the MusicBrainz deliveries replaces this module's transport when it reaches main.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
import re
import threading
import time
import unicodedata

_REQUESTS_PER_MINUTE = 50  # Discogs allows 60 for the whole application key; the cover search shares it.
_PAGE_SIZE = 50
_ARTIST_NUMBER = re.compile(r"\s+\(\d+\)$")
_BRACKETED = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
_BARCODE = re.compile(r"\d{8,14}")


class DiscogsUnavailable(Exception):
    """Discogs did not answer, refused, or no application key is configured."""


def album_match_key(artist: object, title: object) -> str:
    """One key for "the same album": case, accents, punctuation, a leading The, bracketed suffixes and a
    translated title after " = " ignored."""
    def part(value: object) -> str:
        raw = str(value or "").partition(" = ")[0]
        text = unicodedata.normalize("NFKD", _BRACKETED.sub("", raw).strip() or raw).casefold()
        text = "".join(char for char in text if char.isalnum())
        return text[3:] if text.startswith("the") and len(text) > 3 else text
    return f"{part(artist)}\x1f{part(title)}"


def _text(value: object, limit: int = 300) -> str:
    return " ".join(str(value or "").split())[:limit]


def _first(value: object) -> str:
    return _text(value[0]) if isinstance(value, list) and value else _text(value) if isinstance(value, str) else ""


def _year(value: object) -> int | None:
    match = re.match(r"\d{4}", str(value or ""))
    year = int(match.group()) if match else 0
    return year if 1860 <= year <= 2200 else None


def _positive(value: object) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _artist_name(value: object) -> str:
    return _ARTIST_NUMBER.sub("", _text(value))


class DiscogsEditions:
    def __init__(self, get_json: Callable[..., dict | None], *, configured: bool, clock=time.monotonic, sleep=time.sleep):
        self._get_json = get_json
        self._configured = configured
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._recent: deque[float] = deque()

    def reserve(self) -> None:
        """Takes one request of the per-minute allowance, or refuses. Every Discogs request of the app passes here."""
        if not self._configured:
            raise DiscogsUnavailable("not_configured")
        with self._lock:
            now = self._clock()
            while self._recent and now - self._recent[0] >= 60:
                self._recent.popleft()
            if len(self._recent) >= _REQUESTS_PER_MINUTE:
                raise DiscogsUnavailable("busy")
            self._recent.append(now)

    def _get(self, path: str, params: dict[str, object]) -> dict:
        self.reserve()
        payload = self._get_json(path, params)
        if not isinstance(payload, dict):
            raise DiscogsUnavailable("unreachable")
        return payload

    def search(self, text: str, *, format: str = "", country: str = "", year: str = "") -> list[dict[str, object]]:
        """Barcode, then catalogue number, then free text; stops at the first step with results."""
        query = _text(text, 200)
        if not query:
            return []
        filters = {"type": "release", "per_page": _PAGE_SIZE, "format": _text(format, 40), "country": _text(country, 60), "year": _text(year, 4)}
        digits = re.sub(r"[\s-]", "", query)
        steps: list[dict[str, object]] = []
        if _BARCODE.fullmatch(digits):
            steps.append({"barcode": digits})
            steps.append({"barcode": digits[1:] if digits.startswith("0") else f"0{digits}"})
        return self._first_found(steps + [{"catno": query}, {"q": query}], filters)

    def search_printed(self, facts: dict[str, str]) -> list[dict[str, object]]:
        """The editions that carry what was read from a record: its barcode, then its catalogue number with the label,
        with the artist, then artist and title."""
        artist, title, label, number, barcode = (_text(facts.get(name), 120) for name in ("artist", "title", "label", "catalog_number", "barcode"))
        steps: list[dict[str, object]] = [{"barcode": barcode}] if barcode else []
        steps += [{"catno": number, name: value} for name, value in (("label", label), ("artist", artist)) if number and value]
        if number and not (label or artist):
            steps.append({"catno": number})
        if title:
            steps.append({"release_title": title, **({"artist": artist} if artist else {})})
        return self._first_found(steps, {"type": "release", "per_page": _PAGE_SIZE})

    def _first_found(self, steps: list[dict[str, object]], filters: dict[str, object]) -> list[dict[str, object]]:
        for step in steps:
            results = self._get("/database/search", {**filters, **step}).get("results")
            rows = [row for row in (self._search_row(item) for item in results or []) if row]
            if rows:
                return rows
        return []

    def album_editions(self, artist: str, title: str, *, format: str = "", country: str = "", year: str = "") -> dict[str, object]:
        """The editions of one album: its Discogs master's versions, or a plain search when it has no master.

        `choices` holds the formats, countries and years Discogs has for this album, for the three filters."""
        found = self._get("/database/search", {"type": "master", "artist": _text(artist, 200), "release_title": _text(title, 200), "per_page": 5}).get("results")
        master_id = next((_positive(item.get("id")) for item in found or [] if isinstance(item, dict)), None)
        if master_id is None:
            results = self._get("/database/search", {
                "type": "release", "artist": _text(artist, 200), "release_title": _text(title, 200), "per_page": _PAGE_SIZE,
                "format": _text(format, 40), "country": _text(country, 60), "year": _text(year, 4),
            }).get("results")
            return {"editions": [row for row in (self._search_row(item) for item in results or []) if row], "choices": {}}
        payload = self._get(f"/masters/{master_id}/versions", {
            "per_page": 100, "sort": "released", "format": _text(format, 40), "country": _text(country, 60), "released": _text(year, 4),
        })
        choices = {}
        for facet in payload.get("filter_facets") or []:
            name = {"format": "format", "country": "country", "released": "year"}.get(facet.get("id")) if isinstance(facet, dict) else None
            if name:
                choices[name] = [_text(value.get("value"), 60) for value in facet.get("values") or [] if isinstance(value, dict) and _text(value.get("value"), 60)][:200]
        rows = []
        for item in payload.get("versions") or []:
            release_id = _positive(item.get("id")) if isinstance(item, dict) else None
            if release_id is None:
                continue
            rows.append({
                "release_id": release_id, "master_id": master_id, "artist": _text(artist), "title": _text(item.get("title")) or _text(title),
                "year": _year(item.get("released")), "country": _text(item.get("country"), 60),
                "format": _text(", ".join(part for part in (_first(item.get("major_formats")), _text(item.get("format"))) if part), 120),
                "label": _text(item.get("label")), "catalog_number": _text(item.get("catno"), 120), "thumbnail_url": _thumbnail(item.get("thumb")),
            })
        return {"editions": rows, "choices": choices}

    def release(self, release_id: int) -> dict[str, object]:
        """The stored facts of one edition, read when a user adds it."""
        payload = self._get(f"/releases/{int(release_id)}", {})
        if _positive(payload.get("id")) != int(release_id):
            raise DiscogsUnavailable("unreachable")
        artists = [_artist_name(item.get("name")) for item in payload.get("artists") or [] if isinstance(item, dict)]
        formats = payload.get("formats") if isinstance(payload.get("formats"), list) else []
        first_format = formats[0] if formats and isinstance(formats[0], dict) else {}
        labels = payload.get("labels") if isinstance(payload.get("labels"), list) else []
        first_label = labels[0] if labels and isinstance(labels[0], dict) else {}
        barcode = next((
            re.sub(r"[\s-]", "", str(item.get("value") or "")) for item in payload.get("identifiers") or []
            if isinstance(item, dict) and str(item.get("type") or "").casefold() == "barcode"
        ), "")
        artist = _text(", ".join(name for name in artists if name)) or "Unknown artist"
        title = _text(payload.get("title")) or "Untitled"
        descriptions = [part for part in first_format.get("descriptions") or [] if isinstance(part, str)]
        return {
            "release_id": int(release_id), "master_id": _positive(payload.get("master_id")), "artist": artist, "title": title,
            "album_match_key": album_match_key(artist, title), "year": _year(payload.get("year")),
            "country": _text(payload.get("country"), 60),
            "format": _text(", ".join([part for part in [_text(first_format.get("name"))] if part] + descriptions), 120),
            "label": _text(first_label.get("name")), "catalog_number": _text(first_label.get("catno"), 120),
            "barcode": barcode[:40], "thumbnail_url": _thumbnail(payload.get("thumb")),
            "cover_url": next((_thumbnail(image.get("uri")) for image in payload.get("images") or [] if isinstance(image, dict)), ""),
        }

    @staticmethod
    def _search_row(item: object) -> dict[str, object] | None:
        release_id = _positive(item.get("id")) if isinstance(item, dict) else None
        if release_id is None:
            return None
        artist, separator, title = _text(item.get("title")).partition(" - ")
        return {
            "release_id": release_id, "master_id": _positive(item.get("master_id")),
            "artist": _artist_name(artist) if separator else "", "title": title if separator else artist,
            "year": _year(item.get("year")), "country": _text(item.get("country"), 60),
            "format": _text(", ".join(part for part in item.get("format") or [] if isinstance(part, str)), 120),
            "label": _first(item.get("label")), "catalog_number": _text(item.get("catno"), 120), "thumbnail_url": _thumbnail(item.get("thumb")),
        }


def edition_from_basic_information(info: object) -> dict[str, object] | None:
    """The stored facts of an edition, from the `basic_information` of a Discogs collection or want list entry."""
    release_id = _positive(info.get("id")) if isinstance(info, dict) else None
    if release_id is None:
        return None
    first = lambda value: value[0] if isinstance(value, list) and value and isinstance(value[0], dict) else {}  # noqa: E731
    artists = [_artist_name(item.get("name")) for item in info.get("artists") or [] if isinstance(item, dict)]
    artist = _text(", ".join(name for name in artists if name)) or "Unknown artist"
    title = _text(info.get("title")) or "Untitled"
    medium, label = first(info.get("formats")), first(info.get("labels"))
    descriptions = [part for part in medium.get("descriptions") or [] if isinstance(part, str)]
    return {
        "release_id": release_id, "master_id": _positive(info.get("master_id")), "artist": artist, "title": title,
        "album_match_key": album_match_key(artist, title), "year": _year(info.get("year")), "country": "",
        "format": _text(", ".join([part for part in [_text(medium.get("name"))] if part] + descriptions), 120),
        "label": _text(label.get("name")), "catalog_number": _text(label.get("catno"), 120), "barcode": "",
        "thumbnail_url": _thumbnail(info.get("thumb")), "cover_url": _thumbnail(info.get("cover_image")),
    }


def _thumbnail(value: object) -> str:
    """A picture address safe to put in a page: https only."""
    url = str(value or "").strip()
    return url if url.startswith("https://") and len(url) <= 600 and not any(char in url for char in "\"'<> ") else ""


_shared: DiscogsEditions | None = None
_shared_lock = threading.Lock()


def shared_discogs_editions() -> DiscogsEditions:
    """One instance per process, so every request shares the per-minute allowance."""
    global _shared
    with _shared_lock:
        if _shared is None:
            from config import Config
            from music_app.services.cover_provider_runtime import discogs_api_get_json

            _shared = DiscogsEditions(
                lambda path, params: discogs_api_get_json(path, Config.MUSICBRAINZ_USER_AGENT, params=params, context="physical-collection"),
                configured=bool(Config.DISCOGS_AUTH_ENABLED),
            )
        return _shared
