from __future__ import annotations

from collections import Counter
from dataclasses import replace
from threading import Event, Thread, local
import time

import pytest

from music_app.services import cover_provider_registry
from music_app.services import cover_manual_links
from music_app.services import cover_provider_bandcamp
from music_app.services import cover_provider_discogs
from music_app.services import cover_provider_fallback_web
from music_app.services import cover_provider_musicbrainz_caa
from music_app.services import cover_provider_matching
from music_app.services import cover_provider_runtime
from music_app.services.cover_known_album import KnownAlbum
from music_app.services import cover_provider_spotify
from music_app.services.cover_provider_registry import (
    CoverLookupProviderQuery,
    CoverLookupProviderRegistry,
)
from music_app.services.cover_provider_candidates import CoverCandidate
from music_app.services.cover_provider_groups import (
    normalize_cover_provider_groups,
    normalize_enabled_music_services,
)


def _query() -> CoverLookupProviderQuery:
    return CoverLookupProviderQuery(
        artist="Test Artist",
        album="Test Album",
        edition=None,
        year=2001,
        user_agent="AlbumHavenTest/1.0",
    )


def _candidate(source: str, *, acceptable: bool = True) -> CoverCandidate:
    return CoverCandidate(
        source=source,
        url=f"https://images.example/{source}.jpg",
        score=0.95 if acceptable else 0.2,
        width=1200 if acceptable else 200,
        height=1200 if acceptable else 200,
        matched_artist="Test Artist",
        matched_album="Test Album",
        matched_year=2001,
    )


def _patch_service_lookup_output(monkeypatch):
    monkeypatch.setattr(
        cover_provider_registry,
        "build_lookup_matches_from_candidates",
        lambda candidates, **kwargs: [{"source": candidate.source} for candidate in candidates],
    )


def _patch_service_providers(monkeypatch, provider_results: dict[str, object], call_order: list[str]) -> None:
    def provider_search(service_name: str):
        def search(*_args, **_kwargs):
            call_order.append(service_name)
            result = provider_results.get(service_name, [])
            if isinstance(result, Exception):
                raise result
            return result

        return search

    monkeypatch.setattr(cover_provider_runtime, "search_apple_candidates", provider_search("apple"))
    monkeypatch.setattr(cover_provider_runtime, "search_deezer_candidates", provider_search("deezer"))
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_youtube_music_candidates",
        provider_search("youtube_music"),
    )
    monkeypatch.setattr(cover_provider_runtime, "search_spotify_candidates", provider_search("spotify"))
    monkeypatch.setattr(cover_provider_runtime, "search_genius_candidates", provider_search("genius"))


def _search_service_cover_candidates(**kwargs):
    return cover_provider_registry._search_service_cover_candidates(
        artist="Test Artist",
        album="Test Album",
        edition=None,
        year=2001,
        user_agent="AlbumHavenTests/1.0",
        **kwargs,
    )


def _capture_service_events(monkeypatch) -> list[dict[str, object]]:
    captured_events: list[dict[str, object]] = []
    monkeypatch.setattr(
        cover_provider_runtime,
        "log_provider_event",
        lambda config, logger, action, **fields: captured_events.append({"action": action, **fields}),
    )
    return captured_events


def test_cover_lookup_provider_registry_preserves_group_labels_and_order():
    assert CoverLookupProviderRegistry.provider_group_names == [
        "music_services",
        "manual_urls",
        "bandcamp",
        "cover_art_archive",
        "discogs",
        "artist_website_fallback",
    ]


def test_cover_lookup_provider_registry_runs_service_and_manual_groups(monkeypatch):
    calls: list[dict[str, object]] = []

    def fake_service_search(**kwargs):
        calls.append({"group": "services", **kwargs})
        return [{"id": "service-1"}]

    def fake_manual_search(raw_urls, **kwargs):
        calls.append({"group": "manual", "raw_urls": raw_urls, **kwargs})
        return [{"id": "manual-1"}]

    monkeypatch.setattr(cover_provider_registry, "_search_service_cover_candidates", fake_service_search)
    monkeypatch.setattr(cover_manual_links, "add_manual_cover_candidates_from_urls", fake_manual_search)
    service_matches, manual_matches = CoverLookupProviderRegistry().search_music_service_matches(
        _query(),
        manual_urls=["https://images.example/manual.jpg"],
        should_cancel=lambda: False,
    )

    assert service_matches == [{"id": "service-1"}]
    assert manual_matches == [{"id": "manual-1"}]
    assert calls == [
        {
            "group": "services",
            "artist": "Test Artist",
            "album": "Test Album",
            "edition": None,
            "year": 2001,
            "user_agent": "AlbumHavenTest/1.0",
            "allow_apple_web_fallback": True,
            "should_cancel": calls[0]["should_cancel"],
            "enabled_services": None,
            "log_event": None,
        },
        {
            "group": "manual",
            "raw_urls": ["https://images.example/manual.jpg"],
            "target_artist": "Test Artist",
            "target_album": "Test Album",
            "target_edition": None,
            "target_year": 2001,
            "user_agent": "AlbumHavenTest/1.0",
            "should_cancel": calls[1]["should_cancel"],
        },
    ]
    assert normalize_cover_provider_groups() == frozenset(
        CoverLookupProviderRegistry.provider_group_names
    )


def test_cover_lookup_provider_registry_does_not_start_manual_urls_after_service_cancellation(monkeypatch):
    cancel_event = Event()
    manual_calls: list[list[str]] = []

    def fake_service_search(**kwargs):
        cancel_event.set()
        return []

    monkeypatch.setattr(cover_provider_registry, "_search_service_cover_candidates", fake_service_search)
    monkeypatch.setattr(
        cover_manual_links,
        "add_manual_cover_candidates_from_urls",
        lambda raw_urls, **kwargs: manual_calls.append(raw_urls) or [],
    )

    service_matches, manual_matches = CoverLookupProviderRegistry().search_music_service_matches(
        _query(),
        manual_urls=["https://music.apple.com/us/album/test/1"],
        should_cancel=cancel_event.is_set,
    )

    assert service_matches == []
    assert manual_matches == []
    assert manual_calls == []


def test_cover_lookup_provider_registry_uses_query_music_service_configuration(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(
        cover_provider_registry,
        "_search_service_cover_candidates",
        lambda **kwargs: calls.append(kwargs["enabled_services"]) or [],
    )
    query = CoverLookupProviderQuery(
        artist="Test Artist",
        album="Test Album",
        edition=None,
        year=2001,
        user_agent="AlbumHavenTest/1.0",
        enabled_music_services=frozenset({"apple"}),
    )

    CoverLookupProviderRegistry().search_music_service_matches(query)

    assert calls == [frozenset({"apple"})]


def test_enabled_music_service_normalization_rejects_unknown_names():
    with pytest.raises(ValueError, match=r"Unknown music service\(s\): tidal"):
        normalize_enabled_music_services("apple,tidal")


@pytest.mark.parametrize("policy", ["manual-only", "offline"])
def test_cover_lookup_provider_registry_suppresses_external_groups_but_keeps_manual_candidates(
    policy,
    monkeypatch,
):
    def fail_external(*_args, **_kwargs):
        raise AssertionError("external provider group must be disabled")

    monkeypatch.setattr(cover_provider_registry, "_search_service_cover_candidates", fail_external)
    monkeypatch.setattr(cover_provider_bandcamp, "search_bandcamp_cover_candidates", fail_external)
    monkeypatch.setattr(cover_provider_discogs, "search_discogs_cover_candidates", fail_external)
    monkeypatch.setattr(
        cover_provider_musicbrainz_caa,
        "search_cover_art_archive_candidates",
        fail_external,
    )
    monkeypatch.setattr(cover_provider_fallback_web, "search_artist_website_candidates", fail_external)
    monkeypatch.setattr(
        cover_manual_links,
        "add_manual_cover_candidates_from_urls",
        lambda raw_urls, **_kwargs: [{"id": "manual-1", "url": raw_urls[0]}],
    )
    query = CoverLookupProviderQuery(
        artist="Test Artist",
        album="Test Album",
        edition=None,
        year=2001,
        user_agent="AlbumHavenTest/1.0",
        enabled_provider_groups=policy,
    )
    registry = CoverLookupProviderRegistry()

    service_matches, manual_matches = registry.search_music_service_matches(
        query,
        manual_urls=["https://images.example/manual.jpg"],
    )

    assert service_matches == []
    assert manual_matches == [{"id": "manual-1", "url": "https://images.example/manual.jpg"}]
    assert registry.search_bandcamp_matches(query) == []
    assert registry.search_discogs_and_cover_art_archive_matches(query) == ([], [])
    assert registry.search_artist_website_matches(query) == []


def test_search_service_cover_candidates_skips_spotify_when_early_primary_match_exists(monkeypatch):
    call_order: list[str] = []
    captured_events = _capture_service_events(monkeypatch)

    _patch_service_lookup_output(monkeypatch)
    _patch_service_providers(
        monkeypatch,
        {
            "apple": [_candidate("apple")],
            "deezer": [],
            "youtube_music": [],
            "spotify": [_candidate("spotify")],
            "genius": [_candidate("genius")],
        },
        call_order,
    )

    results = _search_service_cover_candidates()

    assert call_order == ["apple", "deezer", "youtube_music"]
    assert results == [{"source": "apple"}]
    assert any(
        event["action"] == "Cover search provider skipped"
        and event.get("service") == "spotify"
        and event.get("reason") == "acceptable_primary_candidate_already_found"
        for event in captured_events
    )


def test_search_service_cover_candidates_keeps_only_largest_acceptable_apple_match(monkeypatch):
    call_order: list[str] = []
    _patch_service_providers(
        monkeypatch,
        {
            "apple": [
                CoverCandidate(
                    source="apple",
                    url="https://images.example/metallica-base.jpg",
                    score=1.59,
                    width=1000,
                    height=1000,
                    matched_artist="Metallica",
                    matched_album="Kill 'Em All",
                    matched_year=1983,
                ),
                CoverCandidate(
                    source="apple",
                    url="https://images.example/metallica-deluxe.jpg",
                    score=1.59,
                    width=1400,
                    height=1400,
                    matched_artist="Metallica",
                    matched_album="Kill 'Em All (Deluxe Edition)",
                    matched_year=1983,
                ),
            ],
        },
        call_order,
    )

    results = cover_provider_registry._search_service_cover_candidates(
        artist="Metallica",
        album="Kill 'Em All",
        edition=None,
        year=1983,
        user_agent="AlbumHavenTests/1.0",
        enabled_services={"apple"},
    )

    assert len(results) == 1
    assert results[0]["source"] == "apple"
    assert results[0]["album"] == "Kill 'Em All (Deluxe Edition)"
    assert results[0]["resolution"] == "1400x1400"


def test_search_service_cover_candidates_runs_genius_when_no_primary_provider_is_acceptable(monkeypatch):
    call_order: list[str] = []

    _capture_service_events(monkeypatch)
    _patch_service_lookup_output(monkeypatch)
    _patch_service_providers(
        monkeypatch,
        {
            "apple": [],
            "deezer": [],
            "youtube_music": [],
            "spotify": [],
            "genius": [_candidate("genius")],
        },
        call_order,
    )

    results = _search_service_cover_candidates()

    assert call_order == ["apple", "deezer", "youtube_music", "spotify", "genius"]
    assert results == [{"source": "genius"}]


def test_search_service_cover_candidates_enabled_services_runs_only_selected_provider(monkeypatch):
    call_order: list[str] = []

    _capture_service_events(monkeypatch)
    _patch_service_lookup_output(monkeypatch)
    _patch_service_providers(
        monkeypatch,
        {
            "apple": [_candidate("apple")],
            "deezer": [_candidate("deezer")],
            "youtube_music": [_candidate("youtube_music")],
            "spotify": [_candidate("spotify")],
            "genius": [_candidate("genius")],
        },
        call_order,
    )

    results = _search_service_cover_candidates(enabled_services={"spotify"})

    assert call_order == ["spotify"]
    assert results == [{"source": "spotify"}]


def test_search_service_cover_candidates_publishes_cumulative_provider_results(monkeypatch):
    call_order: list[str] = []
    published_matches: list[list[dict[str, object]]] = []

    _capture_service_events(monkeypatch)
    _patch_service_lookup_output(monkeypatch)
    _patch_service_providers(
        monkeypatch,
        {
            "apple": [_candidate("apple")],
            "deezer": [_candidate("deezer")],
        },
        call_order,
    )
    results = _search_service_cover_candidates(
        enabled_services={"apple", "deezer"},
        on_candidates=lambda matches: published_matches.append(matches),
    )

    assert call_order == ["apple", "deezer"]
    assert published_matches == [
        [{"source": "apple"}],
        [{"source": "apple"}, {"source": "deezer"}],
    ]
    assert results == [{"source": "apple"}, {"source": "deezer"}]


def test_search_service_cover_candidates_publishes_fast_provider_before_slow_provider_finishes(
    monkeypatch,
):
    release_apple = Event()
    deezer_published = Event()
    errors: list[Exception] = []

    _patch_service_lookup_output(monkeypatch)

    def slow_apple(*_args, **_kwargs):
        assert release_apple.wait(1)
        return [_candidate("apple")]

    monkeypatch.setattr(cover_provider_runtime, "search_apple_candidates", slow_apple)
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_deezer_candidates",
        lambda *_args, **_kwargs: [_candidate("deezer")],
    )
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_youtube_music_candidates",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_spotify_candidates",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_genius_candidates",
        lambda *_args, **_kwargs: [],
    )

    def on_candidates(matches):
        if any(match.get("source") == "deezer" for match in matches):
            deezer_published.set()

    def run_search():
        try:
            _search_service_cover_candidates(on_candidates=on_candidates)
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    worker = Thread(target=run_search)
    worker.start()
    try:
        assert deezer_published.wait(0.5)
    finally:
        release_apple.set()
        worker.join(1)

    assert worker.is_alive() is False
    assert errors == []


def test_search_service_cover_candidates_does_not_republish_after_empty_provider(monkeypatch):
    _patch_service_lookup_output(monkeypatch)
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_apple_candidates",
        lambda *_args, **_kwargs: [_candidate("apple")],
    )
    for provider_name in (
        "search_deezer_candidates",
        "search_youtube_music_candidates",
        "search_spotify_candidates",
        "search_genius_candidates",
    ):
        monkeypatch.setattr(cover_provider_runtime, provider_name, lambda *_args, **_kwargs: [])

    published_sources: list[tuple[str, ...]] = []
    _search_service_cover_candidates(
        on_candidates=lambda matches: published_sources.append(
            tuple(match["source"] for match in matches)
        )
    )

    assert published_sources == [("apple",)]


def test_search_service_cover_candidates_never_publishes_an_older_subset_after_a_newer_one(
    monkeypatch,
):
    first_callback_started = Event()
    newer_callback_finished = Event()
    published_sources: list[tuple[str, ...]] = []

    _patch_service_lookup_output(monkeypatch)

    monkeypatch.setattr(
        cover_provider_runtime,
        "search_apple_candidates",
        lambda *_args, **_kwargs: [_candidate("apple")],
    )

    def deezer_search(*_args, **_kwargs):
        assert first_callback_started.wait(1)
        return [_candidate("deezer")]

    monkeypatch.setattr(cover_provider_runtime, "search_deezer_candidates", deezer_search)
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_youtube_music_candidates",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_spotify_candidates",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_genius_candidates",
        lambda *_args, **_kwargs: [],
    )

    def on_candidates(matches):
        sources = tuple(match["source"] for match in matches)
        if sources == ("apple",):
            first_callback_started.set()
            newer_callback_finished.wait(0.2)
        published_sources.append(sources)
        if len(sources) > 1:
            newer_callback_finished.set()

    _search_service_cover_candidates(on_candidates=on_candidates)

    assert published_sources[:2] == [("apple",), ("apple", "deezer")]


def test_search_service_cover_candidates_forwards_cancellation_predicate_to_apple(monkeypatch):
    predicate = lambda: False
    captured: list[object] = []

    _capture_service_events(monkeypatch)
    _patch_service_lookup_output(monkeypatch)
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_apple_candidates",
        lambda *args, **kwargs: captured.append(kwargs.get("should_cancel")) or [],
    )

    results = _search_service_cover_candidates(
        enabled_services={"apple"},
        should_cancel=predicate,
    )

    assert results == []
    assert captured == [predicate]


def test_search_service_cover_candidates_cancellation_before_provider_returns_collected_matches(monkeypatch):
    call_order: list[str] = []
    should_cancel_results = iter([False, False, True, True])
    captured_events = _capture_service_events(monkeypatch)

    _patch_service_lookup_output(monkeypatch)
    _patch_service_providers(
        monkeypatch,
        {
            "apple": [_candidate("apple")],
            "deezer": [_candidate("deezer")],
            "youtube_music": [_candidate("youtube_music")],
            "spotify": [_candidate("spotify")],
            "genius": [_candidate("genius")],
        },
        call_order,
    )

    results = _search_service_cover_candidates(should_cancel=lambda: next(should_cancel_results))

    assert call_order == ["apple"]
    assert results == [{"source": "apple"}]
    assert any(
        event["action"] == "Cover search canceled before provider"
        and event.get("service") == "deezer"
        for event in captured_events
    )


def test_search_service_cover_candidates_cancellation_after_provider_returns_collected_matches(monkeypatch):
    call_order: list[str] = []
    canceled = Event()
    published_matches: list[list[dict[str, object]]] = []
    captured_events = _capture_service_events(monkeypatch)

    _patch_service_lookup_output(monkeypatch)

    def cancel_after_apple_result():
        call_order.append("apple")
        canceled.set()
        return [_candidate("apple")]

    _patch_service_providers(
        monkeypatch,
        {
            "apple": cancel_after_apple_result,
            "deezer": [],
            "youtube_music": [],
            "spotify": [_candidate("spotify")],
            "genius": [_candidate("genius")],
        },
        call_order,
    )
    monkeypatch.setattr(
        cover_provider_runtime,
        "search_apple_candidates",
        lambda *_args, **_kwargs: cancel_after_apple_result(),
    )

    results = _search_service_cover_candidates(
        should_cancel=canceled.is_set,
        on_candidates=lambda matches: published_matches.append(matches),
    )

    assert call_order.count("apple") == 1
    assert published_matches == []
    assert results == [{"source": "apple"}]
    assert any(
        event["action"].startswith("Cover search canceled")
        for event in captured_events
    )


@pytest.mark.parametrize(
    ("failing_service", "failure"),
    [
        ("apple", ValueError("malformed Apple candidate width")),
        ("deezer", TypeError("invalid Deezer result shape")),
    ],
)
def test_search_service_cover_candidates_reports_and_propagates_unexpected_early_provider_failure(
    failing_service,
    failure,
    monkeypatch,
):
    call_order: list[str] = []
    captured_events = _capture_service_events(monkeypatch)

    _patch_service_lookup_output(monkeypatch)
    _patch_service_providers(
        monkeypatch,
        {
            "apple": failure if failing_service == "apple" else [],
            "deezer": failure if failing_service == "deezer" else [],
            "youtube_music": [],
            "spotify": [],
            "genius": [],
        },
        call_order,
    )

    with pytest.raises(type(failure), match=str(failure)):
        _search_service_cover_candidates()

    assert call_order == (
        ["apple"]
        if failing_service == "apple"
        else ["apple", "deezer"]
    )
    assert any(
        event["action"] == "Cover search provider failed"
        and event.get("service") == failing_service
        and event.get("artist") == "Test Artist"
        and event.get("album") == "Test Album"
        and event.get("error") == str(failure)
        and event.get("error_kind") == "provider-error"
        for event in captured_events
    )


def test_cover_lookup_provider_registry_runs_bandcamp_owner_not_remote_facade(monkeypatch):
    calls: list[dict[str, object]] = []
    should_cancel = lambda: False
    known = KnownAlbum(artist_mbids=("artist-1",))
    musicbrainz_context_resolver = lambda *_args, **kwargs: kwargs

    def fake_bandcamp_search(*args, **kwargs):
        calls.append({"args": args, **kwargs})
        return [_candidate("bandcamp")]

    monkeypatch.setattr(cover_provider_bandcamp, "search_bandcamp_cover_candidates", fake_bandcamp_search)
    monkeypatch.setattr(
        cover_provider_runtime,
        "fetch_musicbrainz_bandcamp_context",
        musicbrainz_context_resolver,
        raising=False,
    )
    matches = CoverLookupProviderRegistry().search_bandcamp_matches(
        replace(_query(), known=known),
        should_cancel=should_cancel,
    )

    assert [(match.get("source"), match.get("url")) for match in matches] == [
        ("bandcamp", "https://images.example/bandcamp.jpg")
    ]
    assert calls[0]["args"] == ()
    assert calls[0]["artist"] == "Test Artist"
    assert calls[0]["album"] == "Test Album"
    assert calls[0]["edition"] is None
    assert calls[0]["year"] == 2001
    assert calls[0]["user_agent"] == "AlbumHavenTest/1.0"
    assert calls[0]["http_get_text"] is cover_provider_runtime.http_get_text
    assert calls[0]["match_score"] is cover_provider_matching.match_score
    assert calls[0]["probe_match_candidates"] is cover_provider_runtime.probe_match_candidates
    assert calls[0]["known"] is known
    assert calls[0]["fetch_musicbrainz_bandcamp_context"]("Test Artist") == {"known": known}
    assert calls[0]["should_cancel"] is should_cancel


def test_cover_lookup_provider_registry_runs_discogs_and_cover_art_archive_in_parallel(monkeypatch):
    cover_art_archive_started = Event()
    discogs_started = Event()
    observed_parallel_overlap: list[bool] = []

    def fake_cover_art_archive_search(**_kwargs):
        cover_art_archive_started.set()
        observed_parallel_overlap.append(discogs_started.wait(1))
        return []

    def fake_discogs_search(**_kwargs):
        discogs_started.set()
        observed_parallel_overlap.append(cover_art_archive_started.wait(1))
        return []

    monkeypatch.setattr(cover_provider_musicbrainz_caa, "search_cover_art_archive_candidates", fake_cover_art_archive_search)
    monkeypatch.setattr(cover_provider_discogs, "search_discogs_cover_candidates", fake_discogs_search)
    discogs_matches, archive_matches = CoverLookupProviderRegistry().search_discogs_and_cover_art_archive_matches(_query())

    assert discogs_matches == []
    assert archive_matches == []
    assert cover_art_archive_started.is_set() is True
    assert discogs_started.is_set() is True
    assert observed_parallel_overlap == [True, True]


def test_cover_lookup_provider_registry_publishes_discogs_before_slower_archive_finishes(monkeypatch):
    release_archive = Event()
    discogs_published = Event()
    callback_payloads: list[tuple[list[dict[str, object]], list[dict[str, object]]]] = []
    errors: list[Exception] = []

    def fake_cover_art_archive_search(**_kwargs):
        assert release_archive.wait(1)
        return []

    def fake_discogs_search(**_kwargs):
        return [{"id": "discogs-fast", "url": "https://images.example/discogs-fast.jpg"}]

    def on_candidates(discogs_matches, archive_matches):
        callback_payloads.append((discogs_matches, archive_matches))
        if discogs_matches:
            discogs_published.set()

    monkeypatch.setattr(cover_provider_musicbrainz_caa, "search_cover_art_archive_candidates", fake_cover_art_archive_search)
    monkeypatch.setattr(cover_provider_discogs, "search_discogs_cover_candidates", fake_discogs_search)

    def run_search():
        try:
            CoverLookupProviderRegistry().search_discogs_and_cover_art_archive_matches(
                _query(),
                on_candidates=on_candidates,
            )
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    worker = Thread(target=run_search)
    worker.start()
    try:
        assert discogs_published.wait(0.5)
    finally:
        release_archive.set()
        worker.join(1)

    assert not worker.is_alive()
    assert errors == []
    assert callback_payloads[0][0][0]["id"] == "discogs-fast"


def test_cover_lookup_provider_registry_forwards_cancellation_to_concurrent_providers(monkeypatch):
    should_cancel = lambda: False
    caa_predicates: list[object] = []
    discogs_predicates: list[object] = []

    def fake_cover_art_archive_search(**kwargs):
        caa_predicates.append(kwargs.get("should_cancel"))
        return []

    def fake_discogs_search(**kwargs):
        discogs_predicates.append(kwargs.get("should_cancel"))
        return []

    monkeypatch.setattr(
        cover_provider_musicbrainz_caa,
        "search_cover_art_archive_candidates",
        fake_cover_art_archive_search,
    )
    monkeypatch.setattr(
        cover_provider_discogs,
        "search_discogs_cover_candidates",
        fake_discogs_search,
    )

    discogs_matches, archive_matches = (
        CoverLookupProviderRegistry().search_discogs_and_cover_art_archive_matches(
            _query(),
            should_cancel=should_cancel,
        )
    )

    assert discogs_matches == []
    assert archive_matches == []
    assert caa_predicates == [should_cancel]
    assert discogs_predicates == [should_cancel]


def test_cover_lookup_provider_registry_bounds_discogs_and_archive_under_one_deadline(monkeypatch):
    provider_timeout_seconds = 0.25
    shared_deadline_seconds = 0.05
    deadline_cancellations: list[str] = []
    providers_started = Event()
    started_count = 0

    monkeypatch.setattr(
        cover_provider_runtime.Config,
        "COVER_LOOKUP_PROVIDER_DEADLINE_SECONDS",
        shared_deadline_seconds,
        raising=False,
    )

    def slow_provider(provider_name: str, **kwargs):
        nonlocal started_count
        started_count += 1
        if started_count == 2:
            providers_started.set()
        assert providers_started.wait(1)
        should_cancel = kwargs["should_cancel"]
        provider_timeout_at = time.perf_counter() + provider_timeout_seconds
        while time.perf_counter() < provider_timeout_at:
            if should_cancel():
                deadline_cancellations.append(provider_name)
                return []
            time.sleep(0.005)
        return []

    monkeypatch.setattr(
        cover_provider_musicbrainz_caa,
        "search_cover_art_archive_candidates",
        lambda **kwargs: slow_provider("cover_art_archive", **kwargs),
    )
    monkeypatch.setattr(
        cover_provider_discogs,
        "search_discogs_cover_candidates",
        lambda **kwargs: slow_provider("discogs", **kwargs),
    )

    started_at = time.perf_counter()
    discogs_matches, archive_matches = (
        CoverLookupProviderRegistry().search_discogs_and_cover_art_archive_matches(
            _query(),
            should_cancel=lambda: False,
        )
    )
    elapsed_seconds = time.perf_counter() - started_at

    assert discogs_matches == []
    assert archive_matches == []
    assert elapsed_seconds < 0.15
    assert sorted(deadline_cancellations) == ["cover_art_archive", "discogs"]


def test_cover_lookup_provider_registry_sanitizes_cover_art_archive_lookup_matches(monkeypatch):
    monkeypatch.setattr(cover_provider_discogs, "search_discogs_cover_candidates", lambda *args, **_kwargs: [])
    monkeypatch.setattr(
        cover_provider_musicbrainz_caa,
        "search_cover_art_archive_candidates",
        lambda *args, **_kwargs: [{
            "id": "release-1:0",
            "source": "cover_art_archive",
            "url": "https://images.example/caa.jpg",
            "thumbnail_url": "https://images.example/caa-thumb.jpg",
            "width": 1200,
            "height": 1000,
            "area": 1200000,
            "artist": "Test Artist",
            "album": "Test Album",
            "year": 2001,
            "release_mbid": "provider-internal-release-id",
            "debug": {
                "release_mbid": "nested-provider-internal-release-id",
                "future_metadata": {"label": "Private CAA detail"},
                "raw_results": [{"release_mbid": "raw-provider-internal-release-id"}],
            },
            "art_kind": "cover",
            "art_label": "Front cover",
            "score": 0.9876,
        }],
    )

    discogs_matches, archive_matches = CoverLookupProviderRegistry().search_discogs_and_cover_art_archive_matches(_query())

    assert discogs_matches == []
    assert archive_matches == [{
        "id": "caa:release-1:0",
        "source": "cover_art_archive",
        "url": "https://images.example/caa.jpg",
        "thumbnail_url": "https://images.example/caa-thumb.jpg",
        "width": 1200,
        "height": 1000,
        "area": 1200000,
        "artist": "Test Artist",
        "album": "Test Album",
        "year": 2001,
        "art_kind": "cover",
        "art_label": "Front cover",
        "score": 0.9876,
        "source_label": "Cover Art Archive",
        "lookup_group": "cover_art_archive",
    }]


def test_cover_lookup_provider_registry_runs_artist_website_owner_not_remote_facade(monkeypatch):
    calls: list[dict[str, object]] = []

    def fake_artist_website_search(*args, **kwargs):
        calls.append({"args": args, **kwargs})
        return [_candidate("artist_website")]

    monkeypatch.setattr(cover_provider_fallback_web, "search_artist_website_candidates", fake_artist_website_search)
    matches = CoverLookupProviderRegistry().search_artist_website_matches(_query())

    assert [(match.get("source"), match.get("url")) for match in matches] == [
        ("artist_website", "https://images.example/artist_website.jpg")
    ]
    assert calls[0]["args"] == ()
    assert calls[0]["artist"] == "Test Artist"
    assert calls[0]["album"] == "Test Album"
    assert calls[0]["edition"] is None
    assert calls[0]["year"] == 2001
    assert calls[0]["user_agent"] == "AlbumHavenTest/1.0"
    assert calls[0]["http_get_json"] is cover_provider_runtime.http_get_json
    assert calls[0]["probe_match_candidates"] is cover_provider_runtime.probe_match_candidates


_EDITION_TITLE = "Harbour Lights [Limited Digipack Edition]"


def _record_service_searches(monkeypatch, found=()):
    """Every service finds something only for (service, title) in `found`; returns the searches of each."""
    searches: dict[str, list[tuple[object, object]]] = {}

    def service(name):
        def search(_artist, album, edition, _year, _user_agent, **_kwargs):
            searches.setdefault(name, []).append((album, edition))
            return [_candidate(name)] if (name, album) in found else []
        return search

    monkeypatch.setattr(cover_provider_spotify, "_SPOTIFY_RATE_LIMIT_LOCAL", local())
    for name in ("apple", "deezer", "youtube_music", "spotify", "genius"):
        monkeypatch.setattr(cover_provider_runtime, f"search_{name}_candidates", service(name))
    _patch_service_lookup_output(monkeypatch)
    return searches


def _look_up_services(album, edition=None, **options):
    return cover_provider_registry._search_service_cover_candidates(
        artist="Example Band", album=album, edition=edition, year=2010, user_agent="AlbumHavenTests/1.0", **options,
    )


@pytest.mark.parametrize("on_candidates", [None, lambda _matches: None])
def test_a_service_that_found_nothing_is_asked_for_the_bare_title_last(monkeypatch, on_candidates):
    searches = _record_service_searches(monkeypatch, found={
        ("deezer", _EDITION_TITLE), ("deezer", "Harbour Lights"), ("youtube_music", "Harbour Lights"),
    })
    matches = _look_up_services(_EDITION_TITLE, on_candidates=on_candidates)
    assert searches == {
        "apple": [(_EDITION_TITLE, None), ("Harbour Lights", None)],
        "deezer": [(_EDITION_TITLE, None)],
        "youtube_music": [(_EDITION_TITLE, None), ("Harbour Lights", None)],
    }
    assert matches == [{"source": "deezer"}, {"source": "youtube_music"}]


@pytest.mark.parametrize("album, edition, last", [
    ("Harbour Lights", "Digipack Edition", [("Harbour Lights", None)]),
    ("Harbour Lights", "Live", []),
    ("Harbour Lights", None, []),
    ("Harbour Lights (Remix)", None, []),
])
def test_every_service_is_asked_for_the_bare_title_only_without_an_edition(monkeypatch, album, edition, last):
    searches = _record_service_searches(monkeypatch)
    _look_up_services(album, edition)
    assert searches == {
        name: [(album, edition), *last] for name in ("apple", "deezer", "youtube_music", "spotify", "genius")
    }


def test_a_lookup_that_ended_asks_for_no_bare_title(monkeypatch):
    searches = _record_service_searches(monkeypatch)
    _look_up_services(_EDITION_TITLE, should_cancel=lambda: bool(searches))
    assert searches == {"apple": [(_EDITION_TITLE, None)]}


def _look_up_archives(album=_EDITION_TITLE, **options):
    return CoverLookupProviderRegistry().search_discogs_and_cover_art_archive_matches(CoverLookupProviderQuery(
        artist="Example Band", album=album, edition=None, year=2010, user_agent="AlbumHavenTests/1.0",
    ), **options)


def test_discogs_and_the_cover_art_archive_are_asked_for_the_bare_title_last(monkeypatch):
    searches = {"discogs": [], "archive": []}

    def search_discogs(**kwargs):
        searches["discogs"].append(kwargs["album"])
        return [] if kwargs["album"] == _EDITION_TITLE else [{"source": "discogs"}]

    def search_archive(**kwargs):
        searches["archive"].append(kwargs["album"])
        kwargs["set_caa_disk_cache"](kwargs["album"], [])
        return []

    kept = []
    monkeypatch.setattr(cover_provider_discogs, "search_discogs_cover_candidates", search_discogs)
    monkeypatch.setattr(cover_provider_musicbrainz_caa, "search_cover_art_archive_candidates", search_archive)
    monkeypatch.setattr(
        cover_provider_registry.cover_provider_cache, "_set_caa_results_disk_cache", lambda key, _found: kept.append(key),
    )
    assert _look_up_archives()[0] == [{"source": "discogs"}]
    assert searches == {name: [_EDITION_TITLE, "Harbour Lights"] for name in searches}
    # What the bare title found under its own rules is not read as the answer for an album of that plain title.
    assert len(kept) == 2 and "Harbour Lights" not in kept


def test_a_provider_at_its_rate_limit_is_not_asked_for_the_bare_title(monkeypatch):
    searches = []

    def search(name, mark_rate_limited):
        def limited(*_args, **_kwargs):
            searches.append(name)
            mark_rate_limited()
            return []
        return limited

    monkeypatch.setattr(cover_provider_spotify, "_SPOTIFY_RATE_LIMIT_LOCAL", local())
    monkeypatch.setattr(
        cover_provider_runtime, "search_spotify_candidates",
        search("spotify", cover_provider_spotify.mark_spotify_rate_limited),
    )
    monkeypatch.setattr(
        cover_provider_discogs, "search_discogs_cover_candidates",
        search("discogs", cover_provider_discogs.mark_discogs_rate_limited),
    )
    _look_up_services(_EDITION_TITLE, enabled_services=["spotify"])
    _look_up_archives(include_cover_art_archive=False)
    assert searches == ["spotify", "discogs"]


def test_the_bare_title_costs_one_handful_of_queries(monkeypatch):
    """Real searches in which no request finds anything; a title that names another recording has no bare search."""
    requests = Counter()

    def get_json(_url, _user_agent, *, service="remote", **_kwargs):
        requests[service] += 1
        return {"results": [], "data": []}

    def get_discogs(*_args, **_kwargs):
        requests["discogs"] += 1
        return {"results": []}

    monkeypatch.setattr(cover_provider_runtime, "http_get_json", get_json)
    monkeypatch.setattr(cover_provider_runtime, "http_get_text", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cover_provider_runtime, "http_get_text_with_url", lambda *_args, **_kwargs: (None, ""))
    monkeypatch.setattr(cover_provider_runtime, "discogs_api_get_json", get_discogs)
    def requests_for(album):
        requests.clear()
        _look_up_services(album, enabled_services=["apple", "deezer"], allow_apple_web_fallback=False)
        _look_up_archives(album, include_cover_art_archive=False)
        return dict(requests)

    assert requests_for("Harbour Lights [Live Edition]") == {"apple": 5, "deezer": 2, "discogs": 5}
    assert requests_for(_EDITION_TITLE) == {"apple": 10, "deezer": 4, "discogs": 10}
