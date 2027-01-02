"""Ratings read from review pages, their common scale, the older reviews of the archives, and album facts and covers."""
from __future__ import annotations

import io
import json
import urllib.error
from datetime import date
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services import release_album_facts, release_review_archives
from music_app.services.release_album_facts import SourceBusy, album_facts, find_covers, larger_picture
from music_app.services.release_review_archives import ARCHIVES, PAGES_PER_RUN, read_archives
from music_app.services.release_review_pages import page_picture, page_verdict, pitchfork_reviews, scale_rating, verdict_score
from music_app.services.release_reviews import Review, filed_subject

TODAY = date(2026, 12, 29)


@pytest.mark.parametrize(("verdict", "score"), [
    ("8 / 10", 80), ("4.5 / 5", 90), ("77/100", 77), ("3,5/5", 70), ("★★★★☆", 80), ("Excellent!", 90), ("Very Good", 70),
    ("Highly recommended", 90), ("Настоятельно рекомендую", 95), ("Not recommended", None), ("11 / 10", None), ("", None),
    ("An album about the sea", None),
])
def test_every_sites_rating_lands_on_one_scale(verdict, score):
    assert verdict_score(verdict) == score


@pytest.mark.parametrize(("site", "verdict", "printed"), [
    ("Angry Metal Guy", "Good!", "3.0 / 5"), ("Angry Metal Guy", "Very Good", "3.5 / 5"), ("Angry Metal Guy", "Iconic", "5.0 / 5"),
    ("Angry Metal Guy", "Disappointing", "2.0 / 5"), ("Angry Metal Guy", "4.0 / 5", "4.0 / 5"),
    ("Angry Metal Guy", "Very Good…", "3.5 / 5"), ("Angry Metal Guy", "Iconic! 1", "5.0 / 5"),
    ("Angry Metal Guy", "Consensus: Great!! 3", "4.0 / 5"), ("Angry Metal Guy", "Good 45", "Good 45"),
    ("Angry Metal Guy", "Recommended", "Recommended"), ("Angry Metal Guy", "", ""), ("Clash", "Good!", "Good!"),
])
def test_a_sites_own_scale_word_is_printed_as_its_number(site, verdict, printed):
    assert scale_rating(site, verdict) == printed
    assert verdict_score(printed) == verdict_score(verdict)


@pytest.mark.parametrize(("page", "verdict"), [
    ('<div aria-label="Rated 4 out of 5"></div>', "4 / 5"),
    ('{"musicRating":{"isBestNewMusic":false,"score":7.0}}', "7 / 10"),
    ('{"reviewRating": {"@type":"Rating","ratingValue":"8.5","bestRating":"10"}}', "8.5 / 10"),
    ("<p>Words</p><p><strong>8/10</strong></p>", "8 / 10"),
    ('<section class="article-review__stars">' + '<svg class="c-svg article-review__star--active"></svg>' * 3
     + '<svg class="c-svg "></svg>' * 2 + "</section>", "3 / 5"),
    ('<section class="article-review__stars">' + '<svg class="c-svg article-review__star--unknown"></svg>' * 5 + "</section>", ""),
    ("<p>They scored 8 out of 9 songs</p>", ""),
])
def test_a_review_page_gives_the_rating_it_prints_and_nothing_is_guessed(page, verdict):
    assert page_verdict(page) == verdict


def test_pitchforks_list_gives_artist_title_rating_and_a_changed_page_is_an_error():
    state = {"items": [{
        "url": "/reviews/albums/northlight-low-water/", "source": {"hed": "*Low Water*"}, "subHed": {"name": "Northlight"},
        "ratingValue": {"score": 8.2}, "pubDate": "2025-03-04T05:00:00Z"}, {"url": "/news/x", "source": {"hed": "News"}}]}
    [review] = pitchfork_reviews(f"<script>window.__PRELOADED_STATE__ = {json.dumps(state)};</script>")
    assert (review["artist"], review["title"], review["verdict"]) == ("Northlight", "Low Water", "8.2 / 10")
    assert review["url"] == "https://pitchfork.com/reviews/albums/northlight-low-water/"
    with pytest.raises(ValueError):
        pitchfork_reviews("<html></html>")


def test_a_headline_that_is_a_sentence_takes_its_artist_from_the_posts_categories():
    assert filed_subject("Northlight Find New Depths on ‘Low Water’", "Album Reviews\nNorthlight") == ("Northlight", "Low Water")
    assert filed_subject("The Year in Rock", "Album Reviews\nNorthlight") is None


class _Archive:
    def __init__(self, states=None):
        self.states, self.pages, self.reviews = states or {}, [], []

    def archive_states(self):
        return self.states

    def upsert_reviews(self, reviews):
        self.reviews += reviews

    def save_archive_page(self, source, *, page, found, oldest, finished, last_page=False):
        self.pages.append((source, page))
        before = self.states.get(source, {}).get("oldest")
        self.states[source] = {
            "next_page": page + 1, "finished_at": TODAY if finished else None, "last_page_reached": last_page,
            "oldest": min(filter(None, (before, oldest)), default=None), "failed_reads": 0,
        }

    def note_archive_failure(self, source):
        state = self.states.setdefault(source, {})
        state["failed_reads"] = state.get("failed_reads", 0) + 1


def _only(monkeypatch, name, read):
    monkeypatch.setattr(release_review_archives, "ARCHIVES", {name: lambda page: str(page)})
    monkeypatch.setattr(release_review_archives, "read_posts", lambda _feed, text, _today: read(int(text)))


def _review(posted):
    return Review("feed:NME Album Reviews", "NME", f"https://x.example/{posted}", "A", "B", "4 / 5", "", posted)


def test_an_archive_is_read_back_to_2025_once_and_goes_on_where_it_stopped(monkeypatch):
    pages = {1: date(2026, 5, 1), 2: date(2025, 2, 1), 3: date(2024, 12, 1)}
    _only(monkeypatch, "NME Album Reviews", lambda page: ([], {}, [_review(pages[page])]))
    catalog = _Archive({"NME Album Reviews": {"next_page": 2, "finished_at": None}})
    assert read_archives(catalog, lambda url: url, TODAY, pause=lambda: None) == 1
    assert catalog.pages == [("NME Album Reviews", 2), ("NME Album Reviews", 3)]
    assert [review.posted for review in catalog.reviews] == [date(2025, 2, 1)]
    assert read_archives(catalog, lambda _url: pytest.fail("a finished archive is not read again"), TODAY, pause=lambda: None) == 0


def test_a_run_reads_a_bounded_number_of_archive_pages(monkeypatch):
    _only(monkeypatch, "NME Album Reviews", lambda _page: ([], {}, [_review(date(2026, 5, 1))]))
    catalog = _Archive()
    read_archives(catalog, lambda url: url, TODAY, pause=lambda: None)
    assert len(catalog.pages) == PAGES_PER_RUN


@pytest.mark.parametrize(("code", "finished"), [(404, True), (503, False)])
def test_the_end_of_an_archive_is_kept_and_a_refusal_is_asked_again(monkeypatch, code, finished):
    def read(_page):
        raise urllib.error.HTTPError("u", code, "", {}, io.BytesIO())
    _only(monkeypatch, "NME Album Reviews", read)
    catalog = _Archive()
    read_archives(catalog, lambda url: url, TODAY, pause=lambda: None)
    assert catalog.pages == ([("NME Album Reviews", 1)] if finished else [])


def test_a_year_asked_for_is_read_on_from_where_the_archive_stopped(monkeypatch):
    """Owner, 2027-01-01: reviews of 2020 are found when asked for; what lies between is kept too."""
    pages = {3: date(2024, 12, 1), 4: date(2021, 6, 1), 5: date(2020, 3, 1), 6: date(2019, 12, 1)}
    _only(monkeypatch, "NME Album Reviews", lambda page: ([], {}, [_review(pages[page])]))
    catalog = _Archive({"NME Album Reviews": {"next_page": 4, "finished_at": TODAY, "oldest": date(2024, 12, 1)}})
    never = lambda _url: pytest.fail("a read archive is not read again")  # noqa: E731
    assert read_archives(catalog, never, TODAY, pause=lambda: None) == 0
    assert release_review_archives.year_progress(catalog.states, 2020) == {"year": 2020, "sites": 1, "sites_read": 0, "ready": False}
    assert read_archives(catalog, lambda url: url, TODAY, pause=lambda: None, oldest=date(2020, 1, 1)) == 2
    assert catalog.pages == [("NME Album Reviews", 4), ("NME Album Reviews", 5), ("NME Album Reviews", 6)]
    assert [review.posted for review in catalog.reviews] == [date(2021, 6, 1), date(2020, 3, 1)]
    assert release_review_archives.year_progress(catalog.states, 2020)["ready"] is True
    assert read_archives(catalog, never, TODAY, pause=lambda: None, oldest=date(2020, 1, 1)) == 0
    assert release_review_archives.year_progress(catalog.states, 2019)["ready"] is False


def test_a_site_that_keeps_failing_does_not_hold_a_year_up(monkeypatch):
    def read(_page):
        raise urllib.error.HTTPError("u", 503, "", {}, io.BytesIO())
    _only(monkeypatch, "NME Album Reviews", read)
    catalog, asked = _Archive(), []
    for _run in range(7):
        read_archives(catalog, lambda url: asked.append(url) or url, TODAY, pause=lambda: None, oldest=date(2020, 1, 1))
    assert len(asked) == 5 and catalog.pages == []
    assert release_review_archives.year_progress(catalog.states, 2020)["ready"] is True


def test_the_last_page_of_a_site_ends_it_for_every_year(monkeypatch):
    _only(monkeypatch, "NME Album Reviews", lambda _page: ([], {}, []))
    catalog = _Archive()
    read_archives(catalog, lambda url: url, TODAY, pause=lambda: None)
    assert catalog.pages == [("NME Album Reviews", 1)]
    assert release_review_archives.year_progress(catalog.states, 2005)["ready"] is True


def test_a_site_is_left_alone_after_far_more_pages_than_its_years_can_hold():
    assert release_review_archives.page_limit(date(2025, 1, 1)) == 400
    assert release_review_archives.page_limit(date(2020, 1, 1)) == 400 + 5 * 250
    assert release_review_archives.site_is_read({"next_page": 1651, "oldest": date(2022, 1, 1)}, date(2020, 1, 1))
    assert not release_review_archives.site_is_read({"next_page": 401, "oldest": date(2022, 1, 1)}, date(2020, 1, 1))


def test_every_archive_belongs_to_a_feed():
    assert set(ARCHIVES) <= {feed["name"] for feed in release_review_archives.FEEDS}


def _picture(width, height):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height)).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_a_sites_own_picture_is_the_cover_when_it_is_square_and_sharp():
    pictures = {
        "https://x.example/columnist.jpg": _picture(900, 600), "https://x.example/small-150x150.jpg": _picture(150, 150),
        "https://x.example/small.jpg": _picture(1000, 1000),
    }
    asked = []
    found = find_covers("A", "B", pictures=["https://x.example/columnist.jpg", "https://x.example/small-150x150.jpg"],
                       fetch=pictures.get, search=lambda *_names: asked.append(1))
    assert [cover["url"] for cover in found] == ["https://x.example/small.jpg"] and asked == []


@pytest.mark.parametrize(("artist", "expected"), [
    ("Northlight", "https://covers.example/n.jpg"), ("", "https://covers.example/n.jpg"), ("Someone Else", "")])
def test_without_a_good_picture_the_cover_search_answers_for_the_same_album_only(artist, expected):
    match = SimpleNamespace(url="https://covers.example/n.jpg", matched_artist=artist, matched_album="Low Water", raw_bytes=_picture(600, 600))
    found = find_covers("Northlight", "Low Water", pictures=["https://x.example/blurry.jpg"],
                        fetch=lambda _url: _picture(120, 120), search=lambda *_names: match)
    assert [cover["url"] for cover in found] == ([expected] if expected else [])


def test_the_large_picture_behind_a_thumbnail():
    assert larger_picture("https://blogger.googleusercontent.com/img/a/s72-c/x.jpg").endswith("/s1200/x.jpg")
    assert larger_picture("https://x.example/a-300x300.jpg?v=1") == "https://x.example/a.jpg?v=1"


def test_a_busy_database_is_not_taken_for_an_unknown_album(monkeypatch):
    monkeypatch.setattr(release_album_facts.musicbrainz_http, "get_json", lambda *_a, **_k: (None, {"status": "http_503"}))
    with pytest.raises(SourceBusy):
        album_facts({}, "Northlight", "Low Water")


def test_a_page_names_its_own_picture():
    page = '<head><meta content="https://site.example/cover.jpg?w=1200&amp;h=630" property="og:image"></head>'
    assert page_picture(page) == "https://site.example/cover.jpg?w=1200&h=630"
    assert page_picture('<meta property="og:image" content="http://site.example/c.jpg">') == ""
    assert page_picture("<p>No picture is named here.</p>") == ""
