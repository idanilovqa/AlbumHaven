"""An album no strict search has a cover for: a looser search, and Claude picks the same album or none."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from music_app.services.release_cover_choice import loosely_found_cover, possible_covers

ALBUM = {"artist": "Percival", "title": "Zakazane Piosenki", "kind": "Album", "tracks": 17, "cover_choices_judged": ""}


class _Claude:
    def __init__(self, answer, stop_reason="end_turn"):
        self.asked, self._answer, self._stop = [], answer, stop_reason
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **request):
        self.asked.append(request["messages"][0]["content"])
        return SimpleNamespace(stop_reason=self._stop, content=[SimpleNamespace(type="text", text=json.dumps(self._answer))])


def _item(number, artist, title, url="https://cdn.example/{}.jpg"):
    return {"id": number, "title": title, "artist": {"name": artist}, "nb_tracks": 17, "record_type": "album", "cover_xl": url.format(number)}


def _shop(*items):
    asked = []
    return asked, lambda url: (asked.append(url), {"data": list(items)})[1]


FOUND = (_item(7, "Percival Schuttenbach", "Zakazane piosenki"), _item(8, "Zakazany Chor", "Piosenki zakazane"))


def test_claude_picks_the_same_album_under_another_artist_name():
    claude = _Claude({"number": 1})
    assert loosely_found_cover(ALBUM, read=_shop(*FOUND)[1], client=claude) == ("https://cdn.example/7.jpg", "7,8")
    [question] = claude.asked
    assert "artist: Percival; album: Zakazane Piosenki" in question and "1. artist: Percival Schuttenbach" in question


@pytest.mark.parametrize("answer", [{"number": None}, {"number": 0}, {"number": 3}, {"number": True}, [1]])
def test_no_or_an_impossible_choice_is_no_cover_and_the_list_is_remembered(answer):
    assert loosely_found_cover(ALBUM, read=_shop(*FOUND)[1], client=_Claude(answer)) == ("", "7,8")


def test_a_declined_answer_is_no_cover():
    assert loosely_found_cover(ALBUM, read=_shop(*FOUND)[1], client=_Claude({"number": 1}, "refusal"))[0] == ""


def test_the_same_list_is_never_asked_about_twice_and_a_new_one_is():
    claude = _Claude({"number": None})
    assert loosely_found_cover({**ALBUM, "cover_choices_judged": "7,8"}, read=_shop(*FOUND)[1], client=claude) == ("", "")
    assert claude.asked == []
    loosely_found_cover({**ALBUM, "cover_choices_judged": "7"}, read=_shop(*FOUND)[1], client=claude)
    assert len(claude.asked) == 1


def test_the_same_name_needs_no_question_and_without_a_key_nothing_else_is_taken():
    claude = _Claude({"number": 1})
    assert loosely_found_cover(ALBUM, read=_shop(FOUND[0], _item(9, "PERCIVAL", "Zakazane piosenki"))[1], client=claude) == (
        "https://cdn.example/9.jpg", "")
    assert claude.asked == []
    assert loosely_found_cover(ALBUM, read=_shop(*FOUND)[1], client=None) == ("", "")


def test_what_cannot_be_the_album_is_never_shown():
    asked, read = _shop(
        _item(1, "Ethel Cain", "Inbred"),  # the artist's other album
        _item(2, "Glen Hansard", "Covers and other songs from a long tour"),  # one word in common
        _item(3, "Ethel Cain", "Covers", "https://cdn.example/cover//1000.jpg"),  # no picture
    )
    assert possible_covers("Ethel Cain", "Ethel Cain: Covers", read) == [] and len(asked) == 2
    assert loosely_found_cover({"artist": "Ethel Cain", "title": "Ethel Cain: Covers"}, read=read, client=None) == ("", "")
    assert possible_covers("A", "B", lambda _url: None) == []
