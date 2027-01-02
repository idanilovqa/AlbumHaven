from __future__ import annotations

import contextvars
from dataclasses import replace
import hashlib
import logging
import sys
import time
from collections.abc import Callable
from concurrent.futures import TimeoutError as FutureTimeoutError
from functools import partial
from pathlib import Path
from threading import Lock

from config import Config
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services import cover_provider_deezer
from music_app.services import cover_provider_fallback_web
from music_app.services import cover_provider_http
from music_app.services import cover_provider_spotify
from music_app.services import cover_provider_bandcamp
from music_app.services import cover_artist_site
from music_app.services import cover_provider_runtime
from music_app.services import cover_provider_cache
from music_app.services import cover_provider_apple
from music_app.services import cover_provider_matching
from music_app.services.cover_judgment import read_picture
from music_app.services.cover_known_album import KnownAlbum
from music_app.services.cover_other_recordings import ANOTHER_RECORDING, NOT_ITS_OWN, RELEASE_COVER_FIRST
from music_app.services.cover_provider_deadline import (
    AutomaticCoverDeadlineExceeded,
    AutomaticCoverSearchFailed,
    SearchTime,
    automatic_cover_budget,
    automatic_cover_budget_active,
    remaining_automatic_cover_seconds,
)
from music_app.services.picture_signature import same_picture
from music_app.services.runtime_shutdown import create_daemon_executor
# Provider calls log per query, candidate and probe: application log only,
# never a log-history write (one database connection each).
from music_app.services.app_logging import log_app_message_event as log_provider_event
from music_app.services.cover_provider_candidates import (
    CoverCandidate,
    current_use_candidate_debug_payload,
    normalize_remote_image_url,
)
from music_app.services.cover_provider_groups import (
    cover_provider_group_enabled,
    normalize_enabled_music_services,
)
from music_app.services.covers import (
    cover_stem,
    find_cover_image,
    image_area,
    image_dimensions,
    image_sharpness,
    embedded_front_cover_bytes,
    image_bytes_are_visually_similar,
    images_are_visually_similar,
    is_authoritative_cover_name,
    is_low_quality_cover_name,
    measure_image_sharpness,
)
from music_app.services.cover_workflow import (
    cover_revision_for_path,
    decode_image_bytes,
    prepare_remote_cover_bytes_for_authoritative_write,
    write_prepared_remote_cover_bytes,
    write_remote_cover_bytes_as_authoritative_cover,
)

CoverSearchCache = cover_provider_cache.CoverSearchCache
SearchRemoteCover = Callable[..., tuple[CoverCandidate | None, list[dict[str, object]]]]
HttpGetBytes = Callable[..., bytes | None]
DecodeImage = Callable[[bytes], tuple[object, int, int] | None]
WriteCover = Callable[[Path, bytes], Path | None]
SuspiciousCacheEntry = Callable[..., bool]

_LOGGER = logging.getLogger(__name__)
_MIN_AUTHORITATIVE_COVER_EDGE = cover_provider_matching.MIN_AUTHORITATIVE_COVER_EDGE
_AUTOMATIC_PROVIDER_BUDGET_SECONDS = 7.0
_AUTOMATIC_ALBUM_BUDGET_SECONDS = 30.0
# Four primary providers for each album searched at once (BULK_COVER_JOB_WORKERS).
_PRIMARY_PROVIDER_EXECUTOR = create_daemon_executor(max_workers=16, thread_name_prefix="albumhaven-cover-primary")
_APPLE_SUFFICIENT_COVER_EDGE = cover_provider_apple._APPLE_SUFFICIENT_COVER_EDGE
_APPLE_MAX_PROBE_CONTENDERS = cover_provider_apple._APPLE_MAX_PROBE_CONTENDERS
_NEGATIVE_CACHE_TTL_SECONDS = cover_provider_cache._NEGATIVE_CACHE_TTL_SECONDS


class AutomaticCoverSearchRun:
    """What the albums of one run share: Spotify stops after its quota answer, Bandcamp is searched for
    one album at a time, and each Bandcamp account's page is read once."""

    def __init__(self):
        self.spotify_disabled = cover_provider_spotify.spotify_cooldown_until() > time.time()
        self._quota_recorded = False
        self._lock = Lock()
        self.bandcamp_turn = Lock()
        self.bandcamp_account_albums: cover_provider_bandcamp.AccountAlbums = {}

    def disable_spotify(self, *, quota_response: bool = True) -> bool:
        with self._lock:
            self.spotify_disabled = True
            if quota_response and not self._quota_recorded:
                self._quota_recorded = True
                return True
            return False


def _log_verbose(logger, message: str, *args: object) -> None:
    callback = getattr(logger, "verbose", None)
    if not callable(callback):
        callback = logger.debug
    callback(message, *args)


def local_cover_requires_upgrade_check(local_cover: Path | None, cached: dict[str, object] | None = None, *, minimum_edge: int | None = None) -> bool:
    if local_cover is None or not local_cover.exists():
        return True
    width, height = image_dimensions(local_cover)
    edge = minimum_edge if minimum_edge is not None else automatic_cover_repair_minimum_edge()
    return width < edge or height < edge


def _http_get_bytes(url: str, *, user_agent: str, service: str, context: str) -> bytes | None:
    return cover_provider_http._http_get_bytes(
        url,
        user_agent=user_agent,
        service=service,
        context=context,
        append_apple_request_trace=cover_provider_apple.append_apple_request_trace,
    )


def _http_get_json(url: str, user_agent: str, *, service: str = "remote", context: str = "") -> dict | None:
    return cover_provider_http._http_get_json(
        url,
        user_agent,
        service=service,
        context=context,
        app_event_logger=log_provider_event,
        append_apple_request_trace=cover_provider_apple.append_apple_request_trace,
    )


def _http_get_text(url: str, user_agent: str, *, service: str = "remote", context: str = "") -> str | None:
    return cover_provider_http._http_get_text(
        url,
        user_agent=user_agent,
        service=service,
        context=context,
        app_event_logger=log_provider_event,
        append_apple_request_trace=cover_provider_apple.append_apple_request_trace,
    )


def _http_get_text_with_url(url: str, user_agent: str, *, service: str = "remote", context: str = "") -> tuple[str | None, str]:
    return cover_provider_http._http_get_text_with_url(
        url,
        user_agent=user_agent,
        service=service,
        context=context,
        app_event_logger=log_provider_event,
        append_apple_request_trace=cover_provider_apple.append_apple_request_trace,
    )


def _probe_candidate_metrics(url: str, *, user_agent: str, service: str, context: str) -> dict[str, object] | None:
    raw_bytes = _http_get_bytes(
        url,
        user_agent=user_agent,
        service=service,
        context=context,
    )
    if not raw_bytes:
        return None
    decoded = decode_image_bytes(raw_bytes)
    if decoded is None:
        return None
    img, width, height = decoded
    try:
        sharpness = measure_image_sharpness(img)
    finally:
        try:
            img.close()
        except Exception:
            pass
    return {
        "raw_bytes": raw_bytes,
        "width": width,
        "height": height,
        "area": width * height,
        "sharpness": sharpness,
    }


def _probe_match_candidates(
    *,
    source: str,
    matches: list[tuple[float, str, dict]],
    user_agent: str,
    query_mode: str,
    artist: str,
    album: str,
    year: int | None,
    raw_results: list[dict] | None = None,
    probe_limit: int | None = 5,
    use_score_cutoff: bool = True,
) -> list[CoverCandidate]:
    positive_matches = [item for item in matches if item[0] > 0 and item[1]]
    if not positive_matches:
        return []
    if source == "apple":
        positive_matches = cover_provider_apple.dedupe_apple_matches(positive_matches)
    positive_matches = cover_provider_matching.prefer_exact_album_title_matches(
        positive_matches,
        target_album=album,
    )
    year_preferred_matches = cover_provider_matching.prefer_release_year_matches(
        positive_matches,
        target_year=year,
    )
    if not year_preferred_matches:
        return []
    best_score = year_preferred_matches[0][0]
    if use_score_cutoff:
        cutoff = cover_provider_matching.strong_match_cutoff(best_score)
        contenders = [item for item in year_preferred_matches if item[0] >= cutoff]
    else:
        cutoff = 0.0
        contenders = list(year_preferred_matches)
    if probe_limit is not None:
        contenders = contenders[:max(1, int(probe_limit or 1))]
    _LOGGER.verbose(
        "Cover candidate probe start source=%s artist=%r album=%r year=%r query_mode=%s best_score=%.4f cutoff=%.4f contenders=%s",
        source,
        artist,
        album,
        year,
        query_mode,
        best_score,
        cutoff,
        [
            {
                "score": round(score, 4),
                "url": url,
            }
            for score, url, _meta in contenders
        ],
    )
    candidates: list[CoverCandidate] = []
    probed_results: list[dict[str, object]] = []
    for score, url, meta in contenders:
        prefetched_raw_bytes = meta.get("prefetched_raw_bytes") if isinstance(meta, dict) else None
        prefetched_width = int(meta.get("prefetched_width") or 0) if isinstance(meta, dict) else 0
        prefetched_height = int(meta.get("prefetched_height") or 0) if isinstance(meta, dict) else 0
        prefetched_area = int(meta.get("prefetched_area") or 0) if isinstance(meta, dict) else 0
        prefetched_sharpness = float(meta.get("prefetched_sharpness") or 0.0) if isinstance(meta, dict) else 0.0
        probe_urls = meta.get("probe_urls") if isinstance(meta, dict) else None
        candidate_probe_urls = [
            normalize_remote_image_url(str(candidate_url or "").strip())
            for candidate_url in (probe_urls if isinstance(probe_urls, list) else [url])
        ]
        candidate_probe_urls = [candidate_url for candidate_url in candidate_probe_urls if candidate_url]
        if isinstance(prefetched_raw_bytes, bytes) and prefetched_width > 0 and prefetched_height > 0:
            raw_bytes = prefetched_raw_bytes
            width = prefetched_width
            height = prefetched_height
            area = prefetched_area or (width * height)
            sharpness = prefetched_sharpness
            successful_url = normalize_remote_image_url(str(url or "").strip())
        else:
            metrics = None
            successful_url = ""
            for probe_index, probe_url in enumerate(candidate_probe_urls, start=1):
                try:
                    metrics = _probe_candidate_metrics(
                        probe_url,
                        user_agent=user_agent,
                        service=source,
                        context=f"probe:{query_mode}:{artist} - {album}",
                    )
                except (AutomaticCoverDeadlineExceeded, AutomaticCoverSearchFailed):
                    if candidates and automatic_cover_budget_active():
                        for candidate in candidates:
                            candidate.debug_payload["automatic_probe_interrupted"] = True
                        return candidates
                    raise
                if metrics:
                    successful_url = probe_url
                    if probe_index > 1:
                        log_provider_event(
                            {},
                            _LOGGER,
                            f"{source.title()} probe fallback succeeded",
                            level="info",
                            artist=artist,
                            album=album,
                            year=year,
                            query_mode=query_mode,
                            score=round(float(score or 0.0), 4),
                            probe_url=probe_url,
                            attempted_urls=candidate_probe_urls,
                            attempt_index=probe_index,
                        )
                    break
            if not metrics:
                _LOGGER.verbose(
                    "Cover candidate probe no-bytes source=%s artist=%r album=%r year=%r score=%.4f url=%s attempted_urls=%s",
                    source,
                    artist,
                    album,
                    year,
                    score,
                    url,
                    candidate_probe_urls,
                )
                if source == "deezer":
                    log_provider_event(
                        {},
                        _LOGGER,
                        "Deezer probe rejected candidate",
                        level="info",
                        artist=artist,
                        album=album,
                        year=year,
                        query_mode=query_mode,
                        score=round(float(score or 0.0), 4),
                        attempted_urls=candidate_probe_urls,
                        candidate_artist=str(meta.get("artist") or meta.get("artistName") or ""),
                        candidate_album=str(meta.get("album") or meta.get("collectionName") or meta.get("title") or ""),
                    )
                continue
            raw_bytes = metrics["raw_bytes"]
            width = int(metrics["width"])
            height = int(metrics["height"])
            area = int(metrics["area"])
            sharpness = float(metrics["sharpness"])
        if not raw_bytes:
            continue
        candidate_meta = {
            "score": round(score, 4),
            "width": width,
            "height": height,
            "area": area,
            "sharpness": round(sharpness, 4),
            "album": str(meta.get("album") or meta.get("collectionName") or meta.get("title") or ""),
            "artist": str(meta.get("artist") or meta.get("artistName") or ""),
            "url": successful_url or normalize_remote_image_url(str(url or "").strip()),
        }
        candidate_year = cover_provider_matching.parse_year(meta.get("year") or meta.get("releaseDate"))
        if candidate_year is not None:
            candidate_meta["year"] = candidate_year
        variant = str(meta.get("variant") or "")
        if variant:
            candidate_meta["variant"] = variant
        album_url = str(meta.get("album_url") or meta.get("collectionViewUrl") or "")
        if album_url:
            candidate_meta["album_url"] = album_url
        probed_results.append(candidate_meta)
        _LOGGER.verbose(
            "Cover candidate probe result source=%s artist=%r album=%r year=%r result=%s",
            source,
            artist,
            album,
            year,
            candidate_meta,
        )
        candidate_debug_payload = dict(meta) if isinstance(meta, dict) else {}
        candidate_debug_payload.update({
            "query_mode": query_mode,
            "raw_results": raw_results or [],
            "probed_contenders": list(probed_results),
            "variant": variant,
            "album_url": album_url,
        })
        candidates.append(
            CoverCandidate(
                source=source,
                url=successful_url or normalize_remote_image_url(str(url or "").strip()),
                score=score,
                width=width,
                height=height,
                raw_bytes=raw_bytes,
                matched_artist=str(candidate_meta.get("artist") or ""),
                matched_album=str(candidate_meta.get("album") or ""),
                matched_year=candidate_year,
                debug_payload=candidate_debug_payload,
            )
        )
        if automatic_cover_budget_active() and cover_provider_matching.cover_candidate_is_acceptable(
            candidates[-1],
            apple_sufficient_cover_edge=_APPLE_SUFFICIENT_COVER_EDGE,
            min_authoritative_cover_edge=_MIN_AUTHORITATIVE_COVER_EDGE,
        ):
            break
        if (
            source == "apple"
            and use_score_cutoff
            and candidates
            and score >= best_score - 0.03
            and cover_provider_apple.apple_candidate_is_sufficient({
                "width": width,
                "height": height,
                "sharpness": sharpness,
            })
        ):
            break
    return candidates


def _select_largest_candidate(
    *,
    source: str,
    matches: list[tuple[float, str, dict]],
    user_agent: str,
    query_mode: str,
    artist: str,
    album: str,
    year: int | None,
    raw_results: list[dict] | None = None,
) -> CoverCandidate | None:
    candidates = _probe_match_candidates(
        source=source,
        matches=matches,
        user_agent=user_agent,
        query_mode=query_mode,
        artist=artist,
        album=album,
        year=year,
        raw_results=raw_results,
        probe_limit=_APPLE_MAX_PROBE_CONTENDERS if source == "apple" else 5,
        use_score_cutoff=True,
    )
    if not candidates:
        return None
    best_candidate = cover_provider_matching.select_largest_candidate(candidates)
    if best_candidate is None:
        return None
    _LOGGER.verbose(
        "Cover candidate selected source=%s artist=%r album=%r year=%r query_mode=%s score=%.4f width=%s height=%s url=%s",
        source,
        artist,
        album,
        year,
        query_mode,
        best_candidate.score,
        best_candidate.width,
        best_candidate.height,
        best_candidate.url,
    )
    return best_candidate


def _search_apple(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    user_agent: str,
    *,
    allow_web_fallback: bool,
    bare_title: bool = False,
) -> CoverCandidate | None:
    return cover_provider_apple.search_apple(
        artist,
        album,
        edition,
        year,
        user_agent,
        allow_web_fallback=False,
        api_only=True,
        **_automatic_query_plan(bare_title),
        parse_year=cover_provider_matching.parse_year,
        similarity=cover_provider_matching.similarity,
        probe_candidate_metrics=_probe_candidate_metrics,
        select_largest_candidate=_select_largest_candidate,
        http_get_json=_http_get_json,
        http_get_text=_http_get_text,
        http_get_text_with_url=_http_get_text_with_url,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        album_name_in_alt=cover_provider_matching.album_name_in_alt,
        log_event=log_provider_event,
        logger=_LOGGER,
    )


def _search_deezer(
    artist: str, album: str, edition: str | None, year: int | None, user_agent: str, *, bare_title: bool = False,
) -> CoverCandidate | None:
    return cover_provider_deezer.search_deezer_cover(
        artist,
        album,
        edition,
        year,
        user_agent,
        http_get_json=_http_get_json,
        automatic=True,
        **_automatic_query_plan(bare_title),
        parse_year=cover_provider_matching.parse_year,
        select_largest_candidate=_select_largest_candidate,
    )


def _automatic_query_variants(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
) -> list[tuple[str, str, str | None, int | None]]:
    variants = cover_provider_matching.build_query_variants(artist, album, edition, year)
    exact = (artist, album, edition, year)
    normalized = next((variant for variant in variants[1:] if variant != exact), None)
    if normalized:
        normalized = (normalized[0], normalized[1], normalized[2] or None, normalized[3])
    retry = normalized or ((artist, album, edition, None) if year is not None else None)
    return [exact, retry] if retry else [exact]


def _automatic_query_plan(bare_title: bool) -> dict[str, object]:
    """Two queries for the title as tagged; one more, without the year, for the title without its edition."""
    if bare_title:
        return {
            "build_query_variants": lambda artist, album, _edition, _year: [(artist, album, None, None)],
            "max_queries": 1,
            "match_score": cover_provider_matching.bare_title_match_score,
        }
    return {
        "build_query_variants": _automatic_query_variants,
        "max_queries": 2,
        "match_score": cover_provider_matching.match_score,
    }


def _search_youtube_music(
    artist: str, album: str, edition: str | None, year: int | None, user_agent: str, *, bare_title: bool = False,
) -> CoverCandidate | None:
    candidates = cover_provider_runtime.search_youtube_music_candidates(
        artist, album, edition, year, user_agent,
        automatic=True,
        **_automatic_query_plan(bare_title),
    )
    return max(candidates, key=cover_provider_matching.primary_fallback_rank, default=None)


def _select_bandcamp_candidate(
    *, source: str, matches: list[tuple[float, str, dict]], query_mode: str, album: str, year: int | None, **kwargs,
) -> CoverCandidate | None:
    """The best match. When the time ended before its image could be measured it is returned unmeasured:
    the image is then read, and its size checked, as any cover that is downloaded."""
    try:
        return _select_largest_candidate(
            source=source, matches=matches, query_mode=query_mode, album=album, year=year, **kwargs,
        )
    except AutomaticCoverDeadlineExceeded:
        titled = cover_provider_matching.prefer_exact_album_title_matches(matches, target_album=album)
        score, url, meta = cover_provider_matching.prefer_release_year_matches(titled, target_year=year)[0]
        return CoverCandidate(
            source=source, url=url, score=score, matched_artist=meta["artist"], matched_album=meta["album"],
            matched_year=meta["year"], debug_payload={**meta, "query_mode": query_mode},
        )


def _search_bandcamp(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    user_agent: str,
    *,
    deadline_at: float | None = None,
    known: KnownAlbum | None = None,
    sites: list[str] | None = None,
    bare_album: str | None = None,
    account_albums: cover_provider_bandcamp.AccountAlbums | None = None,
) -> CoverCandidate | None:
    """``sites``: takes the artist's website where no Bandcamp address is stored, instead of its being read here."""
    def bounded_call(callback, *args, **kwargs):
        if deadline_at is None:
            return callback(*args, **kwargs)
        with automatic_cover_budget(max(0.0, deadline_at - time.perf_counter())):
            return callback(*args, **kwargs)

    def stored_addresses(*args, **kwargs):
        context = bounded_call(cover_provider_runtime.fetch_musicbrainz_bandcamp_context, *args, known=known,
                               look_on_site=sites is None, **kwargs)
        if sites is not None and not context["artist_account_urls"] and not context["label_account_urls"]:
            sites.extend(context["site_urls"])
        return context

    return cover_provider_bandcamp.search_bandcamp_cover(
        artist, album, edition, year, user_agent,
        http_get_text=lambda *args, **kwargs: bounded_call(cover_provider_runtime.http_get_text, *args, **kwargs),
        match_score=cover_provider_matching.match_score,
        similarity=cover_provider_matching.similarity,
        normalize=cover_provider_matching.normalize,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=cover_provider_runtime.probe_match_candidates,
        select_largest_candidate=_select_bandcamp_candidate,
        fetch_musicbrainz_bandcamp_context=stored_addresses,
        known=known,
        should_cancel=(lambda: time.perf_counter() >= deadline_at) if deadline_at is not None else None,
        canonical_album_title=cover_provider_matching.canonical_album_title,
        bare_album=bare_album,
        bare_match_score=cover_provider_matching.bare_title_match_score,
        account_albums=account_albums,
    )


def _bandcamp_on_artist_site(home: str, album: str, artist: str, year: int | None, limit: SearchTime) -> tuple[str, ...] | None:
    """The Bandcamp addresses the artist's website gives; none from a site that is down. None: it was not read, for
    want of time or by an error of this program."""
    reading = _PRIMARY_PROVIDER_EXECUTOR.submit(
        cover_artist_site.look, home, album, artist, year, should_stop=limit.over, waiting=limit.waiting)
    while not reading.done():
        try:
            reading.exception(timeout=min(0.25, max(0.0, limit.ends_at - time.perf_counter())))
        except FutureTimeoutError:
            if limit.over():
                reading.cancel()
                return None
    try:
        found = reading.result()
    except Exception as error:
        _LOGGER.info("An artist's website was not read (%s).", type(error).__name__)
        return None
    return found.bandcamp or (None if found.unread else ())


def _spotify_api_enabled() -> bool:
    return cover_provider_spotify.spotify_api_enabled(config=Config)


def _spotify_request_json(url: str, *, method: str, headers: dict[str, str], data: bytes | None = None, context: str = "") -> dict | None:
    return cover_provider_spotify.spotify_request_json(
        url,
        method=method,
        headers=headers,
        data=data,
        context=context,
        logger=_LOGGER,
        log_event=log_provider_event,
    )


def _spotify_access_token() -> str | None:
    return cover_provider_spotify.spotify_access_token(
        config=Config,
        api_enabled=_spotify_api_enabled,
        request_json=_spotify_request_json,
        log_event=log_provider_event,
    )


def _spotify_api_get(path: str, *, params: dict[str, object] | None = None) -> dict | None:
    return cover_provider_spotify.spotify_api_get(
        path,
        params=params,
        access_token=_spotify_access_token,
        request_json=_spotify_request_json,
        log_event=log_provider_event,
    )


def _spotify_collect_album_matches(
    query_text: str,
    *,
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    enforce_year: bool,
    query_mode: str,
    match_score: Callable[..., float] = cover_provider_matching.match_score,
) -> tuple[list[tuple[float, str, dict]], list[dict]]:
    return cover_provider_spotify.spotify_collect_album_matches(
        query_text,
        artist=artist,
        album=album,
        edition=edition,
        year=year,
        enforce_year=enforce_year,
        query_mode=query_mode,
        config=Config,
        api_get=_spotify_api_get,
        match_score=match_score,
        parse_year=cover_provider_matching.parse_year,
        log_event=log_provider_event,
    )


def _spotify_collect_artist_album_matches(
    query_artist: str,
    *,
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    enforce_year: bool,
    query_mode: str,
) -> tuple[list[tuple[float, str, dict]], list[dict]]:
    return cover_provider_spotify.spotify_collect_artist_album_matches(
        query_artist,
        artist=artist,
        album=album,
        edition=edition,
        year=year,
        enforce_year=enforce_year,
        query_mode=query_mode,
        config=Config,
        api_get=_spotify_api_get,
        similarity=cover_provider_matching.similarity,
        match_score=cover_provider_matching.match_score,
        parse_year=cover_provider_matching.parse_year,
        log_event=log_provider_event,
    )


def _search_spotify(
    artist: str, album: str, edition: str | None, year: int | None, user_agent: str, *, bare_title: bool = False,
) -> CoverCandidate | None:
    plan = _automatic_query_plan(bare_title)
    return cover_provider_spotify.search_spotify(
        artist,
        album,
        edition,
        year,
        user_agent,
        config=Config,
        api_enabled=_spotify_api_enabled,
        global_rate_limit_active=cover_provider_spotify.spotify_global_rate_limit_active,
        reset_rate_limit_state=cover_provider_spotify.reset_spotify_rate_limit_state,
        rate_limited=cover_provider_spotify.spotify_rate_limited,
        search_timed_out=cover_provider_spotify.spotify_search_timed_out,
        build_query_variants=plan["build_query_variants"],
        automatic=True,
        max_queries=plan["max_queries"],
        collect_album_matches=partial(_spotify_collect_album_matches, match_score=plan["match_score"]),
        collect_artist_album_matches=_spotify_collect_artist_album_matches,
        select_largest_candidate=_select_largest_candidate,
        log_event=log_provider_event,
    )


def _run_automatic_provider(
    resolver, args: tuple[object, ...], budget_seconds: float, *, bare_album: str | None = None,
):
    """One provider's search, then (``bare_album``) one by the title without its edition if that found nothing."""
    with automatic_cover_budget(budget_seconds):
        candidate = resolver(*args)
        if not candidate and bare_album:
            remaining_automatic_cover_seconds(float("inf"))
            artist, _album, _edition, year, user_agent = args
            candidate = resolver(artist, bare_album, None, year, user_agent, bare_title=True)
        if not candidate or not (candidate.debug_payload or {}).get("automatic_probe_interrupted"):
            remaining_automatic_cover_seconds(float("inf"))
        return candidate


def search_primary_remote_cover(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    user_agent: str,
    *,
    allow_apple_web_fallback: bool,
    has_local_cover: bool,
    candidate_callback: Callable[..., object] | None = None,
    logger=None,
    enabled_provider_groups: object = None,
    search_run: AutomaticCoverSearchRun | None = None,
    minimum_cover_edge: int = _MIN_AUTHORITATIVE_COVER_EDGE,
    why_not: Callable[[CoverCandidate], str | None] = lambda _candidate: None,
    known_album: Callable[[], KnownAlbum | None] = lambda: None,
) -> tuple[CoverCandidate | None, list[dict[str, object]]]:
    """``why_not``: the reason a cover may not be put in, whatever its names say (``cover_other_recordings``).
    ``known_album`` is asked only once the music services had nothing."""
    resolver_trace: list[dict[str, object]] = []
    search_run = search_run or AutomaticCoverSearchRun()
    primary_resolvers: list[tuple[str, str, object]] = [
        (
            "apple",
            "_search_apple",
            partial(_search_apple, allow_web_fallback=allow_apple_web_fallback),
        ),
        ("deezer", "_search_deezer", _search_deezer),
        ("youtube_music", "_search_youtube_music", _search_youtube_music),
        ("spotify", "_search_spotify", _search_spotify),
    ]
    enabled_service_names = normalize_enabled_music_services(Config.ENABLED_MUSIC_SERVICES)
    effective_groups = Config.COVER_PROVIDER_GROUPS if enabled_provider_groups is None else enabled_provider_groups
    primary_resolvers = [
        item
        for item in primary_resolvers
        if cover_provider_group_enabled(effective_groups, "music_services")
        and (not enabled_service_names or item[0] in enabled_service_names)
    ]
    primary_resolvers = cover_provider_matching.order_provider_items(
        primary_resolvers,
        order=cover_provider_matching.AUTOMATIC_PRIMARY_PROVIDER_ORDER,
        provider_name=lambda item: item[0],
    )
    primary_candidates: list[CoverCandidate] = []
    effective_logger = logger or _LOGGER
    # A process's first request builds the shared SSL context, which can take seconds: done here, before any time
    # limit starts, so that the first album's providers do not lose that time.
    cover_provider_http._http_ssl_context()
    album_deadline = time.perf_counter() + _AUTOMATIC_ALBUM_BUDGET_SECONDS
    # Only an album without any cover is also searched without its edition.
    bare_album = None if has_local_cover else cover_provider_matching.bare_album_title(album, edition)
    def run_resolver(resolver_name: str, resolver) -> tuple[CoverCandidate | None, dict[str, object]]:
        """One provider's search and its trace entry, on its own thread."""
        started_at = time.perf_counter()
        budget_seconds = min(_AUTOMATIC_PROVIDER_BUDGET_SECONDS, album_deadline - started_at)
        if budget_seconds <= 0:
            return None, {"resolver": resolver_name, "elapsed_ms": 0.0, "status": "timeout"}
        apple_trace_enabled = resolver_name == "_search_apple"
        if apple_trace_enabled:
            cover_provider_apple.begin_apple_request_trace()

        def elapsed() -> float:
            return round((time.perf_counter() - started_at) * 1000, 2)

        def with_apple_trace(trace_item: dict[str, object], *, include) -> dict[str, object]:
            if apple_trace_enabled:
                apple_trace = cover_provider_apple.finish_apple_request_trace()
                if apple_trace and include:
                    trace_item["apple_http_trace"] = apple_trace
            return trace_item

        try:
            candidate = _run_automatic_provider(
                resolver, (artist, album, edition, year, user_agent), budget_seconds, bare_album=bare_album,
            )
        except AutomaticCoverDeadlineExceeded:
            return None, with_apple_trace(
                {"resolver": resolver_name, "elapsed_ms": elapsed(), "status": "timeout"}, include=True,
            )
        except cover_provider_spotify.SpotifyCooldown as exc:
            if search_run.disable_spotify(quota_response=exc.quota_response):
                return None, {
                    "resolver": resolver_name, "elapsed_ms": elapsed(),
                    "status": "failed", "reason": "spotify_quota_exceeded",
                    "http_status": 429, "retry_at": exc.retry_at,
                }
            return None, {}
        except AutomaticCoverSearchFailed:
            return None, with_apple_trace(
                {"resolver": resolver_name, "elapsed_ms": elapsed(), "status": "failed"}, include=False,
            )
        except Exception as exc:
            trace_item = with_apple_trace(
                {"resolver": resolver_name, "elapsed_ms": elapsed(), "status": "exception", "error": str(exc)},
                include=True,
            )
            effective_logger.warning(
                "Cover resolver crashed resolver=%s artist=%r album=%r edition=%r year=%r error=%r",
                resolver_name,
                artist,
                album,
                edition,
                year,
                exc,
            )
            return None, trace_item
        elapsed_ms = elapsed()
        trace_item = with_apple_trace(
            {"resolver": resolver_name, "elapsed_ms": elapsed_ms, "status": "matched" if candidate else "no_candidate"},
            include=elapsed_ms >= 3000 or not candidate,
        )
        if candidate:
            trace_item["candidate_source"] = candidate.source
            trace_item["candidate_score"] = round(candidate.score, 4)
            trace_item["matched_artist"] = candidate.matched_artist
            trace_item["matched_album"] = candidate.matched_album
            trace_item["candidate_width"] = int(candidate.width or 0)
            trace_item["candidate_height"] = int(candidate.height or 0)
            trace_item["acceptable"] = cover_provider_matching.cover_candidate_is_acceptable(
                candidate,
                apple_sufficient_cover_edge=max(_APPLE_SUFFICIENT_COVER_EDGE, minimum_cover_edge),
                min_authoritative_cover_edge=minimum_cover_edge,
            )
            if candidate.matched_year is not None:
                trace_item["matched_year"] = candidate.matched_year
        return candidate, trace_item

    # The providers are asked at the same time; their answers are then judged in
    # the usual provider order, so the preferred acceptable answer still wins.
    searches = [
        (resolver_name, _PRIMARY_PROVIDER_EXECUTOR.submit(
            contextvars.copy_context().run, run_resolver, resolver_name, resolver,
        ))
        for provider_name, resolver_name, resolver in primary_resolvers
        if not (provider_name == "spotify" and search_run.spotify_disabled)
    ]
    for resolver_name, future in searches:
        candidate, trace_item = future.result()
        refused = why_not(candidate) if candidate else None
        if refused:
            trace_item["status"] = refused
        if trace_item:
            resolver_trace.append(trace_item)
        if candidate and refused != ANOTHER_RECORDING:
            if candidate_callback is not None:
                try:
                    candidate_callback(candidate)
                except Exception as exc:
                    effective_logger.warning(
                        "Cover candidate publication failed resolver=%s artist=%r album=%r error=%r",
                        resolver_name,
                        artist,
                        album,
                        exc,
                    )
            if refused:
                continue  # Listed in Cover Look Up, and for the check to judge.
            primary_candidates.append(candidate)
            if cover_provider_matching.cover_candidate_is_acceptable(
                candidate,
                apple_sufficient_cover_edge=max(_APPLE_SUFFICIENT_COVER_EDGE, minimum_cover_edge),
                min_authoritative_cover_edge=minimum_cover_edge,
            ):
                return candidate, resolver_trace

    if not primary_candidates:
        if cover_provider_group_enabled(effective_groups, "bandcamp"):
            known = known_album()
            sites: list[str] = []

            def on_bandcamp(known: KnownAlbum | None) -> CoverCandidate | None:
                # One album at a time: Bandcamp's request pace is shared, so albums searched together would spend
                # their time limits waiting for each other. The wait for the turn is not this album's search time.
                waiting_since = time.perf_counter()
                with search_run.bandcamp_turn:
                    started_at = time.perf_counter()
                    budget_seconds = min(_AUTOMATIC_PROVIDER_BUDGET_SECONDS, album_deadline - waiting_since)
                    candidate = None
                    try:
                        with automatic_cover_budget(budget_seconds):
                            remaining_automatic_cover_seconds(float("inf"))
                            candidate = _search_bandcamp(
                                artist, album, edition, year, user_agent,
                                deadline_at=started_at + budget_seconds,
                                known=known, sites=sites,
                                bare_album=bare_album,
                                account_albums=search_run.bandcamp_account_albums,
                            )
                            if not candidate:
                                remaining_automatic_cover_seconds(float("inf"))
                        status = "matched" if candidate else "no_candidate"
                        if candidate and (refused := why_not(candidate)):
                            candidate, status = None, refused
                    except AutomaticCoverDeadlineExceeded:
                        status = "timeout"
                    except AutomaticCoverSearchFailed:
                        status = "failed"
                    except Exception as exc:
                        effective_logger.warning("Bandcamp cover resolver failed artist=%r album=%r error=%r", artist, album, exc)
                        status = "exception"
                resolver_trace.append({
                    "resolver": "_search_bandcamp",
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
                    "status": status,
                })
                return candidate

            bandcamp_candidate = on_bandcamp(known)
            if sites and resolver_trace[-1]["status"] == "no_candidate":
                started_at = time.perf_counter()
                limit = SearchTime(min(_AUTOMATIC_PROVIDER_BUDGET_SECONDS, album_deadline - started_at))
                pages = _bandcamp_on_artist_site(sites[0], album, artist, year, limit)
                album_deadline += limit.waited
                resolver_trace.append({
                    "resolver": "_bandcamp_on_artist_site",
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
                    # Not read is no answer: the album is searched for again sooner.
                    "status": "matched" if pages else "timeout" if pages is None else "no_candidate",
                })
                if pages:
                    bandcamp_candidate = on_bandcamp(replace(known or KnownAlbum(), pages=pages))
            return bandcamp_candidate, resolver_trace
        return None, resolver_trace
    return cover_provider_matching.select_primary_cover_candidate(
        primary_candidates,
        provider_order=cover_provider_matching.AUTOMATIC_PRIMARY_PROVIDER_ORDER,
        apple_sufficient_cover_edge=max(_APPLE_SUFFICIENT_COVER_EDGE, minimum_cover_edge),
        min_authoritative_cover_edge=minimum_cover_edge,
    ), resolver_trace


def covers_found(
    artist: str, album: str, year: int | None, user_agent: str, *, enabled_provider_groups: object, known: KnownAlbum,
    wanted: Callable[[str], bool] = lambda _signature: True,
) -> list[CoverCandidate]:
    """What every music service has under these names, or Bandcamp where none of them has a cover ``wanted`` takes by its
    signature. Nothing is chosen and nothing is written. ``AutomaticCoverSearchFailed`` where nothing was found and the
    artist's website, which may lead there, was not read in time."""
    found: list[CoverCandidate] = []

    def why_not(candidate: CoverCandidate) -> str | None:
        picture = read_picture(candidate.raw_bytes) if candidate.raw_bytes else None
        if picture is None or not wanted(picture[0]):
            return NOT_ITS_OWN
        found.append(replace(candidate, width=picture[1], height=picture[2]))
        return None

    _chosen, trace = search_primary_remote_cover(
        artist, album, None, year, user_agent, allow_apple_web_fallback=False, has_local_cover=False,
        enabled_provider_groups=enabled_provider_groups, why_not=why_not, known_album=lambda: known,
        minimum_cover_edge=sys.maxsize)  # No cover is large enough to end it before every service has answered.
    if not found and any((item.get("resolver"), item.get("status")) == ("_bandcamp_on_artist_site", "timeout") for item in trace):
        raise AutomaticCoverSearchFailed("the artist's website was not read", category="timeout")
    return found


def largest_copy(signature: str, *names: object, **search: object) -> CoverCandidate | None:
    """The largest copy of the picture with that signature that ``covers_found`` has. Another picture is no copy, however
    well its names fit."""
    try:
        copies = covers_found(*names, **search, wanted=lambda other: same_picture(other, signature))
    except AutomaticCoverSearchFailed:
        return None  # The picture is at hand already: only a larger one was looked for.
    return max(copies, key=lambda copy: min(copy.width, copy.height), default=None)


def suspicious_positive_cache_entry(
    cached: dict[str, object],
    *,
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
) -> bool:
    cached_url = str(cached.get("url") or "").strip()
    cached_source = str(cached.get("source") or "").strip()
    cached_artist = str(cached.get("matched_artist") or "").strip()
    cached_album = str(cached.get("matched_album") or "").strip()
    cached_year = cover_provider_matching.parse_year(cached.get("matched_year"))
    if not cached_url or not cached_source:
        return True
    if not cached_artist or not cached_album:
        return True
    return cover_provider_matching.match_score(
        target_artist=artist,
        target_album=album,
        target_edition=edition,
        target_year=year,
        candidate_artist=cached_artist,
        candidate_album=cached_album,
        candidate_year=cached_year,
        enforce_year=bool(year and cached_year),
    ) <= 0


def _write_cover_jpg(folder: Path, raw_bytes: bytes) -> Path | None:
    return write_remote_cover_bytes_as_authoritative_cover(folder, raw_bytes)


def _should_replace_local_cover(
    local_cover: Path | None,
    *,
    local_area: int,
    local_sharpness: float,
    remote_area: int,
    remote_sharpness: float,
) -> tuple[bool, str]:
    if local_cover is None or local_area <= 0:
        return True, "missing_or_invalid_local_cover"
    if is_low_quality_cover_name(local_cover):
        return True, "low_quality_local_cover_name"
    if not is_authoritative_cover_name(local_cover):
        if local_area >= remote_area and local_sharpness >= remote_sharpness:
            return False, "local_noncover_beats_remote"
        return True, "remote_beats_noncover_local"
    if remote_area > local_area:
        return True, "remote_larger_than_local"
    if remote_area >= local_area and remote_sharpness > local_sharpness * 1.05:
        return True, "remote_sharper_same_size"
    if remote_area >= int(local_area * 0.95) and remote_sharpness > local_sharpness * 1.2:
        return True, "remote_much_sharper_similar_size"
    return False, "remote_not_better_than_local"


def validated_selected_cover_path(value: str | None) -> Path | None:
    if not value:
        return None
    try:
        selected = Path(value)
        decoded = decode_image_bytes(selected.read_bytes())
        if decoded is not None:
            image, width, height = decoded
            image.close()
            if width > 0 and height > 0:
                return selected
    except OSError:
        pass
    return None


def ensure_best_cover_for_folder(
    folder: Path,
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    image_extensions: set[str],
    cache: CoverSearchCache,
    user_agent: str,
    force_search: bool = False,
    allow_apple_web_fallback: bool = False,
    allow_apple_web_fallback_when_has_cover: bool = True,
    negative_cache_ttl_seconds: float | None = None,
    enabled_provider_groups: object = None,
    cover_selection_origin: str = "automatic",
    cover_selection_provenance: str | None = None,
    selected_cover_revision: str | None = None,
    selected_remote_cover_url: str | None = None,
    selected_remote_cover_width: int | None = None,
    selected_remote_cover_height: int | None = None,
    reject_if_user_controlled: bool = False,
    *,
    candidate_callback: Callable[..., object] | None = None,
    automatic_write_guard: Callable[..., object] | None = None,
    search_remote_cover_func: SearchRemoteCover = search_primary_remote_cover,
    http_get_bytes_func: HttpGetBytes = _http_get_bytes,
    decode_image_func: DecodeImage = decode_image_bytes,
    write_cover_func: WriteCover = _write_cover_jpg,
    suspicious_cache_entry_func: SuspiciousCacheEntry = suspicious_positive_cache_entry,
    selected_cover_path: str | None = None,
    replacements_are_judged: bool = False,
    logger=None,
) -> tuple[Path | None, bool, dict[str, object]]:
    """``replacements_are_judged``: an automatic cover is replaced by the cover check alone (cover_judgment.py)."""
    from music_app.services.library_hydration import find_cover_for_track_folder

    effective_logger = logger or _LOGGER
    normalized_cover_selection_origin = str(
        cover_selection_origin or "automatic"
    ).strip().casefold()
    selected_user_cover = reject_if_user_controlled and normalized_cover_selection_origin == "user"
    user_controls_cover = selected_user_cover
    minimum_edge = _MIN_AUTHORITATIVE_COVER_EDGE if user_controls_cover else automatic_cover_repair_minimum_edge()
    fetch_started_at = time.perf_counter()
    local_cover = (
        validated_selected_cover_path(selected_cover_path)
        if selected_cover_path else find_cover_for_track_folder(folder, image_extensions)
    )
    local_area = image_area(local_cover) if local_cover else 0
    local_sharpness = image_sharpness(local_cover) if local_cover else 0.0
    local_cover_stem = cover_stem(local_cover) if local_cover else ""
    detail: dict[str, object] = {
        "artist": artist,
        "album": album,
        "edition": edition or "",
        "year": year,
        "folder": str(folder),
        "force_search": force_search,
        "local_cover": str(local_cover) if local_cover else None,
        "local_cover_stem": local_cover_stem,
        "local_area": local_area,
        "local_sharpness": round(local_sharpness, 4),
        "reason": "",
    }
    if not (
        cover_provider_group_enabled(enabled_provider_groups, "music_services")
        or cover_provider_group_enabled(enabled_provider_groups, "bandcamp")
    ):
        detail["reason"] = "remote_provider_group_disabled"
        detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
        return local_cover, False, detail
    if not artist.strip() or not album.strip():
        detail["reason"] = "missing_artist_or_album"
        _log_verbose(effective_logger,
            "Cover fetch skipped folder=%r artist=%r album=%r year=%r reason=%s",
            str(folder),
            artist,
            album,
            year,
            detail["reason"],
        )
        return local_cover, False, detail

    if reject_if_user_controlled and not local_cover and selected_remote_cover_url and all(
        int(edge or 0) >= minimum_edge
        for edge in (selected_remote_cover_width, selected_remote_cover_height)
    ):
        detail["reason"] = "satisfactory_selected_remote_cover_present"
        return None, False, detail
    release_local_cover_stem = cover_stem(local_cover)
    viable_release_local_cover = bool(
        local_cover
        and (
            is_authoritative_cover_name(local_cover)
            or release_local_cover_stem == "front"
            or release_local_cover_stem.startswith(("front-", "front_", "front "))
        )
        and not local_cover_requires_upgrade_check(
            local_cover,
            minimum_edge=_MIN_AUTHORITATIVE_COVER_EDGE,
        )
    )
    if (
        local_cover
        and (selected_user_cover or not force_search)
        and (
            viable_release_local_cover
            or not local_cover_requires_upgrade_check(
                local_cover,
                minimum_edge=minimum_edge,
            )
        )
    ):
        detail["reason"] = "satisfactory_local_cover_present"
        detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
        return local_cover, False, detail

    cache_key = cover_provider_cache.cover_query_key(artist, album, edition, year)
    cached = cache.get(cache_key)
    now = time.time()
    refusals = cover_provider_cache.refusals_in_force(cached, now)
    if refusals is not None and str(folder) not in refusals:
        cached = None
    local_cover_needs_refresh = local_cover_requires_upgrade_check(local_cover, cached, minimum_edge=minimum_edge)
    detail["cache_key"] = cache_key
    detail["local_cover_needs_refresh"] = local_cover_needs_refresh
    effective_negative_cache_ttl_seconds = float(
        _NEGATIVE_CACHE_TTL_SECONDS if negative_cache_ttl_seconds is None else negative_cache_ttl_seconds
    )
    if cached:
        effective_negative_cache_ttl_seconds = min(
            effective_negative_cache_ttl_seconds, cover_provider_cache.miss_ttl_seconds(cached),
        )
    detail["negative_cache_ttl_seconds"] = effective_negative_cache_ttl_seconds
    effective_allow_apple_web_fallback = allow_apple_web_fallback and (
        local_cover is None or allow_apple_web_fallback_when_has_cover
    )
    detail["apple_web_fallback_enabled"] = effective_allow_apple_web_fallback
    if cached and not force_search:
        updated_at = float(cached.get("updated_at") or 0.0)
        is_missing = bool(cached.get("missing"))
        if not is_missing:
            if suspicious_cache_entry_func(
                cached,
                artist=artist,
                album=album,
                edition=edition,
                year=year,
            ):
                detail["reason"] = "suspicious_positive_cache_entry"
                detail["cache_suspicious"] = True
                effective_logger.warning(
                    "Cover fetch ignoring suspicious cache entry folder=%r artist=%r album=%r year=%r cache_key=%r source=%r matched_artist=%r matched_album=%r matched_year=%r",
                    str(folder),
                    artist,
                    album,
                    year,
                    cache_key,
                    str(cached.get("source") or ""),
                    str(cached.get("matched_artist") or ""),
                    str(cached.get("matched_album") or ""),
                    cached.get("matched_year"),
                )
            elif selected_user_cover:
                detail["cache_bypassed"] = True
                _log_verbose(
                    effective_logger,
                    "Cover fetch bypassing positive cache for user-controlled cover folder=%r artist=%r album=%r year=%r cache_key=%r",
                    str(folder),
                    artist,
                    album,
                    year,
                    cache_key,
                )
            elif local_cover and local_area > 0 and not local_cover_needs_refresh:
                detail["reason"] = "successful_cache_and_local_cover_present"
                _log_verbose(effective_logger,
                    "Cover fetch skipped folder=%r artist=%r album=%r year=%r reason=%s cache_key=%r local_cover=%r local_area=%s",
                    str(folder),
                    artist,
                    album,
                    year,
                    detail["reason"],
                    cache_key,
                    str(local_cover),
                    local_area,
                )
                return local_cover, False, detail
            else:
                detail["reason"] = "positive_cache_restore_disabled"
                detail["cache_bypassed"] = True
                detail["cached_url"] = str(cached.get("url") or "")
                _log_verbose(effective_logger,
                    "Cover fetch bypassing positive cache restore folder=%r artist=%r album=%r year=%r cache_key=%r source=%r",
                    str(folder),
                    artist,
                    album,
                    year,
                    cache_key,
                    str(cached.get("source") or ""),
                )
        if updated_at and now - updated_at <= effective_negative_cache_ttl_seconds:
            if is_missing and cached.get("minimum_cover_edge", _MIN_AUTHORITATIVE_COVER_EDGE) == minimum_edge:
                detail["reason"] = "negative_cache_ttl_active"
                detail["cache_age_seconds"] = round(now - updated_at, 2)
                detail["cache_ttl_seconds"] = effective_negative_cache_ttl_seconds
                _log_verbose(effective_logger,
                    "Cover fetch skipped folder=%r artist=%r album=%r year=%r reason=%s cache_key=%r age_seconds=%s ttl_seconds=%s",
                    str(folder),
                    artist,
                    album,
                    year,
                    detail["reason"],
                    cache_key,
                    round(now - updated_at, 2),
                    effective_negative_cache_ttl_seconds,
                )
                return local_cover, False, detail
    elif cached and force_search:
        detail["cache_bypassed"] = True
        _log_verbose(effective_logger,
            "Cover fetch bypassing cache folder=%r artist=%r album=%r year=%r cache_key=%r force_search=%s missing=%s",
            str(folder),
            artist,
            album,
            year,
            cache_key,
            force_search,
            bool(cached.get("missing")),
        )

    candidate, resolver_trace = search_remote_cover_func(
        artist=artist,
        album=album,
        edition=edition,
        year=year,
        user_agent=user_agent,
        allow_apple_web_fallback=effective_allow_apple_web_fallback,
        # A saved choice whose image is out of reach counts as a cover too.
        has_local_cover=bool(local_cover or selected_cover_path or selected_remote_cover_url),
        candidate_callback=candidate_callback,
        logger=effective_logger,
        enabled_provider_groups=enabled_provider_groups,
        minimum_cover_edge=minimum_edge,
    )
    detail["resolver_trace"] = resolver_trace
    if not candidate:
        timed_out = any(item.get("status") == "timeout" for item in resolver_trace)
        failed = any(item.get("status") in {"failed", "exception"} for item in resolver_trace)
        detail["reason"] = "remote_search_timed_out" if timed_out else "remote_search_failed" if failed else "remote_search_returned_no_candidate"
        detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
        waits = any(item.get("status") == RELEASE_COVER_FIRST for item in resolver_trace)
        no_answer = "failure" if failed else "timeout" if timed_out else None
        if waits:
            pass
        elif not no_answer:
            refused = any(item.get("status") in (ANOTHER_RECORDING, NOT_ITS_OWN) for item in resolver_trace)
            cache.set(cache_key, {"updated_at": now, "missing": True, "minimum_cover_edge": minimum_edge,
                                  **({"refused_in": {**(refusals or {}), str(folder): now}} if refused else {})})
        elif any(item.get("status") == "no_candidate" for item in resolver_trace):
            # Some providers found nothing and the others gave no answer: a miss, but not a full one.
            cache.set(cache_key, {
                "updated_at": now, "missing": True, "incomplete": no_answer, "minimum_cover_edge": minimum_edge,
            })
        return local_cover, False, detail
    detail["source"] = candidate.source
    detail["candidate_url"] = candidate.url
    if candidate.debug_payload:
        for key, value in current_use_candidate_debug_payload(candidate.debug_payload).items():
            detail[f"debug_{key}"] = value
    raw_bytes = candidate.raw_bytes
    if raw_bytes is None:
        raw_bytes = http_get_bytes_func(
            candidate.url,
            user_agent=user_agent,
            service=candidate.source,
            context=f"cover-download:{artist} - {album}",
        )
    if not raw_bytes:
        detail["reason"] = "candidate_download_failed"
        detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
        return local_cover, False, detail

    decoded = decode_image_func(raw_bytes)
    if decoded is None:
        detail["reason"] = "candidate_decode_failed"
        detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
        return local_cover, False, detail

    img, width, height = decoded
    if not candidate.width:
        # A match found just before the time ended was not measured; from here on it is as any other candidate.
        candidate.width, candidate.height, candidate.raw_bytes = width, height, raw_bytes
    try:
        remote_width = int(candidate.width or width)
        if not user_controls_cover and (width < minimum_edge or height < minimum_edge):
            detail["reason"] = "replacement_candidate_below_minimum_dimensions"
            return local_cover, False, detail
        remote_height = int(candidate.height or height)
        remote_area = remote_width * remote_height
        remote_sharpness = measure_image_sharpness(img)
        detail["remote_width"] = remote_width
        detail["remote_height"] = remote_height
        detail["decoded_width"] = width
        detail["decoded_height"] = height
        detail["remote_area"] = remote_area
        detail["remote_sharpness"] = round(remote_sharpness, 4)
        _log_verbose(effective_logger,
            "Cover fetch candidate ready folder=%r artist=%r album=%r year=%r source=%s width=%s height=%s remote_area=%s local_area=%s remote_sharpness=%.4f local_sharpness=%.4f",
            str(folder),
            artist,
            album,
            year,
            candidate.source,
            width,
            height,
            remote_area,
            local_area,
            remote_sharpness,
            local_sharpness,
        )
        cache.set(cache_key, {
            "updated_at": now,
            "missing": False,
            "source": candidate.source,
            "url": candidate.url,
            "width": width,
            "height": height,
            "matched_artist": candidate.matched_artist,
            "matched_album": candidate.matched_album,
            "matched_year": candidate.matched_year,
            "managed_cover_written": False,
            "managed_cover_width": 0,
            "managed_cover_height": 0,
            "managed_cover_stem": "",
        })
        should_replace, comparison_reason = _should_replace_local_cover(
            local_cover,
            local_area=local_area,
            local_sharpness=local_sharpness,
            remote_area=remote_area,
            remote_sharpness=remote_sharpness,
        )
        if not user_controls_cover and local_cover_needs_refresh and not should_replace:
            should_replace = True
            comparison_reason = "replacement_meets_minimum_dimensions"
        detail["comparison_reason"] = comparison_reason
        if not should_replace:
            detail["reason"] = comparison_reason
            detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
            _log_verbose(effective_logger,
                "Cover fetch skipped write folder=%r artist=%r album=%r year=%r reason=%s source=%s remote_area=%s local_area=%s remote_sharpness=%.4f local_sharpness=%.4f",
                str(folder),
                artist,
                album,
                year,
                detail["reason"],
                candidate.source,
                remote_area,
                local_area,
                remote_sharpness,
                local_sharpness,
            )
            return local_cover, False, detail

        def publish_automatic_improvement() -> None:
            if candidate_callback is not None:
                try:
                    candidate_callback(candidate, automatic_improvement=True)
                except Exception as exc:
                    effective_logger.warning(
                        "Cover improvement publication failed artist=%r album=%r source=%s error=%r",
                        artist,
                        album,
                        candidate.source,
                        exc,
                    )

        preserve_user_ownership = False
        expected_cover_revision = ""
        if user_controls_cover:
            if local_cover is None or not images_are_visually_similar(local_cover, raw_bytes):
                publish_automatic_improvement()
                detail["reason"] = "user_controlled_improvement_available"
                detail["elapsed_ms"] = round(
                    (time.perf_counter() - fetch_started_at) * 1000,
                    2,
                )
                return local_cover, False, detail
            preserve_user_ownership = True
            expected_cover_revision = cover_revision_for_path(local_cover)
            detail["same_art_quality_upgrade"] = True
        elif replacements_are_judged and local_cover is not None:
            detail["reason"] = "left_to_cover_check"
            detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
            return local_cover, False, detail
        elif local_cover is None:
            # Without a folder image the tracks' embedded art is the album's
            # identity: a provider listing with the right names but another
            # release's artwork must never be written automatically.
            embedded_art = embedded_front_cover_bytes(folder)
            if embedded_art and not image_bytes_are_visually_similar(embedded_art, raw_bytes):
                detail["reason"] = "embedded_art_mismatch"
                detail["elapsed_ms"] = round(
                    (time.perf_counter() - fetch_started_at) * 1000,
                    2,
                )
                return local_cover, False, detail

        if reject_if_user_controlled and automatic_write_guard is None:
            detail["reason"] = "automatic_write_guard_unavailable"
            detail["elapsed_ms"] = round(
                (time.perf_counter() - fetch_started_at) * 1000,
                2,
            )
            return local_cover, False, detail

        production_write = write_cover_func in {
            _write_cover_jpg,
            write_remote_cover_bytes_as_authoritative_cover,
        }
        prepared_write_bytes = (
            prepare_remote_cover_bytes_for_authoritative_write(raw_bytes)
            if production_write
            else raw_bytes
        )
        if prepared_write_bytes is None:
            detail["reason"] = "candidate_encode_failed"
            detail["elapsed_ms"] = round(
                (time.perf_counter() - fetch_started_at) * 1000,
                2,
            )
            return local_cover, False, detail

        def write_action():
            if production_write:
                return write_prepared_remote_cover_bytes(folder, prepared_write_bytes)
            return write_cover_func(folder, prepared_write_bytes)

        # The production guard uses these immutable inputs to stage the
        # targeted database update before the filesystem commit runs.
        write_action.selected_cover_path = folder / "cover.jpg"  # type: ignore[attr-defined]
        write_action.provisional_cover_revision = hashlib.sha256(prepared_write_bytes).hexdigest()  # type: ignore[attr-defined]
        write_action.preserve_user_ownership = preserve_user_ownership  # type: ignore[attr-defined]
        # Owner 2026-12-07: a same-art upgrade of a user's chosen file writes cover.jpg (the previous one kept as a
        # cover-existing backup) and selects it; the chosen file itself is never overwritten.
        write_action.user_selected_cover_path = local_cover if preserve_user_ownership else None  # type: ignore[attr-defined]
        write_action.expected_cover_revision = expected_cover_revision  # type: ignore[attr-defined]
        write_action.prepared_cover_bytes = prepared_write_bytes  # type: ignore[attr-defined]
        write_action.local_cover_width = width  # type: ignore[attr-defined]
        write_action.local_cover_height = height  # type: ignore[attr-defined]
        if automatic_write_guard is not None:
            written = automatic_write_guard(
                write_action,
                cover_selection_origin="automatic",
            )
            if written is False:
                publish_automatic_improvement()
                detail["reason"] = (
                    getattr(write_action, "blocked_reason", None) or "automatic_write_blocked_by_user_selection"
                )
                detail["elapsed_ms"] = round(
                    (time.perf_counter() - fetch_started_at) * 1000,
                    2,
                )
                retained_cover = local_cover if selected_cover_path else local_cover or find_cover_image(folder, image_extensions)
                return retained_cover, False, detail
        else:
            written = write_action()
        if written:
            cache.set(cache_key, {
                "updated_at": now,
                "missing": False,
                "source": candidate.source,
                "url": candidate.url,
                "width": width,
                "height": height,
                "matched_artist": candidate.matched_artist,
                "matched_album": candidate.matched_album,
                "matched_year": candidate.matched_year,
                "managed_cover_written": True,
                "managed_cover_width": remote_width,
                "managed_cover_height": remote_height,
                "managed_cover_stem": cover_stem(written),
            })
            detail["reason"] = "cover_written"
            detail["written_path"] = str(written)
            detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
            return written, True, detail
        detail["reason"] = "write_returned_no_file"
        detail["elapsed_ms"] = round((time.perf_counter() - fetch_started_at) * 1000, 2)
        retained_cover = local_cover if selected_cover_path else local_cover or find_cover_image(folder, image_extensions)
        return retained_cover, False, detail
    finally:
        img.close()
