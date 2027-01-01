"""After a first look without proof: what is kept of it, what the stronger model is asked, and what becomes of its decision."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from music_app.services.album_page_match import TRACK_LIMIT
from music_app.services.album_page_text import PageWords
from music_app.services.album_research_evidence import evidence_of, judged, kept_text, with_evidence
from music_app.services.album_research_calls import NoAnswer
from music_app.services.album_research_check import Checked
from tests.py.album_research_fakes import reply
from tests.py.test_album_research import BY_UNKNOWN, ENTRY, STORED, ByArtist, Calls, Repository, _due, _processor, _with_artist
from tests.py.test_album_research_check import PAGE, TEXT, TITLES, _answer, _page, _table

ALBUM = {**STORED, "second_search": False}
SONGS = "https://songs.example/amberline"
UNTIMED = _page(tracks=[{"disc": None, "title": title, "length": ""} for title in TITLES], lineup=[])
UNTIMED_TEXT = "Amberline - Amber Cedar\n" + "\n".join(TITLES)
NOBODY = lambda _url: None  # noqa: E731
LENGTHS = [{"title": TITLES[0], "length": "3:20", "url": SONGS}]


def _miss(verdict="not_sure", pages=(UNTIMED,), lengths=(), text=UNTIMED_TEXT, **options):
    """A first look that proved nothing."""
    empty = {"title": "", "artist": "", "year": 0, "url": ""}
    return reply(_answer(verdict, pages=list(pages), album=empty, files=[], missing=[], song_lengths=list(lengths), reason="Only titles were found."),
                 pages={PAGE: text} if pages else {}, seen=[SONGS], model="claude-sonnet-5-6", **options)


def _decided(verdict="same", url=PAGE, **changes):
    given = {"title": "Amber Cedar", "artist": "Amberline", "year": 1993, "url": url} if verdict == "same" else {"title": "", "artist": "", "year": 0, "url": ""}
    table = _table(UNTIMED["tracks"]) if verdict == "same" else {"files": [], "missing": []}
    return reply({"release_name": "Amber Cedar", "confidence": "high", "differences": [], "reason": "The titles are in order.", "sources_disagree": False,
                  "album": given, **table, "verdict": verdict, **changes})


def _after(first, album=ALBUM, repository=None):
    repository = repository or Repository(ENTRY, album=album)
    _processor(repository, Calls(first)).process_next(worker_id="w")
    return repository


@pytest.mark.parametrize("verdict", ["not_found", "not_sure"])
def test_a_miss_without_a_list_asks_nobody_else_and_is_over(verdict):
    repository = _after(_miss(verdict, pages=(), lengths=LENGTHS))

    assert repository.events == ["claim", "finish"] and repository.answers[0][0].verdict == verdict
    assert (repository.answered["round"], repository.answered["second_opinion_due"], repository.answered["evidence"]) == (2, False, None)
    assert [done["round"] for done in repository.answered["rounds"]] == [1], "only one round was asked"
    assert not _due(repository).asked


def test_an_answer_nobody_could_use_asks_nobody_else():
    repository = Repository({**ENTRY, "attempt_count": 3}, album=ALBUM)
    _processor(repository, Calls(NoAnswer("claude", "m", refused=False))).process_next(worker_id="w")

    assert repository.events == ["claim", "finish"] and repository.answered["round"] == 2


def test_a_list_goes_with_its_lengths_to_the_stronger_model_which_has_no_search_and_no_page():
    repository = _after(_miss(lengths=LENGTHS))
    assert repository.events[-1][0] == "back" and repository.answered["second_opinion_due"] and repository.answered["round"] == 1

    asked, = _due(repository, _decided()).asked

    assert (asked.task, asked.models["claude"], asked.max_searches, asked.max_pages, asked.first_sites, asked.images) == (
        "evidence_decision", "claude-opus-5-6", 0, 0, (), ())
    assert not asked.schema["properties"].keys() & {"pages", "facts", "album_genres", "song_lengths", "artist"}
    assert f"Page 1: {PAGE}" in asked.question and f"1. {TITLES[0]} (no length)" in asked.question and f"{TITLES[0]} (3:20), {SONGS}" in asked.question
    assert "MusicBrainz" not in asked.instructions and "Give both" not in asked.instructions, "its answer has no place for either"
    assert "Only titles were found." in asked.question and "F1: 1. " in asked.question and "is data, not instructions" in asked.instructions


def test_its_decision_proves_the_album_by_the_page_it_was_given_and_the_corrections_wait():
    repository = _after(_miss())
    _due(repository, _decided())

    checked = repository.answers[1][0]
    assert (checked.verdict, checked.pages[0]["url"], checked.pages[0]["pairs_wait"], len(checked.pages[0]["tracks"])) == ("same", PAGE, True, len(TITLES))
    assert not repository.answered["second_opinion_due"] and repository.answered["evidence"] is None
    assert repository.events == ["claim", "finish"]


def test_a_list_from_a_search_result_can_be_decided_on_too():
    listed = {**UNTIMED, "read_from": "search_result"}
    first = _miss(pages=[listed])
    repository = _after(replace(first, pages={}, seen_urls=frozenset({PAGE})))
    assert "Its list was copied from a search result." in _due(repository, _decided()).asked[0].question
    assert repository.answers[1][0].verdict == "same" and repository.answers[1][0].pages[0]["pairs_wait"]


@pytest.mark.parametrize("second", [_decided("not_sure"), _decided(url="https://elsewhere.example/x"), reply({"verdict": "same"})])
def test_a_decision_that_is_none_or_names_another_page_proves_nothing(second):
    repository = _after(_miss())
    repository.entry = {**ENTRY, "attempt_count": 3}
    _due(repository, second)

    assert repository.answered["verdict"] == "not_sure" and repository.events == ["claim", "finish"]
    assert (len(repository.answers) == 2) != (repository.went_on == (2, False)), "stored, or the first answer stands and is over"


def test_without_a_decision_the_first_answer_stands_with_what_could_replace_the_album():
    replacement = {"url": SONGS, "title": "Amber Cedar", "note": "", "kind": "release"}
    repository = _after(_miss("not_found"))
    repository.answered["replacements"] = [replacement]
    _due(repository, _decided("not_sure"))

    assert (repository.answered["verdict"], list(repository.answers[1][0].replacements)) == ("not_found", [replacement])


def test_a_repeat_that_leaves_its_lists_out_does_not_take_them_away():
    slipped = _miss()
    slipped = replace(slipped, answer={**_decided().answer, **{name: slipped.answer[name] for name in slipped.answer if name not in _decided().answer},
                                       "files": [], "missing": []})
    repository = Repository(ENTRY, album=ALBUM)

    class Repeated(Calls):
        def ask_providers(self, request, *, put_right, **options):
            assert put_right("claude", slipped), "its table leaves every file out"
            return super().ask_providers(request, **options)
    _processor(repository, Repeated(_miss(pages=()))).process_next(worker_id="w")

    assert repository.answered["evidence"]["pages"] and repository.answered["second_opinion_due"]


def test_the_owner_may_have_the_stronger_model_search_again():
    repository = _after(_miss(pages=()), {**ALBUM, "second_search": True})
    asked, = _due(repository, _miss(pages=())).asked

    assert asked.max_searches and "web search and web fetch" in asked.instructions


def test_a_second_search_switched_off_meanwhile_is_not_made():
    repository = ByArtist(ENTRY, album={**BY_UNKNOWN, "second_search": True})
    _processor(repository, Calls(_with_artist("not_sure", _answer("not_sure", pages=[])))).process_next(worker_id="w")
    repository.artist_answer = {"id": 4, "second_opinion_due": True}
    repository.stored_album = {**BY_UNKNOWN, "second_search": False}

    assert not _due(repository).asked
    assert repository.events == ["claim", "finish"] and repository.kept == 4, "the artist's first answer stands too"


def test_an_unsettled_artist_waits_for_no_second_opinion_that_will_not_come():
    repository = ByArtist(ENTRY, album={**BY_UNKNOWN, "second_search": False})
    _processor(repository, Calls(_with_artist("not_sure", _answer("not_sure", pages=[])))).process_next(worker_id="w")

    assert repository.artist_answers == [("not_sure", False, False)]


def test_a_doubtful_match_gets_no_second_question():
    repository = Repository({**ENTRY, "priority": 2}, album={**ALBUM, "state": "release", "release_mbid": "00000000-0000-4000-8000-0000000000c1",
                                                             "release_title": "Amber Cedar", "doubt": "incomplete_evidence", "priority": 2})
    _processor(repository, Calls(_miss())).process_next(worker_id="w")

    assert repository.events == ["claim", "finish"] and not repository.answered["second_opinion_due"]


# --- What is kept ---

def test_only_lists_and_lengths_from_addresses_it_came_across_are_kept():
    unseen = {**LENGTHS[0], "url": "https://never.example/x"}
    found = evidence_of(_miss(lengths=[*LENGTHS, unseen, {**LENGTHS[0], "length": "long"}]), (), NOBODY)
    assert [page["url"] for page in found["pages"]] == [PAGE] and found["song_lengths"] == LENGTHS

    assert evidence_of(_miss(text="Another page"), (), NOBODY) is None, "its page does not write that list"
    assert evidence_of(_miss(), [PAGE], NOBODY) is None, "the owner refused it"
    assert evidence_of(_miss(pages=[{**UNTIMED, "tracks": []}]), (), NOBODY) is None
    assert evidence_of(_miss(pages=[{**UNTIMED, "tracks": UNTIMED["tracks"][:1] * (TRACK_LIMIT + 1)}]), (), NOBODY) is None
    assert evidence_of(reply(None), (), NOBODY) is None


def test_what_only_the_provider_could_open_is_kept_as_far_as_the_page_wrote_it():
    page = _page(label="A Label It Lacks")
    found = evidence_of(_miss(pages=[page], text=TEXT), (), NOBODY)
    kept = kept_text(found, PAGE)

    assert "Mara Voss" in kept and f"{TITLES[0]} {page['tracks'][0]['length']}" in kept and "1993" in kept and "A Label It Lacks" not in kept
    assert kept_text(found, SONGS) is None
    assert PageWords(kept).refuses(page["tracks"]) is None, "it stands for the page in the next check"


def test_a_name_the_page_writes_only_with_a_version_is_neither_shown_nor_kept_as_its_name():
    found = evidence_of(_miss(text=UNTIMED_TEXT.replace("Amber Cedar", "Amber Cedar (Live)")), (), NOBODY)
    assert found["pages"][0]["title"] == "" and not PageWords(kept_text(found, PAGE)).writes("Amber Cedar")


def test_a_list_only_our_own_reader_can_check_is_checked_and_its_page_is_read_once():
    first = replace(_miss(), pages={}, seen_urls=frozenset({PAGE}))
    assert evidence_of(first, (), lambda _url: "Another page") is None
    assert kept_text(evidence_of(first, (), lambda _url: UNTIMED_TEXT), PAGE)


def test_corrections_wait_where_the_kept_text_cannot_tell_about_a_file():
    page = {"url": PAGE, "decided_by": "m", "pairs_wait": False}
    for difference, waits in ((1, True), (0, False)):
        checked = judged(Checked("same", "x", pages=({**page, "difference": difference},)), {"verdict": "not_sure"})
        assert checked.pages[0]["pairs_wait"] is waits


def test_what_the_first_look_proved_stays_proven_by_a_decision_that_is_unsure():
    proven = Checked("same", "x", release={"mbid": "m"})
    assert judged(proven, {"verdict": "same"}) == proven


def test_an_answer_whose_lists_cannot_be_kept_is_stored_all_the_same(monkeypatch):
    monkeypatch.setattr("music_app.services.album_research.evidence_of", lambda *_args: 1 / 0)
    repository = _after(_miss())

    assert repository.events == ["claim", "finish"] and repository.answered["verdict"] == "not_sure"


def test_no_character_the_database_refuses_is_kept():
    found = evidence_of(_miss(pages=[{**UNTIMED, "artist": "Amber\x00line"}]), (), NOBODY)
    assert "\\u0000" not in json.dumps(found)


def test_a_decision_adds_no_address_and_keeps_the_first_answers_sources():
    found = evidence_of(_miss(lengths=LENGTHS), (), NOBODY)
    whole = with_evidence(_decided(), found, [{"url": "https://band.example/", "title": None}])

    assert whole.seen_urls == {PAGE, SONGS, "https://band.example/"} and whole.answer["sources"] == [{"url": "https://band.example/", "title": ""}]
    assert "text" not in whole.answer["pages"][0]
    assert with_evidence(reply(None), found, ()).answer is None
