"""The comparison of the cover judges: it sends nothing unless told to, and counts a wrong cover judged right."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services.cover_judgment import FIRST_MODEL, SECOND_MODEL
from tests.py.test_cover_judgment import art, said

_SPEC = importlib.util.spec_from_file_location("compare_cover_judges", Path(__file__).parents[2] / "scripts" / "compare-cover-judges.py")
judges = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(judges)


@pytest.fixture
def covers(tmp_path):
    for kind in ("amber", "blue"):
        (tmp_path / f"{kind}.jpg").write_bytes(art(kind))
    path = tmp_path / "covers.json"
    path.write_text(json.dumps([
        {"artist": "Amberline", "title": "Amber Cedar", "picture": "amber.jpg", "label": "right"},
        {"artist": "Amberline", "title": "Amber Cedar", "picture": "blue.jpg", "references": ["amber.jpg"], "label": "wrong", "group": "no text"}]),
        encoding="utf-8")
    return path


def test_without_an_approval_only_the_estimate_is_printed(covers, monkeypatch, capsys):
    from music_app.services import album_research_calls

    monkeypatch.setattr(album_research_calls, "ResearchCalls", lambda *_a, **_k: pytest.fail("nothing may be sent"))
    assert judges.main([str(covers)]) == 0
    printed = capsys.readouterr().out
    assert "Nothing was sent" in printed and FIRST_MODEL in printed and SECOND_MODEL in printed


def test_an_approval_names_the_pictures_and_the_most_they_may_cost(covers, monkeypatch, capsys):
    from music_app.services import album_research_calls, album_research_ledger_postgres

    monkeypatch.setattr(album_research_ledger_postgres, "ResearchLedger", type("Ledger", (), {"__init__": lambda self, _config: None}))
    monkeypatch.setattr(album_research_calls, "ResearchCalls", lambda *_a, **_k: SimpleNamespace(
        ask_providers=lambda _request: pytest.fail("nothing may be sent")))
    with pytest.raises(SystemExit, match="3 pictures were approved, and the list has 2"):
        judges.main([str(covers), "--approve", "3", "5"])
    assert judges.main([str(covers), "--approve", "2", "0.001"]) == 0
    assert "Stopped at the approved cost" in capsys.readouterr().out


def test_a_wrong_cover_judged_right_is_counted_for_each_model_and_group(covers):
    entries = judges.load(covers)
    answers = {FIRST_MODEL: [said(), said()], SECOND_MODEL: [said(), None]}

    results = judges.compare(entries, lambda request: answers[request.models["claude"]].pop(0))

    assert results[FIRST_MODEL]["no text"]["wrong covers accepted"] == "1 of 1 (100.0%)"
    assert results[SECOND_MODEL]["all"]["wrong covers accepted"] == "0 of 1 (0.0%)"
    assert results[SECOND_MODEL]["no text"]["wrong covers not sure"] == "1 of 1 (100.0%)"


def test_an_unlabelled_entry_stops_before_anything_is_asked(covers):
    covers.write_text(json.dumps([{"artist": "a", "title": "b", "picture": "amber.jpg", "label": "maybe"}]), encoding="utf-8")
    with pytest.raises(SystemExit, match="Entry 1"):
        judges.load(covers)
