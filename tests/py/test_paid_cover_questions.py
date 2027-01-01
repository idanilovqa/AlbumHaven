"""Every place that can send a paid question about covers, with cover checks off: nothing is asked and no money is held.
The kinds of question come from the code, so a new one fails here until it has its place below. Nothing is paid: every
answer is made up."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from music_app.services import cover_judgment
from music_app.services.cover_check_approval import COVER_CHECKS, EDITION_COVERS
from music_app.services.cover_judgment import (
    EDITION_QUESTION, NOT_SURE, RIGHT, TWO_COVERS, AlbumNames, PairVerdict, Verdict, check_request, edition_pair_request, pair_request,
    read_picture)
from tests.py.test_cover_judgment import (
    BY_ID, FOUND, FRONT, FRONTS, NOW, REISSUE, SILENT, TWO_DATED, Calls, Repository, Writer, _current, album, art, candidate, said, step)
from tests.py.test_cover_paper_strip import STRIP, _said_before, _showing, strip
from tests.py.test_edition_covers import answer, art as edition_art, run  # noqa: F401

MUSIC_APP = Path(cover_judgment.__file__).parents[1]
NAMES, PICTURE = AlbumNames("Amberline", "Amber Cedar", 1993), art("amber", 600)
# The web search of an earlier version: its cost still counts, and nothing builds its question any more.
RETIRED = {"cover_search"}
# Modules that only work out what a question would cost.
ESTIMATES = {"cover_check_approval", "cover_judgment_cost"}


def _calls_in(tree, name):
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)
            and name == (node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None))]


def _functions_calling(tree, name):
    """The innermost functions that call ``name``."""
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    return {min((one for one in functions if call in ast.walk(one)), key=lambda one: one.end_lineno - one.lineno).name
            for call in _calls_in(tree, name)}


QUESTIONS = ast.parse(Path(cover_judgment.__file__).read_text(encoding="utf-8"))
BUILDERS = _functions_calling(QUESTIONS, "ResearchRequest")
# The kinds of question the code can build, by the task names it gives them.
KINDS = {getattr(cover_judgment, name.id) for call in _calls_in(QUESTIONS, "ResearchRequest") for given in call.keywords if given.arg == "task"
         for name in ast.walk(given.value) if isinstance(name, ast.Name) and name.id.isupper()}
# One question of each kind, for the ledger's own test on Postgres.
REQUESTS = [check_request(NAMES, PICTURE, []), check_request(NAMES, PICTURE, [], again=True), pair_request(NAMES, PICTURE, PICTURE, years=(1993, 2011)),
            edition_pair_request(NAMES, PICTURE, PICTURE), edition_pair_request(NAMES, PICTURE, PICTURE, again=True)]


# --- The places: each brings an album to the point where only that question is left ---

def _known(repository, raw, verdict, *, due=False):
    repository.save_verdict(repository.row, read_picture(raw)[0], Verdict(verdict, "It said so.", paper_strip=False),
                            names=AlbumNames.of(repository.row), provider="claude", model="m", now=NOW, second_opinion_due=due)


def _looks(repository, writer, **how):
    return repository, lambda calls: step(repository, writer, calls, times=2, **how)


def _first_look(tmp_path, _run):
    return _looks(Repository(album(candidates=[candidate(FOUND)])), Writer(), web={FOUND: art("amber")})


def _second_look(tmp_path, _run):
    repository = Repository(album(candidates=[candidate(FOUND)]))
    _known(repository, art("amber"), NOT_SURE, due=True)
    return _looks(repository, Writer(), web={FOUND: art("amber")})


def _strip(tmp_path, _run):
    """A cover found right before the question named strips, beside the same artwork without one."""
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)])
    _said_before(repository, writer, seen=None)
    repository.editions = [{"signature": read_picture(art("amber"))[0], "problem": "too_small", "url": REISSUE}]
    return _looks(repository, writer, web={FOUND: art("amber")})


def _sticker(tmp_path, _run):
    """The release's own front, proven by its id: all that is asked is what was added to it."""
    return _looks(Repository(album(**BY_ID, candidates=[candidate(FOUND)]), priority=0), Writer(),
                  web={FRONT: art("amber"), FOUND: art("blue")}, fronts=FRONTS)


def _two_covers(tmp_path, _run):
    repository = Repository(album(candidates=TWO_DATED))
    for kind in ("amber", "blue"):
        _known(repository, art(kind), RIGHT)
    return _looks(repository, Writer(_current(tmp_path)), web={FOUND: art("amber"), REISSUE: art("blue", 600)})


def _other_edition(_tmp_path, run, *, doubted=False):  # noqa: F811
    built = run("sun", "moon", times=0)
    if doubted:
        built.repository.save_pair_verdict(
            built.repository.row, read_picture(edition_art("sun"))[0], read_picture(edition_art("moon", 500))[0],
            PairVerdict(NOT_SURE, None, "Unclear.", None, "neither"), second_opinion_due=True, question_version=EDITION_QUESTION)
    return built.repository, lambda calls: run("sun", "moon", repository=built.repository, writer=built.writer, calls=calls, times=2)


def _doubted_edition(tmp_path, run):  # noqa: F811
    return _other_edition(tmp_path, run, doubted=True)


PLACES = {
    "first look": ("cover_check", _first_look, said()),
    "second look": ("cover_check_again", _second_look, said(NOT_SURE, **SILENT)),
    "paper strip": ("cover_check", _strip, STRIP),
    "sticker": ("cover_check", _sticker, said(additions=["sticker"])),
    "two covers": ("cover_pair", _two_covers, {"verdict": NOT_SURE, "reason": "Unclear."}),
    "other edition": ("edition_pair", _other_edition, answer(TWO_COVERS)),
    "other edition, second look": ("edition_pair_again", _doubted_edition, answer(NOT_SURE)),
}


def _switched(repository, *, line, approval, album_says):
    """The three places the switch is read: by the line that hands out albums to judge, before each question, and in the
    album's own row. Returns the list of questions that were about to be sent."""
    claim, tried = repository.claim, []
    repository.claim = lambda *, judging, **how: claim(judging=judging and line, **how)
    repository.may_ask = lambda entry: tried.append(entry) or approval
    repository.row["checks_on"] = album_says
    return tried


def test_every_kind_of_paid_cover_question_has_its_place_here_and_its_approval():
    assert KINDS == {kind for kind, _place, _answer in PLACES.values()} == {request.task for request in REQUESTS}
    assert KINDS == {*COVER_CHECKS.tasks, *EDITION_COVERS.tasks} - RETIRED


def test_a_cover_question_is_built_and_sent_only_where_the_switch_is_read_first():
    built, sent = set(), set()
    for path in MUSIC_APP.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in ("ResearchRequest", *BUILDERS)):
            continue
        tree = ast.parse(text)
        senders = set().union(*(_functions_calling(tree, name) for name in BUILDERS))
        if senders and path.stem not in ESTIMATES:
            built |= {(path.stem, name) for name in senders}
            sent |= {(path.stem, name) for name in _functions_calling(tree, "ask_providers")}
        if path.stem != "cover_judgment" and ("cover" in path.stem or "edition" in path.stem):
            assert not _calls_in(tree, "ResearchRequest"), path.stem
    assert built == {("cover_judgment_processor", "ask"), ("cover_judgment_processor", "_pair"), ("edition_covers", "_ask")}
    assert sent == {("cover_judgment_processor", "ask_paid")}


@pytest.mark.parametrize("place", PLACES)
def test_with_cover_checks_on_the_place_asks_its_question(tmp_path, run, place):  # noqa: F811
    """Else the tests below would say nothing."""
    kind, build, answered = PLACES[place]
    repository, look = build(tmp_path, run)
    _switched(repository, line=True, approval=True, album_says=True)
    calls = Calls(*[answered] * 4)
    look(calls)
    assert calls.asked and calls.asked[0].task == kind


@pytest.mark.parametrize("place", PLACES)
def test_with_cover_checks_off_no_place_asks_or_comes_near_it(tmp_path, run, place):  # noqa: F811
    _kind, build, answered = PLACES[place]
    repository, look = build(tmp_path, run)
    tried = _switched(repository, line=False, approval=False, album_says=False)
    calls = Calls(*[answered] * 4)
    look(calls)
    assert calls.asked == tried == []


@pytest.mark.parametrize("place", PLACES)
def test_checks_switched_off_while_an_album_is_looked_at_stop_its_question(tmp_path, run, place):  # noqa: F811
    _kind, build, answered = PLACES[place]
    repository, look = build(tmp_path, run)
    tried = _switched(repository, line=True, approval=False, album_says=True)
    calls = Calls(*[answered] * 4)
    look(calls)
    assert calls.asked == [] and tried
