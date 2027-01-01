"""Moving paid research to another database, without one: what the import writes for an album, by which key, and what it
leaves alone. The statements themselves run in the Postgres tests."""
from __future__ import annotations

import json

import pytest

from scripts import move_album_research as move

FACT = {"subject_kind": "release", "field": "genre", "value": "art rock", "url": "https://reviews.example/a", "told_by_album_key": None}
TOLD = {**FACT, "subject_kind": "artist", "value": "folk", "told_by_album_key": "amber"}
ALBUM = {"kind": "album", "key": "amber", "answers": [], "pages": [], "steps": [], "missing": False, "tag_source": None,
         "facts": [FACT, TOLD, {**FACT, "field": "label", "value": "Fixture Records"}],
         "copies": [{"url": "https://shop.example/amber", "page_hash": "0" * 64, "answer": {"tracks": []}, "model": "m", "asked_at": "2026-12-20T10:00:00+00:00"}],
         "genre_asked": {"lacks": ["album", "artist"], "asked_at": "2026-12-21T10:00:00+00:00"}}
SITES = {"kind": "sites", "sites": [{"host": "shop.example", "link_count": 4, "first_seen_at": None, "last_seen_at": None, "searched_in_vain": 2,
                                     "refused_count": 0, "refused_at": None}]}
COSTS = {"kind": "costs", "costs": [{"provider": "claude", "month": "2026-12", "task": "album_search", "model": "m", "calls": 7, "cost_usd": "1.25"}]}


class Connection:
    def __init__(self):
        self.executed, self.commits = [], 0

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        return self

    def fetchone(self):
        return {"library_id": 1}

    def fetchall(self):
        return []

    def commit(self):
        self.commits += 1


class Repository:
    def __init__(self, present):
        self.present = present

    def album(self, _library_id, key):
        return self.present.get(key)


def _import(lines, present, head=None):
    connection, said = Connection(), []
    counts = move.import_research(Repository(present), connection, [json.dumps(head or {"album_research": move.FORMAT, "subjects": 1}),
                                                                   *map(json.dumps, lines)], progress=said.append)
    return connection, counts, said


def _written(connection, sql):
    return [params for statement, params in connection.executed if statement == sql]


def test_what_was_paid_for_beside_an_answer_is_written_for_the_album_by_its_own_keys():
    connection, counts, said = _import([ALBUM, SITES, COSTS], {"amber": {"priority": None, "artist_id": 44}})

    (copies,) = _written(connection, move._INSERT_COPIES_SQL)
    assert (copies["library_id"], copies["album_key"]) == (1, "amber") and json.loads(copies["rows"]) == ALBUM["copies"]
    (asked,) = _written(connection, move._INSERT_GENRE_ASKED_SQL)
    assert (asked["album_key"], asked["lacks"], asked["asked_at"]) == ("amber", ["album", "artist"], "2026-12-21T10:00:00+00:00")
    of_album, of_artist = _written(connection, move._INSERT_FACTS)
    assert json.loads(of_album["rows"]) == [FACT] and of_album["album_key"] == "amber", "the genres alone: other facts belong to an answer"
    assert json.loads(of_artist["rows"]) == [TOLD] and (of_artist["album_key"], of_artist["local_artist_id"]) == (None, 44)
    (sites,) = _written(connection, move._INSERT_SITES_SQL)
    assert json.loads(sites["rows"]) == SITES["sites"]
    assert counts["albums with nothing left to ask"] == 1 and counts["sites"] == 1 and counts["paid calls in the other database"] == 7
    assert said == ["1 of 1"]
    for sql in (move._INSERT_COPIES_SQL, move._INSERT_GENRE_ASKED_SQL, move._INSERT_SITES_SQL, move._INSERT_FACTS):
        assert "on conflict" in sql, "a second import of the same file writes nothing twice"


def test_an_album_that_is_not_there_gets_nothing_and_the_costs_are_never_written_into_this_ledger():
    connection, counts, _said = _import([ALBUM, COSTS], {})
    assert counts["albums not there"] == 1
    assert not [sql for sql, _params in connection.executed if "insert" in sql.casefold() or "update" in sql.casefold() or "delete" in sql.casefold()]
    assert "research_calls" not in "".join(sql for sql, _params in connection.executed)


def test_nothing_the_import_writes_is_a_tag_correction_or_a_choice_nobody_made():
    answers = [{"provider": "claude", "answered_at": "2026-12-20T10:00:00+00:00"}, {"provider": "app", "answered_at": "2026-12-22T10:00:00+00:00"}]
    connection, _counts, _said = _import([{**ALBUM, "answers": answers}], {"amber": {"priority": None, "artist_id": None}})
    written = " ".join(sql for sql, _params in connection.executed).casefold()
    (asked,) = _written(connection, move._ASKED_SQL)
    assert (asked["album_key"], asked["asked_at"]) == ("amber", "2026-12-20T10:00:00+00:00"), "paid for there: here it does not wait for a first question"
    assert "correction" not in written and "album_tag_sources" not in written and "chosen_at" not in move._INSERT_COPIES_SQL
    assert len(_written(connection, move._INSERT_FACTS)) == 1, "without its artist here, what was told of the artist is left out"


def test_an_older_file_is_read_and_another_file_is_refused():
    _connection, counts, said = _import([{**ALBUM, "copies": None, "genre_asked": None}], {"amber": {"priority": None, "artist_id": 1}}, head={"album_research": 4})
    assert counts["albums with nothing left to ask"] == 1 and said == []
    with pytest.raises(SystemExit):
        _import([], {}, head={"album_research": 99})
    with pytest.raises(SystemExit):
        _import([], {}, head=["album_research"])


def test_progress_is_said_every_few_hundred_and_at_the_end():
    said = []
    for done in range(1, 451):
        move._progress(done, 450, said.append)
    assert said == ["200 of 450", "400 of 450", "450 of 450"]
