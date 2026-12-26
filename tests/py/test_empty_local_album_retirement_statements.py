"""How many statements retiring vacated albums costs: one read when no album was emptied, and beyond it only the
carries of what an emptied album holds. What each statement does is proven on Postgres in the live file."""
import pytest

from music_app.services.empty_local_album_retirement import retire_vacated_local_albums

NOTHING = {"holds_album_rating": False, "holds_disc_rating": False, "holds_artist_identity": False}


class _Connection:
    def __init__(self, emptied):
        self.emptied, self.statements = emptied, []

    def execute(self, sql, _parameters=None):
        self.statements.append(" ".join(sql.split()))
        rows = self.emptied if len(self.statements) == 1 else []
        return type("Cursor", (), {"fetchall": lambda _self: rows})()


@pytest.mark.parametrize(("emptied", "expected"), [
    ([], []),
    ([NOTHING], ["delete from library.local_albums"]),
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
    assert len(rest) == len(expected)
    assert all(statement.startswith(start) for statement, start in zip(rest, expected)), rest
