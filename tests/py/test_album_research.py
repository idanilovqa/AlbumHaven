"""One research step: what is asked, when nothing is, and what each ending leaves behind. Fake stores and providers."""
from __future__ import annotations

import asyncio
import gc
import weakref
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services import album_one_copy_postgres, album_research as research_module, album_research_postgres, album_research_worker as worker_module
from music_app.services.album_research import STEPS, AlbumResearchProcessor, goes_on
from music_app.services.album_youtube import YouTubePause
from music_app.services.ai_runs import AiScope, NotApproved
from music_app.services.album_linked_pages import Look
from music_app.services.album_page_copies import PageCopies
from music_app.services.album_research_calls import KeysPaused, NoAnswer, TryLater
from music_app.services.album_research_check import check_album, check_given_page
from music_app.services.album_research_claude import ClaudeResearchProvider
from music_app.services.album_research_keys import ResearchKey
from music_app.services.album_research_postgres import AlbumResearchPostgresRepository
from music_app.services.album_research_providers import ResearchStopped, WebStep
from tests.py.album_research_fakes import KEYS, NOW, Copies, reply
from tests.py.test_album_research_check import ALBUM, PAGE, RELEASE, SECONDS, TEXT, TITLES, _answer, _compared

GROUP = "00000000-0000-4000-8000-0000000000b1"
ARTIST = "00000000-0000-4000-8000-0000000000a1"
ENTRY = {"id": 1, "library_id": 1, "subject_kind": "album", "album_key": "amber", "local_artist_id": None,
         "attempt_count": 1, "worker_id": "w", "priority": 1, "run_id": 5, "run_kind": "albums", "again_since": None}
STORED = {**ALBUM, "year": 1993, "cover_path": None, "state": "unresolved", "release_mbid": None, "release_group_mbid": None, "extra": [], "rejected": [], "still_proven": False,
          "doubt": None, "unknown_artist_id": None, "release_title": None, "release_year": None, "release_artist": None,
          "media": None, "artist_mbid": ARTIST, "disc_position": None, "track_pairing": [], "priority": 1, "signature": "s1", "candidates": [], "waits_for": None, "second_search": True}


class Repository:
    def __init__(self, entry=None, *, album=None, artist=None, answered=None, matching=False, tags=(), facts=(),
                 discogs=None):
        self.entry, self.stored_album, self.stored_artist, self.answered = entry, album, artist, answered
        self.is_matching, self.tags = matching, list(tags)
        self.stored_facts, self.stored_discogs, self.settled, self.kept = list(facts), discogs, None, None
        self.events, self.answers, self.sites, self.saved_tags = [], [], [], None
        self.went_on, self.fresh, self.others_wait, self.compared = None, None, True, False
        self.stored_discogs_release, self.discogs_page, self.retired = None, None, False
        self.found, self.waits_for = {}, None

    def matching(self, *, now):
        return self.is_matching

    def claim(self, *, worker_id, now, facts_only=False):
        if self.entry is None or facts_only and self.entry["priority"] and self.entry.get("run_id"):
            return None
        self.events.append("claim")
        return self.entry

    def finish(self, entry):
        self.events.append("finish")

    later, looked_later = None, ()

    def next_later_look(self):
        return self.later

    def later_looked(self, entry, *, now):
        self.later, self.looked_later = None, (*self.looked_later, entry["album_key"])
        self.free = (self.free[0], (*self.free[1], "youtube"))

    def first_look_waits(self, _entry):
        return self.others_wait

    def discogs_release(self, _entry):
        return self.stored_discogs_release

    def save_discogs_page(self, _entry, page, *, now):
        self.discogs_page = page

    def sort_again(self, _entry):
        self.events.append("sort again")

    def retire_open_answer(self, _entry):
        self.retired = True

    # Whether a provider answered another question about the album before; whether it left the groups.
    asked_another, ungrouped = False, False

    def question_changed(self, _entry, earlier):
        return earlier is None and self.asked_another

    def nothing_to_ask(self, _entry):
        self.ungrouped = True

    # The free steps made so far: the question's signature and their names; whether what was found last was added to the rest.
    free, found_adds = (None, ()), None

    def free_steps_done(self, _entry, signature):
        return self.free[1] if self.free[0] == signature else ()

    def save_found(self, _entry, pages, *, now, signature=None, steps=(), adds=False):
        self.found, self.free, self.found_adds = pages, (signature, tuple(steps)), adds

    def found_pages(self, _entry):
        return [{name: page[name] for name in ("url", "site", "problem", "names_tracks", "title", "artist", "tracks")}
                for page in self.found.get("own_look", ())]

    def put_back(self, entry, *, at, counted, fresh=False, compared=False, leaves_run=False, waits_for=None):
        self.fresh, self.compared, self.left_run, self.waits_for = fresh, compared, leaves_run, waits_for
        self.events.append(("back", at - NOW, counted))

    def album(self, _library_id, _album_key, *, waits_for_copies=True):
        return self.stored_album

    def queued_artist(self, _library_id, _artist_id):
        return self.stored_artist

    def stored_answer(self, _entry, _signature):
        return self.answered

    def keep_answer(self, answer_id, *, number=2, due=False):
        self.kept, self.went_on = answer_id, (number, due)

    def save_answer(self, entry, asked, checked, *, provider, model, now, second_opinion_due=False, is_second=False, history=None, evidence=None):
        self.answers.append((checked, provider, model))
        self.asked = asked
        self.about = asked.get("about")
        self.answered = {"id": 9, "verdict": checked.verdict, "reason": checked.reason, "check_note": checked.note,
                         "sources": checked.sources, "replacements": checked.replacements, "second_opinion_due": second_opinion_due, "evidence": evidence,
                         "answered_at": now, **(history or {})}

    def save_steps(self, _entry, number, provider, steps, *, now):
        self.steps = [*getattr(self, "steps", []), (number, provider, steps)]

    def current_verdict(self, _entry):
        return self.answered["verdict"] if self.answered and not self.answered["second_opinion_due"] else None

    def facts(self, _entry):
        return self.stored_facts

    def discogs(self, _entry):
        return self.stored_discogs

    def settle_facts(self, _entry, *, has, raised, cleared, now):
        assert not set(raised) & set(cleared)
        self.settled = (has, raised, cleared)

    def record_sites(self, hosts, *, now):
        self.sites += hosts

    def top_sites(self):
        return ["progarchives.com"]

    def learned_sites(self, _entry):
        return ["tapes.example"], ["allmusic.com"]

    def run_tags(self, limit):
        return (6, self.tags[:limit]) if self.tags else None

    # Albums without a genre: ``gaps`` batches left to look at, ``genre_run`` the album its run asks about next.
    gaps, genre_run, saved_genres = 0, None, None

    def sweep_genre_gaps(self):
        self.gaps -= 1
        return self.gaps >= 0

    def run_genre(self):
        return self.genre_run

    def save_genres(self, asked, facts, *, artist_id, provider, model, now):
        self.saved_genres, self.genre_run = (asked, facts, artist_id, provider), None

    def official_genres(self, names):
        return {name: name for name in names}

    def known_genres(self, names):
        return set(names)

    def save_tags(self, run_id, tags, *, provider, model, now):
        assert run_id == 6
        self.saved_tags = (tags, provider, model)


class Calls:
    def __init__(self, *script):
        self.script, self.asked, self.can_wait = list(script), [], None

    def ask_providers(self, request, *, scope=None, can_wait=False, keep=None, go_on=None, put_right=None):
        self.scope = scope
        self.can_wait = can_wait
        self.asked.append(request)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if step.steps:
            keep("claude", step.steps)
        if isinstance(step.answer, dict) and step.answer.keys() > request.schema["properties"].keys():
            # A question about a match asks for no table of files.
            step = replace(step, answer={name: step.answer[name] for name in request.schema["properties"]})
        self.further = go_on and go_on("claude", step)
        self.slip = put_right and put_right("claude", step)
        return ResearchKey("claude", 1, "x"), step


class Linked:
    """The free look behind the artist's links, as it comes out; the albums it was made for."""

    def __init__(self, look=Look()):
        self.result, self.looked = look, []

    def look(self, album, links):
        self.looked.append((album["album_key"] if "album_key" in album else album["title"], links))
        return self.result


class MusicBrainz:
    base_url, user_agent = "https://mirror.example", "agent"

    def __init__(self, links=({"url": {"resource": "https://www.progarchives.com/a"}},), up=True, release=(), failure=503):
        self.failure = failure
        self.links, self.up, self.lookups = list(links), up, 0
        self.release, self.urls = dict(release), []

    def get_json(self, url, _agent):
        self.urls.append(url)
        return ({"relations": self.links, **self.release}, {}) if self.up else (None, {"http_status": self.failure})

    def lookup_release_tracklist(self, mbid):
        self.lookups += 1
        return {"classification": "complete", "release": {
            "id": mbid, "title": "Amber Cedar", "date": "1993", "release_group_id": GROUP, "artist_credit": [],
            "media": [{"position": 1, "tracks": [{"position": n, "title": title, "length": length * 1000}
                                                 for n, (title, length) in enumerate(zip(TITLES, SECONDS), 1)]}]}}

    def lookup_release_group(self, mbid, artist_credit=False):
        return {"classification": "complete", "release_group": {"id": mbid, "title": "Amber Cedar", "first_release_date": "1993"}}


def _processor(repository, calls, musicbrainz=None, clock=None, **options):
    options.setdefault("read_bytes", lambda _url, _kinds: None)
    options.setdefault("linked", Linked())
    options.setdefault("discogs", Discogs({"classification": "not_found"}))
    return AlbumResearchProcessor(repository=repository, calls=calls, musicbrainz=musicbrainz or MusicBrainz(),
                                  read_page=options.pop("read_page", lambda _url: (None, False)), now=clock or (lambda: NOW), wait=lambda _seconds: None, **options)


def test_an_answer_whose_check_fails_is_kept_with_its_addresses_and_not_paid_for_again(monkeypatch):
    def broken(*_args, **_options):
        raise ValueError("odd")
    monkeypatch.setattr("music_app.services.album_research.check_album", broken)
    repository = Repository(ENTRY, album=STORED)
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))

    _processor(repository, calls).process_next(worker_id="w")

    (checked, _provider, _model), = repository.answers
    assert checked.verdict == "not_sure" and [page["url"] for page in checked.tried] == [PAGE]


def test_a_page_the_provider_could_not_open_is_opened_once_by_our_own_reader_and_can_settle_the_album():
    repository, opened = Repository(ENTRY, album=STORED), []
    calls = Calls(reply(_answer("not_sure", []), unread={PAGE: "The AI provider may not open this page.", "https://gone.example/": "The page did not open."}))

    _processor(repository, calls, read_page=lambda url: (opened.append(url), (TEXT + "\nReviews", False) if url == PAGE else (None, True))[1]).process_next(worker_id="w")

    (checked, _provider, _model), = repository.answers
    assert (checked.verdict, [page["url"] for page in checked.pages], sorted(opened)) == ("same", [PAGE], ["https://gone.example/", PAGE])
    assert [page["problem"] for page in checked.tried if page["url"] != PAGE] == ["The page no longer exists."]


SCATTERED = "\n".join(["Amberline", "Amber Cedar", "Written and recorded by the band at the old harbour house, one long evening after another.",
                       *(f"{title}, a song of the evening" for title in TITLES), ", ".join(f"{s // 60}:{s % 60:02}" for s in SECONDS),
                       "Thank you for listening to all of it, and for writing to us."])
COPIED = {"read_from": "page", "title": "Amber Cedar", "artist": "Amberline", "reason": "It lists it.",
          "tracks": [{"disc": 1, "title": title, "length": f"{s // 60}:{s % 60:02}"} for title, s in zip(TITLES, SECONDS)]}
CLOSED = "The AI provider may not open this page."


def _reads(script, *, unread, named=(), store=None, text=SCATTERED, entry=ENTRY, album=STORED):
    """The album asked about, with ``script`` after the search's own answer; the store, the repository and every question."""
    answer = _answer("not_sure", [])
    answer["sources"] = [{"url": url, "title": "A page"} for url in named]
    repository, store = Repository(entry, album=album), store or Copies()
    calls = Calls(reply(answer, unread=dict.fromkeys(unread, CLOSED)), *script)
    _processor(repository, calls, read_page=lambda _url: (text, False), copies=PageCopies(calls, store, now=lambda: NOW)).process_next(worker_id="w")
    return store, repository, calls.asked


def test_a_page_a_search_could_not_open_is_read_by_claude_from_the_text_our_own_reader_downloaded():
    store, repository, asked = _reads([reply(COPIED)], unread=[PAGE], named=[PAGE])

    assert (asked[1].task, asked[1].max_pages, asked[1].max_searches) == ("given_page", 0, 0) and SCATTERED in asked[1].question
    assert "tools" not in ClaudeResearchProvider()._parameters(asked[1], None), "the text is sent: Claude opens and searches nothing"
    checked = repository.answers[0][0]
    assert (checked.verdict, checked.pages[0]["url"]) == ("same", PAGE)
    assert SCATTERED not in str(store.kept) and store.kept[PAGE]["answer"]["tracks"]


def test_only_likely_pages_are_read_at_most_three_an_album_and_each_once():
    pages = [f"https://pages{number}.example/a" for number in range(5)]
    assert len(_reads([], unread=pages)[2]) == 1  # Nobody named them, and they are not the artist's own.
    assert len(_reads([reply(COPIED)], unread=["https://amberline.bandcamp.com/album/amber-cedar"])[2]) == 2
    assert len(_reads([], unread=["https://amberline.bandcamp.com/album/other"], text="Another record entirely. " * 20)[2]) == 1

    nothing = reply({**COPIED, "read_from": "nowhere", "tracks": []})
    store, repository, asked = _reads([nothing] * 3, unread=pages, named=pages)
    assert len(asked) == 4 and len(store.kept) == 3
    assert [page["problem"] for page in repository.answers[0][0].tried][:3] == ["This page has no track list."] * 3
    assert len(_reads([], unread=pages, named=pages, store=store)[2]) == 1


@pytest.mark.parametrize("error", [KeysPaused(None), NotApproved("x"), TryLater(timedelta(minutes=2)), ValueError("odd")])
def test_a_page_question_that_fails_costs_the_album_nothing_and_is_not_repeated_at_once(error):
    store, repository, asked = _reads([error], unread=[PAGE, "https://pages.example/a"], named=[PAGE, "https://pages.example/a"])
    assert len(asked) == 2 and store.kept == {} and len(repository.answers) == 1


def test_a_page_question_without_a_usable_answer_is_not_asked_again():
    store, _repository, _asked = _reads([NoAnswer("claude", "claude-sonnet-5-6", refused=False)], unread=[PAGE], named=[PAGE])
    assert store.kept[PAGE]["answer"] is None
    assert len(_reads([], unread=[PAGE], named=[PAGE], store=store)[2]) == 1


def test_an_album_not_found_is_asked_about_checked_and_stored_with_who_answered():
    repository = Repository(ENTRY, album=STORED)
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))

    assert _processor(repository, calls).process_next(worker_id="w") == {"processed": True, "state": "succeeded"}

    (checked, provider, model), = repository.answers
    assert (checked.verdict, provider, model) == ("same", "claude", "claude-opus-5-6")
    assert repository.events == ["claim", "finish"] and repository.sites == ["progarchives.com"]
    assert calls.asked[0].task == "album_search" and "https://www.progarchives.com/a" in calls.asked[0].question


def test_a_match_with_another_track_count_is_settled_as_wrong_by_an_exact_page_without_a_second_question():
    media = [{"position": 1, "tracks": [{"title": title, "length": length * 1000} for title, length in zip(TITLES[:4], SECONDS)]}]
    repository = Repository({**ENTRY, "priority": 2}, album={
        **STORED, "state": "release", "release_mbid": RELEASE, "release_title": "Amber Cedar", "doubt": "incomplete_evidence",
        "priority": 2, "media": media})
    calls = Calls(reply(_answer("not_same"), pages={PAGE: TEXT}))

    _processor(repository, calls).process_next(worker_id="w")

    assert repository.answers[0][0].verdict == "not_same" and not repository.answered["second_opinion_due"]


def test_a_match_whose_other_file_another_edition_has_is_confirmed_and_nobody_is_paid():
    class Editions(MusicBrainz):
        def release_group_editions(self, _group):
            if not self.up:
                return {"classification": "provider_unavailable", "releases": []}
            return {"classification": "complete", "releases": [{"id": "00000000-0000-4000-8000-0000000000e1", "title": "Amber Cedar", "date": "2007",
                    "media": [{"position": 1, "tracks": [{"title": TITLES[4], "length": SECONDS[4] * 1000}]}]}]}
    media = [{"position": 1, "tracks": [{"title": title, "length": length * 1000} for title, length in zip(TITLES[:4], SECONDS)]}]
    album = {**STORED, "state": "release", "release_mbid": RELEASE, "release_group_mbid": GROUP, "release_title": "Amber Cedar",
             "release_artist": "Amberline", "doubt": "incomplete_evidence", "priority": 2, "media": media}
    repository, calls = Repository({**FREE, "priority": 2}, album=album), Calls()

    _processor(repository, calls, Editions()).process_next(worker_id="w")
    (checked, provider, _model), = repository.answers
    assert (checked.verdict, provider, calls.asked) == ("same", "app", [])

    away = Repository({**FREE, "priority": 2}, album=album)
    assert _processor(away, calls, Editions(up=False)).process_next(worker_id="w") == {"processed": False}
    assert not away.answers and not calls.asked


class Discogs:
    """Lists nothing under any artist, unless ``listed``."""

    def __init__(self, *answers, listed=(), up=True):
        self.answers, self.asked, self.listed, self.up = list(answers), [], listed, up

    def search_artists(self, name):
        return {"classification": "complete" if self.up else "provider_unavailable", "artists": [{"id": 7, "name": name}]}

    def artist_releases(self, _number, *, max_pages):
        return {"classification": "complete", "releases": list(self.listed)}

    def search_releases(self, *, limit, query=None, title=None):
        return {"classification": "complete", "releases": []}

    def release(self, number):
        self.asked.append(number)
        return self.answers.pop(0)


@pytest.mark.parametrize("answers, verdict, asked", [
    (("complete",), "same", 1), (("provider_unavailable", "complete"), "same", 2), (("not_found",), "not_sure", 1),
    (("provider_unavailable",) * 3, "not_sure", 3), (None, "not_sure", 0)])
def test_a_discogs_release_the_answer_names_is_asked_for_with_our_own_client(answers, verdict, asked):
    release = {"id": 77, "title": "Amber Cedar", "artists": [{"name": "Amberline"}], "released": "1993", "labels": [
        {"name": "Slate Records", "catno": "SR 1"}], "tracks": [{"disc": 1, "title": title, "length": length * 1000}
                                                                 for title, length in zip(TITLES, SECONDS)]}
    client = Discogs(*({"classification": answer, "release": release} for answer in answers)) if answers else None
    repository = Repository(ENTRY, album=STORED)
    calls = Calls(reply(_answer("not_sure", pages=[], discogs_release="https://www.discogs.com/release/77-Amber-Cedar")))

    _processor(repository, calls, discogs=client).process_next(worker_id="w")

    checked = repository.answers[0][0]
    assert (checked.verdict, len(client.asked) if client else 0) == (verdict, asked)
    assert verdict != "same" or checked.pages[0]["label"] == "Slate Records"


ON_DISCOGS = {"id": 77, "title": "Amber Cedar", "artists": [{"name": "Amberline"}], "released": "1993", "labels": [],
              "tracks": [{"disc": 1, "title": title, "length": length * 1000} for title, length in zip(TITLES, SECONDS)]}
UNTIMED = {**ON_DISCOGS, "tracks": [{**track, "length": None} for track in ON_DISCOGS["tracks"]]}
LISTED = ({"id": 77, "kind": "release", "title": "Amber Cedar", "year": "1993", "main_release": None},)


def test_a_release_discogs_lists_under_the_artist_settles_the_album_before_anyone_is_paid():
    repository, calls = Repository(FREE, album=STORED), Calls()
    linked = Linked()

    _processor(repository, calls, linked=linked, discogs=Discogs({"classification": "complete", "release": ON_DISCOGS}, listed=LISTED)).process_next(worker_id="w")

    (checked, provider, _model), = repository.answers
    assert (checked.verdict, provider, checked.sources[0]["url"]) == ("same", "app", "https://www.discogs.com/release/77")
    assert not calls.asked and not linked.looked


@pytest.mark.parametrize("answer, matched, further", [
    (_answer(), False, False), (_answer("not_sure", pages=[]), False, True), (_answer("not_found", pages=[]), False, True), ({}, False, True),
    (_answer("not_sure", pages=[]), True, False), (_answer("not_sure", pages=[], confidence="low"), True, True)])
def test_the_whole_web_is_searched_only_where_known_sites_left_the_album_open(answer, matched, further):
    checked = check_album("album_match" if matched else "album_search", reply(_compared("album_match", answer) if matched else answer, pages={PAGE: TEXT}),
                          {**ALBUM, "asked": {"mbid": "m", "title": "Amber Cedar", "tracks": []}} if matched else ALBUM,
                          read_page=lambda _url: None, read_release=lambda _url: None)

    assert (goes_on(checked, in_doubt=matched) is not None) == further


def test_a_discogs_release_without_lengths_confirms_the_album_with_a_note_and_a_mark():
    repository, calls = Repository(FREE, album=STORED), Calls()

    _processor(repository, calls, discogs=Discogs({"classification": "complete", "release": UNTIMED}, listed=LISTED)).process_next(worker_id="w")

    (checked, provider, _model), = repository.answers
    assert (checked.verdict, checked.note, provider) == ("same", "The page gives no lengths.", "app")
    assert checked.pages[0]["proves_album"] and checked.pages[0]["lacks_lengths"] and not calls.asked


@pytest.mark.parametrize("length, settled", [(None, True), (999_000, False)])
def test_a_doubtful_match_to_a_musicbrainz_release_without_lengths_is_confirmed_by_its_names_alone(length, settled):
    media = [{"position": 1, "tracks": [{"title": title, "length": length} for title in TITLES]}]
    album = {**STORED, "state": "release", "release_mbid": RELEASE, "release_group_mbid": GROUP, "release_title": "Amber Cedar",
             "release_artist": "Amberline", "doubt": "incomplete_evidence", "priority": 2, "media": media}
    repository = Repository({**FREE, "priority": 2}, album=album)

    _processor(repository, Calls()).process_next(worker_id="w")

    assert [(checked.verdict, checked.lacks_lengths) for checked, *_rest in repository.answers] == ([("same", True)] if settled else [])


@pytest.mark.parametrize("entry, rounds", [({}, 0), ({"run_id": 5, "run_kind": "albums"}, 0), ({"run_id": 5, "run_kind": "deep_search"}, 2)])
@pytest.mark.parametrize("step", ["matching", "discogs", "page_lists"])
def test_a_free_step_that_still_has_to_answer_makes_the_album_wait_whatever_round_is_next(step, entry, rounds):
    repository, calls, linked = Repository({**FREE, **entry}, album={**STORED, "waits_for": step}, answered=_open(rounds) if rounds else None), Calls(), Linked()

    _processor(repository, calls, linked=linked).process_next(worker_id="w")

    assert repository.waits_for == step and not repository.compared and not repository.answers
    # A list that stopped loading holds an album for an hour, so the album is looked at again then.
    again = timedelta(hours=1) if step == "page_lists" else timedelta(days=1)
    assert repository.events == ["claim", ("back", again, False)] and not calls.asked and not linked.looked


def test_without_a_discogs_key_an_unmatched_album_waits():
    repository, calls = Repository(FREE, album=STORED), Calls()

    _processor(repository, calls, discogs=None).process_next(worker_id="w")

    assert repository.waits_for == "discogs" and not repository.compared and not repository.answers and not calls.asked


def test_while_discogs_or_musicbrainz_does_not_answer_the_album_waits():
    for away in ({"discogs": Discogs(up=False)}, {"musicbrainz": MusicBrainz(up=False)}):
        repository, calls = Repository(FREE, album=STORED), Calls()

        assert _processor(repository, calls, **away).process_next(worker_id="w") == {"processed": False}

        assert not calls.asked and repository.events == ["claim", ("back", timedelta(minutes=20), False)] and not repository.compared


@pytest.mark.parametrize("again", [60.0, 86_400.0])
def test_a_linked_page_that_does_not_answer_makes_the_album_wait_once(again):
    repository, calls = Repository(FREE, album=STORED), Calls()

    _processor(repository, calls, linked=Linked(Look(again=again))).process_next(worker_id="w")

    assert repository.waits_for == "linked_pages" and repository.events[-1] == ("back", timedelta(minutes=65), False)
    assert not repository.compared and not repository.answers and not calls.asked

    # The site is still silent: the album goes on without it, and its question waits for nothing but a run.
    repository.entry = {**FREE, "waits_for": "linked_pages"}
    _processor(repository, calls, linked=Linked(Look(again=again))).process_next(worker_id="w")

    assert repository.compared and repository.waits_for is None and not repository.answers and not calls.asked


def test_every_search_and_page_of_a_question_is_kept_as_addresses_a_row_can_hold():
    steps = [WebStep(query="Amber Cedar tracks", links=(PAGE, "https://long.example/" + "a" * 3_000)), WebStep(url=PAGE + "\x00", opened=True),
             WebStep(query="C:\\Music\\Amber", links=tuple(f"https://pages.example/{n}" for n in range(150)))]
    repository = Repository(ENTRY, album=STORED)

    _processor(repository, Calls(reply(_answer(), pages={PAGE: TEXT}, steps=steps))).process_next(worker_id="w")

    (number, provider, kept), = repository.steps
    assert (number, provider) == (1, "claude") and kept[1] == {"url": PAGE, "opened": True}
    assert kept[0]["query"] == "Amber Cedar tracks" and kept[0]["links"][0] == PAGE
    assert all(len(url) <= 2_048 for url in kept[0]["links"]) and len(kept[2]["links"]) == 100 and "Music" not in kept[2]["query"]


def test_a_page_behind_the_artists_links_settles_the_album_and_no_provider_is_asked():
    repository, calls = Repository(FREE, album=STORED), Calls()
    page = check_given_page(PAGE, TEXT, STORED)
    linked = Linked(Look(proven=page))

    _processor(repository, calls, linked=linked).process_next(worker_id="w")

    (checked, provider, model), = repository.answers
    assert (checked.verdict, checked.pages, provider, model) == ("same", (page,), "app", "app") and not calls.asked
    assert checked.sources[0]["url"] == PAGE and not repository.answered["second_opinion_due"]


class Article:
    """The look on Wikipedia, as it comes out."""

    def __init__(self, look):
        self.result = look

    def look(self, _album):
        return self.result


def test_an_article_on_wikipedia_settles_the_album_before_the_artists_links_and_no_provider_is_asked():
    repository, calls, linked = Repository(FREE, album=STORED), Calls(), Linked()
    page = check_given_page("https://en.wikipedia.org/wiki/Amber_Cedar", TEXT, STORED)

    _processor(repository, calls, linked=linked, wikipedia=Article(Look(proven=page))).process_next(worker_id="w")

    (checked, provider, _model), = repository.answers
    assert (checked.verdict, checked.pages, provider) == ("same", (page,), "app") and not calls.asked and not linked.looked


def test_where_wikipedia_does_not_answer_the_artists_links_are_still_opened_and_the_album_waits_once():
    repository, calls, linked = Repository(FREE, album=STORED), Calls(), Linked()
    silent = Article(Look(again=3600.0))

    _processor(repository, calls, linked=linked, wikipedia=silent).process_next(worker_id="w")
    assert linked.looked and repository.waits_for == "linked_pages" and not repository.answers

    repository.entry = {**FREE, "waits_for": "linked_pages"}
    _processor(repository, calls, linked=linked, wikipedia=silent).process_next(worker_id="w")
    assert repository.compared and repository.waits_for is None and not calls.asked


def test_every_question_names_its_approved_run_and_one_no_run_covers_leaves_the_album_waiting():
    repository, calls = Repository(ENTRY, album=STORED), Calls(NotApproved("over"))

    assert _processor(repository, calls).process_next(worker_id="w")["processed"] is False

    assert calls.scope == AiScope(5, ("amber",)) and not repository.answers
    assert repository.events == ["claim", ("back", timedelta(0), False)]

    calls, tags = Calls(NotApproved("over")), Repository(tags=["zz grooveish"])
    assert _processor(tags, calls).process_next(worker_id="w")["processed"] is False
    assert calls.scope == AiScope(6, ("zz grooveish",)) and tags.saved_tags is None


def test_a_page_the_free_look_could_not_confirm_is_kept_and_comes_first_in_the_question():
    found = check_given_page("https://www.progarchives.com/found", "Amberline\nAmber Cedar", STORED)
    repository, calls = Repository(FREE, album=STORED), Calls(reply(_answer("not_sure", pages=[])))

    _processor(repository, calls, linked=Linked(Look(found=(found,)))).process_next(worker_id="w")
    assert repository.compared and not calls.asked and repository.found["own_look"] == [found]
    assert [(page["url"], page["proves_album"]) for page in repository.found["artist_link"]] == [("https://www.progarchives.com/a", False)]

    repository.entry = ENTRY
    _processor(repository, calls).process_next(worker_id="w")
    assert repository.answers[0][0].tried[0]["url"] == "https://www.progarchives.com/found"
    question = calls.asked[0].question
    assert question.index("https://www.progarchives.com/found") < question.index("https://www.progarchives.com/a")


@pytest.mark.parametrize("album, entry", [({"artist_mbid": None}, {}), ({"state": "release", "release_mbid": RELEASE, "release_title": "Amber Cedar",
                                                                       "media": [], "doubt": "incomplete_evidence", "priority": 2}, {"priority": 2})])
def test_the_free_look_is_for_an_unmatched_album_of_a_known_artist(album, entry):
    linked = Linked()

    _processor(Repository({**FREE, **entry}, album={**STORED, **album}), Calls(),
               linked=linked).process_next(worker_id="w")

    assert linked.looked == []


@pytest.mark.parametrize("refusal", [{"unlinked_release_mbid": RELEASE, "unlinked_release_group_mbid": GROUP},
                                     {"unlinked_release_mbid": None, "unlinked_release_group_mbid": GROUP}])
def test_the_one_release_an_album_refuses_is_not_proposed_again(refusal):
    repository = Repository(ENTRY, album={**STORED, **refusal})

    _processor(repository, Calls(reply(_answer(pages=[], musicbrainz_release=f"https://musicbrainz.org/release/{RELEASE}"))),
               MusicBrainz()).process_next(worker_id="w")

    assert repository.answers[0][0].release is None and repository.answers[0][0].verdict != "same"


def test_a_page_musicbrainz_links_to_the_refused_release_is_that_release_too():
    repository = Repository(ENTRY, album={**STORED, "unlinked_release_mbid": RELEASE, "unlinked_release_group_mbid": GROUP})

    _processor(repository, Calls(reply(_answer())), MusicBrainz(links=[{"url": {"resource": PAGE}}]),
               read_page=lambda _url: (TEXT, False)).process_next(worker_id="w")

    assert repository.answers[0][0].pages == () and repository.answers[0][0].verdict != "same"


def test_a_proposed_release_is_looked_up_on_musicbrainz_before_it_counts():
    repository = Repository(ENTRY, album=STORED)
    client = MusicBrainz()

    _processor(repository, Calls(reply(_answer(pages=[], musicbrainz_release=f"https://musicbrainz.org/release/{RELEASE}"))),
               client).process_next(worker_id="w")

    assert repository.answers[0][0].release == {"mbid": RELEASE, "group": GROUP, "title": "Amber Cedar (1993)"} and client.lookups == 1


@pytest.mark.parametrize("change", [{"priority": None}, {"tracks": []}, {"tracks": ALBUM["tracks"] * 41}])
def test_an_album_with_nothing_to_ask_leaves_the_queue_without_a_call(change):
    repository, calls = Repository(ENTRY, album={**STORED, **change}), Calls()

    _processor(repository, calls).process_next(worker_id="w")

    assert not calls.asked and repository.events == ["claim", "finish"]


def test_an_album_discogs_has_is_compared_with_that_release_and_nobody_is_asked():
    repository, calls = Repository({**ENTRY, "priority": 0}, album={**STORED, "priority": 0}), Calls()
    repository.stored_discogs_release = {"release_id": 5, "title": "Amber Cedar", "artists": [{"name": "Amberline"}], "released": "1993",
                                         "tracks": [{"title": title, "length": length * 1000} for title, length in zip(TITLES, SECONDS)]}
    _processor(repository, calls).process_next(worker_id="w")
    assert not calls.asked and repository.events == ["claim", "finish"]
    assert repository.discogs_page["proves_album"] and repository.discogs_page["url"] == "https://www.discogs.com/release/5"


def test_an_album_its_discogs_release_cannot_prove_goes_on_to_the_other_steps_and_its_groups_question():
    repository, calls = Repository({**ENTRY, "priority": 0}, album={**STORED, "priority": 0}), Calls()
    repository.stored_discogs_release = {"release_id": 5, "title": "Winter Atlas", "artists": [{"name": "Someone Else"}], "released": "2001",
                                         "tracks": [{"title": f"Other {number}", "length": 90000} for number in range(3)]}
    _processor(repository, calls).process_next(worker_id="w")
    assert not repository.discogs_page["proves_album"], "the comparison is kept all the same"
    # Sorted anew, the album is no longer one Discogs settles: it is back in the queue at once, and nobody was asked here.
    assert repository.events == ["claim", "sort again", ("back", timedelta(0), False)] and not calls.asked


def test_a_worker_that_asks_nobody_still_makes_the_free_look_and_no_question():
    """Where the server has no key: every free step for an album, and no tags, genres or question of a run."""
    repository, calls = Repository(FREE, album=STORED, tags=["harbor wave"]), Calls()
    asked_for = []
    # As the stored queue does: an album that was not compared yet is claimed whether or not anyone may be asked.
    repository.claim = lambda *, worker_id, now, facts_only=False: asked_for.append(facts_only) or repository.entry
    processor = _processor(repository, calls, asks=False)
    assert processor.process_next(worker_id="w")["processed"] and repository.compared and repository.events[-1][0] == "back"
    repository.entry = None
    assert not processor.process_next(worker_id="w")["processed"] and not calls.asked and not getattr(repository, "saved_tags", None)
    assert asked_for == [True, True]


def test_an_album_nothing_is_to_be_asked_about_is_no_longer_open():
    repository = Repository(ENTRY, album={**STORED, "priority": None}, answered=_open(2))
    assert not _due(repository).asked and repository.retired
    # The same once Discogs has it; and a page the owner refused asks nothing while another one proves the album.
    repository = Repository({**ENTRY, "priority": 0}, album={**STORED, "priority": 0}, answered=_open(2))
    assert not _due(repository).asked and repository.retired
    refused = {**STORED, "rejected": ["https://a.example/1"]}
    assert not _due(Repository(ENTRY, album={**refused, "still_proven": True})).asked
    assert _due(Repository(ENTRY, album=refused), reply(_answer(), pages={PAGE: TEXT})).asked
    # An extra track that is gone by now leaves no question either.
    gone = {**STORED, "priority": 3, "state": "release", "release_mbid": RELEASE}
    assert not _due(Repository({**ENTRY, "priority": 3}, album=gone)).asked


@pytest.mark.parametrize("doubt, compared", [("missing_tracks", RELEASE), ("incomplete_evidence", None)])
def test_a_release_with_tracks_missing_is_still_the_one_its_facts_are_compared_with(doubt, compared):
    album = {**STORED, "state": "release", "release_mbid": RELEASE, "release_title": "Amber Cedar", "doubt": doubt, "priority": 2, "media": []}
    repository = Repository({**ENTRY, "priority": 1}, album=album)  # Queued for another question: nothing is asked here.
    seen = []
    processor = _processor(repository, Calls())
    processor._compare_facts = lambda _entry, release, *_rest, **_more: seen.append(release)
    processor.process_next(worker_id="w")
    assert seen == [compared]


def test_extra_tracks_are_asked_about_alone_and_answered_by_a_page_that_has_them():
    album = {**STORED, "priority": 3, "state": "release", "release_mbid": RELEASE, "release_title": "Amber Cedar", "doubt": None,
             "media": [{"position": 1, "tracks": [{"title": title, "length": 1000} for title in TITLES[:4]]}], "extra": ALBUM["tracks"][4:]}
    repository, calls = Repository({**ENTRY, "priority": 3}, album=album), Calls(reply(_answer(), pages={PAGE: TEXT}))
    _processor(repository, calls).process_next(worker_id="w")
    assert calls.asked[0].task == "extra_tracks" and "The extra tracks:\n5. Quiet Engine (2:34)" in calls.asked[0].question
    assert "Why it is not certain" not in calls.asked[0].question
    assert repository.answers[0][0].verdict == "same" and repository.about == "extra_tracks"


def test_an_album_that_became_a_doubtful_match_since_it_was_queued_is_not_asked_about():
    repository, calls = Repository(ENTRY, album={**STORED, "state": "release", "release_mbid": RELEASE, "priority": 2}), Calls()

    _processor(repository, calls).process_next(worker_id="w")

    assert not calls.asked and repository.events == ["claim", "finish"]


def test_an_unchanged_album_is_never_asked_twice():
    repository, calls = Repository(ENTRY, album=STORED, answered={"id": 9, "verdict": "same", "second_opinion_due": False, "round": 1}), Calls()

    _processor(repository, calls).process_next(worker_id="w")

    assert not calls.asked and repository.events == ["claim", "finish"]


FREE = {**ENTRY, "run_id": None, "run_kind": None}


def test_without_a_run_an_album_is_only_compared_and_then_waits_for_one():
    repository, calls = Repository(FREE, album=STORED), Calls()

    assert _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert repository.events[-1][0] == "back" and repository.compared and not calls.asked
    assert repository.settled is not None and repository.retired, "an open answer was about the files as they were"


@pytest.mark.parametrize("verdict, waits", [("same", False), ("not_sure", True)])
def test_a_settled_answer_takes_the_album_off_the_list_without_a_run(verdict, waits):
    repository = Repository(FREE, album=STORED, answered={**_open(2), "verdict": verdict})

    _processor(repository, Calls()).process_next(worker_id="w")

    assert (repository.events[-1] == "finish") is not waits and repository.compared is waits and not repository.retired


def test_an_album_discogs_is_to_be_asked_about_again_stays_in_the_run():
    repository, calls = Repository(ENTRY, album={**STORED, "priority": 4}), Calls()

    _processor(repository, calls).process_next(worker_id="w")

    assert repository.events[1] == "sort again" and repository.waits_for == "discogs" and not repository.left_run and not calls.asked


@pytest.mark.parametrize("entry", [ENTRY, {**ENTRY, "run_kind": "new_albums"}, FREE])
def test_an_album_asked_about_before_its_files_changed_is_asked_again_by_no_run_for_first_questions(entry):
    repository, calls = Repository(entry, album=STORED), Calls()
    repository.asked_another = True

    _processor(repository, calls).process_next(worker_id="w")

    assert not calls.asked and repository.compared and repository.left_run is bool(entry["run_id"])


AGAIN = {**ENTRY, "run_kind": "again_unmatched", "again_since": NOW}


@pytest.mark.parametrize("priority", [1, 2])
def test_the_owners_run_to_search_again_asks_from_the_start_once_what_was_answered_before_it_was_approved(priority):
    before = {**_open(2), "answered_at": NOW - timedelta(days=9)}
    album = {**STORED, "priority": priority, **({"state": "release", "release_mbid": RELEASE, "release_title": "Amber Cedar", "media": []} if priority == 2 else {})}
    repository = Repository({**AGAIN, "priority": priority}, album=album, answered=before)
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))

    _processor(repository, calls).process_next(worker_id="w")

    assert [request.task for request in calls.asked] == ["album_search" if priority == 1 else "album_match"]
    # The program stopped after the answer was stored and before the entry was done with: nothing is paid for twice.
    repository.answered = {**repository.answered, "second_opinion_due": False, "round": 2, "answered_at": NOW + timedelta(minutes=1)}
    _processor(repository, calls).process_next(worker_id="w")
    assert len(calls.asked) == 1 and repository.events[-1] == "finish"


def test_a_changed_album_is_asked_about_in_the_run_to_search_again():
    repository, calls = Repository(AGAIN, album=STORED), Calls(reply(_answer(), pages={PAGE: TEXT}))
    repository.asked_another = True

    _processor(repository, calls).process_next(worker_id="w")

    assert len(calls.asked) == 1 and repository.events[-1] == "finish"


def test_an_album_to_search_again_has_its_free_look_first_and_keeps_its_answer_until_it_has_another():
    repository, calls = Repository({**FREE, "priority": 2, "again_since": NOW}, album={**STORED, "priority": 2, "state": "release",
                                   "release_mbid": RELEASE, "release_title": "Amber Cedar", "media": []},
                                   answered={**_open(2), "answered_at": NOW - timedelta(days=9)}), Calls()

    _processor(repository, calls).process_next(worker_id="w")

    assert not calls.asked and repository.compared and not repository.retired and not repository.left_run


def test_a_second_opinion_left_from_a_stopped_run_is_given_without_the_first_question():
    due = {**_open(1), "second_opinion_due": True, "answered_at": NOW - timedelta(days=9)}
    for entry in (ENTRY, AGAIN):
        repository, calls = Repository(entry, album=STORED, answered=due), Calls(reply(_answer("not_sure", [])))
        _processor(repository, calls).process_next(worker_id="w")
        assert [request.task for request in calls.asked] == ["second_opinion"], entry["run_kind"]


def test_an_album_the_owner_settled_leaves_its_group():
    repository = Repository(ENTRY, album={**STORED, "priority": None})
    _processor(repository, Calls()).process_next(worker_id="w")
    assert repository.ungrouped and repository.events[-1] == "finish"
    repository = Repository(FREE, album=STORED)
    _processor(repository, Calls()).process_next(worker_id="w")
    assert not repository.ungrouped


@pytest.mark.parametrize("kind", ["deep_search", "independent_look"])
def test_a_deeper_run_leaves_an_album_whose_files_changed_to_a_run_for_albums(kind):
    repository, calls = Repository({**ENTRY, "run_kind": kind}, album=STORED), Calls()

    _processor(repository, calls).process_next(worker_id="w")

    assert repository.left_run and repository.retired and repository.events[-1][0] == "back" and not calls.asked


def test_nothing_is_asked_while_a_matcher_has_work():
    repository, calls = Repository(ENTRY, album=STORED, matching=True), Calls()

    assert not _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert not repository.events


def test_a_doubtful_match_names_the_release_its_doubt_and_both_covers(tmp_path):
    cover = tmp_path / "cover.png"
    Image.new("RGB", (2000, 1000), "red").save(cover)
    remote = BytesIO()
    Image.new("RGB", (600, 600), "blue").save(remote, "JPEG")
    fetched = []
    album = {**STORED, "state": "release", "release_mbid": RELEASE, "release_title": "Amber Cedar", "doubt": "no_matching_edition",
             "priority": 2, "cover_path": str(cover), "media": [{"position": 1, "tracks": [{"title": "Dawn", "length": 1000}]}]}
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))

    _processor(Repository({**ENTRY, "priority": 2}, album=album), calls,
               read_bytes=lambda url, kinds: fetched.append(url) or ("image/jpeg", "utf-8", remote.getvalue())).process_next(worker_id="w")

    (request,) = calls.asked
    assert request.task == "album_match" and "no edition on MusicBrainz fits these files exactly" in request.question
    assert [Image.open(BytesIO(image)).size for _label, image in request.images] == [(512, 256), (512, 512)]
    assert fetched == [f"https://coverartarchive.org/release/{RELEASE}/front-500"]
    assert str(tmp_path) not in request.question


@pytest.mark.parametrize("state, doubt, said", [
    ("release_group", "no_edition_known", "Only the album is known, not the edition."),
    ("release", "missing_tracks", "The matched release lists tracks that are not among these files"),
    ("release", None, "Search by the titles of those songs together with the album's title and artist."),
    ("release", "incomplete_evidence", None)])
def test_an_album_without_its_edition_or_with_tracks_missing_or_extra_is_asked_for_the_edition_that_fits_in_full(state, doubt, said):
    priority = 2 if doubt else 3
    album = {**STORED, "state": state, "release_mbid": RELEASE if state == "release" else None, "release_group_mbid": GROUP,
             "release_title": "Amber Cedar", "doubt": doubt, "priority": priority, "extra": [] if doubt else ALBUM["tracks"][4:],
             "media": [{"position": 1, "tracks": [{"title": "Dawn", "length": 1000}]}]}
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))
    _processor(Repository({**ENTRY, "priority": priority}, album=album), calls).process_next(worker_id="w")
    (request,) = calls.asked
    assert request.task == ("album_match" if doubt else "extra_tracks")
    assert ("whose track list agrees fully with the files" in request.question) == bool(said)
    assert doubt or "The extra tracks:\n5. Quiet Engine (2:34)" in request.question
    assert not said or said in request.question


@pytest.mark.parametrize("known", [{"cover_source": "Discogs"}, {"cover_address": "https://i.discogs.com/abc/R-1.jpeg"},
                                   {"cover_page": "http://www.discogs.com/release/1"}, {"cover_source": "bandcamp"}, {},
                                   {"cover_file_source": "discogs"}, {"cover_file_page": "https://www.discogs.com/release/1"},
                                   {"cover_file_source": "musicbrainz", "cover_file_page": "https://musicbrainz.org/release/1"}])
def test_a_picture_that_came_from_discogs_is_in_no_question(tmp_path, known):
    cover = tmp_path / "cover.png"
    Image.new("RGB", (400, 400), "red").save(cover)
    album = {**STORED, "cover_path": str(cover), "cover_source": None, "cover_address": None, "cover_page": None, **known}
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))
    _processor(Repository(ENTRY, album=album), calls).process_next(worker_id="w")
    (request,) = calls.asked
    sent = [part["type"] for part in ClaudeResearchProvider()._parameters(request, None)["messages"][0]["content"]]
    assert sent.count("image") == len(request.images) == ("discogs" not in str(known).casefold())


def test_a_cover_file_whose_source_was_never_recorded_is_in_the_question(tmp_path):
    cover = tmp_path / "cover.png"
    Image.new("RGB", (400, 400), "red").save(cover)
    album = {**STORED, "cover_path": str(cover), **dict.fromkeys(("cover_source", "cover_address", "cover_page", "cover_file_source", "cover_file_page"))}
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))
    _processor(Repository(ENTRY, album=album), calls).process_next(worker_id="w")
    sent = [part["type"] for part in ClaudeResearchProvider()._parameters(calls.asked[0], None)["messages"][0]["content"]]
    assert sent.count("image") == 1


def _with_cover(tmp_path, answer, *, earlier=None, **album):
    cover = tmp_path / "cover.png"
    Image.new("RGB", (400, 400), "red").save(cover)
    repository = Repository(ENTRY, album={**STORED, "cover_path": str(cover), "cover_revision": "r7", **album}, answered=earlier)
    calls = Calls(reply(answer, pages={PAGE: TEXT}))
    _processor(repository, calls).process_next(worker_id="w")
    return repository, calls


OF_ANOTHER = {"of_something_else": True, "belongs_to": "Mara Voss - Slate Songs (Example Label EX 28)", "url": PAGE}


@pytest.mark.parametrize("said, kept", [
    (OF_ANOTHER, {"belongs_to": OF_ANOTHER["belongs_to"], "url": PAGE, "cover_revision": "r7"}),
    ({**OF_ANOTHER, "belongs_to": "", "url": "https://never.example/seen"}, {"belongs_to": None, "url": None, "cover_revision": "r7"}),
    ({**OF_ANOTHER, "belongs_to": "x" * 400}, {"belongs_to": "x" * 300, "url": PAGE, "cover_revision": "r7"}),
    ({**OF_ANOTHER, "of_something_else": False}, None), ({"of_something_else": True}, None), (None, None)])
def test_an_answer_that_saw_another_albums_cover_leaves_a_hint_and_is_judged_as_without_it(tmp_path, said, kept):
    repository, calls = _with_cover(tmp_path, {**_answer(), "shown_cover": said})

    (request,) = calls.asked
    assert "shown_cover" in request.schema["required"] and '"shown_cover"' in request.instructions
    assert repository.answered["cover_hint"] == kept
    assert repository.answered["verdict"] == "same"


def test_nothing_is_asked_about_a_cover_that_is_not_sent(tmp_path):
    for album in ({"cover_source": "discogs"}, {"cover_path": None}):
        repository, calls = _with_cover(tmp_path, _answer(), **album)
        assert "shown_cover" not in calls.asked[0].schema["properties"] and "shown_cover" not in calls.asked[0].instructions
        assert repository.answered["cover_hint"] is None


def test_a_later_look_that_sees_no_cover_keeps_the_hint_and_one_that_does_replaces_it():
    earlier = {"round": 1, "cover_hint": {"belongs_to": "Mara Voss - Slate Songs", "url": None, "cover_revision": "r7"}}
    history = research_module._history(earlier, 2, research_module.Checked("same", "r"), (), "claude", "m", datetime(2030, 1, 1, tzinfo=timezone.utc))
    assert history["cover_hint"] == earlier["cover_hint"]
    assert research_module._history(None, 1, research_module.Checked("same", "r"), (), "claude", "m", datetime(2030, 1, 1, tzinfo=timezone.utc))["cover_hint"] is None


def test_only_an_albums_covers_are_pictures_in_a_question():
    """A page, pasted text and what an earlier answer found go as text; nothing else builds a picture."""
    import ast
    import inspect

    from music_app.services import album_given_page, album_page_copies, album_research_questions

    passed = [(module.__name__, node.lineno) for module in (research_module, album_given_page, album_page_copies, album_research_questions)
              for node in ast.walk(ast.parse(inspect.getsource(module))) if isinstance(node, ast.keyword) and node.arg == "images"]
    assert [name.rsplit(".", 1)[1] for name, _line in passed] == ["album_research", "album_research_questions"]
    assert "images=self._covers(album)" in inspect.getsource(research_module)


@pytest.mark.parametrize("pause, rest", [
    (KeysPaused(NOW + timedelta(days=11)), timedelta(hours=1)), (KeysPaused(NOW + timedelta(minutes=5)), timedelta(minutes=5)),
    (TryLater(timedelta(minutes=2)), timedelta(minutes=2))])
def test_paused_keys_and_a_busy_provider_put_the_album_back_and_rest(pause, rest):
    at = [NOW]
    repository = Repository(ENTRY, album=STORED)
    processor = _processor(repository, Calls(pause, reply(_answer(), pages={PAGE: TEXT})), clock=lambda: at[0])

    assert not processor.process_next(worker_id="w")["processed"]
    assert repository.events == ["claim", ("back", timedelta(minutes=4) if isinstance(pause, TryLater) else timedelta(0), False)]
    at[0] = NOW + rest - timedelta(seconds=1)
    assert not processor.process_next(worker_id="w")["processed"] and len(repository.events) == 2
    at[0] = NOW + rest
    assert processor.process_next(worker_id="w")["processed"]


def test_a_musicbrainz_outage_costs_no_call():
    repository, calls = Repository(ENTRY, album=STORED), Calls()

    _processor(repository, calls, MusicBrainz(up=False)).process_next(worker_id="w")

    # After the rest another album goes first.
    assert not calls.asked and repository.events == ["claim", ("back", timedelta(minutes=20), False)]


def test_an_artist_gone_from_musicbrainz_holds_up_no_question_and_a_gone_release_is_compared_with_nothing():
    repository, calls = Repository(ENTRY, album=STORED), Calls(reply(_answer(), pages={PAGE: TEXT}))
    _processor(repository, calls, MusicBrainz(up=False, failure=404)).process_next(worker_id="w")
    assert calls.asked and repository.events == ["claim", "finish"]

    repository = Repository({**ENTRY, "priority": 0}, album=CERTAIN, facts=FACTS, discogs={"state": "not_found"})
    _processor(repository, Calls(), MusicBrainz(up=False, failure=404)).process_next(worker_id="w")
    assert repository.settled[:2] == ([], []) and repository.events == ["claim", "finish"]


def test_no_usable_answer_is_asked_again_on_later_days_and_then_not_sure():
    for attempt in (1, 2):
        repository = Repository({**ENTRY, "attempt_count": attempt}, album=STORED)
        _processor(repository, Calls(NoAnswer("claude", "m", refused=False))).process_next(worker_id="w")
        assert repository.events[-1] == ("back", timedelta(days=1), True) and not repository.answers

    repository = Repository({**ENTRY, "attempt_count": 3}, album=STORED)
    _processor(repository, Calls(reply({"wrong": "shape"}))).process_next(worker_id="w")
    assert repository.answers[0][0].verdict == "not_sure"
    # The stronger model still gets its one look.
    assert _due(repository, NoAnswer("claude", "m", refused=False)).asked and repository.kept == 9
    assert repository.events == ["claim", "finish"]


def test_a_failure_puts_the_album_back_for_later_and_a_shutdown_for_now():
    failed = Repository(ENTRY, album=STORED)
    broken = _processor(failed, Calls(RuntimeError("secret text")))
    broken.process_next(worker_id="w")
    stopped = Repository(ENTRY, album=STORED)
    _processor(stopped, Calls(ResearchStopped())).process_next(worker_id="w")

    assert failed.events[-1] == ("back", timedelta(hours=2), True)
    # What failed may fail for the next album too, once its answer is paid for: nothing more is asked for now.
    assert not broken.process_next(worker_id="w")["processed"] and failed.events[-1][0] == "back"
    assert stopped.events[-1] == ("back", timedelta(0), False)


def _due(repository, *script):
    """The second step for the album, over what the first one left."""
    repository.events.clear()
    calls = Calls(*script)
    _processor(repository, calls).process_next(worker_id="w")
    return calls


def test_an_unsettled_answer_is_stored_and_the_stronger_model_is_asked_once_in_a_step_of_its_own():
    repository = Repository(ENTRY, album=STORED)
    _processor(repository, Calls(reply(_answer(pages=[])))).process_next(worker_id="w")
    assert repository.answers[0][0].verdict == "not_sure" and repository.events[-1] == ("back", timedelta(0), False)
    assert repository.settled is None

    assert repository.fresh  # The tries of the first question do not count against the next.
    calls = _due(repository, reply(_answer("not_sure", pages=[])))

    assert (calls.asked[0].task, calls.asked[0].models["claude"]) == ("second_opinion", "claude-opus-5-6")
    assert len(repository.answers) == 2 and repository.events == ["claim", "finish"]
    assert not _due(repository).asked


def test_without_a_second_opinion_the_first_answer_stands_and_a_full_key_holds_up_no_other_album():
    first = {"id": 9, "verdict": "not_sure", "reason": "r", "check_note": None, "sources": [], "second_opinion_due": True, "round": 1}
    repository = Repository({**ENTRY, "attempt_count": 3}, album=STORED, answered=first)
    _due(repository, NoAnswer("claude", "m", refused=True))
    assert repository.kept == 9 and not repository.answers and repository.events == ["claim", "finish"]

    at_cap = Repository(ENTRY, album=STORED, answered=first)
    calls = Calls(KeysPaused(NOW + timedelta(days=11)), KeysPaused(NOW + timedelta(minutes=5)))
    processor = _processor(at_cap, calls)
    assert processor.process_next(worker_id="w")["processed"] and processor.process_next(worker_id="w")["processed"]
    assert at_cap.events == ["claim", ("back", timedelta(days=1), False), "claim", ("back", timedelta(minutes=5), False)]
    assert calls.can_wait and not at_cap.fresh
    # Once no album waits for its first look, a paused second opinion is what the admins hear about.
    alone, calls = Repository(ENTRY, album=STORED, answered=first), Calls(KeysPaused(None))
    alone.others_wait = False
    _processor(alone, calls).process_next(worker_id="w")
    assert calls.can_wait is False


# --- Further rounds ---

def _open(number, **changes):
    return {"id": 9, "verdict": "not_sure", "reason": "r", "check_note": None, "sources": [], "second_opinion_due": False,
            "round": number, "rounds": [{"round": number}], "searched": ["amber cedar 1993"],
            "tried": [{"url": "https://a.example/1", "site": "a.example", "problem": "It lists no tracks.", "round": number}], **changes}


@pytest.mark.parametrize("done, task, provider", [(2, "deep_search", "claude"), (3, "independent_look", "openai")])
def test_an_open_album_goes_on_in_a_deeper_run_and_is_told_what_was_tried(done, task, provider):
    repository = Repository({**ENTRY, "run_kind": task}, album=STORED, answered=_open(done))
    calls = _due(repository, reply(_answer("not_sure", pages=[]), queries=("янтарный кедр",)))

    asked = calls.asked[0]
    assert (asked.task, list(asked.models), asked.effort) == (task, [provider], "high")
    assert asked.max_searches > 5
    assert "https://a.example/1: It lists no tracks." in asked.question and "amber cedar 1993" in asked.question
    assert "original language and script" in asked.instructions
    assert repository.answered["round"] == done + 1 and [item["round"] for item in repository.answered["rounds"]] == [done, done + 1]
    assert repository.answered["searched"] == ["amber cedar 1993", "янтарный кедр"]
    assert not repository.answered["second_opinion_due"]


@pytest.mark.parametrize("changes, album, priority", [
    ({"round": 3}, {}, 1), ({"verdict": "same"}, {}, 1), ({}, {"priority": 2, "state": "release_group"}, 2)])
def test_no_further_round_is_asked_where_none_is_open_the_album_is_proven_or_it_has_a_match(changes, album, priority):
    repository = Repository({**ENTRY, "priority": priority, "run_kind": "deep_search"}, album={**STORED, **album}, answered=_open(2, **changes))
    assert not _due(repository).asked


def test_an_album_not_found_gets_the_second_opinion_and_then_waits_for_a_deeper_run():
    repository = Repository(ENTRY, album=STORED)
    _due(repository, reply(_answer("not_found", pages=[])))
    assert repository.answered["round"] == 1 and repository.answered["second_opinion_due"]
    _due(repository, reply(_answer("not_found", pages=[])))
    assert repository.answered["round"] == 2 and not repository.answered["second_opinion_due"]
    repository.entry = {**ENTRY, "run_kind": "deep_search"}
    _due(repository, reply(_answer("not_found", pages=[])))
    assert repository.answered["round"] == 3 and not repository.answered["second_opinion_due"]
    assert not _due(repository).asked


def test_a_round_without_a_usable_answer_counts_as_done_and_is_not_paid_for_again():
    repository = Repository({**ENTRY, "attempt_count": 3, "run_kind": "independent_look"}, album=STORED, answered=_open(2))
    _due(repository, NoAnswer("claude", "m", refused=True))
    assert (repository.kept, repository.went_on) == (9, (3, True)) and repository.events[-1] == ("back", timedelta(0), False)


# --- Facts and what the providers lack ----------------------------------------------------------------------------

def _fact(number, field, value, *, track=None):
    return {"id": number, "field": field, "value": value, "disc_number": 1 if track else None, "track_number": track}


FACTS = [_fact(1, "label", "Slate Records"), _fact(2, "person", "Mara Voss"), _fact(3, "length", "200000", track=1),
         _fact(4, "note", "Taped in a lighthouse."), _fact(5, "genre", "art rock")]
CERTAIN = {**STORED, "state": "release", "release_mbid": RELEASE, "priority": None}
HELD = {"date": "1993", "release-group": {"genres": [{"name": "rock"}]}, "label-info": [{"label": {"name": "Slate"}}],
        "media": [{"position": 1, "tracks": [{"position": 1, "length": None, "recording": {
            "length": 199_000, "relations": [{"artist": {"name": "Mara  VOSS"}}]}}]}]}


@pytest.mark.parametrize("release, discogs, has, raised", [
    (HELD, {"state": "not_found"}, [1, 2, 3, 5], []),
    ({"media": []}, None, [], ["musicbrainz_lacks_web_facts"]),
    ({**HELD, "label-info": []}, {"state": "not_found"}, [2, 3, 5], ["musicbrainz_lacks_web_facts", "missing_from_discogs"]),
    ({**HELD, "label-info": []}, {"state": "found", "released": None, "labels": [], "tracks": [], "extraartists": []},
     [2, 3, 5], ["musicbrainz_lacks_web_facts", "discogs_lacks_web_facts"]),
    ({**HELD, "label-info": []}, {"state": "found", "released": None, "labels": [{"name": "Slate"}], "tracks": [], "extraartists": []},
     [2, 3, 5], ["musicbrainz_lacks_web_facts"])])
def test_facts_a_provider_has_are_taken_over_and_what_it_lacks_raises_its_flag(release, discogs, has, raised):
    repository = Repository({**ENTRY, "priority": 0}, album=CERTAIN, facts=FACTS, discogs=discogs)
    calls, client = Calls(), MusicBrainz(release=release)

    _processor(repository, calls, client).process_next(worker_id="w")

    assert not calls.asked and len(client.urls) == 1 and repository.settled[:2] == (has, raised)
    assert "missing_from_musicbrainz" not in repository.settled[2]


def test_a_doubtful_match_is_compared_with_nothing_until_research_confirms_it():
    doubtful = {**CERTAIN, "priority": 2}
    repository = Repository({**ENTRY, "priority": 0}, album=doubtful, facts=FACTS)
    client = MusicBrainz()
    _processor(repository, Calls(), client).process_next(worker_id="w")
    assert not client.urls and repository.settled[1] == []

    repository.answered = {"id": 9, "verdict": "same", "second_opinion_due": False, "round": 1}
    _processor(repository, Calls(), MusicBrainz(release={"media": []})).process_next(worker_id="w")
    assert repository.settled[1] == ["musicbrainz_lacks_web_facts"]


def test_facts_are_compared_while_every_key_rests_and_wait_for_musicbrainz():
    repository = Repository(ENTRY, album=STORED)
    processor = _processor(repository, Calls(KeysPaused(None)), MusicBrainz(release=HELD))
    processor.process_next(worker_id="w")
    repository.entry, repository.stored_album, repository.stored_facts = {**ENTRY, "priority": 0}, CERTAIN, FACTS

    assert processor.process_next(worker_id="w")["processed"] and repository.settled[0] == [1, 2, 3, 5]
    repository.settled = None
    assert not _processor(repository, Calls(), MusicBrainz(up=False)).process_next(worker_id="w")["processed"]
    assert repository.settled is None and repository.events[-1] == ("back", timedelta(minutes=20), False)


def test_an_artist_musicbrainz_now_has_loses_its_missing_flag():
    artist = {"name": "Amberline", "albums": [], "priority": None, "signature": "s", "artist_mbid": ARTIST}
    entry = {**ENTRY, "subject_kind": "artist", "album_key": None, "local_artist_id": 7, "priority": 0}
    facts = [_fact(1, "country", "Norway"), _fact(2, "begin", "1990"), _fact(3, "member", "Mara Voss")]
    repository = Repository(entry, artist=artist, facts=facts)

    _processor(repository, Calls(), MusicBrainz(links=[{"artist": {"name": "Mara Voss"}}], release={
        "country": "NO", "life-span": {"begin": "1990-02"}, "genres": []})).process_next(worker_id="w")

    assert repository.settled[:2] == ([1, 2, 3], []) and "missing_from_musicbrainz" in repository.settled[2]


# --- An artist MusicBrainz lacks ----------------------------------------------------------------------------------

UNKNOWN = {"name": "Amberline", "albums": [{"title": "Amber Cedar", "year": 1993}], "priority": 1, "signature": "s",
           "artist_mbid": None}
BY_UNKNOWN = {**STORED, "artist_mbid": None, "unknown_artist_id": 7}


class ByArtist(Repository):
    """Keeps the artist's answer apart from the album's."""

    def __init__(self, *args, artist_answer=None, **options):
        super().__init__(*args, artist=UNKNOWN, **options)
        self.artist_answer, self.artist_answers = artist_answer, []

    def stored_answer(self, entry, signature):
        return self.artist_answer if entry["subject_kind"] == "artist" else super().stored_answer(entry, signature)

    def save_answer(self, entry, asked, checked, **options):
        if entry["subject_kind"] == "album":
            return super().save_answer(entry, asked, checked, **options)
        assert entry["local_artist_id"] == 7 and entry["album_key"] is None and asked["signature"] == "s"
        self.artist_answers.append((checked.verdict, options["second_opinion_due"], options["is_second"]))
        self.artist_answer = {"id": 5, "second_opinion_due": options["second_opinion_due"]}


def _with_artist(verdict="same", album_answer=None, **changes):
    artist = {"verdict": verdict, "reason": "Named there.", "artist_page": PAGE, "musicbrainz_artist": None, "sources": [],
              "country": "", "begin": "", "end": "", "members": [], "sources_disagree": False, **changes}
    return reply({"artist": artist, **(album_answer or _answer())}, pages={PAGE: TEXT})


def test_an_unknown_artist_is_asked_about_once_with_the_first_of_its_unmatched_albums():
    repository = ByArtist(ENTRY, album=BY_UNKNOWN)
    calls = Calls(_with_artist())
    _processor(repository, calls).process_next(worker_id="w")

    assert "artist" in calls.asked[0].schema["properties"] and "Albums of this artist:\nAmber Cedar\n" in calls.asked[0].question
    assert repository.artist_answers == [("same", False, False)] and repository.answers[0][0].verdict == "same"

    repository.answered = None  # Its next album.
    calls = Calls(reply(_answer(), pages={PAGE: TEXT}))
    _processor(repository, calls).process_next(worker_id="w")
    assert "artist" not in calls.asked[0].schema["properties"] and len(repository.artist_answers) == 1


def test_an_unsettled_artist_is_part_of_a_second_opinion_on_its_album_and_a_useless_part_loses_nothing():
    repository = ByArtist(ENTRY, album=BY_UNKNOWN)
    _processor(repository, Calls(_with_artist("not_sure", _answer("not_sure", pages=[])))).process_next(worker_id="w")
    assert repository.artist_answers == [("not_sure", True, False)]

    calls = _due(repository, _with_artist())
    assert calls.asked[0].task == "second_opinion" and "artist" in calls.asked[0].schema["properties"]
    assert repository.artist_answers[1:] == [("same", False, True)]

    settled = ByArtist(ENTRY, album=BY_UNKNOWN)  # No second opinion follows, so this answer stands.
    _processor(settled, Calls(_with_artist("not_sure"))).process_next(worker_id="w")
    assert settled.artist_answers == [("not_sure", False, False)]

    broken = ByArtist(ENTRY, album=BY_UNKNOWN)
    _processor(broken, Calls(_with_artist(verdict="perhaps"))).process_next(worker_id="w")
    assert not broken.artist_answers and broken.answers[0][0].verdict == "same"


def test_an_artist_entry_only_compares_facts():
    repository, calls = Repository({**ENTRY, "subject_kind": "artist", "album_key": None, "local_artist_id": 7}, artist=UNKNOWN), Calls()

    _processor(repository, calls).process_next(worker_id="w")

    assert not calls.asked and repository.settled is not None and repository.events == ["claim", "finish"]


def test_new_tags_are_asked_once_no_album_waits():
    repository = Repository(tags=["harbor wave", r"c:\music\x"])
    answer = {"tags": [{"tag": "harbor wave", "class": "genre", "genre": "new wave", "page": PAGE, "reason": "Used there."}]}
    calls = Calls(reply(answer, pages={PAGE: "Harbor wave"}))

    assert _processor(repository, calls).process_next(worker_id="w")["processed"]

    tags, provider, _model = repository.saved_tags
    assert [(tag["tag"], tag["class"]) for tag in tags] == [("harbor wave", "genre"), (r"c:\music\x", "not_sure")]
    assert provider == "claude" and "music" not in calls.asked[0].question.casefold().replace("musicbrainz", "")
    assert not _processor(Repository(), Calls()).process_next(worker_id="w")["processed"]


def test_a_cover_of_too_many_pixels_is_not_drawn(monkeypatch):
    stored = BytesIO()
    Image.new("RGB", (40, 30), "red").save(stored, "PNG")
    assert research_module._small_cover(BytesIO(stored.getvalue()))
    monkeypatch.setattr(research_module, "_COVER_PIXELS", 40 * 30 - 1)
    assert research_module._small_cover(BytesIO(stored.getvalue())) is None


def test_an_answer_about_tags_that_cannot_be_checked_is_paid_for_once(monkeypatch):
    repository = Repository(tags=["harbor wave"])
    monkeypatch.setattr(research_module, "check_tags", lambda *_args, **_options: 1 / 0)
    calls = Calls(reply({"tags": []}))
    assert _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert len(calls.asked) == 1 and [(tag["tag"], tag["class"]) for tag in repository.saved_tags[0]] == [("harbor wave", "not_sure")]


def test_a_provider_that_fails_closes_no_question_and_is_left_alone_for_a_while():
    """A provider that is down fails every question: none of them is an answer about its tags, genre or album."""
    failed = NoAnswer("claude", "m", refused=False, failed=True)
    tags = Repository(tags=["harbor wave"])
    processor = _processor(tags, Calls(failed, failed))
    assert not processor.process_next(worker_id="w")["processed"] and not getattr(tags, "saved_tags", None)
    assert not processor.process_next(worker_id="w")["processed"] and len(processor._calls.asked) == 1, "it rests"
    albums = Repository({**ENTRY, "attempt_count": 3}, album=STORED)
    processor = _processor(albums, Calls(failed, failed))
    assert not processor.process_next(worker_id="w")["processed"] and not albums.answers
    assert albums.events[-1] == ("back", timedelta(minutes=20), False), "not counted: nobody was asked"
    assert not processor.process_next(worker_id="w")["processed"] and len(processor._calls.asked) == 1


def test_a_failed_call_that_was_paid_for_counts_as_asked_and_is_not_paid_for_again():
    paid = NoAnswer("claude", "m", refused=False, failed=True, billed=True)
    tags = Repository(tags=["harbor wave"])
    processor = _processor(tags, Calls(paid, paid))
    assert processor.process_next(worker_id="w")["processed"]
    assert [(tag["tag"], tag["class"]) for tag in tags.saved_tags[0]] == [("harbor wave", "not_sure")]
    albums = Repository({**ENTRY, "attempt_count": 3}, album=STORED)
    processor = _processor(albums, Calls(paid, paid))
    processor.process_next(worker_id="w")
    assert albums.answers[0][0].verdict == "not_sure"
    assert not processor.process_next(worker_id="w")["processed"] and len(processor._calls.asked) == 1, "it rests all the same"


# --- Albums without a genre ---------------------------------------------------------------------------------------

GENRE_RUN = {"run_id": 8, "library_id": 1, "album_key": "ak", "lacks": None}
GENRE_PAGE = "https://reviews.example/amber-cedar"
NO_GENRE = {**STORED, "corrected_title": None, "corrected_artist": None, "artist_id": 44}


def _genre_answer(**parts):
    return {"album_genres": [], "artist_genres": [], "reason": "Named there.", **parts}


def _told_genre(name, basis="stated", written=None):
    return {"name": name, "written": written or name, "basis": basis, "url": GENRE_PAGE}


def test_looking_for_albums_without_a_genre_asks_nobody_and_goes_a_batch_at_a_time():
    repository, calls = Repository(), Calls()
    repository.gaps = 2
    processor = _processor(repository, calls)
    assert [processor.process_next(worker_id="w")["processed"] for _ in range(3)] == [True, True, False]
    assert calls.asked == [] and repository.saved_genres is None


def test_an_album_without_a_genre_is_asked_about_once_within_its_run_and_only_for_what_lacks_one():
    album = {**NO_GENRE, "lacks_genre": ["album"], "corrected_title": "Amber Cedar", "title": "Amber Ceder"}
    repository = Repository(album=album)
    repository.genre_run = GENRE_RUN
    calls = Calls(reply(_genre_answer(album_genres=[_told_genre("folk rock")], artist_genres=[_told_genre("art rock")]),
                        pages={GENRE_PAGE: f"{album['artist']} - Amber Cedar. A folk rock record with art rock leanings."}))

    assert _processor(repository, calls).process_next(worker_id="w")["processed"]

    request = calls.asked[0]
    assert request.task == "genre_fill" and "Album: Amber Cedar" in request.question, "by its corrected title"
    assert "No genre is known yet for the album." in request.question and "Tracks:" not in request.question
    assert calls.scope.run_id == 8 and calls.scope.items == ("ak",)
    asked, facts, artist_id, provider = repository.saved_genres
    assert asked == GENRE_RUN and provider == "claude" and artist_id == album["artist_id"]
    assert [(fact["subject"], fact["field"], fact["value"], fact["basis"]) for fact in facts] == [("release", "genre", "folk rock", "stated")], \
        "the artist has a genre: what the answer says of it is not kept"
    assert not _processor(repository, Calls()).process_next(worker_id="w")["processed"], "nothing more waits"


def test_an_artist_is_asked_about_with_one_album_only_and_a_nameless_album_not_at_all():
    repository = Repository(album={**NO_GENRE, "lacks_genre": ["album", "artist"]})
    repository.genre_run = {**GENRE_RUN, "lacks": ["album"]}
    calls = Calls(reply(_genre_answer()))
    assert _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert "No genre is known yet for the album." in calls.asked[0].question

    repository = Repository(album={**NO_GENRE, "lacks_genre": ["artist"]})
    repository.genre_run = {**GENRE_RUN, "lacks": ["album"]}
    calls = Calls()
    assert _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert calls.asked == [] and repository.saved_genres[1] is None, "its artist's question goes with another album"

    repository = Repository(album={**NO_GENRE, "lacks_genre": ["album"], "artist": ""})
    repository.genre_run = GENRE_RUN
    assert _processor(repository, calls).process_next(worker_id="w")["processed"] and calls.asked == []


def test_an_answer_about_genres_that_cannot_be_checked_is_paid_for_once(monkeypatch):
    repository = Repository(album={**NO_GENRE, "lacks_genre": ["album"]})
    repository.genre_run = GENRE_RUN
    monkeypatch.setattr(research_module, "check_genres", lambda *_args, **_options: 1 / 0)
    calls = Calls(reply(_genre_answer()))
    assert _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert len(calls.asked) == 1 and repository.saved_genres[1] == [] and repository.genre_run is None


def test_an_album_that_has_its_genre_by_now_is_not_asked_about_and_an_answer_of_no_use_still_counts_as_asked():
    repository = Repository(album={**NO_GENRE, "lacks_genre": []})
    repository.genre_run = GENRE_RUN
    calls = Calls()
    assert _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert calls.asked == [] and repository.saved_genres[1] is None

    repository = Repository(album={**NO_GENRE, "lacks_genre": ["album", "artist"]})
    repository.genre_run = GENRE_RUN
    # A genre the page does not write, and one MusicBrainz has no name for elsewhere in the answer.
    calls = Calls(reply(_genre_answer(album_genres=[_told_genre("folk rock")]), pages={GENRE_PAGE: "A page about something else."}))
    assert _processor(repository, calls).process_next(worker_id="w")["processed"]
    assert repository.saved_genres[1] == []


# --- The worker ---------------------------------------------------------------------------------------------------

def _app(config, enrichment=object()):
    return SimpleNamespace(state=SimpleNamespace(config=config, musicbrainz_enrichment_worker=enrichment))


@pytest.mark.parametrize("config", [{}, KEYS])
def test_there_is_no_worker_without_matching(config):
    assert worker_module.start_album_research_worker(_app(config, enrichment=None)) is None


@pytest.mark.parametrize("keys, asks", [({}, False), ({"ANTHROPIC_API_KEY": "x"}, False), (KEYS, True)])
def test_the_worker_starts_with_or_without_a_key_and_a_stop_ends_a_running_answer(monkeypatch, keys, asks):
    from music_app.services import album_given_page, album_research

    seen = {}
    monkeypatch.setattr(album_given_page.GivenPages, "next", lambda _self: False)

    class Processor:
        def __init__(self, **options):
            seen.update(options)

        def process_next(self, *, worker_id):
            seen["running"] = True
            while not seen["should_stop"]():
                seen["wait"](0.01)
            return {"processed": False}

    monkeypatch.setattr(album_research, "AlbumResearchProcessor", Processor)

    async def run():
        app = _app({**keys, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
        worker = worker_module.start_album_research_worker(app)
        assert worker_module.start_album_research_worker(app) is worker
        while not seen.get("running"):
            await asyncio.sleep(0.01)
        assert await asyncio.wait_for(worker_module.stop_album_research_worker(app), 5)
        assert app.state.album_research_worker is None and not await worker_module.stop_album_research_worker(app)
    asyncio.run(run())
    assert seen["asks"] is asks


def test_no_album_is_begun_beside_a_request_while_a_page_somebody_waits_for_is(monkeypatch):
    order, given = [], [True, False]
    monkeypatch.setattr(worker_module.foreground_requests, "step_aside", lambda: order.append("aside"))
    first = worker_module._WaitedForFirst(SimpleNamespace(next=lambda: given.pop(0)),
                                          SimpleNamespace(process_next=lambda worker_id: order.append("album") or {"processed": True}))
    assert first.process_next(worker_id="w")["processed"] and not order
    first.process_next(worker_id="w")
    assert order == ["aside", "album"]


@pytest.mark.parametrize("state, answer", [
    ("absent", {"state": "not_found"}), ("has", None), ("unclear", None), ("failed", None), ("not_asked", None)])
@pytest.mark.parametrize("kind", ["album", "artist"])
def test_only_an_answer_that_discogs_lists_nothing_says_that_it_lacks_it(kind, state, answer):
    key = "amber-cedar" if kind == "album" else 7
    asked = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return None

        def execute(self, _sql, params):
            asked.append(params)
            stored = [{"key": key, "state": state, "observed_at": NOW, "asking": False}] if "keys" in params else []
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: stored)

    repository = AlbumResearchPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "fake"}, connect=lambda _url: Connection())
    entry = {"library_id": 3, "subject_kind": kind, "album_key": "amber-cedar" if kind == "album" else None,
             "local_artist_id": 7}
    assert repository.discogs(entry) == answer
    assert (asked[-1]["library_id"], asked[-1]["keys"]) == (3, [key])


# --- The order of the steps, and those after the question ---

def _found(site, **changes):
    page = check_given_page(f"https://{site}/amber", TEXT + "\nReviews", ALBUM)
    return {**page, **changes}


class Steps:
    """Every free step but the matching, each noting that it was asked."""

    def __init__(self, proves=None, waits=None, unasked=None):
        self.proves, self.waits, self.unasked, self.asked = proves, waits, unasked, []

    def look(self, name):
        self.asked.append(name)
        if name == "page_lists" and self.unasked:
            return Look(unasked=True, again=self.unasked[0])
        return Look(proven=_found("shop.example") if name == self.proves else None, again=60.0 if name == self.waits else None)


def _with_steps(repository, calls, asked, **options):
    processor = _processor(repository, calls, **options)
    processor._looks = {name: lambda _album, _links, name=name: (asked.look(name), f"Found by {name}.") for name in processor._looks}
    return processor


LATER = {"answer_id": 3, "library_id": 1, "subject_kind": "album", "album_key": "amber", "local_artist_id": None, "evidence_signature": "s1"}


def test_the_free_steps_run_in_one_order_before_the_question_and_youtube_after_it():
    assert STEPS == ("discogs", "linked_pages", "page_lists", "deezer", "ask", "youtube")
    steps, repository = Steps(), Repository({**ENTRY, "run_id": None}, album=STORED)
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    assert steps.asked == ["discogs", "linked_pages", "page_lists", "deezer"] and repository.compared

    # The order is changed in that one place.
    moved, repository = Steps(proves="youtube"), Repository({**ENTRY, "run_id": None}, album=STORED)
    _with_steps(repository, Calls(), moved, steps=("youtube", "discogs", "ask", "linked_pages")).process_next(worker_id="w")
    assert moved.asked == ["youtube"] and [checked.verdict for checked, *_rest in repository.answers] == ["same"]


def test_the_free_steps_are_made_once_for_an_album_as_it_is_also_where_they_found_nothing():
    free = {**ENTRY, "run_id": None}
    steps, repository = Steps(), Repository(free, album=STORED)
    processor = _with_steps(repository, Calls(), steps, youtube=object(), asks=False)
    for _again in range(2):
        repository.compared = False
        processor.process_next(worker_id="w")
        assert steps.asked == ["discogs", "linked_pages", "page_lists", "deezer"] and repository.compared
    assert repository.free == (STORED["signature"], ("discogs", "linked_pages", "page_lists", "deezer")) and repository.found_adds is False

    # A list of pages that is new here is the one step to make again, and what the others found stays.
    repository.free = (STORED["signature"], ("discogs", "linked_pages", "deezer"))
    processor.process_next(worker_id="w")
    assert steps.asked[4:] == ["page_lists"] and repository.found_adds is True
    # Other tags make it another question.
    repository.stored_album = {**STORED, "signature": "other"}
    processor.process_next(worker_id="w")
    assert steps.asked[5:] == ["discogs", "linked_pages", "page_lists", "deezer"] and repository.free[0] == "other"


def test_an_album_waits_for_a_resting_site_that_lists_it_and_is_asked_about_only_after_that_look():
    free = {**ENTRY, "run_id": None}
    steps, repository = Steps(unasked=(21_600.0,)), Repository(free, album=STORED)
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    # The other free steps go on meanwhile, and none is made twice, however often the site refuses.
    assert steps.asked == ["discogs", "linked_pages", "page_lists", "deezer"] and repository.waits_for == "page_lists" and not repository.compared
    assert repository.free[1] == ("discogs", "linked_pages", "deezer")
    repository.entry = {**free, "waits_for": "page_lists"}
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    assert steps.asked[4:] == ["page_lists"] and repository.waits_for == "page_lists" and not repository.compared

    # Left out for good, it holds no album back; the step stays to be made.
    out, repository.entry = Steps(unasked=(None,)), {**free, "waits_for": "page_lists"}
    _with_steps(repository, Calls(), out).process_next(worker_id="w")
    assert out.asked == ["page_lists"] and repository.compared and repository.free[1] == ("discogs", "linked_pages", "deezer")

    proves, repository.entry = Steps(proves="page_lists"), dict(free)
    _with_steps(repository, Calls(), proves).process_next(worker_id="w")
    assert proves.asked == ["page_lists"] and [checked.verdict for checked, *_rest in repository.answers] == ["same"]


def test_an_album_nobody_asked_about_is_looked_for_on_youtube_once_without_a_run():
    steps, repository = Steps(), Repository(None, album=STORED)
    repository.free = (STORED["signature"], ("discogs", "linked_pages", "page_lists", "deezer"))
    unasked = {**LATER, "answer_id": None, "evidence_signature": STORED["signature"]}
    processor = _with_steps(repository, Calls(), steps, youtube=object(), asks=False)
    for _question in range(2):  # The second time as an album a paid question left open since.
        repository.later = unasked
        processor.process_next(worker_id="w")
    assert steps.asked == ["youtube"] and repository.looked_later == ("amber", "amber") and not repository.answers

    repository.free, repository.later = (STORED["signature"], ()), unasked
    _with_steps(repository, Calls(), Steps(proves="youtube"), youtube=object(), asks=False).process_next(worker_id="w")
    assert [(checked.verdict, provider) for checked, provider, _model in repository.answers] == [("same", "app")]


def test_an_album_whose_paid_rounds_are_over_still_has_its_free_look_when_its_user_repeats_it():
    steps, repository = Steps(waits="linked_pages"), Repository({**ENTRY, "run_id": None}, album=STORED, answered=_open(4))
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    assert steps.asked == ["discogs", "linked_pages"] and repository.waits_for == "linked_pages"
    # Its second look goes on where the first one stopped.
    steps, repository.entry = Steps(proves="deezer"), {**ENTRY, "run_id": None, "waits_for": "linked_pages"}
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    assert steps.asked == ["linked_pages", "page_lists", "deezer"] and [checked.verdict for checked, *_rest in repository.answers] == ["same"]


@pytest.mark.parametrize("step", ["linked_pages", "page_lists", "deezer"])
def test_an_album_waits_for_the_first_step_that_did_not_answer_and_goes_no_further(step):
    steps, repository = Steps(waits=step), Repository({**ENTRY, "run_id": None}, album=STORED)
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    assert steps.asked[-1] == step and repository.waits_for == step and not repository.compared

    # Its second try: those after it are still looked at, and one of them can settle the album.
    again, repository = Steps(waits=step, proves="deezer" if step != "deezer" else None), Repository({**ENTRY, "run_id": None, "waits_for": step}, album=STORED)
    _with_steps(repository, Calls(), again).process_next(worker_id="w")
    assert again.asked == ["discogs", "linked_pages", "page_lists", "deezer"] and bool(repository.answers) == (step != "deezer")


def test_each_free_step_has_a_second_try_of_its_own():
    """A site that fell silent in one step leaves the next step's its wait."""
    steps, repository = Steps(waits="deezer"), Repository({**ENTRY, "run_id": None, "waits_for": "linked_pages"}, album=STORED)
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    assert repository.waits_for == "deezer" and not repository.compared


def test_an_album_the_question_left_open_is_looked_for_on_youtube_once_and_the_answer_stays_with_what_was_asked():
    open_answer = {"id": 3, "round": 2, "rounds": [{"round": 1}, {"round": 2}], "tried": [], "searched": ["amber"], "verdict": "not_sure", "second_opinion_due": False}
    steps, repository = Steps(proves="youtube"), Repository(None, album=STORED, answered=open_answer)
    repository.later = LATER
    processor = _with_steps(repository, Calls(), steps, youtube=object())

    assert processor.process_next(worker_id="w") == {"processed": True, "state": "succeeded"}
    (checked, provider, _model), = repository.answers
    assert (checked.verdict, checked.reason, provider) == ("same", "Found by youtube.", "app")
    assert repository.answered["round"] == 2 and len(repository.answered["rounds"]) == 3 and "sort again" in repository.events
    assert steps.asked == ["youtube"] and repository.looked_later == ("amber",)
    assert processor.process_next(worker_id="w") == {"processed": False}


@pytest.mark.parametrize("album", [None, {**STORED, "signature": "s2"}, {**STORED, "priority": 0}, {**STORED, "priority": None}])
def test_an_album_that_changed_since_is_not_looked_for_there(album):
    steps, repository = Steps(proves="youtube"), Repository(None, album=album)
    repository.later = LATER
    _with_steps(repository, Calls(), steps, youtube=object()).process_next(worker_id="w")
    assert not steps.asked and not repository.answers and repository.looked_later == ("amber",)


def test_without_a_key_youtube_is_no_step_and_its_albums_are_looked_for_once_there_is_one():
    repository = Repository(None, album=STORED)
    repository.later = LATER
    assert _processor(repository, Calls()).process_next(worker_id="w") == {"processed": False} and repository.later


def test_at_youtubes_daily_limit_the_album_waits_for_the_next_day_and_other_work_goes_on():
    class Limited:
        looks = 0

        def look(self, _album):
            self.looks += 1
            raise YouTubePause(NOW + timedelta(hours=9), "the daily limit is reached")

    youtube, repository, now = Limited(), Repository(None, album=STORED), [NOW]
    repository.later = LATER
    processor = _processor(repository, Calls(), clock=lambda: now[0], youtube=youtube)
    for _time in range(3):
        processor.process_next(worker_id="w")
    assert youtube.looks == 1 and repository.later == LATER and not repository.answers
    now[0] += timedelta(hours=9)
    processor.process_next(worker_id="w")
    assert youtube.looks == 2


def test_an_odd_reply_about_one_album_holds_up_no_other():
    class Broken:
        def look(self, _album):
            raise KeyError("snippet")

    repository = Repository(None, album=STORED)
    repository.later = LATER
    _processor(repository, Calls(), youtube=Broken()).process_next(worker_id="w")
    assert repository.looked_later == ("amber",) and not repository.answers


class HeldTwice:
    """The database of ``AlbumResearchPostgresRepository.album`` for one album in two folders, the second without disc numbers."""

    def __init__(self, *, out_of_date=False):
        self.out_of_date = out_of_date

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return None

    def transaction(self):
        return self

    def execute(self, sql, params):
        sql % params  # As the real one, it refuses a statement that names a value it is not given.
        files = [{"id": first + number, "title": title, "corrected_title": None, "duration_seconds": seconds, "disc_number": disc, "track_number": number, "artist": ALBUM["artist"],
                  "folder": folder, "format": "mp3", "image": False, "copy": copy}
                 for copy, (first, folder, disc) in enumerate(((10, "A", 1), (20, "B", None)), 1)
                 for number, (title, seconds) in enumerate(zip(TITLES, SECONDS), 1)]
        rows = []
        if sql is album_research_postgres._ALBUM_SQL:
            rows = [{**{name: value for name, value in STORED.items() if name not in ("tracks", "candidates")}, "album_id": 7, "file_count": len(files),
                     "copies_waiting_since": None, "extra": [{"id": 11, "title": "Song"}, {"id": 21, "title": "Song"}]}]
        elif sql is album_one_copy_postgres._ALBUMS_SQL:
            rows = [{"id": 7, "album_key": "amber", "title": ALBUM["title"], "out_of_date": self.out_of_date, "tracks": files}]
        return SimpleNamespace(fetchall=lambda: rows)


def _held_twice(**options):
    return AlbumResearchPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "x"}, connect=lambda _url: HeldTwice(**options)).album(1, "amber")


def test_every_step_the_question_and_the_check_get_the_songs_of_one_copy(monkeypatch):
    album, seen = _held_twice(), {}
    steps = Steps()
    repository = Repository({**ENTRY, "run_id": None}, album=album)
    processor = _with_steps(repository, Calls(), steps, youtube=object())
    for name, look in list(processor._looks.items()):
        processor._looks[name] = lambda given, links, name=name, look=look: (seen.setdefault(name, given["tracks"]), look(given, links))[1]
    processor.process_next(worker_id="w")
    repository.entry, repository.later, repository.answered = None, {**LATER, "evidence_signature": album["signature"]}, _open(2)
    processor.process_next(worker_id="w")

    asked = Repository({**ENTRY}, album=album)
    calls = Calls(reply(_answer()))
    monkeypatch.setattr(research_module, "check_album", lambda _task, _reply, given, **_readers: seen.setdefault("check", given["tracks"]) and None)
    _processor(asked, calls).process_next(worker_id="w")
    question = calls.asked[0].question.split("Tracks:")[1].split("\n\n")[0].strip().splitlines()

    assert set(seen) == {step for step in STEPS if step != "ask"} | {"check"}
    assert {name: [track["title"] for track in tracks] for name, tracks in seen.items()} == {name: list(TITLES) for name in seen}
    assert len(question) == len(TITLES) and "more than one copy" in calls.asked[0].question


def test_an_album_held_twice_knows_every_file_of_a_song_and_is_another_question_than_all_its_files():
    album = _held_twice()
    assert [track["id"] for track in album["tracks"]] == [10 + number for number in range(1, len(TITLES) + 1)]
    assert sorted(album["copies"]) == [(20 + number, 10 + number) for number in range(1, len(TITLES) + 1)]
    assert album["signature"] != STORED["signature"] and [track["id"] for track in album["extra"]] == [11]
    page = check_given_page("https://shop.example/amber", TEXT + "\nReviews", album)
    assert (page["proves_album"], page["match_kind"], page["file_count"]) == (True, "exact", 2 * len(TITLES))


def test_an_album_whose_copies_are_not_told_apart_yet_waits_and_nothing_is_looked_up():
    album = _held_twice(out_of_date=True)
    assert album["waits_for"] == "copies" and not album["tracks"]
    for entry in ({**ENTRY, "run_id": None}, ENTRY):
        steps, repository = Steps(), Repository(entry, album=album)
        _with_steps(repository, Calls(), steps).process_next(worker_id="w")
        assert repository.waits_for == "copies" and not steps.asked and not repository.answers and not repository.retired


def test_an_album_left_open_before_is_looked_up_again_before_a_deeper_question_is_paid_for():
    steps, repository = Steps(proves="page_lists"), Repository({**ENTRY, "run_id": None}, album=STORED, answered=_open(2))
    _with_steps(repository, Calls(), steps).process_next(worker_id="w")
    (checked, provider, _model), = repository.answers
    assert (checked.verdict, provider, repository.answered["round"], repository.compared) == ("same", "app", 2, False)


def test_the_history_of_an_answer_holds_what_a_row_can():
    answered = {**_open(4), "rounds": [{"round": number} for number in (1, 2, 2, 3, 3, 4, 4, 4)]}
    repository = Repository(None, album=STORED, answered=answered)
    repository.later = LATER
    _with_steps(repository, Calls(), Steps(proves="youtube"), youtube=object()).process_next(worker_id="w")
    assert len(repository.answered["rounds"]) == 8 and repository.answered["rounds"][-1]["provider"] == "app"


def test_a_later_step_whose_answer_cannot_be_stored_holds_up_no_other_album(monkeypatch):
    repository = Repository(None, album=STORED, answered=_open(2))
    repository.later = LATER
    processor = _with_steps(repository, Calls(), Steps(proves="youtube"), youtube=object())
    monkeypatch.setattr(repository, "save_answer", lambda *_args, **_options: 1 / 0)
    assert processor.process_next(worker_id="w")["processed"] and repository.looked_later == ("amber",)


def test_an_album_that_cannot_be_read_for_its_later_look_holds_up_no_other_album(monkeypatch):
    repository = Repository(None, album=STORED, answered=_open(2))
    repository.later = LATER
    processor = _with_steps(repository, Calls(), Steps(proves="youtube"), youtube=object())
    monkeypatch.setattr(repository, "album", lambda *_args, **_options: 1 / 0)
    assert processor.process_next(worker_id="w")["processed"] and repository.looked_later == ("amber",)


class _Text(str):
    """A page's text that can be watched."""


@pytest.mark.parametrize("ends", ["stored", "slip", "crash", "not stored"])
def test_nothing_of_a_page_is_left_once_its_answer_is_stored_or_lost(monkeypatch, ends):
    from music_app.services import album_research
    mark = "Seventeen words of a page that nobody may keep"
    page = _Text(f"{TEXT}\n{mark}")
    watched, repository = weakref.ref(page), Repository(ENTRY, album=STORED)
    answer = _answer(**({"files": []} if ends == "slip" else {}))
    if ends == "crash":
        checked = album_research.check_album

        def broken(*args, **options):
            checked(*args, **options)
            raise RuntimeError("stopped")
        monkeypatch.setattr(album_research, "check_album", broken)
    if ends == "not stored":
        monkeypatch.setattr(repository, "save_answer", lambda *_args, **_options: (_ for _ in ()).throw(RuntimeError("database gone")))
    calls = Calls(reply(answer, pages={PAGE: page}))
    del page

    _processor(repository, calls).process_next(worker_id="w")
    calls.further = calls.slip = None
    gc.collect()

    assert mark not in repr([vars(repository), [vars(given) for given, *_rest in repository.answers]])
    assert watched() is None
    assert ends == "not stored" or repository.answers


def test_a_slip_in_the_table_of_files_is_named_once_and_then_nothing_of_the_table_is_used():
    repository = Repository(ENTRY, album=STORED)
    calls = Calls(reply(_answer(files=[]), pages={PAGE: TEXT}))

    _processor(repository, calls).process_next(worker_id="w")

    assert "F1, F2, F3, F4, F5 is missing" in calls.slip and calls.further is None
    checked = repository.answers[0][0]
    assert checked.verdict == "same" and "F1, F2, F3, F4, F5 is missing" in checked.note  # Our own comparison proves it.
    assert not any(page.get("file_pairs") for page in checked.pages)


def test_a_repeat_that_gives_up_takes_away_no_proof_the_first_answer_had():
    repository = Repository(ENTRY, album=STORED)
    calls = Calls()

    def ask_providers(_request, *, put_right, **_options):
        assert put_right("claude", reply(_answer(files=[]), pages={PAGE: TEXT}))
        return ResearchKey("claude", 1, "x"), reply(_answer("not_sure", pages=[]), pages={PAGE: TEXT})
    calls.ask_providers = ask_providers
    _processor(repository, calls).process_next(worker_id="w")

    checked = repository.answers[0][0]
    assert checked.verdict == "same" and checked.pages[0]["proves_album"]


def test_files_that_changed_while_the_question_was_asked_leave_the_album_undecided():
    repository = Repository(ENTRY, album=STORED)
    calls, ask = Calls(reply(_answer(), pages={PAGE: TEXT})), Calls.ask_providers

    def changed_meanwhile(*args, **options):
        repository.stored_album = {**STORED, "signature": "other files"}
        return ask(calls, *args, **options)
    calls.ask_providers = changed_meanwhile

    _processor(repository, calls).process_next(worker_id="w")

    checked = repository.answers[0][0]
    assert (checked.verdict, checked.note) == ("not_sure", "The files changed while the question was asked.") and not checked.pages
