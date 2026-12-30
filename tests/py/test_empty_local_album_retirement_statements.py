"""How many statements retiring vacated albums costs: one read when no album was emptied, and beyond it only the
carries of the choices an emptied album holds and the one carry of everything else. What each statement does is proven on Postgres in the live file."""
import re

import pytest

from music_app.services import emptied_album_choices
from music_app.services.empty_local_album_retirement import _CARRY_SQL, CARRIED_TABLES, retire_vacated_local_albums
from music_app.services.emptied_album_choices import KINDS

NO_CHOICE = {"id": 41, "successor_key": "owner::next", "holds_rating": False, "holds_carried": False,
             **{kind.holds: False for kind in KINDS}}


class _Connection:
    def __init__(self, emptied):
        self.emptied, self.statements = emptied, []

    def execute(self, sql, _parameters=None):
        self.statements.append(" ".join(sql.split()))
        rows = self.emptied if self.statements[-1].startswith("select album.id") else []
        return type("Cursor", (), {"fetchall": lambda _self: rows})()


@pytest.mark.parametrize(("emptied", "expected"), [
    ([], []),
    ([NO_CHOICE], ["delete from library.local_albums"]),
    ([{**NO_CHOICE, "holds_carried": True}], ["with vacated as materialized", "delete from library.local_albums"]),
    ([{**NO_CHOICE, "holds_carried": True, "successor_key": None}], ["delete from library.local_albums"]),
    ([{**NO_CHOICE, "holds_rating": True}], ["select vacated.library_id", "delete from library.local_albums"]),
    ([NO_CHOICE, {**NO_CHOICE, "holds_rating": True, "holds_carried": True}],
     ["select vacated.library_id", "with vacated as materialized", "delete from library.local_albums"]),
])
def test_a_retirement_runs_only_the_statements_the_emptied_albums_need(emptied, expected):
    connection = _Connection(emptied)
    retire_vacated_local_albums(connection, [(40, None), (41, 50)])
    read, *rest = connection.statements
    assert read.startswith("select album.id from unnest(")
    assert "held." not in read and not any(kind.held in read for kind in KINDS), "the read every move makes asks for nothing else"
    if emptied:
        assert rest.pop(0).startswith("select album.id, successor.album_key as successor_key, coalesce(")
    assert len(rest) == len(expected)
    assert all(statement.startswith(start) for statement, start in zip(rest, expected)), rest


@pytest.mark.parametrize("emptied, expected", [([NO_CHOICE], 2), ([], 1)])
def test_a_caller_that_knows_an_album_was_emptied_saves_the_first_read(emptied, expected):
    connection = _Connection(emptied)
    retire_vacated_local_albums(connection, [(41, 50)], known_empty=True)
    assert connection.statements[0].startswith("select album.id, successor.album_key as successor_key")
    assert len(connection.statements) == expected


def test_what_is_carried_is_asked_for_in_every_table_the_carry_names():
    connection = _Connection([NO_CHOICE])
    retire_vacated_local_albums(connection, [(41, 50)])
    asked = connection.statements[1].split(" as holds_carried")[0]
    for table in CARRIED_TABLES:
        assert re.search(rf"from {table.table} held where [^)]* and {re.escape(table.worth)} limit 1", asked), table.table
        assert table.worth in _CARRY_SQL, table.table
    assert "library.artist_subsection_albums" in asked


# Every table a move carries, by name: copied row by row, or moved with its rows' ids. A table added to the carry is
# added here.
COPIED = ["app.album_ratings", "app.album_disc_ratings", "library.local_album_artist_identities",
          "library.album_tag_sources", "library.album_page_requests", "library.web_release_pages",
          "library.album_page_copies", "library.album_research_states", "library.genre_gaps",
          "library.album_cover_verdicts", "library.album_cover_pair_verdicts",
          "library.track_identity_tag_requests",
          "library.local_album_type_choices"]
MOVED = ["library.web_facts", "library.web_facts", "library.research_answers", "library.research_steps"]


def test_one_statement_carries_every_carried_table_and_a_retirement_without_choices_takes_five():
    assert sorted(table.table for table in CARRIED_TABLES if not table.moves) == sorted(COPIED)
    assert sorted(table.table for table in CARRIED_TABLES if table.moves) == sorted(MOVED)

    connection = _Connection([{**NO_CHOICE, "holds_rating": True, "holds_carried": True}])
    retire_vacated_local_albums(connection, [(41, 50)])
    read, asked, logged, carry, delete = connection.statements
    assert [statement.split(" ", 1)[0] for statement in (read, asked, logged, carry, delete)] == ["select", "select", "select", "with", "delete"]
    for table in COPIED:
        assert carry.count(f"insert into {table} as own (") == 1, table
    for table in set(MOVED):
        assert carry.count(f"update {table} carried set ") == MOVED.count(table), table
    assert len(re.findall(r"carried_\d+ as \(", carry)) == len(COPIED) + len(MOVED), "one step for each table"
    for other in (read, asked, logged, delete):
        assert " as own (" not in other and " carried set " not in other

    nothing = _Connection([])
    retire_vacated_local_albums(nothing, [(41, 50)])
    assert len(nothing.statements) == 1


def test_an_album_that_holds_every_kind_of_choice_costs_nineteen_statements_however_many_were_emptied():
    """The two reads, what is dropped, each kind's carry, the ratings' log, the one carry of everything else, and the delete. An album
    holds either a release picked by hand or an unlink."""
    everything = {**dict.fromkeys(NO_CHOICE, True), "holds_release_unlink": False, "successor_key": "owner::next"}
    for albums in (1, 25, 250):
        connection = _Connection([{**everything, "id": album} for album in range(albums)])
        retire_vacated_local_albums(connection, [(album, 1000 + album) for album in range(albums)])
        assert len(connection.statements) == 19


@pytest.mark.parametrize("held", [("holds_chosen_cover",), ("holds_chosen_cover", "holds_additional_artwork")])
def test_a_choice_costs_its_own_carry_and_the_read_of_what_is_dropped(held):
    connection = _Connection([{**NO_CHOICE, **dict.fromkeys(held, True)}])
    retire_vacated_local_albums(connection, [(41, 50)])
    assert len(connection.statements) == 4 + len(held)


def test_every_kind_of_choice_says_what_is_lost_of_it_and_the_read_of_what_is_dropped_asks_for_each():
    for kind in KINDS:
        assert kind.lost, f"{kind.holds} would go without a word"
        for label, lost in kind.lost:
            assert f"'{label}' as label where {lost}" in emptied_album_choices._DROPPED_SQL, label


def test_the_mark_of_a_year_edit_is_told_from_a_persons_by_the_source_the_edit_writes():
    from music_app.services import scan_cache_persistence

    assert emptied_album_choices.EDIT_SPLIT_SOURCE == scan_cache_persistence._SOURCE
