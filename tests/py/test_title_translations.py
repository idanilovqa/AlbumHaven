"""Machine translations of titles (migration 0566): what is asked, what is kept, and that nothing is asked unapproved."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from music_app.services import title_translations
from music_app.services.ai_runs import AiScope, NotApproved
from music_app.services.album_research_calls import KeysPaused, NoAnswer, TryLater
from music_app.services.title_translations import (
    BATCH, KIND, TitleTranslationProcessor, read_answers, translation_request)
from music_app.services.track_songs_postgres import apply_english_titles

NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)
TITLES = [("key-1", "Glashafen"), ("key-2", "Harbour"), ("key-3", "Papierboote")]


def test_the_question_holds_the_titles_alone_and_lets_the_model_search_nothing():
    request = translation_request(["Glashafen", "C:\\Music\\Private Folder\\01 Papierboote.mp3"])
    assert (request.task, request.max_searches, request.max_pages) == (KIND, 0, 0)
    asked = json.loads(request.question)
    assert asked[0] == {"number": 1, "title": "Glashafen"}
    assert "Private Folder" not in request.question and "C:" not in request.question
    assert list(request.models) == ["claude"], "one provider's cheapest model"
    # A whole batch of the longest titles costs less than a cent to ask.
    assert translation_request(["x" * 300] * BATCH).highest_cost(request.models["claude"]) < 1


def test_each_title_is_kept_as_translated_as_english_already_or_as_unanswered():
    kept = read_answers(TITLES, {"titles": [{"number": 1, "english": "  Glass \n Harbour "}, {"number": 2, "english": "harbour"},
                                            {"number": "3", "english": "ignored: no number"}, "not an item"]})
    assert kept == [{"title_key": "key-1", "state": "translated", "english": "Glass Harbour"},
                    {"title_key": "key-2", "state": "same", "english": None},
                    {"title_key": "key-3", "state": "unanswered", "english": None}]
    assert [row["state"] for row in read_answers(TITLES[:1], {"titles": [{"number": 1, "english": None}]})] == ["same"]
    assert [row["state"] for row in read_answers(TITLES, None)] == ["unanswered"] * 3
    assert len(read_answers(TITLES[:1], {"titles": [{"number": 1, "english": "y" * 900}]})[0]["english"]) == 300


class Titles:
    def __init__(self, found):
        self.found, self.kept, self.passed = found, [], []

    def next_titles(self):
        return self.found

    def keep(self, run_id, answers, *, model, now, passed=()):
        self.kept.append((run_id, list(answers), model, now))
        self.passed += [list(passed)] if passed else []


class Calls:
    def __init__(self, outcome):
        self.outcome, self.asked = outcome, []

    def ask_providers(self, request, *, scope, can_wait):
        self.asked.append((request, scope, can_wait))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return None, self.outcome


def test_without_an_approved_run_nothing_is_asked():
    titles, calls = Titles(None), Calls(None)
    assert TitleTranslationProcessor(titles, calls).process_next(worker_id="t") == {"processed": False, "state": "idle"}
    assert calls.asked == [] and titles.kept == []


def test_a_batch_is_asked_once_under_its_run_and_its_answers_are_kept():
    reply = SimpleNamespace(model="model-a", answer={"titles": [{"number": 1, "english": "Glass Harbour"},
                                                               {"number": 2, "english": None}]})
    titles, calls = Titles((7, TITLES)), Calls(reply)
    result = TitleTranslationProcessor(titles, calls, now=lambda: NOW).process_next(worker_id="t")
    assert result == {"processed": True, "state": "succeeded"}
    [(request, scope, can_wait)] = calls.asked
    assert scope == AiScope(7, ("key-1", "key-2", "key-3")) and can_wait is True
    assert [item["title"] for item in json.loads(request.question)] == ["Glashafen", "Harbour", "Papierboote"]
    [(run_id, kept, model, at)] = titles.kept
    assert (run_id, model, at) == (7, "model-a", NOW)
    assert [row["state"] for row in kept] == ["translated", "same", "unanswered"]


def test_a_question_the_provider_declines_is_not_asked_again():
    titles, calls = Titles((7, TITLES)), Calls(NoAnswer("claude", "model-a", refused=True))
    assert TitleTranslationProcessor(titles, calls, now=lambda: NOW).process_next(worker_id="t")["processed"] is True
    assert [row["state"] for row in titles.kept[0][1]] == ["unanswered"] * 3


def test_a_request_that_failed_leaves_its_titles_waiting_for_the_next_run():
    titles, calls = Titles((7, TITLES)), Calls(NoAnswer("claude", "model-a", refused=False))
    assert TitleTranslationProcessor(titles, calls, now=lambda: NOW).process_next(worker_id="t")["state"] == "failed"
    assert titles.kept == [(7, [], None, NOW)] and titles.passed == [["key-1", "key-2", "key-3"]]


@pytest.mark.parametrize("text, states", [
    ('{"titles": [{"number": 1, "english": "Glass Harbour"}, {"number": 2, "english": null}, {"number": 3, "engl',
     ["translated", "same", "unanswered"]),
    ('{"titles": [{"number": 1, "english": "Glass [Harbour]"}, {"number": 2, "english": "Harb', ["translated", "unanswered", "unanswered"]),
    ('{"titles": [{"number": 1, "english": "Glass Harb', ["unanswered"] * 3),
    ('{"tit', ["unanswered"] * 3),
    (None, ["unanswered"] * 3),
])
def test_an_answer_cut_off_at_its_limit_keeps_what_it_reached_and_asks_no_title_again(text, states):
    titles, calls = Titles((7, TITLES)), Calls(NoAnswer("claude", "model-a", refused=False, final=True, cut_text=text))
    assert TitleTranslationProcessor(titles, calls, now=lambda: NOW).process_next(worker_id="t") == {"processed": True, "state": "succeeded"}
    [(run_id, kept, model, at)] = titles.kept
    assert (run_id, model, at, titles.passed) == (7, "model-a", NOW, [])
    assert [row["state"] for row in kept] == states


def test_the_longest_batch_fits_its_answer():
    """A letter of any script comes to two tokens of English at most, and as much again is left for thinking."""
    request = translation_request(["\u591c" * 300] * BATCH)
    assert request.max_output_tokens >= 2 * BATCH * (300 * 2 + 20)


@pytest.mark.parametrize("why", [NotApproved("off"), KeysPaused(None), TryLater(NOW - NOW)])
def test_titles_wait_while_ai_is_off_the_limit_is_reached_or_no_key_has_room(why):
    titles, calls = Titles((7, TITLES)), Calls(why)
    assert TitleTranslationProcessor(titles, calls).process_next(worker_id="t") == {"processed": False, "state": "waiting"}
    assert titles.kept == [], "nothing is marked as asked"


def test_the_worker_starts_only_with_a_claude_key_beside_the_musicbrainz_worker(monkeypatch):
    started = []
    monkeypatch.setattr("music_app.services.musicbrainz_enrichment_worker.MusicBrainzEnrichmentWorker",
                        lambda **options: SimpleNamespace(start=lambda: started.append(options["worker_id"])))
    monkeypatch.setattr(title_translations, "ResearchCalls", lambda config, **_options: None)
    database = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}
    for config, musicbrainz in (({**database}, object()), ({**database, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"}, None)):
        app = SimpleNamespace(state=SimpleNamespace(config=config, musicbrainz_enrichment_worker=musicbrainz))
        assert title_translations.start_title_translation_worker(app) is None
    app = SimpleNamespace(state=SimpleNamespace(config={**database, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"},
                                                musicbrainz_enrichment_worker=object()))
    worker = title_translations.start_title_translation_worker(app)
    assert worker is not None and title_translations.start_title_translation_worker(app) is worker and len(started) == 1


def song(number, english=None, machine=None):
    return {"disc_number": 1, "track_number": number, "section": None, "translated_title": english, "machine_title": machine}


def test_a_machine_translation_is_shown_last_and_marked_and_the_album_s_own_is_named():
    rows = [{"disc_number": 1, "track_number": number} for number in (1, 2, 3, 4)]
    rows[0]["title_translation"] = "Edition's"
    album = apply_english_titles({"track_rows": rows}, [song(1, machine="Machine 1"), song(2, "MusicBrainz 2", "Machine 2"),
                                                       song(3, machine="Machine 3")], "Glass Harbour")
    assert [(row.get("title_translation"), row.get("title_translation_machine", False)) for row in album["track_rows"]] == [
        ("Edition's", False), ("MusicBrainz 2", False), ("Machine 3", True), (None, False)]
    assert album["title_machine_translation"] == "Glass Harbour"
    assert "title_machine_translation" not in apply_english_titles({"track_rows": rows}, [], None)
