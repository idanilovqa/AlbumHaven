"""How many statements retiring vacated albums costs: one read when no album was emptied, and beyond it only the
carries of what an emptied album holds. What each statement does is proven on Postgres in the live file."""
import pytest

from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
from music_app.services import emptied_album_choices
from music_app.services.emptied_album_choices import KINDS

NO_CHOICE = {"id": 41, "successor_key": "owner::next", "successor_artist_id": 7, **{kind.holds: False for kind in KINDS}}
NOTHING = {"holds_album_rating": False, "holds_disc_rating": False, "holds_artist_identity": False}


class _Connection:
    def __init__(self, emptied, choices=()):
        choices = list(choices) or [{**NO_CHOICE, "id": 41 - place} for place in range(len(emptied))]
        emptied = [{**row, "id": choice["id"]} for row, choice in zip(emptied, choices)]
        self.reads, self.statements = [emptied, choices], []

    def execute(self, sql, _parameters=None):
        self.statements.append(" ".join(sql.split()))
        rows = self.reads.pop(0) if self.reads else []
        return type("Cursor", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: None})()


@pytest.mark.parametrize(("emptied", "expected"), [
    ([], []),
    # The read of its choices deletes an album that holds nothing.
    ([NOTHING], []),
    ([{**NOTHING, "holds_artist_identity": True}],
     ["insert into library.local_album_artist_identities", "delete from library.local_albums"]),
    ([{**NOTHING, "holds_album_rating": True}],
     ["select vacated.library_id", "insert into app.album_ratings", "delete from library.local_albums"]),
    ([NOTHING, {**NOTHING, "holds_disc_rating": True}],
     ["select vacated.library_id", "insert into app.album_disc_ratings", "delete from library.local_albums"]),
])
def test_a_retirement_runs_only_the_statements_the_emptied_albums_need(emptied, expected):
    connection = _Connection(emptied)
    retire_vacated_local_albums(connection, [(40, None), (41, 50)])
    read, *rest = connection.statements
    assert read.startswith("select exists")
    assert not any(kind.held in read for kind in KINDS), "the read every move makes asks for no other choice"
    if emptied:
        choices = rest.pop(0)
        assert choices.startswith("with emptied as materialized ( select album.id, successor.album_key as successor_key")
        assert "delete from library.local_albums" in choices
    assert len(rest) == len(expected)
    assert all(statement.startswith(start) for statement, start in zip(rest, expected)), rest


def test_an_album_that_holds_every_kind_of_choice_costs_twenty_statements_however_many_were_emptied():
    """The two reads, what is dropped, each kind's carry, the ratings' log and carries, and the delete. An album
    holds either a release picked by hand or an unlink."""
    everything = {**dict.fromkeys(NO_CHOICE, True), "holds_release_unlink": False, "successor_key": "owner::next"}
    for albums in (1, 25, 250):
        connection = _Connection([dict.fromkeys(NOTHING, True)] * albums,
                                 [{**everything, "id": album} for album in range(albums)])
        retire_vacated_local_albums(connection, [(album, 1000 + album) for album in range(albums)])
        assert len(connection.statements) == 20


def test_songs_that_went_to_several_albums_cost_one_statement_more_however_many_the_albums():
    """The one that queues their artists to be matched again, as the release was picked by hand."""
    everything = {**dict.fromkeys(NO_CHOICE, True), "holds_release_unlink": False, "successor_artist_id": 7}
    for albums, parts in ((1, 2), (1, 250), (25, 10)):
        moves = [(album, 1000 * (album + 1) + part) for album in range(albums) for part in range(parts)]
        connection = _Connection([dict.fromkeys(NOTHING, True)] * len(moves), [
            {**everything, "id": album, "successor_key": f"owner::{successor}"} for album, successor in moves])
        retire_vacated_local_albums(connection, moves)
        assert len(connection.statements) == 21
        assert sum("insert into ops.metadata_enrichment_jobs" in sent for sent in connection.statements) == 1


@pytest.mark.parametrize("held", [("holds_chosen_cover",), ("holds_chosen_cover", "holds_additional_artwork")])
def test_a_choice_costs_its_own_carry_and_the_read_of_what_is_dropped(held):
    connection = _Connection([NOTHING], [{**NO_CHOICE, **dict.fromkeys(held, True)}])
    retire_vacated_local_albums(connection, [(41, 50)])
    assert len(connection.statements) == 4 + len(held)


def test_the_read_of_what_is_dropped_asks_only_for_the_kinds_the_emptied_albums_hold():
    held = ("holds_chosen_cover", "holds_queue_row")
    connection = _Connection([NOTHING], [{**NO_CHOICE, **dict.fromkeys(held, True)}])
    retire_vacated_local_albums(connection, [(41, 50)])
    (read,) = [sent for sent in connection.statements if "cross join lateral ( select" in sent and " as label " in sent]
    for kind in KINDS:
        for label, _lost in kind.lost:
            assert (f"'{label}' as label" in read) == (kind.holds in held), label
    assert "delete from library.ignored_repairs" not in read
    assert read.count("delete from") == 2, "the two tables of the Edits Queue's rows"


def test_every_kind_of_choice_says_what_is_lost_of_it_and_the_read_of_what_is_dropped_asks_for_each():
    for kind in KINDS:
        assert kind.lost, f"{kind.holds} would go without a word"
        for label, lost in kind.lost:
            assert f"'{label}' as label where {lost}" in emptied_album_choices._dropped_sql(KINDS), label


def test_the_mark_of_a_year_edit_is_told_from_a_persons_by_the_source_the_edit_writes():
    from music_app.services import scan_cache_persistence

    assert emptied_album_choices.EDIT_SPLIT_SOURCE == scan_cache_persistence._SOURCE


def test_the_carry_of_an_unlink_works_out_its_rows_once():
    """Nearly all its time is planning: the rows it takes were written out, and planned, twice."""
    from music_app.services import emptied_album_choices

    assert emptied_album_choices._UNLINK_CARRY.count("distinct on") == 1


def test_the_match_of_known_artists_is_queued_without_the_library_sweep():
    """A split that keeps a choice queues its artists: planned with the sweep over every album, that took longer than
    any other statement of the choices."""
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_release_identity_postgres import enqueue_artists

    sent = []

    class Connection:
        def execute(self, sql, parameters):
            sent.append((sql, parameters))
            return self

        def fetchone(self):
            return {"enqueued": 2}

    assert enqueue_artists(Connection(), [7, 9], reason="album_split", observed_at=datetime.now(timezone.utc)) == 2
    [(sql, parameters)] = sent
    assert parameters["local_artist_ids"] == [7, 9]
    assert "albums_due" not in sql and "local_album_musicbrainz_releases" not in sql
