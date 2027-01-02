from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from urllib.parse import urlparse

from music_app.services.cover_provider_deadline import (
    automatic_cover_budget_active,
    remaining_automatic_cover_seconds,
)
from music_app.services.kept_connections import open_url

_MIN_REQUEST_INTERVAL_SECONDS = 1.05
_MAX_ATTEMPTS = 3
_SUCCESS_CACHE_TTL_SECONDS = 60 * 60 * 6
_MISS_CACHE_TTL_SECONDS = 60 * 15
# The answers kept, the latest used, by the bytes MusicBrainz sent; parsed they take about four times as much.
_MAX_CACHED_BYTES = 4 * 1024 * 1024
_BLOCK_COOLDOWN_SECONDS = 60 * 15
_MIRROR_DOWN_SECONDS = 60 * 5

_REQUEST_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_NEXT_ALLOWED_AT_MONOTONIC = 0.0
_BLOCKED_UNTIL = 0.0
_BLOCK_REASON = ""
_MIRROR_DOWN_UNTIL = 0.0
_CACHE_MISS = object()
_URL_CACHE: dict[str, dict[str, object]] = {}


def _cache_key(url: str, accept: str) -> str:
    return f"{accept}::{str(url or '').strip()}"


def _ttl(entry: dict[str, object]) -> int:
    return _SUCCESS_CACHE_TTL_SECONDS if entry["ok"] else _MISS_CACHE_TTL_SECONDS


def _get_cached_value(url: str, accept: str) -> object | None:
    cache_key = _cache_key(url, accept)
    now = time.time()
    with _CACHE_LOCK:
        entry = _URL_CACHE.get(cache_key)
        if not isinstance(entry, dict):
            return None
        ok = bool(entry["ok"])
        if now - entry["updated_at"] > _ttl(entry):
            _URL_CACHE.pop(cache_key, None)
            return None
        _URL_CACHE[cache_key] = _URL_CACHE.pop(cache_key)  # the latest used, dropped last
        payload = entry.get("payload")
        if ok and isinstance(payload, dict):
            return dict(payload)
        return _CACHE_MISS


def _set_cached_value(url: str, accept: str, payload: dict | None, *, size: int = 0) -> None:
    cache_key = _cache_key(url, accept)
    with _CACHE_LOCK:
        now = time.time()
        for key in [key for key, entry in _URL_CACHE.items() if key == cache_key or now - entry["updated_at"] > _ttl(entry)]:
            del _URL_CACHE[key]
        if size > _MAX_CACHED_BYTES:
            return
        _URL_CACHE[cache_key] = {
            "size": size,
            "updated_at": now,
            "ok": isinstance(payload, dict),
            "payload": dict(payload) if isinstance(payload, dict) else None,
        }
        held = sum(entry["size"] for entry in _URL_CACHE.values())
        while held > _MAX_CACHED_BYTES:
            held -= _URL_CACHE.pop(next(iter(_URL_CACHE)))["size"]


def _set_block(reason: str, *, cooldown_seconds: float = _BLOCK_COOLDOWN_SECONDS) -> None:
    global _BLOCKED_UNTIL, _BLOCK_REASON
    with _STATE_LOCK:
        _BLOCKED_UNTIL = max(_BLOCKED_UNTIL, time.time() + max(30.0, float(cooldown_seconds or 0.0)))
        _BLOCK_REASON = str(reason or "").strip() or "blocked"


def _blocked_state() -> tuple[bool, float, str]:
    with _STATE_LOCK:
        blocked_until = float(_BLOCKED_UNTIL or 0.0)
        reason = str(_BLOCK_REASON or "").strip()
    remaining = blocked_until - time.time()
    if remaining > 0:
        return True, remaining, reason
    return False, 0.0, ""


def _mark_request_complete() -> None:
    global _NEXT_ALLOWED_AT_MONOTONIC
    with _STATE_LOCK:
        _NEXT_ALLOWED_AT_MONOTONIC = time.monotonic() + _MIN_REQUEST_INTERVAL_SECONDS


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(str(url or "")).hostname or "").casefold()
    return host in {"localhost", "127.0.0.1", "::1"}


def _mark_mirror_down() -> None:
    global _MIRROR_DOWN_UNTIL
    with _STATE_LOCK:
        _MIRROR_DOWN_UNTIL = time.monotonic() + _MIRROR_DOWN_SECONDS


def mirror_unavailable(url: str) -> bool:
    """True while a loopback mirror that refused a connection is skipped."""
    if not _is_loopback_url(url):
        return False
    with _STATE_LOCK:
        return time.monotonic() < _MIRROR_DOWN_UNTIL


def _wait_for_delay(delay: float, should_cancel: Callable[[], bool] | None = None) -> bool:
    if not automatic_cover_budget_active():
        time.sleep(delay)
        return True
    end = time.monotonic() + delay
    while True:
        if callable(should_cancel) and should_cancel():
            return False
        remaining = remaining_automatic_cover_seconds(float("inf"))
        delay = end - time.monotonic()
        if delay <= 0:
            return True
        time.sleep(min(delay, remaining, 0.05))


def _wait_for_slot(should_cancel: Callable[[], bool] | None = None) -> bool:
    while True:
        with _STATE_LOCK:
            delay = max(0.0, _NEXT_ALLOWED_AT_MONOTONIC - time.monotonic())
        if delay <= 0:
            return True
        if not _wait_for_delay(delay, should_cancel):
            return False


def _block_reason_from_http_error(status_code: int, body: bytes) -> str:
    if int(status_code or 0) in {403, 429}:
        return f"http_{int(status_code)}"
    text = body.decode("utf-8", errors="ignore").casefold() if body else ""
    if any(token in text for token in ("rate limit", "too many requests", "forbidden", "access denied", "temporarily blocked")):
        return "http_blocked"
    return ""


def _block_reason_from_exception(error: object) -> str:
    text = str(error or "").casefold()
    if any(token in text for token in (
        "unexpected eof while reading",
        "eof occurred in violation of protocol",
        "failed to receive handshake",
        "ssl/tls connection failed",
        "tlsv1 alert",
        "handshake failure",
    )):
        return "tls_handshake_blocked"
    return ""


def _is_retryable_http_status(status_code: int) -> bool:
    return int(status_code or 0) == 503


def _backoff_delay(attempt: int) -> float:
    return min(8.0, 0.75 * (2 ** max(0, attempt - 1)))


def get_json(
    url: str,
    user_agent: str,
    *,
    accept: str = "application/json",
    extra_headers: dict[str, str] | None = None,
    timeout: float = 15.0,
    context: str = "",
    should_cancel: Callable[[], bool] | None = None,
    cache_failures: bool = True,
) -> tuple[dict | None, dict[str, object]]:
    """Fetch MusicBrainz JSON through the shared rate-limited transport.

    ``cache_failures=False`` is for identity enrichment, where a direct-entity
    404 can be temporary mirror catch-up and must be retried rather than
    remembered as a miss.
    """
    del context

    def failed(metadata: dict[str, object]) -> tuple[None, dict[str, object]]:
        if cache_failures:
            _set_cached_value(url, accept, None)
        return None, metadata

    if callable(should_cancel) and should_cancel():
        return None, {"status": "canceled", "cache_hit": False, "attempt": 0}
    cached = _get_cached_value(url, accept)
    if cached is _CACHE_MISS and cache_failures:
        return None, {"status": "cached_miss", "cache_hit": True}
    if isinstance(cached, dict):
        return cached, {"status": "cache", "http_status": 200, "cache_hit": True}
    if mirror_unavailable(url):
        return None, {"status": "mirror_unavailable", "cache_hit": False, "attempt": 0}

    # The public service is shared and rate limited; a loopback mirror is not,
    # so its requests skip the process-wide lock, spacing and public block.
    throttled = not _is_loopback_url(url)
    mark_complete = _mark_request_complete if throttled else (lambda: None)
    with _REQUEST_LOCK if throttled else nullcontext():
        if callable(should_cancel) and should_cancel():
            return None, {"status": "canceled", "cache_hit": False, "attempt": 0}
        cached = _get_cached_value(url, accept)
        if cached is _CACHE_MISS and cache_failures:
            return None, {"status": "cached_miss", "cache_hit": True}
        if isinstance(cached, dict):
            return cached, {"status": "cache", "http_status": 200, "cache_hit": True}

        blocked, retry_after_seconds, blocked_reason = _blocked_state() if throttled else (False, 0.0, "")
        if blocked:
            return failed({
                "status": "blocked",
                "cache_hit": False,
                "retry_after_seconds": round(retry_after_seconds, 2),
                "blocked_reason": blocked_reason,
            })

        headers = {
            "User-Agent": user_agent,
            "Accept": accept,
        }
        for header_key, header_value in (extra_headers or {}).items():
            if str(header_key or "").strip() and str(header_value or "").strip():
                headers[str(header_key)] = str(header_value)

        for attempt in range(1, _MAX_ATTEMPTS + 1):
            if callable(should_cancel) and should_cancel():
                return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
            slot_ready = True
            if throttled:
                slot_ready = _wait_for_slot(should_cancel) if automatic_cover_budget_active() else _wait_for_slot()
            if slot_ready is False:
                return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
            if callable(should_cancel) and should_cancel():
                return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
            request = urllib.request.Request(url, headers=headers)
            request_timeout = remaining_automatic_cover_seconds(float(timeout or 15.0))
            try:
                with open_url(request, timeout=request_timeout) as response:
                    body = response.read()
                payload = json.loads(body.decode("utf-8"))
                mark_complete()
                if callable(should_cancel) and should_cancel():
                    return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
                if isinstance(payload, dict):
                    _set_cached_value(url, accept, payload, size=len(body))
                    return payload, {"status": "network", "http_status": 200, "cache_hit": False, "attempt": attempt}
                return failed({"status": "invalid_response", "cache_hit": False, "attempt": attempt})
            except urllib.error.HTTPError as exc:
                body = b""
                try:
                    body = exc.read()
                except Exception:
                    body = b""
                mark_complete()
                if callable(should_cancel) and should_cancel():
                    return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
                block_reason = _block_reason_from_http_error(int(getattr(exc, "code", 0) or 0), body)
                if block_reason:
                    _set_block(block_reason)
                status_code = int(getattr(exc, "code", 0) or 0)
                if _is_retryable_http_status(status_code) and attempt < _MAX_ATTEMPTS and not block_reason:
                    if not _wait_for_delay(_backoff_delay(attempt), should_cancel):
                        return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
                    continue
                remaining_automatic_cover_seconds(float("inf"))
                metadata = {
                    "status": f"http_{status_code}",
                    "http_status": status_code,
                    "cache_hit": False,
                    "attempt": attempt,
                }
                if block_reason:
                    metadata["blocked_reason"] = block_reason
                return failed(metadata)
            except (urllib.error.URLError, ssl.SSLError, TimeoutError, socket.timeout) as exc:
                mark_complete()
                if callable(should_cancel) and should_cancel():
                    return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
                if not throttled:
                    reason = getattr(exc, "reason", exc)
                    if isinstance(exc, (TimeoutError, socket.timeout)) or isinstance(reason, (TimeoutError, socket.timeout)):
                        # Out of time (often the album's own lookup time, not the
                        # mirror): the mirror stays in use and nothing is remembered.
                        return None, {"status": "timeout", "cache_hit": False, "attempt": attempt}
                    # A local mirror that refuses or cannot be reached is down, not
                    # busy: skip it for a while so callers go straight to the public service.
                    _mark_mirror_down()
                    return None, {"status": "mirror_unavailable", "cache_hit": False, "attempt": attempt}
                block_reason = _block_reason_from_exception(getattr(exc, "reason", exc))
                if block_reason:
                    _set_block(block_reason)
                    return failed({"status": "blocked", "cache_hit": False, "attempt": attempt, "blocked_reason": block_reason})
                if attempt < _MAX_ATTEMPTS:
                    if not _wait_for_delay(_backoff_delay(attempt), should_cancel):
                        return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
                    continue
                remaining_automatic_cover_seconds(float("inf"))
                reason = getattr(exc, "reason", exc)
                status = "timeout" if isinstance(reason, (TimeoutError, socket.timeout)) else "connection_error"
                return failed({"status": status, "cache_hit": False, "attempt": attempt})
            except (json.JSONDecodeError, UnicodeDecodeError):
                mark_complete()
                return failed({"status": "invalid_response", "cache_hit": False, "attempt": attempt})
            except Exception as exc:
                mark_complete()
                if callable(should_cancel) and should_cancel():
                    return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
                block_reason = _block_reason_from_exception(exc)
                if block_reason:
                    _set_block(block_reason)
                    return failed({"status": "blocked", "cache_hit": False, "attempt": attempt, "blocked_reason": block_reason})
                if attempt < _MAX_ATTEMPTS:
                    if not _wait_for_delay(_backoff_delay(attempt), should_cancel):
                        return None, {"status": "canceled", "cache_hit": False, "attempt": attempt}
                    continue
                remaining_automatic_cover_seconds(float("inf"))
                return failed({"status": type(exc).__name__, "cache_hit": False, "attempt": attempt})

    return failed({"status": "exhausted", "cache_hit": False})


def count_until(chunks: Iterable[bytes], pattern: re.Pattern[bytes], stop_at: int) -> tuple[int, bool]:
    """Count ``pattern`` across a streamed body, reading no further once ``stop_at`` matches
    are seen. A match split across two chunks counts once. Returns (count, stopped early)."""
    count, tail = 0, b""
    for chunk in chunks:
        data = tail + chunk
        count += sum(1 for match in pattern.finditer(data) if match.end() > len(tail))
        if count >= stop_at:
            return stop_at, True
        tail = data[-128:]
    return count, False


def count_json_matches(
    url: str,
    user_agent: str,
    *,
    pattern: re.Pattern[bytes],
    stop_at: int,
    timeout: float = 30.0,
    chunk_size: int = 64 * 1024,
) -> tuple[int | None, dict[str, object]]:
    """How many times ``pattern`` occurs in a MusicBrainz response, counted while it streams
    and closed as soon as ``stop_at`` is reached, so a huge payload is neither downloaded in
    full nor parsed nor kept in the URL cache. One attempt: the caller retries later."""
    throttled = not _is_loopback_url(url)
    with _REQUEST_LOCK if throttled else nullcontext():
        blocked, retry_after_seconds, blocked_reason = _blocked_state() if throttled else (False, 0.0, "")
        if blocked:
            return None, {"status": "blocked", "retry_after_seconds": round(retry_after_seconds, 2),
                          "blocked_reason": blocked_reason}
        if throttled:
            _wait_for_slot()
        request = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"})
        try:
            with open_url(request, timeout=float(timeout or 30.0)) as response:
                count, stopped = count_until(iter(lambda: response.read(chunk_size), b""), pattern, stop_at)
            return count, {"status": "network", "http_status": 200, "stopped_early": stopped}
        except urllib.error.HTTPError as exc:
            exc.close()
            status_code = int(getattr(exc, "code", 0) or 0)
            block_reason = _block_reason_from_http_error(status_code, b"")
            if throttled and block_reason:
                _set_block(block_reason)
            return None, {"status": f"http_{status_code}", "http_status": status_code}
        except (OSError, http.client.HTTPException) as exc:
            # URLError, TLS errors, timeouts, a reset or a truncated body mid-stream.
            reason = getattr(exc, "reason", exc)
            return None, {"status": "timeout" if isinstance(reason, (TimeoutError, socket.timeout))
                          else "connection_error"}
        finally:
            if throttled:
                _mark_request_complete()


def default_user_agent(app_name: str, app_version: str, contact_email: str) -> str:
    product_name = "".join(ch for ch in str(app_name or "AlbumHaven") if ch.isalnum() or ch in {"-", "_"})
    product_name = product_name or "AlbumHaven"
    comment_name = str(app_name or "Album Haven").strip() or "Album Haven"
    email = str(contact_email or "").strip() or "albumhaven@example.com"
    return f"{product_name}/{str(app_version or '').strip() or '0.0.0'} ({comment_name}; {email})"
