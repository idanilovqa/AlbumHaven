from __future__ import annotations
from tests.py.cover_unit_safety import cover_unit_transports

import hashlib
import io
from threading import Event
import time
from types import SimpleNamespace

import pytest

from music_app.services import cover_artist_site
from music_app.services import cover_refresh_provider
from music_app.services import cover_provider_apple
from music_app.services import cover_provider_deezer
from music_app.services import cover_provider_http
from music_app.services.cover_judgment import read_picture
from music_app.services.cover_known_album import KnownAlbum
from music_app.services.cover_provider_candidates import CoverCandidate
from music_app.services.cover_provider_cache import CoverSearchCache


def test_disc_folder_lookup_reuses_parent_album_cover(tmp_path):
    image = pytest.importorskip("PIL.Image")
    album_folder = tmp_path / "Artist" / "Album"
    disc_folder = album_folder / "CD1"
    disc_folder.mkdir(parents=True)
    cover = album_folder / "cover.png"
    image.new("RGB", (1600, 1600), "red").save(cover)

    selected, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        disc_folder,
        "Artist",
        "Album",
        None,
        2001,
        {".png"},
        CoverSearchCache(),
        "AlbumHavenTests/1.0",
        search_remote_cover_func=lambda **_kwargs: (
            None,
            [{"resolver": "_search_apple", "status": "no_candidate"}],
        ),
    )

    assert (selected, downloaded) == (cover, False)
    assert detail["reason"] == "satisfactory_local_cover_present"


@pytest.mark.parametrize("location", ["parent", "other"])
@pytest.mark.parametrize("valid", [True, False, None])
def test_protected_selected_artwork_outside_folder_is_validated_and_retained(tmp_path, location, valid):
    from types import SimpleNamespace

    image = pytest.importorskip("PIL.Image")
    folder = tmp_path / "Album" / "CD1"
    folder.mkdir(parents=True)
    selected = (folder.parent if location == "parent" else tmp_path) / "selected.png"
    if valid:
        image.new("RGB", (500, 500), "red").save(selected)
    elif valid is False:
        selected.write_bytes(b"corrupt image")
    image.new("RGB", (300, 300), "blue").save(folder / "cover.png")
    path, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".png"},
        SimpleNamespace(get=lambda _key: {}, set=lambda *_args: None), "Tests/1.0",
        cover_selection_origin="user", cover_selection_provenance="explicit", reject_if_user_controlled=True,
        selected_cover_path=str(selected),
        search_remote_cover_func=lambda **_kwargs: (None, [{"resolver": "_search_apple", "status": "failed"}]),
    )
    assert path == (selected if valid else None)
    assert downloaded is False
    assert detail["local_area"] == (250000 if valid else 0)
    assert detail["reason"] == "remote_search_failed"


@pytest.mark.parametrize("guard_result", [False, None])
def test_invalid_selection_does_not_fall_back_after_unsuccessful_write(tmp_path, guard_result):
    from types import SimpleNamespace

    image = pytest.importorskip("PIL.Image")
    folder = tmp_path / "Album"
    folder.mkdir()
    image.new("RGB", (300, 300), "blue").save(folder / "cover.png")
    raw = io.BytesIO()
    image.new("RGB", (1600, 1600), "red").save(raw, format="PNG")
    candidate = CoverCandidate(source="apple", url="https://images.example/cover.png", width=1600, height=1600, score=0.99, matched_artist="Artist", matched_album="Album")
    selected, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".png"},
        SimpleNamespace(get=lambda _key: {}, set=lambda *_args: None), "Tests/1.0",
        selected_cover_path=str(tmp_path / "missing.png"),
        automatic_write_guard=lambda *_args, **_kwargs: guard_result,
        search_remote_cover_func=lambda *_args, **_kwargs: (candidate, []),
        http_get_bytes_func=lambda *_args, **_kwargs: raw.getvalue(),
    )
    assert selected is None
    assert downloaded is False
    assert detail["reason"] == ("automatic_write_blocked_by_user_selection" if guard_result is False else "write_returned_no_file")


def test_automatic_write_guard_receives_final_encoded_cover_revision(tmp_path):
    image_module = pytest.importorskip("PIL.Image")
    raw = io.BytesIO()
    image_module.new("RGB", (1600, 1600), (30, 120, 220)).save(raw, format="PNG")
    raw_bytes = raw.getvalue()
    candidate = CoverCandidate(
        source="apple",
        url="https://images.example/final-revision.png",
        width=1600,
        height=1600,
        score=0.99,
        matched_artist="Artist",
        matched_album="Album",
    )
    observed = {}

    def guard(write_action, *, cover_selection_origin):
        written = write_action()
        observed["origin"] = cover_selection_origin
        observed["provisional"] = write_action.provisional_cover_revision
        observed["actual"] = hashlib.sha256(written.read_bytes()).hexdigest()
        assert (write_action.local_cover_width, write_action.local_cover_height) == (1600, 1600)
        return written

    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    written, downloaded, _detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder,
        "Artist",
        "Album",
        None,
        2026,
        {".jpg"},
        CoverSearchCache(),
        "AlbumHavenTests/1.0",
        cover_selection_origin="automatic",
        reject_if_user_controlled=True,
        automatic_write_guard=guard,
        search_remote_cover_func=lambda *_args, **_kwargs: (candidate, []),
        http_get_bytes_func=lambda *_args, **_kwargs: raw_bytes,
    )

    assert downloaded is True
    assert written == folder / "cover.jpg"
    assert observed == {
        "origin": "automatic",
        "provisional": observed["actual"],
        "actual": observed["actual"],
    }


@pytest.mark.parametrize("remote_matches_embedded_art", [False, True])
def test_automatic_cover_never_replaces_embedded_art_with_another_releases_art(tmp_path, remote_matches_embedded_art):
    image_module = pytest.importorskip("PIL.Image")
    image_draw = pytest.importorskip("PIL.ImageDraw")
    id3 = pytest.importorskip("mutagen.id3")

    def art(size, palette):
        image = image_module.new("RGB", (size, size), palette[0])
        draw = image_draw.Draw(image)
        draw.ellipse((size // 4, size // 4, size * 3 // 4, size * 3 // 4), fill=palette[1])
        draw.rectangle((0, size * 4 // 5, size, size), fill=palette[2])
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=92)
        return buffer.getvalue()

    archspire = ((20, 18, 12), (220, 170, 60), (70, 60, 40))
    yaruga = ((200, 200, 205), (30, 60, 40), (120, 130, 125))
    folder = tmp_path / "Archspire - The Vessel (2026)"
    folder.mkdir()
    track = folder / "01 - Archspire - Liminal Cypher.mp3"
    track.write_bytes(b"")
    tags = id3.ID3()
    tags.add(id3.APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=art(500, archspire)))
    tags.save(track)
    remote_bytes = art(1400, archspire if remote_matches_embedded_art else yaruga)
    candidate = CoverCandidate(
        source="youtube_music", url="https://images.example/the-vessel.jpg", width=1400, height=1400,
        score=0.99, matched_artist="Archspire", matched_album="The Vessel",
    )

    written, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Archspire", "The Vessel", None, 2026, {".jpg"},
        CoverSearchCache(), "AlbumHavenTests/1.0",  # Postgres-backed; no database here
        cover_selection_origin="automatic",
        reject_if_user_controlled=True,
        automatic_write_guard=lambda write_action, **_kwargs: write_action(),
        search_remote_cover_func=lambda *_args, **_kwargs: (candidate, []),
        http_get_bytes_func=lambda *_args, **_kwargs: remote_bytes,
    )

    if remote_matches_embedded_art:
        assert downloaded is True and written == folder / "cover.jpg"
    else:
        assert downloaded is False
        assert detail["reason"] == "embedded_art_mismatch"
        assert not (folder / "cover.jpg").exists()


def test_satisfactory_local_cover_skips_remote_without_lookup_cache(tmp_path):
    image_module = pytest.importorskip("PIL.Image")
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover = folder / "cover.jpg"
    image_module.new("RGB", (1200, 1200), (20, 30, 40)).save(cover)

    resolved, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".jpg"},
        CoverSearchCache(), "AlbumHavenTests/1.0",
        search_remote_cover_func=lambda *_args, **_kwargs: pytest.fail("remote search should not run"),
    )

    assert (resolved, downloaded) == (cover, False)
    assert detail["reason"] == "satisfactory_local_cover_present"


def test_background_refresh_prefers_viable_front_art_before_remote_search(tmp_path, monkeypatch):
    image_module = pytest.importorskip("PIL.Image")
    monkeypatch.setattr(
        cover_refresh_provider,
        "automatic_cover_repair_minimum_edge",
        lambda: 2000,
    )
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    front = folder / "front-scan.jpg"
    image_module.new("RGB", (1200, 1200), "navy").save(front)
    image_module.new("RGB", (2400, 2400), "red").save(folder / "booklet-page.jpg")

    resolved, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2007, {".jpg"},
        CoverSearchCache(), "AlbumHavenTests/1.0",
        search_remote_cover_func=lambda *_args, **_kwargs: pytest.fail(
            "viable release-local front art must prevent remote search"
        ),
    )

    assert (resolved, downloaded) == (front, False)
    assert detail["reason"] == "satisfactory_local_cover_present"


@pytest.mark.parametrize("local_art", ["absent", "invalid"])
def test_background_refresh_still_searches_when_local_art_is_not_viable(tmp_path, local_art):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    if local_art == "invalid":
        (folder / "front-scan.jpg").write_bytes(b"not an image")
    searches = []

    resolved, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2007, {".jpg"},
        CoverSearchCache(), "AlbumHavenTests/1.0",
        search_remote_cover_func=lambda *_args, **_kwargs: (
            searches.append("remote") or None,
            [{"resolver": "_search_apple", "status": "no_candidate"}],
        ),
    )

    assert searches == ["remote"]
    assert (resolved, downloaded) == (
        folder / "front-scan.jpg" if local_art == "invalid" else None,
        False,
    )
    assert detail["reason"] == "remote_search_returned_no_candidate"


def test_search_primary_remote_cover_keeps_apple_provider_threshold(monkeypatch):
    calls: list[str] = []

    def fake_apple(*_args, **_kwargs):
        calls.append("apple")
        return CoverCandidate(
            source="apple",
            url="https://images.example/apple.jpg",
            width=1200,
            height=1200,
            score=0.86,
            matched_artist="Artist",
            matched_album="Album",
        )

    def fake_deezer(*_args, **_kwargs):
        calls.append("deezer")
        return CoverCandidate(
            source="deezer",
            url="https://images.example/deezer.jpg",
            width=1500,
            height=1500,
            score=0.92,
            matched_artist="Artist",
            matched_album="Album",
        )

    def fail_spotify(*_args, **_kwargs):
        raise AssertionError("Deezer should be acceptable before Spotify runs")

    monkeypatch.setattr(cover_provider_apple, "begin_apple_request_trace", lambda: None)
    monkeypatch.setattr(cover_provider_apple, "finish_apple_request_trace", lambda: [])
    monkeypatch.setattr(cover_provider_apple, "search_apple", fake_apple)
    monkeypatch.setattr(cover_provider_deezer, "search_deezer_cover", fake_deezer)
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", fail_spotify)
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", lambda *_args, **_kwargs: None)  # no network

    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist",
        "Album",
        None,
        2001,
        "AlbumHavenTests/1.0",
        allow_apple_web_fallback=True,
        has_local_cover=False,
    )

    assert selected is not None
    assert selected.source == "deezer"
    assert calls == ["apple", "deezer"]
    assert trace[0]["resolver"] == "_search_apple"
    assert trace[0]["acceptable"] is False
    assert trace[1]["resolver"] == "_search_deezer"
    assert trace[1]["acceptable"] is True


def test_search_primary_remote_cover_publishes_each_candidate_before_acceptance(monkeypatch):
    events: list[tuple[str, str]] = []

    def fake_apple(*_args, **_kwargs):
        events.append(("searched", "apple"))
        return CoverCandidate(
            source="apple",
            url="https://images.example/apple.jpg",
            width=900,
            height=900,
            score=0.8,
            matched_artist="Artist",
            matched_album="Album",
        )

    def fake_deezer(*_args, **_kwargs):
        events.append(("searched", "deezer"))
        return CoverCandidate(
            source="deezer",
            url="https://images.example/deezer.jpg",
            width=1500,
            height=1500,
            score=0.92,
            matched_artist="Artist",
            matched_album="Album",
        )

    def late_spotify(*_args, **_kwargs):
        events.append(("searched", "spotify"))
        return CoverCandidate(
            source="spotify", url="https://images.example/spotify.jpg", width=3000, height=3000,
            score=0.99, matched_artist="Artist", matched_album="Album",
        )

    monkeypatch.setattr(cover_refresh_provider, "_search_apple", fake_apple)
    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", fake_deezer)
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", late_spotify)

    selected, _trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist",
        "Album",
        None,
        2001,
        "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False,
        has_local_cover=False,
        candidate_callback=lambda candidate, **_kwargs: events.append(
            ("published", candidate.source)
        ),
    )

    assert selected is not None
    assert selected.source == "deezer"
    # Providers are asked at the same time, but answers are published and judged in
    # provider order: the first acceptable one wins over a later, larger answer.
    assert [event for event in events if event[0] == "published"] == [
        ("published", "apple"),
        ("published", "deezer"),
    ]
    assert {source for kind, source in events if kind == "searched"} >= {"apple", "deezer"}


def test_search_primary_remote_cover_logs_candidate_callback_failure_and_continues(
    monkeypatch,
    caplog,
):
    provider_calls: list[str] = []

    def candidate(source, *, width, score):
        def search(*_args, **_kwargs):
            provider_calls.append(source)
            return CoverCandidate(
                source=source,
                url=f"https://images.example/{source}.jpg",
                width=width,
                height=width,
                score=score,
                matched_artist="Artist",
                matched_album="Album",
            )

        return search

    monkeypatch.setattr(
        cover_refresh_provider,
        "_search_apple",
        candidate("apple", width=900, score=0.8),
    )
    monkeypatch.setattr(
        cover_refresh_provider,
        "_search_deezer",
        candidate("deezer", width=1500, score=0.92),
    )
    monkeypatch.setattr(
        cover_refresh_provider,
        "_search_spotify",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Deezer should stop provider traversal")
        ),
    )
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", lambda *_args, **_kwargs: None)  # no network

    def reject_publication(_candidate, **_kwargs):
        raise RuntimeError("snapshot unavailable")

    with caplog.at_level("WARNING"):
        selected, _trace = cover_refresh_provider.search_primary_remote_cover(
            "Artist",
            "Album",
            None,
            2001,
            "AlbumHavenTests/1.0",
            allow_apple_web_fallback=False,
            has_local_cover=False,
            candidate_callback=reject_publication,
        )

    assert selected is not None
    assert selected.source == "deezer"
    assert provider_calls == ["apple", "deezer"]
    assert "snapshot unavailable" in caplog.text


def test_search_primary_remote_cover_uses_extracted_primary_resolvers(monkeypatch):
    calls: list[tuple[str, bool | None]] = []

    def fake_apple(*_args, allow_web_fallback, **_kwargs):
        calls.append(("apple", allow_web_fallback))
        return CoverCandidate(
            source="apple",
            url="https://images.example/apple.jpg",
            width=900,
            height=900,
            score=0.8,
            matched_artist="Artist",
            matched_album="Album",
        )

    def fake_deezer(*_args, **_kwargs):
        calls.append(("deezer", None))
        return CoverCandidate(
            source="deezer",
            url="https://images.example/deezer.jpg",
            width=1500,
            height=1500,
            score=0.92,
            matched_artist="Artist",
            matched_album="Album",
        )

    def fake_spotify(*_args, **_kwargs):
        # The providers are asked together (main 2fa4c97d4), so Spotify may answer too; a larger
        # acceptable answer from a later provider still loses to Deezer's.
        calls.append(("spotify", None))
        return CoverCandidate(
            source="spotify",
            url="https://images.example/spotify.jpg",
            width=3000,
            height=3000,
            score=0.99,
            matched_artist="Artist",
            matched_album="Album",
        )

    monkeypatch.setattr(cover_provider_apple, "search_apple", fake_apple)
    monkeypatch.setattr(cover_provider_deezer, "search_deezer_cover", fake_deezer)
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", fake_spotify)
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", lambda *_args, **_kwargs: None)  # no network

    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist",
        "Album",
        None,
        2001,
        "AlbumHavenTests/1.0",
        allow_apple_web_fallback=True,
        has_local_cover=False,
    )

    assert selected is not None
    assert selected.source == "deezer"
    # Asked at the same time, in any order; each once, Apple without its web fallback.
    assert len(calls) == len(set(calls))
    assert {("apple", False), ("deezer", None)} <= set(calls) <= {("apple", False), ("deezer", None), ("spotify", None)}
    # Judged in provider order, up to the first acceptable answer.
    assert [item["resolver"] for item in trace] == ["_search_apple", "_search_deezer"]


def test_search_primary_remote_cover_uses_extracted_apple_trace(monkeypatch):
    original_begin = cover_provider_apple.begin_apple_request_trace

    def fake_begin():
        cover_provider_apple.append_apple_request_trace(
            context="stale",
            status="should-clear",
            elapsed_ms=1,
        )
        original_begin()

    def fake_apple(*_args, **_kwargs):
        cover_provider_apple.append_apple_request_trace(
            context="apple-search",
            status="success:200",
            elapsed_ms=12.345,
        )
        return None

    monkeypatch.setattr(cover_provider_apple, "begin_apple_request_trace", fake_begin)
    monkeypatch.setattr(cover_provider_apple, "search_apple", fake_apple)
    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", lambda *_args, **_kwargs: None)

    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist",
        "Album",
        None,
        2001,
        "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False,
        has_local_cover=False,
    )

    assert selected is None
    assert trace[0]["resolver"] == "_search_apple"
    assert trace[0]["status"] == "no_candidate"
    assert trace[0]["apple_http_trace"] == [
        {
            "context": "apple-search",
            "status": "success:200",
            "elapsed_ms": 12.35,
        }
    ]


def test_search_primary_remote_cover_uses_only_configured_apple_service(monkeypatch):
    calls: list[str] = []

    def fake_apple(*_args, **_kwargs):
        calls.append("apple")
        return None

    def unexpected_deezer(*_args, **_kwargs):
        calls.append("deezer")
        raise AssertionError("Deezer is disabled for automatic cover refresh")

    def unexpected_spotify(*_args, **_kwargs):
        calls.append("spotify")
        raise AssertionError("Spotify is disabled for automatic cover refresh")

    monkeypatch.setattr(
        cover_refresh_provider.Config,
        "ENABLED_MUSIC_SERVICES",
        frozenset({"apple"}),
    )
    monkeypatch.setattr(
        cover_refresh_provider.Config,
        "COVER_PROVIDER_GROUPS",
        frozenset({"music_services"}),
    )
    monkeypatch.setattr(cover_refresh_provider, "_search_apple", fake_apple)
    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", unexpected_deezer)
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", unexpected_spotify)

    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist",
        "Album",
        None,
        2001,
        "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False,
        has_local_cover=False,
    )

    assert selected is None
    assert calls == ["apple"]
    assert [item["resolver"] for item in trace] == ["_search_apple"]


def test_the_first_automatic_search_builds_the_ssl_context_before_any_time_limit_starts(monkeypatch):
    from music_app.services import cover_provider_deadline

    now = [100.0]
    clock = SimpleNamespace(perf_counter=lambda: now[0], time=time.time)
    monkeypatch.setattr(cover_refresh_provider, "time", clock)
    monkeypatch.setattr(cover_provider_deadline, "time", clock)
    monkeypatch.setattr(cover_provider_http, "_HTTP_SSL_CONTEXT", None)

    def slow_build():
        now[0] += 4.0
        return "ssl-context"

    monkeypatch.setattr(cover_provider_http, "_build_http_ssl_context", slow_build)
    # The album's limit equals one provider's, so time taken from either shows in what the provider has left.
    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_ALBUM_BUDGET_SECONDS", 7.0)
    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_PROVIDER_BUDGET_SECONDS", 7.0)
    monkeypatch.setattr(cover_refresh_provider.Config, "ENABLED_MUSIC_SERVICES", frozenset({"deezer"}))
    monkeypatch.setattr(cover_refresh_provider.Config, "COVER_PROVIDER_GROUPS", frozenset({"music_services"}))
    left = []

    def search(*_args, **_kwargs):
        cover_provider_http._http_ssl_context()  # what the provider's first request does
        left.append(cover_provider_deadline.remaining_automatic_cover_seconds(float("inf")))

    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", search)

    cover_refresh_provider.search_primary_remote_cover(
        "Artist", "Album", None, 2001, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False,
    )

    assert left == [7.0]


def test_search_primary_remote_cover_keeps_default_automatic_services(monkeypatch):
    calls: list[str] = []

    def no_candidate(provider):
        def search(*_args, **_kwargs):
            calls.append(provider)
            return None

        return search

    monkeypatch.setattr(
        cover_refresh_provider.Config,
        "ENABLED_MUSIC_SERVICES",
        cover_refresh_provider.normalize_enabled_music_services(None),
    )
    monkeypatch.setattr(cover_refresh_provider, "_search_apple", no_candidate("apple"))
    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", no_candidate("deezer"))
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", no_candidate("youtube_music"), raising=False)
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", no_candidate("spotify"))
    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", no_candidate("bandcamp"), raising=False)

    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist",
        "Album",
        None,
        2001,
        "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False,
        has_local_cover=False,
    )

    assert selected is None
    assert calls == ["apple", "deezer", "youtube_music", "spotify", "bandcamp"]
    assert [item["resolver"] for item in trace] == [
        "_search_apple",
        "_search_deezer",
        "_search_youtube_music",
        "_search_spotify",
        "_search_bandcamp",
    ]


def test_automatic_apple_stops_at_confident_1200_square(monkeypatch):
    monkeypatch.setattr(cover_refresh_provider, "_search_apple", lambda *_args, **_kwargs: CoverCandidate(
        source="apple", url="https://images.example/apple.jpg", width=1200,
        height=1200, score=0.92, matched_artist="Artist", matched_album="Album",
    ))
    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", lambda *_args, **_kwargs: pytest.fail("Deezer should not run"))
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", lambda *_args, **_kwargs: None)  # no network
    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist", "Album", None, 2001, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False,
    )
    assert selected.source == "apple"
    assert [item["resolver"] for item in trace] == ["_search_apple"]


def test_automatic_apple_uses_api_only_even_when_web_fallback_is_requested(monkeypatch):
    seen = {}

    def fake_search(*_args, **kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(cover_provider_apple, "search_apple", fake_search)
    cover_refresh_provider._search_apple(
        "Artist", "Album", None, 2001, "AlbumHavenTests/1.0",
        allow_web_fallback=True,
    )
    assert seen["api_only"] is True
    assert seen["allow_web_fallback"] is False
    assert seen["max_queries"] == 2


def test_automatic_query_variants_choose_exact_then_normalized_retry():
    variants = cover_refresh_provider._automatic_query_variants("Simon & Garfunkel", "Album", None, 2001)
    assert variants == [
        ("Simon & Garfunkel", "Album", None, 2001),
        ("Simon and Garfunkel", "Album", None, 2001),
    ]


def test_automatic_query_variants_use_yearless_retry_when_no_normalization():
    variants = cover_refresh_provider._automatic_query_variants("Artist", "Album", None, 2001)
    assert variants == [
        ("Artist", "Album", None, 2001),
        ("Artist", "Album", None, None),
    ]


_EDITION_TITLE = "Harbour Lights [Limited Digipack Edition]"


def _record_primary_searches(monkeypatch, *, finds=lambda _provider, _album: False):
    """Every music service answers from `finds(provider, album)`; returns the titles each was asked for."""
    asked = {}

    def provider(name):
        def search(_artist, album, _edition, _year, _user_agent, **_kwargs):
            asked.setdefault(name, []).append(album)
            return CoverCandidate(
                source=name, url=f"https://images.example/{name}.jpg", width=1200, height=1200, score=0.95,
                matched_artist="Example Band", matched_album="Harbour Lights",
            ) if finds(name, album) else None
        return search

    for name in ("apple", "deezer", "youtube_music", "spotify"):
        monkeypatch.setattr(cover_refresh_provider, f"_search_{name}", provider(name))
    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cover_refresh_provider.cover_provider_spotify, "spotify_cooldown_until", lambda: 0)
    return asked


def _search_album(album, *, edition=None, has_local_cover=False):
    return cover_refresh_provider.search_primary_remote_cover(
        "Example Band", album, edition, 2010, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=has_local_cover,
    )


def test_a_title_with_its_edition_is_searched_once_more_without_it(monkeypatch):
    asked = _record_primary_searches(
        monkeypatch, finds=lambda provider, album: provider == "spotify" and album == "Harbour Lights",
    )
    selected, _trace = _search_album(_EDITION_TITLE)
    assert selected.source == "spotify"
    assert asked == {
        name: [_EDITION_TITLE, "Harbour Lights"] for name in ("apple", "deezer", "youtube_music", "spotify")
    }


@pytest.mark.parametrize("edition, searches", [("Limited Digipack Edition", 2), ("Live", 1), ("2011 Remix", 1)])
def test_an_edition_in_its_own_tag_is_left_out_of_one_more_search(monkeypatch, edition, searches):
    asked = _record_primary_searches(monkeypatch)
    _search_album("Harbour Lights", edition=edition)
    assert asked == {name: ["Harbour Lights"] * searches for name in ("apple", "deezer", "youtube_music", "spotify")}


def test_the_bare_search_names_no_edition(monkeypatch):
    queries = []

    def get_json(url, _user_agent, *, service="remote", context="", **_kwargs):
        queries.append(context)
        return {"data": []}

    monkeypatch.setattr(cover_refresh_provider, "_http_get_json", get_json)
    cover_refresh_provider._run_automatic_provider(
        cover_refresh_provider._search_deezer, ("Example Band", "Harbour Lights", "Digipack Edition", 2010, "Tests/1.0"),
        5.0, bare_album="Harbour Lights",
    )
    assert ["Digipack" in query for query in queries] == [True, True, False]


def test_the_bare_title_is_not_searched_when_the_full_title_was_found(monkeypatch):
    asked = _record_primary_searches(monkeypatch, finds=lambda _provider, _album: True)
    assert _search_album(_EDITION_TITLE)[0] is not None
    assert all(titles == [_EDITION_TITLE] for titles in asked.values())


@pytest.mark.parametrize("album, has_local_cover", [
    (_EDITION_TITLE, True), ("Harbour Lights", False), ("Harbour Lights (Live)", False),
])
def test_no_bare_search_for_an_album_with_a_cover_or_without_an_edition_note(monkeypatch, album, has_local_cover):
    asked = _record_primary_searches(monkeypatch)
    _search_album(album, has_local_cover=has_local_cover)
    assert all(titles == [album] for titles in asked.values())


@pytest.mark.parametrize("selection", [
    {}, {"selected_cover_path": "Z:/missing/chosen.png"},
    {"selected_remote_cover_url": "https://images.example/chosen.png"},
])
def test_a_saved_cover_choice_counts_as_a_cover(tmp_path, selection):
    seen = []

    def search(**kwargs):
        seen.append(kwargs["has_local_cover"])
        return None, [{"resolver": "_search_apple", "status": "no_candidate"}]

    cover_refresh_provider.ensure_best_cover_for_folder(
        tmp_path, "Example Band", _EDITION_TITLE, None, 2010, {".png"}, CoverSearchCache(), "AlbumHavenTests/1.0",
        search_remote_cover_func=search, **selection,
    )
    assert seen == [bool(selection)]


def test_the_bare_search_sends_one_request_per_provider(monkeypatch):
    requests = []

    def get_json(url, _user_agent, *, service="remote", context="", **_kwargs):
        requests.append((service, context))
        return {"results": []} if service == "apple" else {"data": []}

    monkeypatch.setattr(cover_refresh_provider, "_http_get_json", get_json)
    cover_refresh_provider._search_apple(
        "Example Band", "Harbour Lights", None, 2010, "Tests/1.0", allow_web_fallback=False, bare_title=True,
    )
    cover_refresh_provider._search_deezer("Example Band", "Harbour Lights", None, 2010, "Tests/1.0", bare_title=True)
    assert [service for service, _context in requests] == ["apple", "deezer"]
    assert all("2010" not in context for _service, context in requests)


def test_automatic_service_wrappers_request_two_query_api_paths(monkeypatch):
    from music_app.services import cover_provider_runtime, cover_provider_spotify

    seen = {}
    monkeypatch.setattr(cover_provider_deezer, "search_deezer_cover", lambda *_args, **kwargs: seen.setdefault("deezer", kwargs))
    def fake_youtube(*_args, **kwargs):
        seen["youtube_music"] = kwargs
        return []
    monkeypatch.setattr(cover_provider_runtime, "search_youtube_music_candidates", fake_youtube)
    monkeypatch.setattr(cover_provider_spotify, "search_spotify", lambda *_args, **kwargs: seen.setdefault("spotify", kwargs))

    for provider in (
        cover_refresh_provider._search_deezer,
        cover_refresh_provider._search_youtube_music,
        cover_refresh_provider._search_spotify,
    ):
        provider("Artist", "Album", None, 2001, "AlbumHavenTests/1.0")

    for name in ("deezer", "youtube_music", "spotify"):
        assert seen[name]["automatic"] is True
        assert seen[name]["max_queries"] == 2
        assert seen[name]["build_query_variants"]("Artist", "Album", None, 2001) == [
            ("Artist", "Album", None, 2001),
            ("Artist", "Album", None, None),
        ]


def test_bandcamp_does_not_run_when_a_smaller_primary_cover_exists(monkeypatch):
    monkeypatch.setattr(cover_refresh_provider, "_search_apple", lambda *_args, **_kwargs: CoverCandidate(
        source="apple", url="https://images.example/apple.jpg", width=800,
        height=800, score=0.95, matched_artist="Artist", matched_album="Album",
    ))
    for provider in ("_search_deezer", "_search_youtube_music", "_search_spotify"):
        monkeypatch.setattr(cover_refresh_provider, provider, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", lambda *_args, **_kwargs: pytest.fail("Bandcamp should not run"))
    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist", "Album", None, 2001, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False,
    )
    assert selected.source == "apple"
    assert [item["resolver"] for item in trace] == [
        "_search_apple", "_search_deezer", "_search_youtube_music", "_search_spotify",
    ]


def test_spotify_quota_disables_only_the_current_automatic_run(monkeypatch):
    from music_app.services.cover_provider_spotify import SpotifyCooldown
    calls = []
    monkeypatch.setattr(cover_refresh_provider.cover_provider_spotify, "spotify_cooldown_until", lambda: 0)
    for provider in ("_search_apple", "_search_deezer", "_search_youtube_music", "_search_bandcamp"):
        monkeypatch.setattr(cover_refresh_provider, provider, lambda *_args, _name=provider, **_kwargs: calls.append(_name))
    def quota(*_args, **_kwargs):
        calls.append("_search_spotify")
        raise SpotifyCooldown(212.0, quota_response=True)
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", quota)
    run = cover_refresh_provider.AutomaticCoverSearchRun()
    def search(context):
        return cover_refresh_provider.search_primary_remote_cover(
            "Artist", "Album", None, 2001, "Tests/1.0",
            allow_apple_web_fallback=False, has_local_cover=False, search_run=context,
        )[1]
    first = search(run)
    assert next(item for item in first if item["resolver"] == "_search_spotify")["reason"] == "spotify_quota_exceeded"
    second = search(run)
    assert all(item["resolver"] != "_search_spotify" for item in second)
    assert calls.count("_search_spotify") == 1
    assert calls.count("_search_bandcamp") == 2
    search(cover_refresh_provider.AutomaticCoverSearchRun())
    assert calls.count("_search_spotify") == 2


def test_existing_spotify_cooldown_skips_provider_without_blaming_an_album(monkeypatch):
    monkeypatch.setattr(cover_refresh_provider.cover_provider_spotify, "spotify_cooldown_until", lambda: float("inf"))
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", lambda *_args, **_kwargs: pytest.fail("Cooling down"))
    for provider in ("_search_apple", "_search_deezer", "_search_youtube_music", "_search_bandcamp"):
        monkeypatch.setattr(cover_refresh_provider, provider, lambda *_args, **_kwargs: None)
    run = cover_refresh_provider.AutomaticCoverSearchRun()
    _, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist", "Album", None, 2001, "Tests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False, search_run=run,
    )
    assert run.spotify_disabled
    assert all(item["status"] == "no_candidate" for item in trace)
    assert all(item["resolver"] != "_search_spotify" for item in trace)


def test_inflight_quota_response_is_attributed_after_another_worker_observes_cooldown(monkeypatch):
    monkeypatch.setattr(cover_refresh_provider.cover_provider_spotify, "spotify_cooldown_until", lambda: 0)
    run = cover_refresh_provider.AutomaticCoverSearchRun()
    assert run.disable_spotify(quota_response=False) is False
    assert run.spotify_disabled is True
    assert run.disable_spotify(quota_response=True) is True
    assert run.disable_spotify(quota_response=True) is False


def test_automatic_timeout_is_reported_separately_from_no_match(monkeypatch):
    from music_app.services.cover_provider_deadline import AutomaticCoverDeadlineExceeded

    monkeypatch.setattr(cover_refresh_provider, "_search_apple", lambda *_args, **_kwargs: (
        (_ for _ in ()).throw(AutomaticCoverDeadlineExceeded())
    ))
    for provider in ("_search_deezer", "_search_youtube_music", "_search_spotify", "_search_bandcamp"):
        monkeypatch.setattr(cover_refresh_provider, provider, lambda *_args, **_kwargs: None)

    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist", "Album", None, 2001, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False,
    )

    assert selected is None
    assert trace[0]["status"] == "timeout"
    assert trace[1]["resolver"] == "_search_deezer"


def test_slow_provider_budget_expires_and_next_provider_can_progress(monkeypatch):
    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_PROVIDER_BUDGET_SECONDS", 0.005, raising=False)

    def slow_apple(*_args, **_kwargs):
        time.sleep(0.02)
        return CoverCandidate(
            source="apple", url="https://images.example/apple.jpg", width=1200,
            height=1200, score=0.95, matched_artist="Artist", matched_album="Album",
        )

    monkeypatch.setattr(cover_refresh_provider, "_search_apple", slow_apple)
    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", lambda *_args, **_kwargs: CoverCandidate(
        source="deezer", url="https://images.example/deezer.jpg", width=1200,
        height=1200, score=0.95, matched_artist="Artist", matched_album="Album",
    ))
    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist", "Album", None, 2001, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False,
    )

    assert selected.source == "deezer"
    assert [item["status"] for item in trace] == ["timeout", "matched"]


def test_timed_out_automatic_lookup_is_not_negative_cached(tmp_path):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cache = CoverSearchCache()

    selected, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".jpg"}, cache,
        "AlbumHavenTests/1.0",
        search_remote_cover_func=lambda *_args, **_kwargs: (
            None, [{"resolver": "_search_apple", "status": "timeout", "elapsed_ms": 10}]
        ),
    )

    assert (selected, downloaded) == (None, False)
    assert detail["reason"] == "remote_search_timed_out"
    assert cache.get(detail["cache_key"]) is None


@pytest.mark.parametrize("failure_reason", ["candidate_download_failed", "candidate_decode_failed"])
@pytest.mark.parametrize("expired_negative", [False, True])
@pytest.mark.parametrize("user_cover", [False, True])
def test_candidate_transfer_failure_keeps_normal_search_retryable(
    tmp_path, failure_reason, expired_negative, user_cover,
):
    from music_app.services.cover_provider_cache import cover_query_key

    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    selected_cover = folder / "cover.png" if user_cover else None
    if selected_cover:
        image = pytest.importorskip("PIL.Image")
        image.new("RGB", (300, 300), "blue").save(selected_cover)
    original_artwork = selected_cover.read_bytes() if selected_cover else None
    cache = CoverSearchCache()
    cache_key = cover_query_key("Artist", "Album", None, 2001)
    baseline = {"updated_at": 1.0, "missing": True} if expired_negative else None
    if baseline:
        cache.set(cache_key, baseline)
    searches = []
    downloads = []
    candidate = CoverCandidate(source="apple", url="https://images.example/cover.png",
                               width=1600, height=1600, score=0.99)

    def search(*_args, **_kwargs):
        searches.append(True)
        return (candidate if len(searches) == 1 else None), [
            {"resolver": "_search_apple", "status": "matched" if len(searches) == 1 else "no_candidate"},
        ]

    def download(*_args, **_kwargs):
        downloads.append(True)
        return None if failure_reason == "candidate_download_failed" else b"invalid-image"

    def lookup():
        return cover_refresh_provider.ensure_best_cover_for_folder(
            folder, "Artist", "Album", None, 2001, {".png"}, cache, "AlbumHavenTests/1.0",
            negative_cache_ttl_seconds=60,
            cover_selection_origin="user" if user_cover else "automatic",
        cover_selection_provenance="explicit" if user_cover else None,
            reject_if_user_controlled=user_cover,
            selected_cover_path=str(selected_cover) if selected_cover else None,
            search_remote_cover_func=search, http_get_bytes_func=download,
            decode_image_func=lambda _raw: None,
            write_cover_func=lambda *_args, **_kwargs: pytest.fail("Failed candidate must not replace artwork"),
            automatic_write_guard=lambda *_args, **_kwargs: pytest.fail("Failed candidate must not promote a selection"),
        )

    selected, downloaded, detail = lookup()
    assert (selected, downloaded) == (selected_cover, False)
    assert detail["reason"] == failure_reason
    assert searches == [True] and downloads == [True]
    assert cache.get(cache_key) == baseline
    selected, downloaded, detail = lookup()
    assert (selected, downloaded) == (selected_cover, False)
    assert detail["reason"] == "remote_search_returned_no_candidate"
    assert searches == [True, True] and downloads == [True]
    genuine_negative = cache.get(cache_key)
    assert genuine_negative["missing"] is True
    assert genuine_negative["updated_at"] > 1.0
    selected, downloaded, detail = lookup()
    assert (selected, downloaded) == (selected_cover, False)
    assert detail["reason"] == "negative_cache_ttl_active"
    assert searches == [True, True] and downloads == [True]
    assert cache.get(cache_key) == genuine_negative
    if selected_cover:
        assert selected_cover.read_bytes() == original_artwork
    else:
        assert list(folder.iterdir()) == []


def test_failed_automatic_lookup_is_not_negative_cached(tmp_path):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cache = CoverSearchCache()

    selected, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".jpg"}, cache,
        "AlbumHavenTests/1.0",
        search_remote_cover_func=lambda *_args, **_kwargs: (
            None, [{"resolver": "_search_apple", "status": "exception", "elapsed_ms": 10}]
        ),
    )

    assert (selected, downloaded) == (None, False)
    assert detail["reason"] == "remote_search_failed"
    assert cache.get(detail["cache_key"]) is None


def test_bandcamp_only_group_skips_music_services(monkeypatch):
    monkeypatch.setattr(cover_refresh_provider, "_search_apple", lambda *_args, **_kwargs: pytest.fail("Apple disabled"))
    monkeypatch.setattr(cover_refresh_provider, "_search_deezer", lambda *_args, **_kwargs: pytest.fail("Deezer disabled"))
    monkeypatch.setattr(cover_refresh_provider, "_search_youtube_music", lambda *_args, **_kwargs: pytest.fail("YouTube disabled"))
    monkeypatch.setattr(cover_refresh_provider, "_search_spotify", lambda *_args, **_kwargs: pytest.fail("Spotify disabled"))
    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", lambda *_args, **_kwargs: None)

    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Artist", "Album", None, 2001, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False,
        enabled_provider_groups=frozenset({"bandcamp"}),
    )

    assert selected is None
    assert [item["resolver"] for item in trace] == ["_search_bandcamp"]


def test_largest_copy_of_a_picture_comes_from_any_service_and_another_picture_never(monkeypatch):
    def cover(source, edge, *, other=False):
        image = pytest.importorskip("PIL.Image").new("RGB", (edge, edge), "#c77f1a")
        image.paste("#101010" if other else "#ffffff", (0, 0, edge // 2, edge // 3))
        target = io.BytesIO()
        image.save(target, "PNG")
        return CoverCandidate(source=source, url=f"https://images.example/{source}.png", width=edge, height=edge, score=1.0,
                              raw_bytes=target.getvalue())

    answers = {"apple": cover("apple", 1300), "deezer": cover("deezer", 1500), "spotify": cover("spotify", 1800, other=True)}
    for source in ("apple", "deezer", "youtube_music", "spotify"):
        monkeypatch.setattr(cover_refresh_provider, f"_search_{source}", lambda *_args, source=source, **_kwargs: answers.get(source))
    monkeypatch.setattr(cover_refresh_provider.cover_provider_spotify, "spotify_cooldown_until", lambda: 0)
    on_bandcamp = []
    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", lambda *_args, **_kwargs: on_bandcamp.append(1))
    signature = read_picture(cover("archive", 900).raw_bytes)[0]

    def largest():
        return cover_refresh_provider.largest_copy(signature, "Test Artist", "Quiet Harbour", 2001, "AlbumHavenTests/1.0",
                                                   enabled_provider_groups=None, known=KnownAlbum())

    assert (largest().source, largest().width, on_bandcamp) == ("deezer", 1500, [])
    found = cover_refresh_provider.covers_found("Test Artist", "Quiet Harbour", 2001, "AlbumHavenTests/1.0",
                                                enabled_provider_groups=None, known=KnownAlbum())
    assert {(cover.source, cover.width) for cover in found} == {("apple", 1300), ("deezer", 1500), ("spotify", 1800)}
    answers.update(apple=None, deezer=None)
    assert largest() is None and on_bandcamp == [1]


def _bandcamp_by_the_artists_site(monkeypatch, look):
    asked = []

    def search_bandcamp(*_args, known, sites, **_kwargs):
        asked.append(known.pages if known else ())
        if known and known.pages:
            return CoverCandidate(source="bandcamp", url="https://images.example/bandcamp.jpg", width=1200, height=1200, score=1.0)
        sites.append("https://testartist.example/")

    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", search_bandcamp)
    monkeypatch.setattr(cover_refresh_provider.cover_artist_site, "look", look)
    selected, trace = cover_refresh_provider.search_primary_remote_cover(
        "Test Artist", "Quiet Harbour", None, 2001, "AlbumHavenTests/1.0", allow_apple_web_fallback=False,
        has_local_cover=False, enabled_provider_groups=frozenset({"bandcamp"}))
    return selected, [(item["resolver"], item["status"]) for item in trace], asked


def test_artists_site_that_links_to_bandcamp_leads_the_search_there(monkeypatch):
    address = "https://testartist.bandcamp.com/album/qh"

    selected, trace, asked = _bandcamp_by_the_artists_site(
        monkeypatch, lambda *_args, **_kwargs: cover_artist_site.SitePages(bandcamp=(address,)))

    assert selected.source == "bandcamp" and asked == [(), (address,)]
    assert trace == [("_search_bandcamp", "no_candidate"), ("_bandcamp_on_artist_site", "matched"), ("_search_bandcamp", "matched")]


def test_artists_site_that_is_not_read_in_time_ends_the_search_and_is_no_answer(monkeypatch):
    released = Event()
    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_PROVIDER_BUDGET_SECONDS", 0.1)
    try:
        selected, trace, asked = _bandcamp_by_the_artists_site(monkeypatch, lambda *_args, **_kwargs: released.wait(5))
    finally:
        released.set()

    assert (selected, asked) == (None, [()])
    # A search with a timeout is believed for hours, not weeks, so a later run asks again.
    assert trace == [("_search_bandcamp", "no_candidate"), ("_bandcamp_on_artist_site", "timeout")]


@pytest.mark.parametrize("look, status", [
    (lambda *_args, **_how: cover_artist_site.SitePages(), "no_candidate"), (lambda *_args, **_how: 1 / 0, "timeout")])
def test_only_an_artists_site_that_was_asked_can_have_no_address_to_give(monkeypatch, look, status):
    assert _bandcamp_by_the_artists_site(monkeypatch, look)[1][-1] == ("_bandcamp_on_artist_site", status)


def test_the_turn_at_an_artists_site_is_waited_for_beyond_the_limit_of_the_search(monkeypatch):
    address = "https://testartist.bandcamp.com/album/qh"
    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_PROVIDER_BUDGET_SECONDS", 0.2)
    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_ALBUM_BUDGET_SECONDS", 0.4)

    def look(*_args, should_stop, waiting, **_kwargs):
        with waiting():
            time.sleep(0.8)
        return cover_artist_site.SitePages(unread=True) if should_stop() else cover_artist_site.SitePages(bandcamp=(address,))

    selected, trace, asked = _bandcamp_by_the_artists_site(monkeypatch, look)

    # The album's own limit moves along too: Bandcamp is still asked with the address.
    assert selected.source == "bandcamp" and asked == [(), (address,)] and trace[1] == ("_bandcamp_on_artist_site", "matched")


def test_a_search_for_other_covers_says_when_the_artists_site_was_not_read(monkeypatch):
    def search_bandcamp(*_args, sites, **_kwargs):
        sites.append("https://testartist.example/")

    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", search_bandcamp)
    names = ("Test Artist", "Quiet Harbour", 2001, "AlbumHavenTests/1.0")
    how = {"enabled_provider_groups": frozenset({"bandcamp"}), "known": KnownAlbum()}
    monkeypatch.setattr(cover_refresh_provider.cover_artist_site, "look", lambda *_args, **_how: cover_artist_site.SitePages())
    assert cover_refresh_provider.covers_found(*names, **how) == []

    monkeypatch.setattr(cover_refresh_provider.cover_artist_site, "look", lambda *_args, **_how: cover_artist_site.SitePages(unread=True))
    with pytest.raises(cover_refresh_provider.AutomaticCoverSearchFailed):
        cover_refresh_provider.covers_found(*names, **how)
    # A larger copy of a picture that is at hand already is only an improvement.
    assert cover_refresh_provider.largest_copy("signature", *names, **how) is None


def test_bandcamp_only_group_reaches_resolver_from_album_refresh(tmp_path):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    seen = {}

    def search(**kwargs):
        seen["groups"] = kwargs["enabled_provider_groups"]
        return None, [{"resolver": "_search_bandcamp", "status": "no_candidate"}]

    _selected, _downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".jpg"}, CoverSearchCache(),
        "AlbumHavenTests/1.0", enabled_provider_groups=frozenset({"bandcamp"}),
        search_remote_cover_func=search,
    )

    assert seen["groups"] == frozenset({"bandcamp"})
    assert detail["reason"] == "remote_search_returned_no_candidate"


def test_automatic_deezer_probe_stops_after_satisfactory_candidate(monkeypatch):
    from music_app.services.cover_provider_deadline import automatic_cover_budget

    seen = []
    monkeypatch.setattr(cover_refresh_provider, "_LOGGER", type("Logger", (), {"verbose": lambda self, *_args: None})())

    def probe(url, **_kwargs):
        seen.append(url)
        if len(seen) > 1:
            pytest.fail("second probe should not run after a satisfactory cover")
        return {"raw_bytes": b"cover", "width": 1400, "height": 1400, "area": 1960000, "sharpness": 1.0}

    monkeypatch.setattr(cover_refresh_provider, "_probe_candidate_metrics", probe)
    with automatic_cover_budget(2.0):
        candidates = cover_refresh_provider._probe_match_candidates(
            source="deezer",
            matches=[
                (0.95, "https://example.test/first.jpg", {"artist": "Artist", "album": "Album"}),
                (0.9, "https://example.test/second.jpg", {"artist": "Artist", "album": "Album"}),
            ],
            user_agent="AlbumHavenTests/1.0", query_mode="test", artist="Artist", album="Album", year=None,
        )

    assert len(candidates) == 1
    assert seen == ["https://example.test/first.jpg"]


def test_automatic_probe_prefers_exact_album_title_over_partial(monkeypatch):
    monkeypatch.setattr(
        cover_refresh_provider,
        "_LOGGER",
        type("Logger", (), {"verbose": lambda self, *_args: None})(),
    )
    monkeypatch.setattr(
        cover_refresh_provider,
        "_probe_candidate_metrics",
        lambda *_args, **_kwargs: {
            "raw_bytes": b"cover",
            "width": 1400,
            "height": 1400,
            "area": 1960000,
            "sharpness": 1.0,
        },
    )

    candidates = cover_refresh_provider._probe_match_candidates(
        source="deezer",
        matches=[
            (
                1.0,
                "https://example.test/parade-live.jpg",
                {"artist": "Miriodor", "album": "Parade + Live at NEARfest"},
            ),
            (
                1.0,
                "https://example.test/parade.jpg",
                {"artist": "Miriodor", "album": "Parade"},
            ),
        ],
        user_agent="AlbumHavenTests/1.0",
        query_mode="artist+album",
        artist="Miriodor",
        album="Parade",
        year=2005,
        probe_limit=None,
    )

    assert [candidate.url for candidate in candidates] == [
        "https://example.test/parade.jpg"
    ]


def test_automatic_probe_keeps_smaller_candidate_on_later_timeout(monkeypatch):
    from music_app.services.cover_provider_deadline import AutomaticCoverDeadlineExceeded, automatic_cover_budget
    monkeypatch.setattr(cover_refresh_provider, "_LOGGER", type("Logger", (), {"verbose": lambda self, *_args: None})())

    def probe(url, **_kwargs):
        if "second" in url:
            raise AutomaticCoverDeadlineExceeded()
        return {"raw_bytes": b"cover", "width": 900, "height": 900, "area": 810000, "sharpness": 1.0}

    monkeypatch.setattr(cover_refresh_provider, "_probe_candidate_metrics", probe)
    with automatic_cover_budget(2.0):
        candidates = cover_refresh_provider._probe_match_candidates(
            source="deezer",
            matches=[
                (0.95, "https://example.test/first.jpg", {"artist": "Artist", "album": "Album"}),
                (0.9, "https://example.test/second.jpg", {"artist": "Artist", "album": "Album"}),
            ],
            user_agent="AlbumHavenTests/1.0", query_mode="test", artist="Artist", album="Album", year=None,
        )

    assert len(candidates) == 1
    assert candidates[0].width == 900


def test_refresh_http_get_bytes_uses_extracted_http_owner(monkeypatch):
    calls: list[dict[str, object]] = []

    def fake_http_get_bytes(url, user_agent, accept="*/*", **kwargs):
        calls.append({
            "url": url,
            "user_agent": user_agent,
            "accept": accept,
            **kwargs,
        })
        return b"image-bytes"

    monkeypatch.setattr(cover_provider_http, "_http_get_bytes", fake_http_get_bytes)

    payload = cover_refresh_provider._http_get_bytes(
        "https://images.example/cover.jpg",
        user_agent="AlbumHavenTests/1.0",
        service="apple",
        context="cover-download:Artist - Album",
    )

    assert payload == b"image-bytes"
    assert calls == [
        {
            "url": "https://images.example/cover.jpg",
            "user_agent": "AlbumHavenTests/1.0",
            "accept": "*/*",
            "service": "apple",
            "context": "cover-download:Artist - Album",
            "append_apple_request_trace": cover_provider_apple.append_apple_request_trace,
        }
    ]


@pytest.mark.parametrize("policy", ["manual-only", "offline"])
def test_cover_refresh_suppresses_external_search_for_manual_only_and_offline_policies(
    policy,
    tmp_path,
):
    def fail_external_search(*_args, **_kwargs):
        raise AssertionError("cover refresh must not call an external provider")

    selected, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        tmp_path / "Artist" / "Album",
        "Artist",
        "Album",
        None,
        2001,
        {".jpg"},
        CoverSearchCache(),
        "AlbumHavenTests/1.0",
        enabled_provider_groups=policy,
        search_remote_cover_func=fail_external_search,
    )

    assert selected is None
    assert downloaded is False
    assert detail["reason"] == "remote_provider_group_disabled"


@pytest.mark.parametrize("external_selection", [False, True])
def test_user_controlled_cover_publishes_improvement_without_writing_bytes(
    tmp_path,
    monkeypatch,
    external_selection,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    current_cover = (tmp_path if external_selection else folder) / "cover.jpg"
    original_bytes = b"user-selected-cover"
    current_cover.write_bytes(original_bytes)
    if external_selection:
        pytest.importorskip("PIL.Image").new("RGB", (400, 400), "red").save(current_cover)
        original_bytes = current_cover.read_bytes()
    candidate = CoverCandidate(
        source="cover_art_archive",
        url="https://images.example/improvement.jpg",
        raw_bytes=b"automatic-improvement",
        width=1600,
        height=1600,
        score=0.99,
        matched_artist="Artist",
        matched_album="Album",
    )
    publication_events: list[tuple[CoverCandidate, bool]] = []

    class DecodedImage:
        def close(self):
            return None

    def fake_search(*_args, candidate_callback, **_kwargs):
        candidate_callback(candidate)
        return candidate, []

    def publish_candidate(discovered, *, automatic_improvement=False):
        publication_events.append((discovered, automatic_improvement))

    monkeypatch.setattr(cover_refresh_provider, "find_cover_image", lambda *_args: current_cover)
    monkeypatch.setattr(cover_refresh_provider, "image_dimensions", lambda *_args: (400, 400))
    monkeypatch.setattr(cover_refresh_provider, "image_area", lambda *_args: 160_000)
    monkeypatch.setattr(cover_refresh_provider, "image_sharpness", lambda *_args: 1.0)
    monkeypatch.setattr(cover_refresh_provider, "measure_image_sharpness", lambda *_args: 2.0)

    selected, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder,
        "Artist",
        "Album",
        None,
        2001,
        {".jpg"},
        CoverSearchCache(),
        "AlbumHavenTests/1.0",
        cover_selection_origin="user", cover_selection_provenance="explicit",
        reject_if_user_controlled=True,
        candidate_callback=publish_candidate,
        selected_cover_path=str(current_cover) if external_selection else None,
        search_remote_cover_func=fake_search,
        decode_image_func=lambda _raw: (DecodedImage(), 1600, 1600),
        write_cover_func=lambda *_args: (_ for _ in ()).throw(
            AssertionError("A user-controlled cover must never be overwritten")
        ),
    )

    assert selected == current_cover
    assert downloaded is False
    assert current_cover.read_bytes() == original_bytes
    assert publication_events[0] == (candidate, False)
    assert publication_events[-1] == (candidate, True)
    assert detail["reason"] == "user_controlled_improvement_available"


def test_user_controlled_cover_bypasses_positive_result_cache_to_find_new_candidates(
    tmp_path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    current_cover = folder / "cover.jpg"
    current_cover.write_bytes(b"user-selected-cover")
    cache = CoverSearchCache()
    cache.set(
        "artist::album::::2001",
        {
            "updated_at": 1.0,
            "missing": False,
            "source": "apple",
            "url": "https://images.example/previous.jpg",
            "matched_artist": "Artist",
            "matched_album": "Album",
            "matched_year": 2001,
        },
    )
    search_calls = []

    monkeypatch.setattr(cover_refresh_provider, "find_cover_image", lambda *_args: current_cover)
    monkeypatch.setattr(cover_refresh_provider, "image_dimensions", lambda *_args: (1600, 1600))
    monkeypatch.setattr(cover_refresh_provider, "image_area", lambda *_args: 2_560_000)
    monkeypatch.setattr(cover_refresh_provider, "image_sharpness", lambda *_args: 2.0)

    def search(**_kwargs):
        search_calls.append(True)
        return None, []

    automatic_result = cover_refresh_provider.ensure_best_cover_for_folder(
        folder,
        "Artist",
        "Album",
        None,
        2001,
        {".jpg"},
        cache,
        "AlbumHavenTests/1.0",
        cover_selection_origin="automatic",
        reject_if_user_controlled=True,
        search_remote_cover_func=search,
    )
    assert automatic_result[2]["reason"] == "satisfactory_local_cover_present"
    assert search_calls == []

    monkeypatch.setattr(cover_refresh_provider, "image_dimensions", lambda *_args: (600, 600))
    monkeypatch.setattr(cover_refresh_provider, "image_area", lambda *_args: 360_000)

    user_result = cover_refresh_provider.ensure_best_cover_for_folder(
        folder,
        "Artist",
        "Album",
        None,
        2001,
        {".jpg"},
        cache,
        "AlbumHavenTests/1.0",
        cover_selection_origin="user", cover_selection_provenance="explicit",
        reject_if_user_controlled=True,
        search_remote_cover_func=search,
    )
    assert user_result[2]["reason"] == "remote_search_returned_no_candidate"
    assert search_calls == [True]


@pytest.mark.parametrize("dimensions", [(1200, 1200), (1600, 1600), (1800, 1200)])
def test_explicit_satisfactory_selected_cover_skips_automatic_provider_queries(tmp_path, dimensions):
    image = pytest.importorskip("PIL.Image")
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    selected = tmp_path / "selected.png"
    image.new("RGB", dimensions, "red").save(selected)
    image.new("RGB", (200, 200), "blue").save(folder / "cover.png")
    chosen, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".png"},
        SimpleNamespace(get=lambda *_args: None, set=lambda *_args: None), "Tests/1.0",
        selected_cover_path=str(selected), cover_selection_origin="user", cover_selection_provenance="explicit",
        reject_if_user_controlled=True,
        search_remote_cover_func=lambda **_kwargs: pytest.fail("satisfactory explicit artwork queried provider"),
    )
    assert chosen == selected
    assert downloaded is False
    assert detail["reason"] == "satisfactory_local_cover_present"


@pytest.mark.parametrize("dimensions", [(1199, 1600), (1600, 1199)])
def test_rectangular_explicit_artwork_with_one_small_edge_still_checks_providers(tmp_path, dimensions):
    image = pytest.importorskip("PIL.Image")
    folder = tmp_path / "Album"
    folder.mkdir()
    selected = folder / "selected.png"
    image.new("RGB", dimensions, "green").save(selected)
    calls = []
    cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".png"},
        SimpleNamespace(get=lambda *_args: None, set=lambda *_args: None), "Tests/1.0",
        selected_cover_path=str(selected), cover_selection_origin="user", cover_selection_provenance="explicit", reject_if_user_controlled=True,
        search_remote_cover_func=lambda **kwargs: (calls.append(kwargs) or None, []),
    )
    assert len(calls) == 1


def test_user_controlled_cover_accepts_better_same_art_upgrade_and_marks_guard_policy(
    tmp_path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    current_cover = folder / "cover.jpg"
    original_bytes = b"user-selected-cover"
    upgraded_bytes = b"better-same-art-cover"
    current_cover.write_bytes(original_bytes)
    candidate = CoverCandidate(
        source="apple",
        url="https://images.example/same-art-upgrade.jpg",
        raw_bytes=upgraded_bytes,
        width=1600,
        height=1600,
        score=0.99,
        matched_artist="Artist",
        matched_album="Album",
    )
    observed = {}

    class DecodedImage:
        def close(self):
            return None

    monkeypatch.setattr(cover_refresh_provider, "find_cover_image", lambda *_args: current_cover)
    monkeypatch.setattr(cover_refresh_provider, "image_dimensions", lambda *_args: (400, 400))
    monkeypatch.setattr(cover_refresh_provider, "image_area", lambda *_args: 160_000)
    monkeypatch.setattr(cover_refresh_provider, "image_sharpness", lambda *_args: 1.0)
    monkeypatch.setattr(cover_refresh_provider, "measure_image_sharpness", lambda *_args: 2.0)
    monkeypatch.setattr(
        cover_refresh_provider,
        "images_are_visually_similar",
        lambda existing_path, raw_bytes: existing_path == current_cover and raw_bytes == upgraded_bytes,
        raising=False,
    )

    def write_cover(target_folder, raw_bytes):
        assert target_folder == folder
        current_cover.write_bytes(raw_bytes)
        return current_cover

    def guard(write_action, *, cover_selection_origin):
        observed.update(
            origin=cover_selection_origin,
            preserve_user_ownership=getattr(write_action, "preserve_user_ownership", False),
            expected_cover_revision=getattr(write_action, "expected_cover_revision", ""),
            prepared_cover_bytes=getattr(write_action, "prepared_cover_bytes", b""),
        )
        return write_action()

    selected, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder,
        "Artist",
        "Album",
        None,
        2001,
        {".jpg"},
        CoverSearchCache(),
        "AlbumHavenTests/1.0",
        cover_selection_origin="user", cover_selection_provenance="explicit",
        reject_if_user_controlled=True,
        automatic_write_guard=guard,
        search_remote_cover_func=lambda **_kwargs: (candidate, []),
        decode_image_func=lambda _raw: (DecodedImage(), 1600, 1600),
        write_cover_func=write_cover,
    )

    assert selected == current_cover
    assert downloaded is True
    assert current_cover.read_bytes() == upgraded_bytes
    assert detail["reason"] == "cover_written"
    assert observed == {
        "origin": "automatic",
        "preserve_user_ownership": True,
        "expected_cover_revision": hashlib.sha256(original_bytes).hexdigest(),
        "prepared_cover_bytes": upgraded_bytes,
    }


@pytest.mark.parametrize("judged", [False, True])
@pytest.mark.parametrize("found, edge, grows", [("amber", 1600, True), ("blue", 1600, False), ("amber", 300, False)])
def test_a_chosen_covers_file_grows_only_into_a_larger_scan_of_the_same_picture(tmp_path, found, edge, grows, judged):
    """Real pictures in a folder of the test's own, compared by the search itself: the file of a cover chosen in the app
    is replaced by a larger scan of that picture, and by nothing else. The cover check being on changes none of it."""
    from PIL import Image

    from music_app.services.cover_judgment import read_picture
    from music_app.services.picture_signature import same_picture
    from tests.py.test_cover_judgment import art

    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover = folder / "cover.jpg"
    cover.write_bytes(art("amber", 500))
    before = cover.read_bytes()
    candidate = CoverCandidate(
        source="apple", url="https://images.example/found.jpg", raw_bytes=art(found, edge), width=edge, height=edge,
        score=0.99, matched_artist="Artist", matched_album="Album")
    kept_as_the_users = []

    def guard(write_action, *, cover_selection_origin):
        kept_as_the_users.append(getattr(write_action, "preserve_user_ownership", False))
        return write_action()

    _selected, downloaded, _detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".jpg"}, CoverSearchCache(), "AlbumHavenTests/1.0",
        cover_selection_origin="user", cover_selection_provenance="explicit", reject_if_user_controlled=True,
        replacements_are_judged=judged, automatic_write_guard=guard,
        search_remote_cover_func=lambda **_kwargs: (candidate, []))

    if not grows:
        assert (cover.read_bytes(), downloaded, kept_as_the_users) == (before, False, [])
        return
    with Image.open(cover) as shown:
        assert shown.size == (edge, edge)
    assert same_picture(read_picture(cover.read_bytes())[0], read_picture(before)[0])
    assert (downloaded, kept_as_the_users) == (True, [True]) and sorted(path.name for path in folder.iterdir())[-1] == "cover.jpg"


def test_same_art_upgrade_of_a_chosen_non_cover_file_targets_cover_jpg(tmp_path, monkeypatch):
    """Owner 2026-12-07, FTC-COVERS-019: the upgrade writes cover.jpg and leaves the chosen file untouched."""
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    chosen = folder / "front.png"
    chosen.write_bytes(b"user-chosen-front")
    upgraded_bytes = b"better-same-art-cover"
    candidate = CoverCandidate(
        source="apple", url="https://images.example/same-art-upgrade.jpg", raw_bytes=upgraded_bytes,
        width=1600, height=1600, score=0.99, matched_artist="Artist", matched_album="Album",
    )
    observed = {}

    class DecodedImage:
        def close(self):
            return None

    monkeypatch.setattr(cover_refresh_provider, "validated_selected_cover_path", lambda value: chosen)
    monkeypatch.setattr(cover_refresh_provider, "image_dimensions", lambda *_args: (400, 400))
    monkeypatch.setattr(cover_refresh_provider, "image_area", lambda *_args: 160_000)
    monkeypatch.setattr(cover_refresh_provider, "image_sharpness", lambda *_args: 1.0)
    monkeypatch.setattr(cover_refresh_provider, "measure_image_sharpness", lambda *_args: 2.0)
    monkeypatch.setattr(
        cover_refresh_provider, "images_are_visually_similar",
        lambda existing_path, raw_bytes: existing_path == chosen and raw_bytes == upgraded_bytes, raising=False,
    )

    def write_cover(target_folder, raw_bytes):
        (target_folder / "cover.jpg").write_bytes(raw_bytes)
        return target_folder / "cover.jpg"

    def guard(write_action, *, cover_selection_origin):
        observed.update(
            selected_cover_path=write_action.selected_cover_path,
            user_selected_cover_path=getattr(write_action, "user_selected_cover_path", None),
            expected_cover_revision=write_action.expected_cover_revision,
        )
        return write_action()

    selected, downloaded, _detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Artist", "Album", None, 2001, {".jpg", ".png"}, CoverSearchCache(), "AlbumHavenTests/1.0",
        cover_selection_origin="user", cover_selection_provenance="explicit", reject_if_user_controlled=True,
        selected_cover_path=str(chosen), automatic_write_guard=guard,
        search_remote_cover_func=lambda **_kwargs: (candidate, []),
        decode_image_func=lambda _raw: (DecodedImage(), 1600, 1600), write_cover_func=write_cover,
    )

    assert (selected, downloaded) == (folder / "cover.jpg", True)
    assert chosen.read_bytes() == b"user-chosen-front"
    assert observed == {
        "selected_cover_path": folder / "cover.jpg",
        "user_selected_cover_path": chosen,
        "expected_cover_revision": hashlib.sha256(b"user-chosen-front").hexdigest(),
    }


def test_automatic_cover_write_guard_blocks_before_write_or_commits_with_origin(
    tmp_path,
    monkeypatch,
):
    blocked_folder = tmp_path / "Blocked" / "Album"
    accepted_folder = tmp_path / "Accepted" / "Album"
    blocked_folder.mkdir(parents=True)
    accepted_folder.mkdir(parents=True)
    blocked_cover = blocked_folder / "cover.jpg"
    blocked_cover.write_bytes(b"user-controlled-cover")
    accepted_cover = accepted_folder / "cover.jpg"
    candidate = CoverCandidate(
        source="cover_art_archive",
        url="https://images.example/automatic.jpg",
        raw_bytes=b"automatic-cover",
        width=1600,
        height=1600,
        score=0.99,
        matched_artist="Artist",
        matched_album="Album",
    )
    events: list[tuple[str, str]] = []
    blocked_publications: list[tuple[CoverCandidate, bool]] = []

    class DecodedImage:
        def close(self):
            return None

    monkeypatch.setattr(
        cover_refresh_provider,
        "find_cover_image",
        lambda folder, _extensions: blocked_cover if folder == blocked_folder else None,
    )
    monkeypatch.setattr(cover_refresh_provider, "image_dimensions", lambda *_args: (400, 400))
    monkeypatch.setattr(cover_refresh_provider, "image_area", lambda *_args: 160_000)
    monkeypatch.setattr(cover_refresh_provider, "image_sharpness", lambda *_args: 1.0)
    monkeypatch.setattr(cover_refresh_provider, "measure_image_sharpness", lambda *_args: 2.0)
    monkeypatch.setattr(cover_refresh_provider, "images_are_visually_similar", lambda *_args: True)

    def fake_search(**_kwargs):
        return candidate, []

    def blocked_guard(write_action, *, cover_selection_origin):
        events.append(("blocked-guard", cover_selection_origin))
        return False

    blocked_result = cover_refresh_provider.ensure_best_cover_for_folder(
        blocked_folder,
        "Artist",
        "Album",
        None,
        2001,
        {".jpg"},
        CoverSearchCache(),
        "AlbumHavenTests/1.0",
        cover_selection_origin="automatic",
        reject_if_user_controlled=True,
        automatic_write_guard=blocked_guard,
        candidate_callback=lambda discovered, *, automatic_improvement=False: (
            blocked_publications.append((discovered, automatic_improvement))
        ),
        search_remote_cover_func=fake_search,
        decode_image_func=lambda _raw: (DecodedImage(), 1600, 1600),
        write_cover_func=lambda *_args: (_ for _ in ()).throw(
            AssertionError("The ownership guard blocked this write")
        ),
    )

    def accepted_write(folder, raw_bytes):
        events.append(("write", "automatic"))
        assert folder == accepted_folder
        assert raw_bytes == b"automatic-cover"
        accepted_cover.write_bytes(raw_bytes)
        return accepted_cover

    def accepted_guard(write_action, *, cover_selection_origin):
        events.append(("accepted-guard", cover_selection_origin))
        return write_action()

    accepted_result = cover_refresh_provider.ensure_best_cover_for_folder(
        accepted_folder,
        "Artist",
        "Album",
        None,
        2001,
        {".jpg"},
        CoverSearchCache(),
        "AlbumHavenTests/1.0",
        cover_selection_origin="automatic",
        reject_if_user_controlled=True,
        automatic_write_guard=accepted_guard,
        search_remote_cover_func=fake_search,
        decode_image_func=lambda _raw: (DecodedImage(), 1600, 1600),
        write_cover_func=accepted_write,
    )

    assert blocked_result[0] == blocked_cover
    assert blocked_result[1] is False
    assert blocked_cover.read_bytes() == b"user-controlled-cover"
    assert blocked_publications == [(candidate, True)]
    assert accepted_result[0] == accepted_cover
    assert accepted_result[1] is True
    assert events == [
        ("blocked-guard", "automatic"),
        ("accepted-guard", "automatic"),
        ("write", "automatic"),
    ]


def _bandcamp_match(year=2010):
    return [(1.35, "https://f4.bcbits.com/img/a123_10.jpg", {"album": "Harbour Lights", "artist": "Example Band", "year": year})]


def _search_bandcamp_only(run=None):
    return cover_refresh_provider.search_primary_remote_cover(
        "Example Band", "Harbour Lights", None, 2010, "AlbumHavenTests/1.0",
        allow_apple_web_fallback=False, has_local_cover=False,
        enabled_provider_groups=frozenset({"bandcamp"}), search_run=run,
    )


def test_a_bandcamp_match_is_returned_when_the_time_ends_before_its_image(monkeypatch):
    from music_app.services import cover_provider_bandcamp
    from music_app.services.cover_provider_deadline import AutomaticCoverDeadlineExceeded

    def out_of_time(**_kwargs):
        raise AutomaticCoverDeadlineExceeded()

    monkeypatch.setattr(cover_refresh_provider, "_select_largest_candidate", out_of_time)
    monkeypatch.setattr(
        cover_provider_bandcamp, "_build_bandcamp_matches",
        lambda *_args, **_kwargs: [("label-catalog:example.bandcamp.com", _bandcamp_match())],
    )
    selected, trace = _search_bandcamp_only()
    assert (selected.source, selected.url, selected.raw_bytes) == ("bandcamp", _bandcamp_match()[0][1], None)
    assert trace[-1]["status"] == "matched"


def test_an_unmeasured_match_is_measured_when_its_image_is_read(tmp_path):
    image = pytest.importorskip("PIL.Image")
    buffer = io.BytesIO()
    image.new("RGB", (1600, 1500), "red").save(buffer, "PNG")
    candidate = CoverCandidate(source="bandcamp", url="https://f4.bcbits.com/img/a123_10.jpg", score=1.35)

    cover, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        tmp_path, "Example Band", "Harbour Lights", None, 2010, {".jpg"}, CoverSearchCache(), "AlbumHavenTests/1.0",
        search_remote_cover_func=lambda **_kwargs: (candidate, [{"resolver": "_search_bandcamp", "status": "matched"}]),
        http_get_bytes_func=lambda *_args, **_kwargs: buffer.getvalue(),
    )

    assert (cover, downloaded, detail["reason"]) == (tmp_path / "cover.jpg", True, "cover_written")
    assert (candidate.width, candidate.height) == (1600, 1500)


def test_a_late_bandcamp_match_is_not_reported_as_a_timeout(monkeypatch):
    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_PROVIDER_BUDGET_SECONDS", 0.01)
    found = CoverCandidate(source="bandcamp", url="https://f4.bcbits.com/img/a1_10.jpg", score=1.35)

    def slow_match(*_args, **_kwargs):
        time.sleep(0.05)
        return found

    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", slow_match)
    selected, trace = _search_bandcamp_only()
    assert selected is found
    assert trace[-1]["status"] == "matched"


def test_albums_of_a_run_take_turns_at_bandcamp_and_the_wait_is_not_search_time(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock

    from music_app.services.cover_provider_deadline import remaining_automatic_cover_seconds

    monkeypatch.setattr(cover_refresh_provider, "_AUTOMATIC_PROVIDER_BUDGET_SECONDS", 5.0)
    active, together, remaining, shared, lock = [], [], [], [], Lock()

    def search(*_args, account_albums, **_kwargs):
        with lock:
            active.append(1)
            together.append(len(active))
        remaining.append(remaining_automatic_cover_seconds(float("inf")))
        shared.append(id(account_albums))
        time.sleep(0.4)
        with lock:
            active.pop()

    monkeypatch.setattr(cover_refresh_provider, "_search_bandcamp", search)
    run = cover_refresh_provider.AutomaticCoverSearchRun()
    with ThreadPoolExecutor(3) as pool:
        traces = [future.result()[1] for future in [pool.submit(_search_bandcamp_only, run) for _ in range(3)]]
    assert together == [1, 1, 1]
    assert min(remaining) > 4.5  # Waiting 0.4 s and 0.8 s for the turn took nothing from the limit of 5 s.
    assert len(set(shared)) == 1
    assert [trace[-1]["status"] for trace in traces] == ["no_candidate"] * 3


def _search_with_statuses(folder, cache, statuses, **options):
    searched = []

    def search(**_kwargs):
        searched.append(True)
        return None, [{"resolver": f"_search_{index}", "status": status} for index, status in enumerate(statuses)]

    _cover, _downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(
        folder, "Example Band", "Harbour Lights", None, 2010, {".jpg"}, cache, "AlbumHavenTests/1.0",
        search_remote_cover_func=search, **options,
    )
    return bool(searched), detail


def test_a_miss_with_a_timeout_is_remembered_for_twelve_hours(tmp_path, monkeypatch):
    cache, statuses = CoverSearchCache(), ["no_candidate", "no_candidate", "timeout"]
    now = [1_000_000.0]
    monkeypatch.setattr(cover_refresh_provider.time, "time", lambda: now[0])
    searched, detail = _search_with_statuses(tmp_path, cache, statuses)
    assert (searched, detail["reason"]) == (True, "remote_search_timed_out")
    assert cache.get(detail["cache_key"])["incomplete"] == "timeout"

    now[0] += 11 * 3600
    searched, detail = _search_with_statuses(tmp_path, cache, statuses)
    assert (searched, detail["reason"]) == (False, "negative_cache_ttl_active")
    # A rescan someone starts asks again.
    assert _search_with_statuses(tmp_path, cache, statuses, negative_cache_ttl_seconds=0.0)[0] is True
    assert _search_with_statuses(tmp_path, cache, statuses, force_search=True)[0] is True
    now[0] += 13 * 3600
    assert _search_with_statuses(tmp_path, cache, ["no_candidate"])[0] is True

    # The later search in which every provider answered is a full miss again.
    now[0] += 13 * 3600
    assert "incomplete" not in cache.get(detail["cache_key"])
    assert _search_with_statuses(tmp_path, cache, statuses)[0] is False


@pytest.mark.parametrize("statuses", [
    ["no_candidate", "failed"], ["no_candidate", "timeout", "failed"], ["exception", "no_candidate"],
])
def test_a_miss_with_a_failure_is_remembered_for_one_hour(tmp_path, monkeypatch, statuses):
    cache, now = CoverSearchCache(), [1_000_000.0]
    monkeypatch.setattr(cover_refresh_provider.time, "time", lambda: now[0])
    assert _search_with_statuses(tmp_path, cache, statuses)[0] is True
    now[0] += 0.9 * 3600
    assert _search_with_statuses(tmp_path, cache, statuses)[0] is False
    now[0] += 0.2 * 3600
    assert _search_with_statuses(tmp_path, cache, statuses)[0] is True


@pytest.mark.parametrize("statuses", [
    ["timeout", "timeout"], ["failed", "failed"], ["timeout", "exception"], ["failed"],
])
def test_a_search_without_any_answer_is_not_remembered(tmp_path, statuses):
    cache = CoverSearchCache()
    _searched, detail = _search_with_statuses(tmp_path, cache, statuses)
    assert cache.get(detail["cache_key"]) is None
