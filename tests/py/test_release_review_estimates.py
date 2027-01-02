"""A rating for reviews that print none: a word or two that stand in the review, and never an unasked request."""
from __future__ import annotations

import json
import logging
from datetime import date
from types import SimpleNamespace

import pytest

from music_app.services import release_refresh, release_review_estimates as estimates

REVIEW = ("The band returns after six years with nine songs. " * 12) + "In the end this is a truly majestic record, and I’m glad."


class _Claude:
    """Stands in for the service: gives one answer and keeps what it was asked."""

    def __init__(self, answer, stop_reason="end_turn"):
        self.asked, self._answer, self._stop = [], answer, stop_reason
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **request):
        self.asked.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        text = self._answer if isinstance(self._answer, str) else json.dumps(self._answer)
        return SimpleNamespace(stop_reason=self._stop, content=[
            SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)])


def test_the_verdict_is_a_word_or_two_of_the_review_with_a_score():
    claude = _Claude({"words": "truly majestic", "score": 92})
    assert estimates.estimated_rating(claude, "Airbag", "The Century of the Self", REVIEW) == ("Truly majestic", 92)
    [request] = claude.asked
    assert "Airbag" in request["messages"][0]["content"] and "truly majestic record" in request["messages"][0]["content"]


@pytest.mark.parametrize("answer", [
    {"words": "a masterpiece", "score": 95},  # not said in the review
    {"words": "majestic", "score": None},
    {"words": "", "score": 60},
    {"words": "majestic", "score": 101},
    {"words": "jest", "score": 50},  # part of a word
    {"words": "this is a truly majestic record", "score": 90},  # a sentence, not a word or two
    "not json",
    "[]",
])
def test_an_answer_the_review_does_not_bear_out_is_no_rating(answer):
    assert estimates.estimated_rating(_Claude(answer), "A", "B", REVIEW) is None


def test_a_declined_or_cut_off_answer_is_no_rating():
    for reason in ("refusal", "max_tokens", "schema_enforcement_failed"):
        assert estimates.estimated_rating(_Claude({"words": "majestic", "score": 90}, reason), "A", "B", REVIEW) is None


def test_words_are_found_whatever_the_apostrophe_and_case():
    assert estimates.stated_estimate({"words": "I'm GLAD", "score": 80}, REVIEW) == ("I'm GLAD", 80)
    assert estimates.stated_estimate({"words": "настоящий шедевр", "score": 97}, "Это Настоящий  шедевр!") == ("Настоящий шедевр", 97)


def test_a_page_without_a_review_is_not_asked_about_and_a_long_one_is_shortened():
    claude = _Claude({"words": "majestic", "score": 90})
    assert estimates.estimated_rating(claude, "A", "B", "Page not found") is None and claude.asked == []
    assert estimates.estimated_rating(claude, "A", "B", "word " * 40_000 + "majestic") == ("Majestic", 90)
    assert len(claude.asked[0]["messages"][0]["content"]) < 13_000


class _Catalog:
    """Two reviews without a rating; everything else of the daily read has nothing to do."""

    def __init__(self):
        self.saved, self.steps = {}, {}

    def reviews_to_estimate(self, rated_on_page, limit, never):
        assert limit == release_refresh.REVIEW_ESTIMATES_PER_RUN and "feed:NME Album Reviews" in rated_on_page
        # Nothing of The Guardian's is sent to Claude (owner, 2027-01-01).
        assert "feed:The Guardian Album Reviews" in never
        return [{"id": 1, "url": "https://gone.example/a", "site_id": None, "artist": "A", "title": "One"},
                {"id": 2, "url": "https://site.example/b", "site_id": None, "artist": "B", "title": "Two"}]

    def save_estimate(self, review_id, estimate): self.saved[review_id] = estimate
    def record_refresh(self, name, **state): self.steps[name] = state["status"]
    near_artists = SimpleNamespace(near=lambda _names: set(), mark_listed=lambda: 0)
    def __getattr__(self, _name): return lambda *_args, **_kwargs: []


def _run(monkeypatch, claude, key="test-key"):
    catalog = _Catalog()

    def fetch_text(url, *_args, **_kwargs):
        if url == "https://site.example/b":
            return f"<article><p>{REVIEW}</p></article>"
        raise release_refresh.SourceRefused("no")

    monkeypatch.setattr(release_refresh, "estimates_client", lambda _key: claude)
    release_refresh.refresh_releases(
        {"ALBUM_HAVEN_ANTHROPIC_API_KEY": key}, logger=logging.getLogger("test"), checkpoint=lambda: None, progress=lambda **_state: None, catalog=catalog,
        fetch=lambda *_args, **_kwargs: {}, fetch_text=fetch_text, today=date(2026, 12, 29), pause=lambda _seconds: None)
    return catalog


def test_the_daily_read_rates_what_it_can_and_a_site_that_refuses_stops_nothing(monkeypatch):
    catalog = _run(monkeypatch, _Claude({"words": "majestic", "score": 90}))
    assert catalog.saved == {1: None, 2: ("Majestic", 90)} and catalog.steps["review-estimates"] == "ok"


def test_when_the_service_fails_the_review_is_asked_about_again_later(monkeypatch):
    catalog = _run(monkeypatch, _Claude(RuntimeError("no credit")))
    assert 2 not in catalog.saved and catalog.steps["review-estimates"] == "failed"


def test_without_a_key_the_daily_read_asks_nothing(monkeypatch):
    catalog = _run(monkeypatch, _Claude({"words": "majestic", "score": 90}), key=" ")
    assert catalog.saved == {} and "review-estimates" not in catalog.steps
