"""AcoustID: which MusicBrainz recordings a fingerprint is (https://acoustid.org/webservice).

A look-up sends the fingerprint, the song's whole length and the two keys, the keys in headers: never a name, a tag,
a path or an id of the library. Nothing here logs, and no answer or error holds a key or what was sent.

One request at a time, at most one a second. A refusal for too many requests (HTTP 429, error 14) is waited out, longer
each time it comes again; until then nothing is sent.
"""
from __future__ import annotations

import gzip
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Mapping

BASE_URL = "https://api.acoustid.org/v2/lookup"
_META = "recordings releasegroups"
_INTERVAL_SECONDS = 1.0
_TIMEOUT_SECONDS = 20
_MAX_ANSWER_BYTES = 4 * 1024 * 1024
_FIRST_WAIT_SECONDS, _LONGEST_WAIT_SECONDS = 60.0, 3600.0
# The service's error codes.
_TOO_MANY = 14
_KEY_REFUSED = frozenset({4, 6, 21})  # Application key, user key, user key missing.
_NOT_A_FINGERPRINT = frozenset({3, 8})  # Fingerprint, duration.


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The keys go to no other address."""

    def redirect_request(self, *_args, **_kwargs):
        return None


class AcoustIdClient:
    def __init__(self, *, app_key: str, user_key: str, base_url: str = BASE_URL,
                 monotonic: Callable[[], float] = time.monotonic, sleep: Callable[[float], object] = time.sleep) -> None:
        self._keys = {"Acoustid-App-Key": app_key, "Acoustid-User-Key": user_key}
        self._url, self._monotonic, self._sleep = base_url, monotonic, sleep
        self._open = urllib.request.build_opener(_NoRedirect).open
        self._one_at_a_time = threading.Lock()
        self._next_at = self._blocked_until = self._waited = 0.0

    def lookup(self, fingerprint: str, seconds: float) -> dict[str, object]:
        """The ``recordings`` that sound so, the best ``score`` first, each with its ``id`` and, where the service
        knows them, ``title``, ``length`` (ms), ``artist_mbids``, ``artist_names`` and ``release_groups``.
        ``classification``: "complete", "rate_limited" (with ``cooldown_seconds``), "key_refused", "rejected" (this
        fingerprint, for good) or "unavailable"."""
        with self._one_at_a_time:
            if (left := self._blocked_until - self._monotonic()) > 0:
                return _failed("rate_limited", cooldown_seconds=left)
            if (left := self._next_at - self._monotonic()) > 0:
                self._sleep(left)
            try:
                status, body, retry_after = self._send(fingerprint, seconds)
            finally:
                self._next_at = self._monotonic() + _INTERVAL_SECONDS
            answer = _parsed(body)
            error = answer.get("error")
            code = error.get("code") if isinstance(error, Mapping) else None
            if status == 429 or code == _TOO_MANY:
                self._waited = min(max(self._waited * 2, _FIRST_WAIT_SECONDS), _LONGEST_WAIT_SECONDS)
                wait = min(max(self._waited, retry_after), _LONGEST_WAIT_SECONDS)
                self._blocked_until = self._monotonic() + wait
                return _failed("rate_limited", cooldown_seconds=wait)
            if code in _KEY_REFUSED:
                return _failed("key_refused")
            if code in _NOT_A_FINGERPRINT:
                return _failed("rejected")
            if status != 200 or answer.get("status") != "ok" or not isinstance(answer.get("results"), list):
                return _failed("unavailable")
            self._waited = 0.0
            return {"classification": "complete", "recordings": _recordings(answer["results"])}

    def _send(self, fingerprint: str, seconds: float) -> tuple[int, bytes, float]:
        """The status, the answer and the seconds it asks to wait; status 0 where no answer came."""
        sent = urllib.parse.urlencode({"format": "json", "meta": _META, "duration": int(seconds),
                                       "fingerprint": fingerprint})
        request = urllib.request.Request(self._url, data=gzip.compress(sent.encode("ascii")), method="POST", headers={
            **self._keys, "Content-Type": "application/x-www-form-urlencoded", "Content-Encoding": "gzip",
            "Accept": "application/json", "User-Agent": "AlbumHaven"})
        try:
            with self._open(request, timeout=_TIMEOUT_SECONDS) as response:
                return response.status, _read(response), 0.0
        except urllib.error.HTTPError as error:
            with error:
                try:
                    return error.code, _read(error), _seconds(error.headers.get("Retry-After"))
                except (OSError, http.client.HTTPException):
                    return error.code, b"", 0.0
        except (OSError, ValueError, http.client.HTTPException):
            return 0, b"", 0.0


def _failed(classification: str, **more: float) -> dict[str, object]:
    return {"classification": classification, "recordings": [], **more}


def _read(response) -> bytes:
    body = response.read(_MAX_ANSWER_BYTES + 1)
    return body if len(body) <= _MAX_ANSWER_BYTES else b""


def _seconds(value: object) -> float:
    text = str(value or "").strip()
    return float(text) if text.isascii() and text.isdigit() else 0.0


def _parsed(body: bytes) -> Mapping[str, object]:
    try:
        answer = json.loads(body)
    except ValueError:
        return {}
    return answer if isinstance(answer, Mapping) else {}


def _recordings(results: list[object]) -> list[dict[str, object]]:
    """Each recording once, with the best score of the sounds it is linked to."""
    found: dict[str, dict[str, object]] = {}
    for result in _mappings(results):
        score = result.get("score")
        score = float(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else 0.0
        for recording in _mappings(result.get("recordings")):
            mbid = _mbid(recording.get("id"))
            if mbid is None or mbid in found and found[mbid]["score"] >= score:
                continue
            artists = [artist for artist in _mappings(recording.get("artists")) if _mbid(artist.get("id"))]
            length = recording.get("duration")
            found[mbid] = {
                "id": mbid, "score": score, "title": _text(recording.get("title")),
                "length": round(length * 1000) if isinstance(length, (int, float)) and length > 0 else None,
                "artist_mbids": [_mbid(artist["id"]) for artist in artists],
                "artist_names": [_text(artist.get("name")) for artist in artists],
                "release_groups": [
                    {"id": _mbid(group["id"]), "title": _text(group.get("title")), "type": _text(group.get("type")),
                     "secondary_types": [str(kind) for kind in group.get("secondarytypes") or []]}
                    for group in _mappings(recording.get("releasegroups")) if _mbid(group.get("id"))]}
    return sorted(found.values(), key=lambda recording: (-recording["score"], recording["id"]))


def _mappings(value: object) -> list[Mapping[str, object]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _text(value: object) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _mbid(value: object) -> str | None:
    try:
        return str(uuid.UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None
