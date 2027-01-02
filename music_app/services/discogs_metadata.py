"""The one Discogs database client: the MusicBrainz fallback (Delivery 2, S3), the per-album lookups
and the edition check of every album (Delivery 4).

Requests use the operator's Discogs key and secret, are paced under Discogs' rate limit, and keep a
404 and a rate limit apart from an outage. Each method returns plain projections of the fields read.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

from config import Config
from music_app.services.cover_provider_discogs import discogs_auth_headers
from music_app.services.discogs_profile_country import profile_origin_country
from music_app.services.release_versions import names_instrumental, whole_instrumental

JsonDict = dict[str, object]
# ``get_json(path, params) -> dict | None``; None is a provider failure (rate limit,
# network, authentication), never "not found".
DiscogsGetter = Callable[[str, dict[str, object]], "JsonDict | None"]
_PACE = threading.Lock()
_LAST_REQUEST = [0.0]
_MIN_INTERVAL_SECONDS = 1.05
# The answer a getter gives for Discogs' 404: the entity does not exist (not an outage).
NOT_FOUND = "__not_found__"
# The answer for Discogs' 429, and for a request held back while its rest lasts (not an outage).
RATE_LIMITED = "__rate_limited__"
# How long Discogs asked this process to rest after a 429 (monotonic seconds), and the usual rest.
_RESTS_UNTIL = [0.0]
_REST_SECONDS = 60.0
_LONGEST_REST_SECONDS = 300.0
# The cover providers spend the same allowance: this near its end, requests are spread further apart.
_FEW_LEFT = 5
_SLOW_INTERVAL_SECONDS = 5.0
_IMAGES_KEPT = 60


def has_discogs_key(config: Mapping[str, object]) -> bool:
    """Whether the operator set Discogs' key and secret: without them nothing asks Discogs."""
    return all(str(config.get(name) or "").strip() for name in ("DISCOGS_CONSUMER_KEY", "DISCOGS_CONSUMER_SECRET"))


def discogs_rests() -> bool:
    """Whether Discogs told this process to wait: no request is sent until it may be."""
    return time.monotonic() < _RESTS_UNTIL[0]


def _rest(retry_after: object) -> None:
    seconds = float(retry_after) if str(retry_after or "").strip().isdigit() else _REST_SECONDS
    _RESTS_UNTIL[0] = time.monotonic() + min(max(seconds, 1.0), _LONGEST_REST_SECONDS)


def _heed_allowance(remaining: object) -> None:
    """Discogs says how many requests its moving minute still allows."""
    if str(remaining or "").strip().isdigit() and int(remaining) <= _FEW_LEFT:
        _LAST_REQUEST[0] = time.monotonic() + _SLOW_INTERVAL_SECONDS - _MIN_INTERVAL_SECONDS


def discogs_get_json(path: str, params: dict[str, object], *, user_agent: str, config=None,
                     timeout: float = 15.0) -> JsonDict | None:
    """One authenticated Discogs database request that keeps a 404 apart from an outage
    and a rate limit (the cover providers' transport reports all as no payload). None for network
    and server errors, which the job retries later."""
    config = config or Config
    if discogs_rests():
        return {RATE_LIMITED: True}
    with _PACE:
        # Discogs allows 60 authenticated requests a minute.
        wait = _LAST_REQUEST[0] + _MIN_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST[0] = time.monotonic()
    base = str(getattr(config, "DISCOGS_API_BASE_URL", "") or "https://api.discogs.com").rstrip("/")
    query = urllib.parse.urlencode({key: value for key, value in params.items() if value is not None})
    request = urllib.request.Request(f"{base}{path}" + (f"?{query}" if query else ""), headers={
        "User-Agent": user_agent, "Accept": "application/json", **discogs_auth_headers(config=config)})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            _heed_allowance((getattr(response, "headers", None) or {}).get("X-Discogs-Ratelimit-Remaining"))
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 429:
            _rest((error.headers or {}).get("Retry-After"))
            return {RATE_LIMITED: True}
        return {NOT_FOUND: True} if error.code == 404 else None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


_DURATION = re.compile(r"^(?:(\d+):)?(\d{1,3}):(\d{2})$")
_TRAILING_NUMBER = re.compile(r"\s+\(\d+\)$")


def duration_ms(value: object) -> int | None:
    """Discogs writes durations as "m:ss" or "h:mm:ss"; empty means unknown."""
    match = _DURATION.match(str(value or "").strip())
    if not match:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return ((hours * 60 + minutes) * 60 + seconds) * 1000


def artist_name(value: object) -> str:
    """Discogs numbers same-named artists: "Twin Name (2)" is "Twin Name"."""
    return _TRAILING_NUMBER.sub("", str(value or "").strip())


# Discogs credits a compilation to its artist "Various".
VARIOUS_ARTISTS_ID = 194


def credited_name(artist: Mapping[str, object], name: object) -> str:
    """``name`` as an album shows it: "Various Artists" where the credit is Discogs' "Various"."""
    return "Various Artists" if str(artist.get("id") or "") == str(VARIOUS_ARTISTS_ID) else artist_name(name)


# "1-3", "CD2-4", "2.07": the disc before the separator; a plain "3" or "A1" is disc 1.
_DISC_POSITION = re.compile(r"^(?:cd|dis[ck])?\s*(\d+)[-.]\d", re.IGNORECASE)


def _disc(position: object) -> int:
    match = _DISC_POSITION.match(str(position or "").strip())
    return int(match.group(1)) if match else 1


# "CD-3", "DVD-1", "DVD1-3": the medium before the separator, with or without its number.
_MEDIUM_POSITION = re.compile(r"^(cd|sacd|dvd|bd|lp)\s*(\d*)\s*[-.]\s*\w", re.IGNORECASE)


def _number_media(tracks: list[JsonDict]) -> None:
    """Positions that name their medium without a disc number ("CD-3", "DVD-1") are one disc for each medium, in
    the order listed: a CD and the DVD beside it are never one disc."""
    media = [match and (match.group(1).lower(), match.group(2))
             for match in (_MEDIUM_POSITION.match(track["position"].strip()) for track in tracks)]
    if not any(medium and (medium[0] != "cd" or not medium[1]) for medium in media):
        return
    # After the discs of the positions that name none: "1" to "10" beside "DVD-1" are the CD, disc 1.
    plain = max((track["disc"] for track, medium in zip(tracks, media) if not medium), default=0)
    discs = {medium: disc for disc, medium in enumerate(dict.fromkeys(filter(None, media)), start=plain + 1)}
    for track, medium in zip(tracks, media):
        if medium:
            track["disc"] = discs[medium]


def _credits(items: object) -> list[JsonDict]:
    return [{"id": int(item["id"]), "name": credited_name(item, item.get("name")),
             "anv": str(item.get("anv") or "") or None, "join": str(item.get("join") or "")}
            for item in items or [] if isinstance(item, dict) and str(item.get("id") or "").isdigit()]


def _relations(items: object) -> list[JsonDict]:
    """A band's members or an artist's bands, each once: ``active`` False for a former one, None when
    Discogs does not say."""
    related = {int(item["id"]): {"id": int(item["id"]), "name": artist_name(item.get("name")),
                                 "active": item["active"] if isinstance(item.get("active"), bool) else None}
               for item in items or [] if isinstance(item, dict) and str(item.get("id") or "").isdigit()
               and artist_name(item.get("name"))}
    return list(related.values())


def _images(items: object) -> list[JsonDict]:
    """Where a release's images are and how large, the primary first; no picture is fetched."""
    images = [{"type": "primary" if item.get("type") == "primary" else "secondary", "url": _text(item.get("uri")),
               "thumb_url": _text(item.get("uri150")),
               **{side: int(item[side]) if str(item.get(side) or "").isdigit() else None
                  for side in ("width", "height")}}
              for item in items or [] if isinstance(item, dict) and str(item.get("uri") or "").startswith("https://")]
    return sorted(images, key=lambda image: image["type"] != "primary")[:_IMAGES_KEPT]


def _text(value: object) -> str | None:
    return str(value or "").strip() or None


def _texts(values: object) -> list[str]:
    return [text for text in map(_text, values or []) if text]


def _extra_credits(items: object, *, applies_to: bool) -> list[JsonDict]:
    """Discogs' ``extraartists``: writers, composers, producers, each with its role; a release's
    credit also names the tracks it applies to ("A1, A3"), none when it applies to all."""
    return [{"id": int(item["id"]), "name": artist_name(item.get("name")), "anv": _text(item.get("anv")),
             "role": _text(item.get("role")), **({"tracks": _text(item.get("tracks"))} if applies_to else {})}
            for item in items or [] if isinstance(item, dict) and str(item.get("id") or "").isdigit()]


_RELEASED = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")


def release_date(value: object) -> str | None:
    """Discogs' release date, to the precision it knows: "1999-03-00" is "1999-03"."""
    match = _RELEASED.match(str(value or "").strip())
    if not match or match.group(1) == "0000":
        return None
    parts = [match.group(1)]
    for part in match.groups()[1:]:
        if not part or part == "00":
            break
        parts.append(part)
    return "-".join(parts)


# A suite part's own numeral before its song: "I. Roots", "II - Bark", "4: Crown".
_PART_NUMERAL = re.compile(r"^\s*(?P<numeral>[IVXL]{1,6}|\d{1,2})\s*[.:)\-–—]\s*(?P<song>\S.*)$")
_ROMAN_VALUES = (("L", 50), ("XL", 40), ("X", 10), ("IX", 9), ("V", 5), ("IV", 4), ("I", 1))


def _roman(number: int) -> str:
    text = ""
    for numeral, value in _ROMAN_VALUES:
        while number >= value:
            text, number = text + numeral, number - value
    return text


def _suite_part_title(suite: str, number: int, title: object) -> str:
    """A suite's sub-track as "<Suite> - <Roman> - <song>": the numeral its own title leads with,
    in Roman, else its place in the suite."""
    song = str(title or "").strip()
    found = _PART_NUMERAL.match(song)
    if found:
        numeral, song = found.group("numeral"), found.group("song").strip()
        number = int(numeral) if numeral.isdigit() else number
        roman = _roman(number) if numeral.isdigit() else numeral
    else:
        roman = _roman(number)
    return " - ".join(part for part in (suite, roman, song) if part)


class DiscogsMetadataClient:
    def __init__(self, get_json: DiscogsGetter) -> None:
        self._get_json = get_json
        self._counting = threading.local()

    @contextmanager
    def counting(self) -> Iterator[list[int]]:
        """Within the block, the one-item list holds the number of requests this thread has sent: each lane of the
        worker counts its own."""
        self._counting.sent = sent = [0]
        try:
            yield sent
        finally:
            self._counting.sent = None

    def _get(self, path: str, **params: object) -> JsonDict:
        if (sent := getattr(self._counting, "sent", None)) is not None:
            sent[0] += 1
        payload = self._get_json(path, {key: value for key, value in params.items() if value is not None})
        if payload is None:
            return {"classification": "provider_unavailable"}
        if isinstance(payload, dict) and payload.get(NOT_FOUND):
            # A search can list an artist Discogs has since removed or merged.
            return {"classification": "not_found"}
        if isinstance(payload, dict) and payload.get(RATE_LIMITED):
            return {"classification": "rate_limited"}
        if not isinstance(payload, dict):
            return {"classification": "invalid_response"}
        return {"classification": "complete", "payload": payload}

    def search_artists(self, name: str, *, limit: int = 10) -> JsonDict:
        found = self._get("/database/search", q=name, type="artist", per_page=limit)
        if found["classification"] != "complete":
            return found
        return {"classification": "complete", "artists": [
            {"id": int(item["id"]), "name": artist_name(item.get("title"))}
            for item in found["payload"].get("results") or [] if isinstance(item, dict) and item.get("id")]}

    def search_releases(self, *, barcode: str | None = None, artist: str | None = None,
                        title: str | None = None, query: str | None = None, track: str | None = None,
                        limit: int = 5) -> JsonDict:
        """Releases by barcode, by artist and title (S8 sub-sections) or song (``track``), or by free text (``query``).
        Candidates only: a release counts once its title, track titles and track count agree."""
        found = self._get("/database/search", type="release", barcode=barcode or None, artist=artist or None,
                          release_title=title or None, track=track or None, q=query or None, per_page=limit)
        if found["classification"] != "complete":
            return found
        return {"classification": "complete", "releases": [
            {"id": int(item["id"]), "title": str(item.get("title") or ""), "year": str(item.get("year") or "") or None,
             **({"master_id": int(item["master_id"])}
                if str(item.get("master_id") or "").isdigit() and int(item["master_id"]) else {})}
            for item in found["payload"].get("results") or [] if isinstance(item, dict)
            and str(item.get("id") or "").isdigit()]}

    def artist(self, artist_id: int) -> JsonDict:
        found = self._get(f"/artists/{int(artist_id)}")
        if found["classification"] != "complete":
            return found
        payload = found["payload"]
        return {"classification": "complete", "artist": {
            "id": int(artist_id), "name": artist_name(payload.get("name")),
            "real_name": str(payload.get("realname") or "").strip() or None,
            "name_variations": [str(name).strip() for name in payload.get("namevariations") or [] if str(name).strip()],
            "aliases": _credits(payload.get("aliases")),
            "members": _relations(payload.get("members")), "groups": _relations(payload.get("groups")),
            # The one country of origin its profile clearly states, else None.
            "country": profile_origin_country(payload.get("profile")),
            # As Discogs writes it, markup included; artist_biography.plain_profile reads it.
            "profile": str(payload.get("profile") or "").strip(),
        }}

    def artist_releases(self, artist_id: int, *, max_pages: int = 2, per_page: int = 100) -> JsonDict:
        """Masters and releases the artist is a main artist of (not appearances)."""
        items: list[JsonDict] = []
        for page in range(1, max_pages + 1):
            found = self._get(f"/artists/{int(artist_id)}/releases", page=page, per_page=per_page, sort="year")
            if found["classification"] != "complete":
                return {**found, "releases": items}
            payload = found["payload"]
            for item in payload.get("releases") or []:
                if not isinstance(item, dict) or not item.get("id") or str(item.get("role") or "Main") != "Main":
                    continue
                kind = str(item.get("type") or "release")
                items.append({"id": int(item["id"]), "kind": kind, "title": str(item.get("title") or ""),
                              "year": str(item.get("year") or "") or None,
                              "main_release": int(item["main_release"]) if kind == "master" and
                              str(item.get("main_release") or "").isdigit() else None})
            pagination = payload.get("pagination") or {}
            if page >= int(pagination.get("pages") or 1):
                break
        return {"classification": "complete", "releases": items}

    def master_main_release(self, master_id: int) -> JsonDict:
        """The id of the release Discogs shows for the master; None when it names none."""
        found = self._get(f"/masters/{int(master_id)}")
        if found["classification"] != "complete":
            return found
        main = str(found["payload"].get("main_release") or "")
        return {"classification": "complete", "release_id": int(main) if main.isdigit() and int(main) else None}

    def master_year(self, master_id: int) -> JsonDict:
        """The year of a master, the album's original one; None when Discogs names none (it writes 0)."""
        found = self._get(f"/masters/{int(master_id)}")
        if found["classification"] != "complete":
            return found
        year = str(found["payload"].get("year") or "")
        return {"classification": "complete", "year": int(year) if re.fullmatch(r"[1-9]\d{3}", year) else None}

    def master_versions(self, master_id: int, *, page: int = 1, per_page: int = 100) -> JsonDict:
        """The master's versions, one page: each release's id and format, for comparing their track
        order, and what its edition is told by before its own page is read. ``total``: how many it has in all."""
        found = self._get(f"/masters/{int(master_id)}/versions", per_page=per_page, page=page if page > 1 else None)
        if found["classification"] != "complete":
            return found
        versions = [
            {"id": int(item["id"]), "format": str(item.get("format") or ""),
             **{field: text for field, text in (
                 ("major_formats", _texts(item.get("major_formats"))), ("country", _text(item.get("country"))),
                 ("year", (release_date(item.get("released")) or "")[:4]), ("catno", _text(item.get("catno"))),
                 ("label", _text(item.get("label")))) if text}}
            for item in found["payload"].get("versions") or [] if isinstance(item, dict)
            and str(item.get("id") or "").isdigit()]
        total = (found["payload"].get("pagination") or {}).get("items")
        return {"classification": "complete", "versions": versions,
                "total": max(len(versions), total if isinstance(total, int) else 0)}

    def release(self, release_id: int) -> JsonDict:
        found = self._get(f"/releases/{int(release_id)}")
        if found["classification"] != "complete":
            return found
        payload = found["payload"]
        tracks, section = [], None
        listed, suites = [], 0
        for track in payload.get("tracklist") or []:
            kind = str(track.get("type_") or "track") if isinstance(track, dict) else ""
            if kind == "index":
                # A suite's index entry lists its parts as sub-tracks: each is a track, named
                # "<Suite> - <Roman> - <song>" (matcher 12).
                suite = str(track.get("title") or "").strip()
                parts = [part for part in track.get("sub_tracks") or []
                         if isinstance(part, dict) and str(part.get("type_") or "track") == "track"]
                # ``suite`` lets the parts be read as the one track they make (discogs_edition_scoring).
                suites += 1
                whole = {"number": suites, "title": suite, "length": duration_ms(track.get("duration"))}
                listed += [{**part, "title": _suite_part_title(suite, number, part.get("title")), "suite": whole}
                           for number, part in enumerate(parts, 1)]
            else:
                listed.append(track)
        for track in listed:
            kind = str(track.get("type_") or "track") if isinstance(track, dict) else ""
            if kind == "heading":
                # A heading names the tracks after it, up to the next heading (S8 sub-sections).
                section = str(track.get("title") or "").strip() or None
            elif kind == "track":
                tracks.append({"position": str(track.get("position") or ""), "disc": _disc(track.get("position")),
                               "title": str(track.get("title") or ""), "length": duration_ms(track.get("duration")),
                               "artists": _credits(track.get("artists")), "section": section,
                               **({"suite": track["suite"]} if track.get("suite") else {}),
                               **({"instrumental": True} if names_instrumental(section) or whole_instrumental(payload.get("title")) else {}),
                               "extraartists": _extra_credits(track.get("extraartists"), applies_to=False)})
        if any(track["position"].isdigit() for track in tracks):
            # Beside plain numbers, a suite's "2.1" is part one of track two, not disc two.
            for track in tracks:
                track["disc"] = 1 if track.get("suite") else track["disc"]
        _number_media(tracks)
        return {"classification": "complete", "release": {
            "id": int(release_id), "title": str(payload.get("title") or ""),
            "year": str(payload.get("year") or "") or None,
            "master_id": int(payload["master_id"]) if str(payload.get("master_id") or "").isdigit() and
            int(payload["master_id"]) else None,
            "artists": _credits(payload.get("artists")),
            "barcodes": sorted({re.sub(r"\D", "", str(item.get("value") or ""))
                                for item in payload.get("identifiers") or []
                                if isinstance(item, dict) and str(item.get("type") or "") == "Barcode"} - {""}),
            "tracks": tracks,
            "extraartists": _extra_credits(payload.get("extraartists"), applies_to=True),
            "genres": _texts(payload.get("genres")), "styles": _texts(payload.get("styles")),
            "labels": [{"id": int(item["id"]) if str(item.get("id") or "").isdigit() else None,
                        "name": _text(item.get("name")), "catno": _text(item.get("catno"))}
                       for item in payload.get("labels") or [] if isinstance(item, dict) and _text(item.get("name"))],
            "country": _text(payload.get("country")),
            "formats": [{"name": _text(item.get("name")),
                         "qty": int(item["qty"]) if str(item.get("qty") or "").isdigit() else None,
                         "descriptions": _texts(item.get("descriptions")),
                         "text": _text(item.get("text"))}
                        for item in payload.get("formats") or [] if isinstance(item, dict) and _text(item.get("name"))],
            "released": release_date(payload.get("released")),
            "images": _images(payload.get("images")),
        }}
