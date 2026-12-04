from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from psycopg.types.json import Jsonb

from config import Config
from music_app.services.postgres_connections import leased_connection

_LOGGER = logging.getLogger(__name__)

_NEGATIVE_CACHE_TTL_SECONDS = 60 * 60 * 24 * 30
_BULK_NEGATIVE_CACHE_TTL_SECONDS = 60 * 60 * 12
_CAA_RESULTS_CACHE_TTL_SECONDS = 60 * 60 * 6
_CAA_RESULTS_KEY_PREFIX = "caa-results::"

_MUSICBRAINZ_RELEASE_DISK_CACHE_LOCK = threading.Lock()
_CAA_RESULTS_CACHE_LOCK = threading.Lock()

_CYRILLIC_TO_LATIN = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "yo",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}
_SEARCH_SYMBOL_WORDS = {
    "?": "question mark",
    "!": "exclamation mark",
    "&": "and",
    "+": "plus",
    "@": "at",
    "#": "number",
    "%": "percent",
    "$": "dollar",
    "*": "star",
}


class CoverSearchCache:
    """Cover provider answers, one `library.cover_provider_cache_entries` row per query key (migration 0293).

    `get` reads one row by its primary key; `set` stages an answer and `save` upserts only the staged keys, so
    no lookup or save loads or rewrites the whole cache. Without a database URL, or in a browse-only app
    (`writable=False`), new answers live in this process only: nothing is written to a file or the database."""

    def __init__(self, database_url: str | None = None, *, connect=None, writable: bool = True):
        self.database_url = str(database_url or "").strip()
        self.writable = writable
        self._connect = connect or leased_connection
        self._staged: dict[str, dict[str, object]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> dict[str, object] | None:
        with self._lock:
            staged = self._staged.get(key)
        if staged is not None:
            return dict(staged)
        if not self.database_url:
            return None
        try:
            with self._connect(self.database_url) as connection:
                row = connection.execute(_SELECT_ENTRY_SQL, (key,)).fetchone()
        except Exception:
            _LOGGER.warning("Cover provider cache read failed key=%r", key, exc_info=True)
            return None
        payload = _row_payload(row)
        return dict(payload) if isinstance(payload, dict) else None

    def get_many(self, keys: Iterable[str]) -> dict[str, dict[str, object]]:
        """The answers for many keys in one query (staged answers win)."""
        wanted = list(dict.fromkeys(str(key) for key in keys))
        with self._lock:
            found = {key: dict(self._staged[key]) for key in wanted if key in self._staged}
        missing = [key for key in wanted if key not in found]
        if not missing or not self.database_url:
            return found
        try:
            with self._connect(self.database_url) as connection:
                rows = connection.execute(_SELECT_ENTRIES_SQL, (missing,)).fetchall()
        except Exception:
            _LOGGER.warning("Cover provider cache batch read failed keys=%d", len(missing), exc_info=True)
            return found
        for row in rows:
            key, payload = (row["cache_key"], row["payload"]) if isinstance(row, dict) else row
            if isinstance(payload, dict):
                found[str(key)] = dict(payload)
        return found

    def set(self, key: str, value: dict[str, object]) -> None:
        with self._lock:
            self._staged.pop(key, None)
            self._staged[key] = dict(value)
            # Answers that are never written (browse-only, no database, failed saves) stay bounded.
            while len(self._staged) > _STAGED_ENTRY_LIMIT:
                del self._staged[next(iter(self._staged))]

    def save(self) -> None:
        if not self.database_url or not self.writable:
            return
        with self._lock:
            staged = dict(self._staged)
        if not staged:
            return
        keys = list(staged)
        try:
            with self._connect(self.database_url) as connection:
                connection.execute(_UPSERT_ENTRIES_SQL, (
                    keys,
                    [Jsonb(staged[key]) for key in keys],
                    [_entry_expires_at(key, staged[key]) for key in keys],
                ))
        except Exception:
            _LOGGER.warning("Cover provider cache write failed entries=%d", len(staged), exc_info=True)
            return
        with self._lock:
            for key, value in staged.items():
                if self._staged.get(key) == value:
                    del self._staged[key]


_UNEXPIRED = "(expires_at is null or expires_at > now())"
_SELECT_ENTRY_SQL = f"select payload from library.cover_provider_cache_entries where cache_key = %s and {_UNEXPIRED}"
_SELECT_ENTRIES_SQL = (
    f"select cache_key, payload from library.cover_provider_cache_entries where cache_key = any(%s) and {_UNEXPIRED}"
)
_UPSERT_ENTRIES_SQL = """
    insert into library.cover_provider_cache_entries (cache_key, payload, updated_at, expires_at)
    select entry.cache_key, entry.payload, now(), to_timestamp(entry.expires_at)
    from unnest(%s::text[], %s::jsonb[], %s::float8[]) as entry(cache_key, payload, expires_at)
    on conflict (cache_key) do update
      set payload = excluded.payload, updated_at = excluded.updated_at, expires_at = excluded.expires_at
"""
_IMPORT_ENTRIES_SQL = """
    insert into library.cover_provider_cache_entries (cache_key, payload)
    select entry.key, entry.value from jsonb_each(%s::jsonb) as entry
    where btrim(entry.key) <> '' and jsonb_typeof(entry.value) = 'object'
    on conflict (cache_key) do nothing
"""
_IMPORT_SOURCE = "cover_search_cache_json"
_IMPORT_BATCH_SIZE = 500


def _entry_expires_at(key: str, payload: dict[str, object]) -> float | None:
    """When an answer stops being used, as a Unix time; None for answers kept until replaced.

    Cover Art Archive results last 6 hours. A "not found" answer lasts 30 days, the longest any reader
    trusts it (a bulk run trusts it for only 12 hours, and still applies that limit itself). Migration
    0340 backfilled existing rows with the same rule."""
    if key.startswith(_CAA_RESULTS_KEY_PREFIX):
        ttl = _CAA_RESULTS_CACHE_TTL_SECONDS
    elif payload.get("missing") is True:
        ttl = _NEGATIVE_CACHE_TTL_SECONDS
    else:
        return None
    updated_at = payload.get("updated_at")
    # Readers ignore an answer without a time, so it expires at once.
    started = float(updated_at) if isinstance(updated_at, (int, float)) and not isinstance(updated_at, bool) else 0.0
    return started + ttl


def _row_payload(row: object) -> object:
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get("payload")
    return row[0]


def cover_cache_writable(config) -> bool:
    """A browse-only app reads provider answers but never writes them (the shared-database writer rule)."""
    return config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True


_STAGED_ENTRY_LIMIT = 4096
_PROCESS_CACHES: dict[tuple[str, bool], CoverSearchCache] = {}
_PROCESS_CACHES_LOCK = threading.Lock()


def cover_search_cache_for(config) -> CoverSearchCache:
    """This process's cache for the app database and writer role. Cover batches share it, so an answer not
    yet written, or never written in a browse-only app, still spares the next batch a provider search."""
    key = (str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip(), cover_cache_writable(config))
    with _PROCESS_CACHES_LOCK:
        cache = _PROCESS_CACHES.get(key)
        if cache is None:
            cache = _PROCESS_CACHES[key] = CoverSearchCache(key[0], writable=key[1])
        return cache


_SHARED_CACHE_CONFIG: dict[str, object] = {"ALBUM_HAVEN_APP_DATABASE_URL": Config.ALBUM_HAVEN_APP_DATABASE_URL}


def configure_shared_cover_search_cache(config) -> None:
    """Points the provider helpers' default cache at this app's database and writer role."""
    global _SHARED_CACHE_CONFIG
    _SHARED_CACHE_CONFIG = {
        key: config.get(key) for key in ("ALBUM_HAVEN_APP_DATABASE_URL", "SHARED_LIBRARY_BROWSE_ONLY")
    }


def _shared_cover_search_cache() -> CoverSearchCache:
    return cover_search_cache_for(_SHARED_CACHE_CONFIG)


def import_cover_search_cache_file(config, *, connect=None, stop_requested=None) -> dict[str, object]:
    """One-time startup backfill of an existing cover_search_cache.json into Postgres, in logged batches.

    Rows already in Postgres win. A finished import is recorded, so later startups read only that one row.
    The file is left in place and no longer read."""
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url or not cover_cache_writable(config):
        return {"status": "skipped"}
    connector = connect or leased_connection
    with connector(database_url) as connection:
        if connection.execute(
            "select 1 from library.cover_provider_cache_imports where source = %s", (_IMPORT_SOURCE,)
        ).fetchone() is not None:
            return {"status": "done"}
    source = Path(config.get("COVER_CACHE_PATH") or "")
    queries: dict[str, object] = {}
    if source.is_file():
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except Exception:
            _LOGGER.warning("Cover provider cache import could not read the old cache file", exc_info=True)
            return {"status": "failed"}
        if isinstance(payload, dict) and isinstance(payload.get("queries"), dict):
            queries = {str(key): value for key, value in payload["queries"].items() if isinstance(value, dict)}
    keys = list(queries)
    total = len(keys)
    if total:
        _LOGGER.info("Cover provider cache import started entries=%d", total)
    for start in range(0, total, _IMPORT_BATCH_SIZE):
        if stop_requested is not None and stop_requested.is_set():
            _LOGGER.info("Cover provider cache import paused imported=%d of %d", start, total)
            return {"status": "stopped", "imported": start, "total": total}
        batch = {key: queries[key] for key in keys[start:start + _IMPORT_BATCH_SIZE]}
        with connector(database_url) as connection:
            connection.execute(_IMPORT_ENTRIES_SQL, (Jsonb(batch),))
        _LOGGER.info("Cover provider cache import progress imported=%d of %d", start + len(batch), total)
    with connector(database_url) as connection:
        connection.execute(
            "insert into library.cover_provider_cache_imports (source, entry_count) values (%s, %s)"
            " on conflict (source) do nothing",
            (_IMPORT_SOURCE, total),
        )
    _LOGGER.info("Cover provider cache import finished entries=%d", total)
    return {"status": "imported", "total": total}


# At most this many expired rows are deleted per transaction, and this many transactions per pass.
_PRUNE_BATCH_SIZE = 500
_PRUNE_BATCHES_PER_PASS = 20
_PRUNE_INTERVAL_SECONDS = 60 * 60
# The partial index on expires_at (migration 0340) finds expired rows without reading live ones.
_PRUNE_EXPIRED_SQL = """
    delete from library.cover_provider_cache_entries
    where cache_key in (
      select cache_key from library.cover_provider_cache_entries
      where expires_at is not null and expires_at <= now()
      order by expires_at
      limit %s
      for update skip locked
    )
    and expires_at <= now()
"""


def prune_expired_cover_provider_cache_entries(database_url: str, *, connect=None, stop_requested=None) -> int:
    """One prune pass: deletes expired answers, one transaction per batch, until a batch comes back short
    or the pass has run its batches. Returns the number of rows deleted."""
    connector = connect or leased_connection
    deleted = 0
    for _ in range(_PRUNE_BATCHES_PER_PASS):
        if stop_requested is not None and stop_requested.is_set():
            break
        with connector(database_url) as connection:
            batch = connection.execute(_PRUNE_EXPIRED_SQL, (_PRUNE_BATCH_SIZE,)).rowcount
        deleted += max(batch, 0)
        if batch < _PRUNE_BATCH_SIZE:
            break
    return deleted


class CoverProviderCachePruner:
    """Deletes expired cover provider answers once per interval on its own thread.

    Only a writable app with a database prunes; a browse-only app never deletes shared rows."""

    def __init__(self, config, *, logger=None, connect=None, interval_seconds: float = _PRUNE_INTERVAL_SECONDS):
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._writable = cover_cache_writable(config)
        self._logger = logger or _LOGGER
        self._connect = connect
        self._interval_seconds = interval_seconds
        self._stop_requested = threading.Event()
        self._worker: threading.Thread | None = None

    def start(self) -> None:
        if not self._database_url or not self._writable or self._worker is not None:
            return
        self._worker = threading.Thread(
            target=self._prune_on_interval, name="albumhaven-cover-provider-cache-prune", daemon=True,
        )
        self._worker.start()

    def _prune_on_interval(self) -> None:
        # The first pass waits one interval, so it never competes with startup.
        while not self._stop_requested.wait(self._interval_seconds):
            try:
                deleted = prune_expired_cover_provider_cache_entries(
                    self._database_url, connect=self._connect, stop_requested=self._stop_requested,
                )
            except Exception:
                self._logger.warning("Cover provider cache prune failed.", exc_info=True)
                continue
            if deleted:
                self._logger.info("Cover provider cache pruned expired entries=%d", deleted)

    def stop(self, *, timeout_seconds: float = 30.0) -> None:
        self._stop_requested.set()
        worker = self._worker
        if worker is None:
            return
        worker.join(timeout_seconds)
        if worker.is_alive():
            raise TimeoutError(f"Cover provider cache prune did not stop within {timeout_seconds:g} seconds.")


def _replace_search_symbols(value: str) -> str:
    result: list[str] = []
    for char in value or "":
        replacement = _SEARCH_SYMBOL_WORDS.get(char)
        if replacement is None:
            result.append(char)
            continue
        result.append(f" {replacement} ")
    return "".join(result)


def _transliterate_cyrillic(value: str) -> str:
    result: list[str] = []
    for char in value or "":
        lower = char.lower()
        replacement = _CYRILLIC_TO_LATIN.get(lower)
        if replacement is None:
            result.append(char)
            continue
        if char.isupper():
            if len(replacement) > 1:
                result.append(replacement[:1].upper() + replacement[1:])
            else:
                result.append(replacement.upper())
        else:
            result.append(replacement)
    return "".join(result)


def _normalize(value: str) -> str:
    symbol_expanded = _replace_search_symbols(value or "")
    transliterated = _transliterate_cyrillic(symbol_expanded)
    ascii_text = unicodedata.normalize("NFKD", transliterated).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", ascii_text.casefold()).strip()


def _query_key(artist: str, album: str, edition: str | None, year: int | None) -> str:
    return f"{_normalize(artist)}::{_normalize(album)}::{_normalize(edition or '')}::{year or ''}"


def cover_query_key(artist: str, album: str, edition: str | None, year: int | None) -> str:
    return _query_key(artist, album, edition, year)


def _musicbrainz_release_disk_cache_key(cache_key: str) -> str:
    return f"musicbrainz-release::{cache_key}"


def _get_musicbrainz_release_disk_cache(
    cache_key: str,
    *,
    cache: CoverSearchCache | None = None,
) -> list[dict] | None:
    disk_cache = cache or _shared_cover_search_cache()
    with _MUSICBRAINZ_RELEASE_DISK_CACHE_LOCK:
        cached = disk_cache.get(_musicbrainz_release_disk_cache_key(cache_key))
    releases = cached.get("releases") if isinstance(cached, dict) else None
    if not isinstance(releases, list):
        return None
    return [item for item in releases if isinstance(item, dict)]


def _set_musicbrainz_release_disk_cache(
    cache_key: str,
    releases: list[dict],
    *,
    cache: CoverSearchCache | None = None,
) -> None:
    sanitized_releases = [dict(item) for item in releases if isinstance(item, dict)]
    if not sanitized_releases:
        return
    disk_cache = cache or _shared_cover_search_cache()
    with _MUSICBRAINZ_RELEASE_DISK_CACHE_LOCK:
        disk_cache.set(
            _musicbrainz_release_disk_cache_key(cache_key),
            {
                "updated_at": time.time(),
                "releases": sanitized_releases,
            },
        )
        disk_cache.save()


def _caa_results_disk_cache_key(cache_key: str) -> str:
    return f"{_CAA_RESULTS_KEY_PREFIX}{cache_key}"


def _get_caa_results_disk_cache(
    cache_key: str,
    *,
    cache: CoverSearchCache | None = None,
) -> list[dict] | None:
    disk_cache = cache or _shared_cover_search_cache()
    with _CAA_RESULTS_CACHE_LOCK:
        cached = disk_cache.get(_caa_results_disk_cache_key(cache_key))
    if not isinstance(cached, dict):
        return None
    updated_at = float(cached.get("updated_at") or 0.0)
    if not updated_at or (time.time() - updated_at) > _CAA_RESULTS_CACHE_TTL_SECONDS:
        return None
    candidates = cached.get("candidates")
    if not isinstance(candidates, list):
        return None
    return [item for item in candidates if isinstance(item, dict)]


def _set_caa_results_disk_cache(
    cache_key: str,
    candidates: list[dict],
    *,
    cache: CoverSearchCache | None = None,
) -> None:
    sanitized_candidates = [dict(item) for item in candidates if isinstance(item, dict)]
    if not sanitized_candidates:
        return
    disk_cache = cache or _shared_cover_search_cache()
    with _CAA_RESULTS_CACHE_LOCK:
        disk_cache.set(
            _caa_results_disk_cache_key(cache_key),
            {
                "updated_at": time.time(),
                "ttl_seconds": _CAA_RESULTS_CACHE_TTL_SECONDS,
                "candidates": sanitized_candidates,
            },
        )
        disk_cache.save()
