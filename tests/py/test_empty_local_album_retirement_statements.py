"""How many statements retiring vacated albums costs: one read when no album was emptied, and beyond it only the
carries of the choices an emptied album holds and the one carry of everything else. What each statement does is proven on Postgres in the live file."""
import re

import pytest

from music_app.services import emptied_album_choices
from music_app.services.empty_local_album_retirement import (
    _CARRY_SQL, CARRIED_TABLES, CarriedTable, retire_vacated_local_albums)
from music_app.services.emptied_album_choices import KINDS

NO_CHOICE = {"id": 41, "successor_key": "owner::next", "successor_artist_id": 7, "holds_rating": False, "holds_carried": False,
             **{kind.holds: False for kind in KINDS}}


class _Connection:
    """``held``: what each emptied album holds, a row for each album its songs went to."""

    def __init__(self, held):
        choices = [{**NO_CHOICE, "id": 41 - place, **row} for place, row in enumerate(held)]
        self.reads, self.statements = [[{"id": row["id"]} for row in choices], choices], []

    def execute(self, sql, _parameters=None):
        self.statements.append(" ".join(sql.split()))
        rows = self.reads.pop(0) if self.reads else []
        return type("Cursor", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: None})()


@pytest.mark.parametrize(("emptied", "expected"), [
    ([], []),
    # The read of its choices deletes an album that holds nothing.
    ([{}], []),
    ([{"holds_carried": True}], ["with vacated as materialized", "delete from library.local_albums"]),
    ([{"holds_carried": True, "successor_key": None}], ["delete from library.local_albums"]),
    ([{"holds_rating": True, "successor_key": None}], ["select vacated.library_id", "delete from library.local_albums"]),
    ([{}, {"holds_rating": True, "holds_carried": True}],
     ["select vacated.library_id", "with vacated as materialized", "delete from library.local_albums"]),
])
def test_a_retirement_runs_only_the_statements_the_emptied_albums_need(emptied, expected):
    connection = _Connection(emptied)
    retire_vacated_local_albums(connection, [(40, None), (41, 50)])
    read, *rest = connection.statements
    assert read.startswith("select album.id from ")
    assert not any(kind.held in read for kind in KINDS), "the read every move makes asks for no choice"
    assert not any(table.table in read for table in CARRIED_TABLES), "nor for anything else an album may hold"
    if emptied:
        choices = rest.pop(0)
        assert all(table.is_held().split(" limit")[0] in choices for table in CARRIED_TABLES), "nothing carried goes unasked"
        assert choices.startswith("with emptied as materialized ( select album.id, successor.album_key as successor_key")
        assert "delete from library.local_albums" in choices
    assert len(rest) == len(expected)
    assert all(statement.startswith(start) for statement, start in zip(rest, expected)), rest


@pytest.mark.parametrize("held, expected", [([{"holds_chosen_cover": True}], 4), ([{}], 1), ([], 1)])
def test_a_caller_that_knows_an_album_was_emptied_saves_the_first_read(held, expected):
    connection = _Connection(held)
    del connection.reads[0]
    retire_vacated_local_albums(connection, [(41, 50)], known_empty=True)
    assert connection.statements[0].startswith("with emptied as materialized (")
    assert len(connection.statements) == expected


def test_a_place_in_a_subsection_is_held_by_the_album_and_goes_to_each_of_its_successors():
    connection = _Connection([{}])
    retire_vacated_local_albums(connection, [(41, 50)])
    assert "from library.artist_subsection_albums places" in connection.statements[1].split(" as holds_carried")[0]
    carry = " ".join(_CARRY_SQL.split())
    assert carry.count("insert into library.artist_subsection_albums") == 1
    assert carry.count("delete from library.artist_subsection_albums") == 1


# Every table a move carries, by name: copied row by row, or moved with its rows' ids. A table added to the carry is
# added here.
COPIED = ["app.album_ratings", "app.album_disc_ratings", "library.local_album_artist_identities",
          "library.album_tag_sources", "library.album_page_requests", "library.web_release_pages", "library.web_facts",
          "library.album_page_copies", "library.album_research_states", "library.genre_gaps",
          "library.album_cover_verdicts", "library.album_cover_pair_verdicts",
          "library.local_album_type_choices"]
MOVED = ["library.web_facts", "library.web_facts", "library.research_answers", "library.research_steps"]


def test_one_statement_carries_every_carried_table_and_a_retirement_without_choices_takes_five():
    assert sorted(table.table for table in CARRIED_TABLES if not table.moves) == sorted(COPIED)
    assert sorted(table.table for table in CARRIED_TABLES if table.moves) == sorted(MOVED)

    connection = _Connection([{"holds_rating": True, "holds_carried": True}])
    retire_vacated_local_albums(connection, [(41, 50)])
    read, asked, logged, carry, delete = connection.statements
    assert [statement.split(" ", 1)[0] for statement in (read, asked, logged, carry, delete)] == ["select", "with", "select", "with", "delete"]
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


def test_songs_that_went_to_several_albums_cost_one_statement_more_however_many_the_albums():
    """The one that queues their artists to be matched again, as the release was picked by hand."""
    everything = {**dict.fromkeys(NO_CHOICE, True), "holds_release_unlink": False, "successor_artist_id": 7}
    for albums, parts in ((1, 2), (1, 250), (25, 10)):
        moves = [(album, 1000 * (album + 1) + part) for album in range(albums) for part in range(parts)]
        connection = _Connection([
            {**everything, "id": album, "successor_key": f"owner::{successor}"} for album, successor in moves])
        retire_vacated_local_albums(connection, moves)
        assert len(connection.statements) == 20
        assert sum("insert into ops.metadata_enrichment_jobs" in sent for sent in connection.statements) == 1


@pytest.mark.parametrize("held", [("holds_chosen_cover",), ("holds_chosen_cover", "holds_additional_artwork")])
def test_a_choice_costs_its_own_carry_and_the_read_of_what_is_dropped(held):
    connection = _Connection([dict.fromkeys(held, True)])
    retire_vacated_local_albums(connection, [(41, 50)])
    assert len(connection.statements) == 4 + len(held)


def test_a_row_that_moves_goes_to_one_of_several_albums_and_a_copied_one_may_say_less_there():
    for table in CARRIED_TABLES:
        assert not table.moves or "takes_over" in table.split or table.split == "false", table.table
    page = CarriedTable("library.pages", keys=("md5({}url)",), copied=("url", "proves"), split="vacated.takes_over",
                        split_values={"proves": "false"})
    copied = " ".join(page.statement().split())
    assert "held.album_key = vacated.album_key and (not vacated.split or vacated.takes_over)" in copied
    assert "select held.library_id, held.new_album, held.url, case when held.was_split then false else held.proves end from" in copied
    note = " ".join(CarriedTable("library.notes", moves=True, keys=("id",), split="vacated.takes_over").statement().split())
    assert "was_split" not in note and "(not vacated.split or vacated.takes_over)" in note


def test_every_kind_of_choice_says_what_is_lost_of_it_and_the_read_of_what_is_dropped_asks_for_each():
    for kind in KINDS:
        assert kind.lost, f"{kind.holds} would go without a word"
        for label, lost in kind.lost:
            assert f"'{label}' as label where {lost}" in emptied_album_choices._DROPPED_SQL, label


def test_the_mark_of_a_year_edit_is_told_from_a_persons_by_the_source_the_edit_writes():
    from music_app.services import scan_cache_persistence

    assert emptied_album_choices.EDIT_SPLIT_SOURCE == scan_cache_persistence._SOURCE
