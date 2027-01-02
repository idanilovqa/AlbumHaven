"""The corrections read of a gallery response names its library, so that the index on (library_id, album_key) answers
it."""
from __future__ import annotations

from music_app.services import musicbrainz_correction_display as display
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed


class _Connection:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return type("Cursor", (), {"fetchall": lambda _self: []})()


def test_the_corrections_read_names_its_library():
    connection = _Connection()
    display.project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, {
        "albums": [{"key": "a", "name": "A", "album_artist": "Avlen"}]}, connect=lambda _url: connection)
    ((sql, _params),) = connection.calls
    where = " ".join(sql.split()).rsplit(" where ", 1)[1]
    assert where.startswith("albums.library_id = (select library_id from active_library) and albums.album_key = any(")


def _index_conditions(plan):
    found = [plan["Index Cond"]] if plan.get("Relation Name") == "local_albums" and "Index Cond" in plan else []
    return found + [condition for child in plan.get("Plans", []) for condition in _index_conditions(child)]


def test_live_the_corrections_read_of_a_page_looks_its_albums_up_by_library_and_key(monkeypatch):
    """By key alone the index on (library_id, album_key) is read from end to end, one entry per album of the library."""
    setup_url, *_rest = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("set local enable_seqscan = off")
        ((plan,),) = [row.values() for row in connection.execute(
            "explain (format json) " + display._PAYLOAD_SQL, {"album_keys": ["rel-cedar", "rel-else"]}).fetchall()]
        conditions = _index_conditions(plan[0]["Plan"])
        assert any("library_id" in condition and "album_key" in condition for condition in conditions), conditions
