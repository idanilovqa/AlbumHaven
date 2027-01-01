from __future__ import annotations

import json
from contextlib import nullcontext
from threading import Event, Thread
import time

import pytest

from music_app.services import cover_provider_apple
from music_app.services import cover_provider_fallback_web
from music_app.services import cover_provider_matching
from music_app.services.cover_known_album import KnownAlbum
from music_app.services.cover_provider_candidates import CoverCandidate


@pytest.fixture(autouse=True)
def _bandcamp_answers_again():
    from music_app.services import cover_provider_bandcamp as bandcamp

    bandcamp._RESTS_UNTIL[0] = 0.0
    yield
    bandcamp._RESTS_UNTIL[0] = 0.0


def _list_page(*albums) -> str:
    """An account's ``/music`` page: address, title and, on a label's, the artist of each album."""
    return "".join(
        f'<li data-item-id="album-{place}" class="music-grid-item square"><a href="{address}"><p class="title"> {title} '
        + (f'<br><span class="artist-override"> {artist[0]} </span>' if artist else "") + "</p></a></li>"
        for place, (address, title, *artist) in enumerate(albums))


def _album_page_with_songs(title: str, artist: str, songs=()) -> str:
    data = {"@type": "MusicAlbum", "@id": "https://linkedartist.bandcamp.com/album/one", "name": title, "track": {"itemListElement": [
        {"item": {"name": name, "duration": f"P00H{seconds // 60:02d}M{seconds % 60:02d}S"}} for name, seconds in songs]}}
    return (f'<meta property="og:title" content="{title}, by {artist}">'
            '<meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">'
            f'<script type="application/ld+json">{json.dumps(data)}</script>')


def _linked_search(album, pages, *, known=None, context=None, artist="Test Artist", year=2001):
    """The automatic search of an album whose artist's account is stored; ``pages``: by address. The matches and the
    addresses that were asked for."""
    from music_app.services import cover_provider_bandcamp as bandcamp
    from music_app.services.cover_provider_deadline import automatic_cover_budget

    requested = []
    with automatic_cover_budget(5.0):
        candidates = bandcamp.search_bandcamp_cover_candidates(
            artist, album, None, year, "AlbumHavenTests/1.0",
            http_get_text=lambda url, *_args, **_kwargs: requested.append(url) or pages.get(url),
            match_score=cover_provider_matching.match_score,
            similarity=cover_provider_matching.similarity,
            normalize=cover_provider_matching.normalize,
            parse_year=cover_provider_matching.parse_year,
            extract_og_image=cover_provider_fallback_web.extract_og_image,
            extract_meta_content=cover_provider_apple.extract_apple_meta_content,
            probe_match_candidates=_probe_from_matches,
            fetch_musicbrainz_bandcamp_context=lambda *_args, **_kwargs: context or {"artist_account_urls": [_ACCOUNT]},
            canonical_album_title=cover_provider_matching.canonical_album_title,
            known=known,
            log_event=None,
            logger=_logger(),
        )
    return [candidate.debug_payload["album_url"] for candidate in candidates], requested


_ACCOUNT = "https://linkedartist.bandcamp.com"
_SONGS = (("First Stone", 157), ("Second Rain", 215), ("Third Light", 131), ("Fourth Hill", 250))


def _known(songs=_SONGS) -> KnownAlbum:
    return KnownAlbum(songs=tuple({"title": title, "duration_seconds": seconds} for title, seconds in songs))


def test_album_is_found_by_its_listed_title_whatever_its_address_says():
    # An account in another script gives its albums addresses without a word in them.
    pages = {f"{_ACCOUNT}/music": _list_page(("/album/--2", "Зимний свет"), ("/album/--3", "Белый берег")),
             f"{_ACCOUNT}/album/--3": _album_page_with_songs("Белый берег", "Test Artist")}

    found, requested = _linked_search("Белый Берег", pages)

    assert found == [f"{_ACCOUNT}/album/--3"]
    # One page for the list and one for the album: no other album is opened to look at its address.
    assert requested == [f"{_ACCOUNT}/music", f"{_ACCOUNT}/album/--3"]


@pytest.mark.parametrize("title", ["2001 - Quiet Harbour", "Quiet Harbour (2001)", "Quiet Harbour (Remastered)", "QUIET HARBOUR"])
def test_words_beside_the_title_hide_no_album(title):
    pages = {f"{_ACCOUNT}/music": _list_page(("/album/qh", title)), f"{_ACCOUNT}/album/qh": _album_page_with_songs("Quiet Harbour", "Test Artist")}

    assert _linked_search("Quiet Harbour", pages)[0] == [f"{_ACCOUNT}/album/qh"]


def test_ep_of_the_albums_name_is_taken_for_it_only_with_its_songs():
    pages = {f"{_ACCOUNT}/music": _list_page(("/album/qh-ep", "Quiet Harbour EP")),
             f"{_ACCOUNT}/album/qh-ep": _album_page_with_songs("Quiet Harbour EP", "Test Artist", _SONGS)}

    assert _linked_search("Quiet Harbour", pages, known=_known())[0] == [f"{_ACCOUNT}/album/qh-ep"]
    assert _linked_search("Quiet Harbour", pages)[0] == []


def test_album_listed_under_a_translated_title_is_found_by_its_songs():
    other = tuple((f"Other {place}", 300 + place * 20) for place in range(4))
    pages = {f"{_ACCOUNT}/music": _list_page(("/album/--1", "Зимний свет"), ("/album/--3", "Белый альбом"), ("/album/--4", "Утро")),
             f"{_ACCOUNT}/album/--1": _album_page_with_songs("Зимний свет", "Test Artist", other),
             f"{_ACCOUNT}/album/--3": _album_page_with_songs("Белый альбом", "Test Artist", _SONGS)}

    found, requested = _linked_search("Test Artist (White Album)", pages, known=_known())

    assert found == [f"{_ACCOUNT}/album/--3"]
    assert f"{_ACCOUNT}/album/--4" not in requested  # The proof ends the search.
    # Without songs to compare nothing but the name can tell, and no page is opened in vain.
    assert _linked_search("Test Artist (White Album)", pages, known=_known(_SONGS[:2])) == ([], [f"{_ACCOUNT}/music"])


def test_a_long_list_is_not_gone_through_by_songs():
    pages = {f"{_ACCOUNT}/music": _list_page(*((f"/album/a{place}", f"Work {place}") for place in range(40)))}

    assert _linked_search("Quiet Harbour", pages, known=_known()) == ([], [f"{_ACCOUNT}/music"])


def test_album_of_the_same_name_with_other_songs_is_not_put_in():
    pages = {f"{_ACCOUNT}/music": _list_page(("/album/qh", "Quiet Harbour")),
             f"{_ACCOUNT}/album/qh": _album_page_with_songs("Quiet Harbour", "Test Artist", tuple((f"Live {place}", 400 + place * 30) for place in range(9)))}

    assert _linked_search("Quiet Harbour", pages, known=_known())[0] == []


def test_the_end_of_a_long_list_is_read_too():
    later = json.dumps([{"title": "Quiet Harbour", "page_url": "/album/qh", "type": "album"}]).replace('"', "&quot;")
    pages = {f"{_ACCOUNT}/music": f'<ol data-client-items="{later}">' + _list_page(("/album/one", "Another")) + "</ol>",
             f"{_ACCOUNT}/album/qh": _album_page_with_songs("Quiet Harbour", "Test Artist")}

    assert _linked_search("Quiet Harbour", pages)[0] == [f"{_ACCOUNT}/album/qh"]


def test_account_with_one_album_shows_that_album_instead_of_a_list():
    page = _album_page_with_songs("Quiet Harbour", "Test Artist")

    assert _linked_search("Quiet Harbour", {f"{_ACCOUNT}/music": page, f"{_ACCOUNT}/album/one": page})[0] == [f"{_ACCOUNT}/album/one"]


def test_label_list_offers_only_the_artists_own_albums():
    pages = {f"{_ACCOUNT}/music": _list_page(("/album/theirs", "Quiet Harbour", "Somebody Else"), ("/album/ours", "Quiet Harbour", "Test Artist")),
             f"{_ACCOUNT}/album/ours": _album_page_with_songs("Quiet Harbour", "Test Artist")}

    found, requested = _linked_search("Quiet Harbour", pages, known=_known())

    assert found == [f"{_ACCOUNT}/album/ours"]
    assert f"{_ACCOUNT}/album/theirs" not in requested


def test_bandcamp_is_left_alone_once_it_asks_for_a_browser():
    from music_app.services.cover_provider_deadline import AutomaticCoverSearchFailed

    requested = []
    pages = {f"{_ACCOUNT}/music": "<title>Client Challenge</title>"}
    pages_seen = type("Pages", (), {"get": lambda _self, url: requested.append(url) or pages.get(url)})()

    for _album in range(3):
        # Not remembered as "no cover": it is looked for again later.
        with pytest.raises(AutomaticCoverSearchFailed):
            _linked_search("Quiet Harbour", pages_seen)

    assert requested == [f"{_ACCOUNT}/music"]


def test_unanswered_link_question_is_no_proof_that_there_is_no_cover():
    from music_app.services.cover_provider_deadline import AutomaticCoverSearchFailed

    with pytest.raises(AutomaticCoverSearchFailed):
        _linked_search("Quiet Harbour", {}, context={"unanswered": True})


def _logger():
    return type("Logger", (), {"verbose": lambda self, *args, **kwargs: None})()


def _probe_from_matches(**kwargs) -> list[CoverCandidate]:
    candidates: list[CoverCandidate] = []
    for score, url, meta in kwargs["matches"]:
        candidates.append(
            CoverCandidate(
                source=kwargs["source"],
                url=url,
                score=score,
                width=1200,
                height=1200,
                matched_artist=str(meta.get("artist") or ""),
                matched_album=str(meta.get("album") or ""),
                matched_year=meta.get("year") if isinstance(meta.get("year"), int) else None,
                debug_payload={
                    **meta,
                    "query_mode": kwargs["query_mode"],
                    "probed_contenders": [{"url": url, "status": "ok"}],
                },
            )
        )
    return candidates


@pytest.mark.parametrize("stage", ["musicbrainz", "direct", "linked"])
@pytest.mark.parametrize("failure", [ConnectionError, TimeoutError])
@pytest.mark.parametrize("automatic", [True, False])
def test_automatic_discovery_failure_is_retryable(stage, failure, automatic):
    from music_app.services import cover_provider_bandcamp as bandcamp
    from music_app.services.cover_provider_deadline import (
        AutomaticCoverDeadlineExceeded,
        AutomaticCoverSearchFailed,
        automatic_cover_budget,
    )

    failed = Event()

    def get_text(url, *_args, **_kwargs):
        failing_account = "linkedartist" if stage == "linked" else "testartist"
        if stage != "musicbrainz" and failing_account in url and not failed.is_set():
            failed.set()
            raise failure("transient discovery failure")
        return None

    def get_context(*_args, **_kwargs):
        if stage == "musicbrainz":
            raise failure("transient discovery failure")
        return {"artist_account_urls": ["https://linkedartist.bandcamp.com"]}

    expected = AutomaticCoverDeadlineExceeded if failure is TimeoutError else AutomaticCoverSearchFailed
    # The automatic lookup requests no guessed address, so a "direct" failure cannot happen there.
    raises = automatic and stage != "direct"
    with automatic_cover_budget(5.0) if automatic else nullcontext():
        with pytest.raises(expected) if raises else nullcontext():
            candidates = bandcamp.search_bandcamp_cover_candidates(
                "Test Artist", "Test Album", None, 2001, "AlbumHavenTests/1.0",
                http_get_text=get_text,
                match_score=lambda **_kwargs: 0.93,
                similarity=cover_provider_matching.similarity,
                normalize=cover_provider_matching.normalize,
                parse_year=cover_provider_matching.parse_year,
                extract_og_image=cover_provider_fallback_web.extract_og_image,
                extract_meta_content=cover_provider_apple.extract_apple_meta_content,
                probe_match_candidates=_probe_from_matches,
                fetch_musicbrainz_bandcamp_context=get_context,
                log_event=None,
                logger=_logger(),
            )
    if not raises:
        assert candidates == []
    if automatic:
        assert not failed.is_set() or stage == "linked"


def test_automatic_search_without_musicbrainz_guesses_no_bandcamp_address():
    from music_app.services import cover_provider_bandcamp as bandcamp
    from music_app.services.cover_provider_deadline import automatic_cover_budget

    from music_app.services.cover_provider_deadline import AutomaticCoverSearchFailed

    requested = []

    def get_context(*_args, **_kwargs):
        raise ConnectionError("MusicBrainz unavailable")

    def get_text(url, *_args, **_kwargs):
        requested.append(url)
        return None

    # Without MusicBrainz there is no Bandcamp address to use: nothing is requested,
    # and the album stays retryable instead of being remembered as not found.
    with automatic_cover_budget(5.0), pytest.raises(AutomaticCoverSearchFailed):
        bandcamp.search_bandcamp_cover_candidates(
            "Test Artist", "Test Album", None, 2001, "AlbumHavenTests/1.0",
            http_get_text=get_text,
            match_score=lambda **_kwargs: 0.93,
            similarity=cover_provider_matching.similarity,
            normalize=cover_provider_matching.normalize,
            parse_year=cover_provider_matching.parse_year,
            extract_og_image=cover_provider_fallback_web.extract_og_image,
            extract_meta_content=cover_provider_apple.extract_apple_meta_content,
            probe_match_candidates=_probe_from_matches,
            fetch_musicbrainz_bandcamp_context=get_context,
            log_event=None,
            logger=_logger(),
        )
    assert requested == []


def test_automatic_search_finds_the_album_through_the_linked_accounts_own_page():
    from music_app.services import cover_provider_bandcamp as bandcamp
    from music_app.services.cover_provider_deadline import automatic_cover_budget

    requested = []

    def get_context(*_args, **_kwargs):
        return {"artist_account_urls": ["https://linkedartist.bandcamp.com"]}

    def get_text(url, *_args, **_kwargs):
        requested.append(url)
        if url == "https://linkedartist.bandcamp.com/music":
            return _list_page(("/album/test-album-remaster", "Test Album"))
        if url == "https://linkedartist.bandcamp.com/album/test-album-remaster":
            return (
                '<meta property="og:title" content="Test Album | Test Artist">'
                '<meta property="og:description" content="Test Album by Test Artist">'
                '<meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">'
            )
        return None

    with automatic_cover_budget(5.0):
        candidates = bandcamp.search_bandcamp_cover_candidates(
            "Test Artist", "Test Album", None, 2001, "AlbumHavenTests/1.0",
            http_get_text=get_text,
            match_score=lambda **_kwargs: 0.93,
            similarity=cover_provider_matching.similarity,
            normalize=cover_provider_matching.normalize,
            parse_year=cover_provider_matching.parse_year,
            extract_og_image=cover_provider_fallback_web.extract_og_image,
            extract_meta_content=cover_provider_apple.extract_apple_meta_content,
            probe_match_candidates=_probe_from_matches,
            fetch_musicbrainz_bandcamp_context=get_context,
            log_event=None,
            logger=_logger(),
        )

    assert [candidate.url for candidate in candidates] == ["https://f4.bcbits.com/img/a123_10.jpg"]
    # Only the linked account's own page and the album it links: no guessed account
    # (testartist.bandcamp.com) and no album address guessed from the title.
    assert all(url.startswith("https://linkedartist.bandcamp.com") for url in requested)
    assert not any(url.endswith("/album/test-album") for url in requested)


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("catalog_match", [True, False])
@pytest.mark.parametrize("stalled", [True, False])
def test_guessed_account_catalog_is_used_only_by_a_lookup_the_owner_starts(automatic, catalog_match, stalled):
    from music_app.services import cover_provider_bandcamp as bandcamp
    from music_app.services.cover_provider_deadline import automatic_cover_budget

    catalog_requested = Event()
    discovery_finished = Event()
    catalog_calls = []
    deadline = time.perf_counter() + 0.5

    def get_context(*_args, **kwargs):
        try:
            while stalled and not kwargs["should_cancel"]():
                time.sleep(0.001)
            return {}
        finally:
            discovery_finished.set()

    def get_text(url, *_args, **_kwargs):
        if url == "https://testartist.bandcamp.com/music":
            catalog_calls.append(url)
            catalog_requested.set()
            return _list_page(("/album/test-album-2", "Test Album"))
        if catalog_match and url.endswith("/album/test-album-2"):
            return (
                '<meta property="og:title" content="Test Album | Test Artist">'
                '<meta property="og:description" content="Test Album by Test Artist">'
                '<meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">'
            )
        return None

    with automatic_cover_budget(0.5) if automatic else nullcontext():
        candidates = bandcamp.search_bandcamp_cover_candidates(
            "Test Artist", "Test Album", None, 2001, "AlbumHavenTests/1.0",
            http_get_text=get_text,
            match_score=lambda **_kwargs: 0.93,
            similarity=cover_provider_matching.similarity,
            normalize=cover_provider_matching.normalize,
            parse_year=cover_provider_matching.parse_year,
            extract_og_image=cover_provider_fallback_web.extract_og_image,
            extract_meta_content=cover_provider_apple.extract_apple_meta_content,
            probe_match_candidates=_probe_from_matches,
            fetch_musicbrainz_bandcamp_context=get_context,
            should_cancel=lambda: time.perf_counter() >= deadline,
            log_event=None, logger=_logger(),
        )
    assert discovery_finished.wait(1.0)
    # The automatic lookup never requests the guessed account; a manual one does
    # once MusicBrainz has answered.
    assert catalog_requested.is_set() is (not automatic and not stalled)
    assert len(catalog_calls) <= 1
    assert bool(candidates) is (catalog_match and not automatic and not stalled)
    if candidates:
        assert candidates[0].url == "https://f4.bcbits.com/img/a123_10.jpg"


def test_candidate_url_upgrades_mid_size_bcbits_images():
    from music_app.services import cover_provider_bandcamp as bandcamp

    assert bandcamp.bandcamp_candidate_url("https://f4.bcbits.com/img/a123_5.jpg") == "https://f4.bcbits.com/img/a123_10.jpg"
    assert bandcamp.bandcamp_candidate_url("https://f4.bcbits.com/img/a123_10.jpg") == "https://f4.bcbits.com/img/a123_10.jpg"
    assert bandcamp.bandcamp_candidate_url("") is None


def test_client_challenge_detection_matches_current_bandcamp_markers():
    from music_app.services import cover_provider_bandcamp as bandcamp

    assert bandcamp.bandcamp_client_challenge_detected("<title>Client Challenge</title>") is True
    assert bandcamp.bandcamp_client_challenge_detected('<script src="/_fs-ch-abc.js"></script>') is True
    assert bandcamp.bandcamp_client_challenge_detected("JavaScript is disabled in your browser") is True
    assert bandcamp.bandcamp_client_challenge_detected("<html>normal album page</html>") is False


def test_slug_variants_include_edition_and_two_to_variants():
    from music_app.services import cover_provider_bandcamp as bandcamp

    assert bandcamp._bandcamp_album_slug_variants("2 Hearts", "Deluxe Edition") == [
        "2-hearts-deluxe-edition",
        "the-2-hearts-deluxe-edition",
        "to-hearts-deluxe-edition",
        "the-to-hearts-deluxe-edition",
    ]
    assert bandcamp._bandcamp_album_slug_variants("Road to Home", None) == [
        "road-to-home",
        "the-road-to-home",
        "road-2-home",
        "the-road-2-home",
    ]


def test_direct_artist_account_match_returns_before_catalog_probe():
    from music_app.services import cover_provider_bandcamp as bandcamp

    html_by_url = {
        "https://testartist.bandcamp.com/album/test-album": """
            <meta property="og:title" content="Test Album | Test Artist">
            <meta property="og:description" content="Test Album by Test Artist">
            <meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">
            released January 1, 2001
        """,
    }
    events: list[dict[str, object]] = []
    calls: list[str] = []

    candidates = bandcamp.search_bandcamp_cover_candidates(
        "Test Artist",
        "Test Album",
        None,
        2001,
        "AlbumHavenTests/1.0",
        http_get_text=lambda url, *args, **kwargs: calls.append(url) or html_by_url.get(url),
        match_score=lambda **kwargs: 0.93,
        similarity=lambda left, right: 1.0 if left and right else 0.0,
        normalize=cover_provider_matching.normalize,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=_probe_from_matches,
        dedupe_candidates=lambda items: items,
        fetch_musicbrainz_bandcamp_context=lambda *args, **kwargs: {
            "artists": ["Test Artist"],
            "labels": ["Test Label"],
            "artist_account_urls": [],
            "label_account_urls": [],
        },
        log_event=lambda config, logger, action, **fields: events.append({"action": action, **fields}),
        logger=_logger(),
    )

    assert "https://testartist.bandcamp.com/music" not in calls
    assert "https://testartist.bandcamp.com/album/test-album" in calls
    assert candidates[0].url == "https://f4.bcbits.com/img/a123_10.jpg"
    assert candidates[0].debug_payload["variant"] == "direct-account"
    assert candidates[0].debug_payload["album_url"] == "https://testartist.bandcamp.com/album/test-album"
    assert not any(event["action"] == "Bandcamp account catalog probed" for event in events)
    assert any(event["action"] == "Bandcamp account album matched" for event in events)


def test_artist_plural_and_missing_album_article_find_bandcamp_account():
    from music_app.services import cover_provider_bandcamp as bandcamp

    html_by_url = {
        "https://flamingrow.bandcamp.com/": (
            '<a href="/album/the-pure-shine">The Pure Shine</a>'
        ),
        "https://flamingrow.bandcamp.com/artists": "<html></html>",
        "https://flamingrow.bandcamp.com/album/the-pure-shine": """
            <meta property="og:title" content="The Pure Shine | Flaming Row">
            <meta property="og:description" content="The Pure Shine by Flaming Row">
            <meta property="og:image" content="https://f4.bcbits.com/img/a987_5.jpg">
            released December 10, 2019
        """,
    }
    calls: list[str] = []

    candidates = bandcamp.search_bandcamp_cover_candidates(
        "Flaming Rows",
        "Pure Shine",
        None,
        2019,
        "AlbumHavenTests/1.0",
        http_get_text=lambda url, *args, **kwargs: calls.append(url) or html_by_url.get(url),
        match_score=cover_provider_matching.match_score,
        similarity=cover_provider_matching.similarity,
        normalize=cover_provider_matching.normalize,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=_probe_from_matches,
        dedupe_candidates=lambda items: items,
        fetch_musicbrainz_bandcamp_context=lambda *args, **kwargs: {
            "artists": [],
            "labels": [],
            "artist_account_urls": [],
            "label_account_urls": [],
        },
        log_event=None,
        logger=_logger(),
    )

    assert "https://flamingrow.bandcamp.com/" not in calls
    assert "https://flamingrow.bandcamp.com/album/the-pure-shine" in calls
    assert len(candidates) == 1
    assert candidates[0].matched_artist == "Flaming Row"
    assert candidates[0].matched_album == "The Pure Shine"


def test_bandcamp_direct_and_label_accounts_do_not_use_plural_escape_for_other_artists():
    from music_app.services import cover_provider_bandcamp as bandcamp

    album_html = """
        <meta property="og:title" content="The Album | The Signal">
        <meta property="og:description" content="The Album by The Signal">
        <meta property="og:image" content="https://f4.bcbits.com/img/a555_5.jpg">
        released January 1, 2001
    """

    for album_url, context in (
        (
            "https://thesignals.bandcamp.com/album/the-album",
            {
                "artists": [],
                "labels": [],
                "artist_account_urls": [],
                "label_account_urls": [],
            },
        ),
        (
            "https://testlabel.bandcamp.com/album/the-album",
            {
                "artists": [],
                "labels": ["Test Label"],
                "artist_account_urls": [],
                "label_account_urls": ["https://testlabel.bandcamp.com/"],
            },
        ),
    ):
        candidates = bandcamp.search_bandcamp_cover_candidates(
            "The Signals",
            "The Album",
            None,
            2001,
            "AlbumHavenTests/1.0",
            http_get_text=lambda url, *_args, **_kwargs: (
                album_html if url == album_url else None
            ),
            match_score=cover_provider_matching.match_score,
            similarity=lambda _target, _candidate: 0.99,
            normalize=cover_provider_matching.normalize,
            parse_year=cover_provider_matching.parse_year,
            extract_og_image=cover_provider_fallback_web.extract_og_image,
            extract_meta_content=cover_provider_apple.extract_apple_meta_content,
            probe_match_candidates=_probe_from_matches,
            dedupe_candidates=lambda items: items,
            fetch_musicbrainz_bandcamp_context=lambda *_args, **_kwargs: context,
            log_event=None,
            logger=_logger(),
        )

        assert candidates == [], album_url


def test_musicbrainz_label_account_finds_morse_portnoy_george_without_catalog_crawl():
    from music_app.services import cover_provider_bandcamp as bandcamp

    album_url = "https://insideoutmusic.bandcamp.com/album/cover-to-cover"
    calls: list[str] = []
    html_by_url = {
        album_url: """
            <meta property="og:title" content="Cover To Cover | Morse/Portnoy/George">
            <meta property="og:description" content="Cover To Cover by Morse/Portnoy/George">
            <meta property="og:image" content="https://f4.bcbits.com/img/a193_5.jpg">
            released July 24, 2020
        """,
    }

    candidates = bandcamp.search_bandcamp_cover_candidates(
        "Morse, Portnoy & George",
        "Cover To Cover",
        None,
        2006,
        "AlbumHavenTests/1.0",
        http_get_text=lambda url, *args, **kwargs: calls.append(url) or html_by_url.get(url),
        match_score=cover_provider_matching.match_score,
        similarity=cover_provider_matching.similarity,
        normalize=cover_provider_matching.normalize,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=_probe_from_matches,
        dedupe_candidates=lambda items: items,
        fetch_musicbrainz_bandcamp_context=lambda *args, **kwargs: {
            "artists": ["Morse Portnoy George"],
            "labels": ["Inside Out Music"],
            "artist_account_urls": [],
            "label_account_urls": ["https://insideoutmusic.bandcamp.com/"],
        },
        log_event=None,
        logger=_logger(),
    )

    assert [candidate.debug_payload["album_url"] for candidate in candidates] == [album_url]
    assert album_url in calls
    assert "https://insideoutmusic.bandcamp.com/" not in calls
    assert "https://insideoutmusic.bandcamp.com/artists" not in calls
    assert all("unrelated" not in url for url in calls)


def test_direct_bandcamp_discovery_does_not_wait_for_musicbrainz_context():
    from music_app.services import cover_provider_bandcamp as bandcamp

    context_started = Event()
    release_context = Event()
    album_url = "https://flamingrow.bandcamp.com/album/the-pure-shine"

    def fetch_context(*_args, **_kwargs):
        context_started.set()
        release_context.wait(2)
        return {
            "artists": [],
            "labels": [],
            "artist_account_urls": [],
            "label_account_urls": [],
        }

    def http_get_text(url, *_args, **_kwargs):
        if url != album_url:
            return None
        return """
            <meta property="og:title" content="The Pure Shine | Flaming Row">
            <meta property="og:description" content="The Pure Shine by Flaming Row">
            <meta property="og:image" content="https://f4.bcbits.com/img/a987_5.jpg">
            released December 10, 2019
        """

    started_at = time.perf_counter()
    try:
        candidates = bandcamp.search_bandcamp_cover_candidates(
            "Flaming Rows",
            "Pure Shine",
            None,
            2019,
            "AlbumHavenTests/1.0",
            http_get_text=http_get_text,
            match_score=cover_provider_matching.match_score,
            similarity=cover_provider_matching.similarity,
            normalize=cover_provider_matching.normalize,
            parse_year=cover_provider_matching.parse_year,
            extract_og_image=cover_provider_fallback_web.extract_og_image,
            extract_meta_content=cover_provider_apple.extract_apple_meta_content,
            probe_match_candidates=_probe_from_matches,
            dedupe_candidates=lambda items: items,
            fetch_musicbrainz_bandcamp_context=fetch_context,
            log_event=None,
            logger=_logger(),
        )
        elapsed_seconds = time.perf_counter() - started_at
    finally:
        release_context.set()

    assert context_started.is_set()
    assert elapsed_seconds < 0.5
    assert [candidate.debug_payload["album_url"] for candidate in candidates] == [album_url]


def test_direct_bandcamp_match_does_not_wait_for_blocked_musicbrainz_linked_probe():
    from music_app.services import cover_provider_bandcamp as bandcamp

    linked_probe_started = Event()
    release_linked_probe = Event()
    search_done = Event()
    direct_album_url = "https://raceartist.bandcamp.com/album/race-album"
    linked_album_url = "https://slowlabel.bandcamp.com/album/race-album"
    results: list[list[CoverCandidate]] = []
    errors: list[BaseException] = []

    def fetch_context(*_args, **_kwargs):
        return {
            "artists": ["Race Artist"],
            "labels": ["Slow Label"],
            "artist_account_urls": [],
            "label_account_urls": ["https://slowlabel.bandcamp.com"],
        }

    def http_get_text(url, *_args, **_kwargs):
        if url == linked_album_url:
            linked_probe_started.set()
            release_linked_probe.wait(2)
            return None
        if url == direct_album_url:
            assert linked_probe_started.wait(0.5)
            return """
                <meta property="og:title" content="Race Album | Race Artist">
                <meta property="og:description" content="Race Album by Race Artist">
                <meta property="og:image" content="https://f4.bcbits.com/img/a2468_5.jpg">
                released January 1, 2001
            """
        return None

    def run_search() -> None:
        try:
            results.append(
                bandcamp.search_bandcamp_cover_candidates(
                    "Race Artist",
                    "Race Album",
                    None,
                    2001,
                    "AlbumHavenTests/1.0",
                    http_get_text=http_get_text,
                    match_score=cover_provider_matching.match_score,
                    similarity=cover_provider_matching.similarity,
                    normalize=cover_provider_matching.normalize,
                    parse_year=cover_provider_matching.parse_year,
                    extract_og_image=cover_provider_fallback_web.extract_og_image,
                    extract_meta_content=cover_provider_apple.extract_apple_meta_content,
                    probe_match_candidates=_probe_from_matches,
                    dedupe_candidates=lambda items: items,
                    fetch_musicbrainz_bandcamp_context=fetch_context,
                    log_event=None,
                    logger=_logger(),
                )
            )
        except BaseException as exc:
            errors.append(exc)
        finally:
            search_done.set()

    search_thread = Thread(target=run_search, daemon=True)
    search_thread.start()
    try:
        assert linked_probe_started.wait(0.5)
        assert search_done.wait(0.5), (
            "Bandcamp search blocked on a MusicBrainz-linked account after its parallel direct account matched"
        )
    finally:
        release_linked_probe.set()
        search_thread.join(2)

    assert not errors
    assert len(results) == 1
    assert [candidate.debug_payload["album_url"] for candidate in results[0]] == [direct_album_url]


def test_bandcamp_search_observes_cancellation_while_discovery_futures_are_blocked():
    from music_app.services import cover_provider_bandcamp as bandcamp

    musicbrainz_started = Event()
    direct_probe_started = Event()
    release_discovery = Event()
    cancel_search = Event()
    search_done = Event()
    results: list[list[CoverCandidate]] = []
    errors: list[BaseException] = []

    def fetch_context(*_args, **_kwargs):
        musicbrainz_started.set()
        release_discovery.wait(2)
        return {
            "artists": [],
            "labels": [],
            "artist_account_urls": [],
            "label_account_urls": [],
        }

    def http_get_text(_url, *_args, **_kwargs):
        direct_probe_started.set()
        release_discovery.wait(2)
        return None

    def run_search() -> None:
        try:
            results.append(
                bandcamp.search_bandcamp_cover_candidates(
                    "Blocked Artist",
                    "Blocked Album",
                    None,
                    2001,
                    "AlbumHavenTests/1.0",
                    http_get_text=http_get_text,
                    match_score=cover_provider_matching.match_score,
                    similarity=cover_provider_matching.similarity,
                    normalize=cover_provider_matching.normalize,
                    parse_year=cover_provider_matching.parse_year,
                    extract_og_image=cover_provider_fallback_web.extract_og_image,
                    extract_meta_content=cover_provider_apple.extract_apple_meta_content,
                    probe_match_candidates=_probe_from_matches,
                    dedupe_candidates=lambda items: items,
                    fetch_musicbrainz_bandcamp_context=fetch_context,
                    should_cancel=cancel_search.is_set,
                    log_event=None,
                    logger=_logger(),
                )
            )
        except BaseException as exc:
            errors.append(exc)
        finally:
            search_done.set()

    search_thread = Thread(target=run_search, daemon=True)
    search_thread.start()
    try:
        assert musicbrainz_started.wait(0.5)
        assert direct_probe_started.wait(0.5)

        cancel_search.set()

        assert search_done.wait(0.5), "Bandcamp search ignored cancellation while discovery futures were blocked"
    finally:
        release_discovery.set()
        search_thread.join(2)

    assert not errors
    assert results == [[]]


def test_musicbrainz_failure_does_not_suppress_direct_bandcamp_match():
    from music_app.services import cover_provider_bandcamp as bandcamp

    direct_probe_started = Event()
    album_url = "https://flamingrow.bandcamp.com/album/the-pure-shine"

    def fail_context(*_args, **_kwargs):
        assert direct_probe_started.wait(0.5)
        raise RuntimeError("MusicBrainz unavailable")

    def http_get_text(url, *_args, **_kwargs):
        if url != album_url:
            return None
        direct_probe_started.set()
        time.sleep(0.02)
        return """
            <meta property="og:title" content="The Pure Shine | Flaming Row">
            <meta property="og:description" content="The Pure Shine by Flaming Row">
            <meta property="og:image" content="https://f4.bcbits.com/img/a987_5.jpg">
            released December 10, 2019
        """

    candidates = bandcamp.search_bandcamp_cover_candidates(
        "Flaming Rows",
        "Pure Shine",
        None,
        2019,
        "AlbumHavenTests/1.0",
        http_get_text=http_get_text,
        match_score=cover_provider_matching.match_score,
        similarity=cover_provider_matching.similarity,
        normalize=cover_provider_matching.normalize,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=_probe_from_matches,
        dedupe_candidates=lambda items: items,
        fetch_musicbrainz_bandcamp_context=fail_context,
        log_event=None,
        logger=_logger(),
    )

    assert [candidate.debug_payload["album_url"] for candidate in candidates] == [album_url]


def test_rejection_paths_skip_bad_bandcamp_account_album_pages():
    from music_app.services import cover_provider_bandcamp as bandcamp

    html_by_url = {
        "https://testartist.bandcamp.com/music": _list_page(("/album/wrong-album", "Wrong"), ("/album/test-album", "Test Album")),
        "https://testartist.bandcamp.com/album/wrong-album": """
            <meta property="og:title" content="Wrong Album | Other Artist">
            <meta property="og:description" content="Wrong Album by Other Artist">
        """,
        "https://testartist.bandcamp.com/album/test-album": """
            <meta property="og:title" content="Test Album | Other Artist">
            <meta property="og:description" content="Test Album by Other Artist">
        """,
        "https://testlabel.bandcamp.com/music": _list_page(("/album/test-album", "Test Album", "Test Artist")),
        "https://testlabel.bandcamp.com/album/test-album": """
            <meta property="og:title" content="Test Album | Test Artist">
            <meta property="og:description" content="Test Album by Test Artist">
            <meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">
        """,
    }
    events: list[dict[str, object]] = []

    candidates = bandcamp.search_bandcamp_cover_candidates(
        "Test Artist",
        "Test Album",
        None,
        None,
        "AlbumHavenTests/1.0",
        http_get_text=lambda url, *args, **kwargs: html_by_url.get(url),
        match_score=lambda **_kwargs: 0.0,
        similarity=lambda left, right: 0.2,
        normalize=cover_provider_matching.normalize,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=_probe_from_matches,
        dedupe_candidates=lambda items: items,
        fetch_musicbrainz_bandcamp_context=lambda *args, **kwargs: {
            "artists": ["Test Artist"],
            "labels": ["Test Label"],
            "artist_account_urls": [],
            "label_account_urls": [],
        },
        log_event=lambda config, logger, action, **fields: events.append({"action": action, **fields}),
        logger=_logger(),
    )

    assert candidates == []
    rejection_reasons = {
        str(event.get("reason"))
        for event in events
        if event.get("action") == "Bandcamp account album rejected"
    }
    assert rejection_reasons == {"album_slug_mismatch", "listed_artist_mismatch", "match_score_non_positive"}
    assert any(event["action"] == "Bandcamp direct account guesses exhausted" for event in events)


def test_direct_album_slug_does_not_override_rejected_artist_identity():
    from music_app.services import cover_provider_bandcamp as bandcamp

    html_by_url = {
        "https://metallica.bandcamp.com/": "<html></html>",
        "https://metallica.bandcamp.com/artists": "<html></html>",
        "https://metallica.bandcamp.com/album/kill-em-all": """
            <meta property="og:title" content="Kill 'Em All | Metallica Orchestra">
            <meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">
            released July 25, 1983
        """,
    }

    candidates = bandcamp.search_bandcamp_cover_candidates(
        "Metallica",
        "Kill 'Em All",
        None,
        1983,
        "AlbumHavenTests/1.0",
        http_get_text=lambda url, *args, **kwargs: html_by_url.get(url),
        match_score=cover_provider_matching.match_score,
        similarity=cover_provider_matching.similarity,
        normalize=cover_provider_matching.normalize,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=_probe_from_matches,
        dedupe_candidates=lambda items: items,
        fetch_musicbrainz_bandcamp_context=lambda *args, **kwargs: {
            "artists": [],
            "labels": [],
            "artist_account_urls": [],
            "label_account_urls": [],
        },
        log_event=None,
        logger=_logger(),
    )

    assert candidates == []


def test_manual_pasted_bandcamp_album_url_expands_to_candidate():
    from music_app.services import cover_provider_bandcamp as bandcamp

    candidates = bandcamp.expand_bandcamp_album_url_candidates(
        "https://testartist.bandcamp.com/album/test-album?from=search",
        target_artist="Test Artist",
        target_album="Test Album",
        target_edition=None,
        target_year=2001,
        user_agent="AlbumHavenTests/1.0",
        http_get_text=lambda url, *args, **kwargs: """
            <meta property="og:title" content="Test Album | Bandcamp">
            <meta property="og:description" content="Test Album by Test Artist. Released 2001.">
            <meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">
        """,
        match_score=lambda **kwargs: 0.91,
        parse_year=cover_provider_matching.parse_year,
        extract_og_image=cover_provider_fallback_web.extract_og_image,
        extract_meta_content=cover_provider_apple.extract_apple_meta_content,
        probe_match_candidates=_probe_from_matches,
    )

    assert len(candidates) == 1
    assert candidates[0].url == "https://f4.bcbits.com/img/a123_10.jpg"
    assert candidates[0].debug_payload["query_mode"] == "manual-url"
    assert candidates[0].debug_payload["variant"] == "manual-url"
    assert candidates[0].debug_payload["album_url"] == "https://testartist.bandcamp.com/album/test-album?from=search"


_BAND_PAGE = "https://examplestrings.bandcamp.com"


def _album_link(slug: str, title: str) -> str:
    return f'<a href="/album/{slug}"><div class="art"></div><p class="title">{title}</p></a>'


def _album_page(title: str, artist: str = "Example Strings", year: int = 2010) -> str:
    return (
        f'<meta property="og:title" content="{title} | {artist}">'
        f'<meta property="og:description" content="{title} by {artist}">'
        '<meta property="og:image" content="https://f4.bcbits.com/img/a123_5.jpg">'
        f"released January 1, {year}"
    )


_EIGHT_ALBUMS = "".join(_album_link(f"record-{word}", f"Record {word.title()}") for word in (
    "one", "two", "three", "four", "five", "six", "seven", "eight",
))


def _search_known_account(pages, album="Harbour Lights", *, edition=None, label=False, account_albums=None, on_request=None, **options):
    """The automatic lookup with one account MusicBrainz links; returns its candidate and the addresses requested."""
    from music_app.services import cover_provider_bandcamp as bandcamp
    from music_app.services.cover_provider_deadline import automatic_cover_budget

    requested = []

    def get_text(url, *_args, **_kwargs):
        requested.append(url.removeprefix(_BAND_PAGE))
        if on_request is not None:
            on_request(requested[-1])
        return pages.get(requested[-1])

    def select(**kwargs):
        return next(iter(_probe_from_matches(**kwargs)), None)

    accounts = {"label_account_urls" if label else "artist_account_urls": [f"{_BAND_PAGE}/"]}
    with automatic_cover_budget(5.0):
        candidate = bandcamp.search_bandcamp_cover(
            "Example Strings", album, edition, 2010, "AlbumHavenTests/1.0",
            http_get_text=get_text,
            match_score=cover_provider_matching.match_score,
            similarity=cover_provider_matching.similarity,
            normalize=cover_provider_matching.normalize,
            parse_year=cover_provider_matching.parse_year,
            extract_og_image=cover_provider_fallback_web.extract_og_image,
            extract_meta_content=cover_provider_apple.extract_apple_meta_content,
            probe_match_candidates=_probe_from_matches,
            select_largest_candidate=select,
            fetch_musicbrainz_bandcamp_context=lambda *_args, **_kwargs: accounts,
            canonical_album_title=cover_provider_matching.canonical_album_title,
            account_albums=account_albums,
            log_event=None,
            logger=_logger(),
            **options,
        )
    return candidate, requested


def test_a_known_account_without_the_album_costs_one_request():
    candidate, requested = _search_known_account({"/music": _EIGHT_ALBUMS})
    assert candidate is None
    assert requested == ["/music"]


@pytest.mark.parametrize("slug, listed", [("harbour-lights", "Harbour Lights"), ("album-9", "Harbour Lights")])
def test_a_known_account_with_the_album_costs_two_requests(slug, listed):
    candidate, requested = _search_known_account({
        "/music": _EIGHT_ALBUMS + _album_link(slug, listed) + _album_link("harbour-lights-tour", "Harbour Lights Tour"),
        f"/album/{slug}": _album_page("Harbour Lights"),
    })
    assert candidate.matched_album == "Harbour Lights"
    assert requested == ["/music", f"/album/{slug}"]


def test_a_title_without_latin_letters_is_chosen_by_its_listed_title():
    candidate, requested = _search_known_account({
        "/music": _EIGHT_ALBUMS + _album_link("--7", "Гавань"), "/album/--7": _album_page("Гавань"),
    }, album="Гавань")
    assert candidate is not None
    assert requested == ["/music", "/album/--7"]


@pytest.mark.parametrize("label, roster_link, asks_roster", [
    (True, "", True), (False, '<a href="/artists">artists</a>', True), (False, "", False),
])
def test_the_roster_is_asked_only_where_one_can_exist(label, roster_link, asks_roster):
    candidate, requested = _search_known_account({
        "/music": roster_link + _album_link("harbour-lights", "Harbour Lights"),
        "/artists": '<li><a href="/x">Example Strings</a></li>',
        "/album/harbour-lights": _album_page("Harbour Lights"),
    }, label=label)
    assert candidate is not None
    assert ("/artists" in requested) is asks_roster


def test_an_accounts_page_is_read_once_for_all_its_albums_in_a_run():
    titles = {"harbour-lights": "Harbour Lights", "winter-roads": "Winter Roads", "paper-boats": "Paper Boats"}
    pages = {"/music": "".join(_album_link(slug, title) for slug, title in titles.items())}
    pages |= {f"/album/{slug}": _album_page(title) for slug, title in titles.items()}
    account_albums, requested = {}, []
    for title in titles.values():
        candidate, requests = _search_known_account(pages, album=title, account_albums=account_albums)
        assert candidate.matched_album == title
        requested += requests
    assert requested == ["/music", *(f"/album/{slug}" for slug in titles)]


def test_the_album_list_keeps_every_address_and_the_title_its_link_shows():
    from music_app.services import cover_provider_bandcamp as bandcamp

    page = (
        '<link rel="next" href="/album/first">'
        '<a href="/album/second"><img src="x.jpg"></a>'
        '<a href="/album/second?from=grid"><p class="title">Second &amp; Last<br>'
        '<span class="artist-override">Someone Else</span></p></a>'
        '<a href="https://label.bandcamp.com/album/third">Third</a>'
    )
    assert bandcamp._extract_bandcamp_albums_from_account_html(page, _BAND_PAGE) == {
        f"{_BAND_PAGE}/album/first": "",
        f"{_BAND_PAGE}/album/second": "Second & Last",
        "https://label.bandcamp.com/album/third": "Third",
    }


def test_the_accounts_kept_for_a_run_are_bounded(monkeypatch):
    from music_app.services import cover_provider_bandcamp as bandcamp

    monkeypatch.setattr(bandcamp, "_MAX_ACCOUNTS_KEPT", 2)
    account_albums = {"https://a.example": ({}, False), "https://b.example": ({}, False)}
    _search_known_account({"/music": _EIGHT_ALBUMS}, account_albums=account_albums)
    assert list(account_albums) == ["https://b.example", _BAND_PAGE]


@pytest.mark.parametrize("ending", ["time", "failure"])
def test_a_found_cover_survives_the_end_of_the_search(ending):
    from music_app.services.cover_provider_deadline import AutomaticCoverSearchFailed

    ended = Event()

    def on_request(path):
        if path == "/album/harbour-lights-ii":
            ended.set()
            if ending == "failure":
                raise AutomaticCoverSearchFailed()
            time.sleep(0.3)

    # The first page is a fit but not the exact title, so the search goes on to the second.
    candidate, requested = _search_known_account({
        "/music": _album_link("harbour-lights-deluxe", "Harbour Lights Deluxe") + _album_link("harbour-lights-ii", "Harbour Lights II"),
        "/album/harbour-lights-deluxe": _album_page("Harbour Lights Deluxe"),
        "/album/harbour-lights-ii": _album_page("Harbour Lights II"),
    }, on_request=on_request, should_cancel=(ended.is_set if ending == "time" else None))
    assert ended.is_set()
    assert candidate.matched_album == "Harbour Lights Deluxe"


def test_a_refused_account_page_is_a_failed_search():
    from music_app.services.cover_provider_deadline import AutomaticCoverSearchFailed

    with pytest.raises(AutomaticCoverSearchFailed):
        _search_known_account({"/music": "<title>Client Challenge</title>"})


def test_a_page_under_the_bare_title_counts_only_when_asked_for():
    pages = {
        "/music": _EIGHT_ALBUMS + _album_link("harbour-lights", "Harbour Lights"),
        "/album/harbour-lights": _album_page("Harbour Lights"),
    }
    # A note the title rule does not pass over: with "Limited ... Edition" the listed name alone is taken for the album's.
    title = "Harbour Lights [Digipack]"
    candidate, requested = _search_known_account(
        pages, album=title, bare_album="Harbour Lights", bare_match_score=cover_provider_matching.bare_title_match_score,
    )
    assert candidate.matched_album == "Harbour Lights"
    assert requested == ["/music", "/album/harbour-lights"]
    assert _search_known_account(pages, album=title) == (None, ["/music"])


@pytest.mark.parametrize("listed, found", [
    (["Harbour Lights"], "Harbour Lights"),
    (["Harbour Lights", "Harbour Lights (2011 Remaster)"], "Harbour Lights (2011 Remaster)"),
    (["Harbour Lights (2011 Remaster)", "Harbour Lights"], "Harbour Lights (2011 Remaster)"),
])
def test_a_page_of_the_plain_album_counts_when_no_page_has_the_tagged_edition(listed, found):
    slugs = {"Harbour Lights": "harbour-lights", "Harbour Lights (2011 Remaster)": "harbour-lights-2011-remaster"}
    pages = {"/music": "".join(_album_link(slugs[title], title) for title in listed)}
    pages.update({f"/album/{slugs[title]}": _album_page(title) for title in listed})
    candidate, requested = _search_known_account(
        pages, edition="2011 Remaster", bare_album="Harbour Lights",
        bare_match_score=cover_provider_matching.bare_title_match_score,
    )
    assert candidate.matched_album == found
    assert len(requested) == len(set(requested)) <= 3


@pytest.mark.parametrize("edition, album", [(None, "Harbour Lights [Limited Digipack Edition]"), ("Digipack", "Harbour Lights")])
def test_a_manual_lookup_takes_the_bare_title_from_the_accounts_own_list(monkeypatch, album, edition):
    from music_app.services import cover_provider_registry, cover_provider_runtime

    home = "https://examplestring.bandcamp.com"
    pages = {
        f"{home}/music": _EIGHT_ALBUMS + _album_link("harbour-lights", "Harbour Lights"),
        f"{home}/album/harbour-lights": _album_page("Harbour Lights", artist="Example String"),
    }
    requested = []

    def get_text(url, *_args, **_kwargs):
        requested.append(url)
        return pages.get(url)

    monkeypatch.setattr(cover_provider_runtime, "http_get_text", get_text)
    monkeypatch.setattr(cover_provider_runtime, "fetch_musicbrainz_bandcamp_context", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(cover_provider_runtime, "probe_match_candidates", _probe_from_matches)
    matches = cover_provider_registry.CoverLookupProviderRegistry().search_bandcamp_matches(
        cover_provider_registry.CoverLookupProviderQuery(
            artist="Example String", album=album, edition=edition, year=2010, user_agent="AlbumHavenTests/1.0",
        ),
    )
    assert len(matches) == 1
    # One page more than before: the page of the album its own list shows.
    assert requested.count(f"{home}/music") == requested.count(f"{home}/album/harbour-lights") == 1
