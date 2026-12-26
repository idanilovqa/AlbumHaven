"""folder_review_for: an edition's albums' folders as Combine lists them, read by key from the stored track paths
in one statement, each folder carrying its album and that album's disc in the edition; no folder is read."""
from __future__ import annotations

import pytest

from music_app.services.album_folder_combine import folder_review_for, folder_sources


class Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)


class Connection:
    def __init__(self, rows):
        self.rows = rows
        self.statements = []

    def execute(self, query, params=None):
        self.statements.append((query, params))
        return Rows(self.rows)


def _row(album_key, path, number, title):
    return {"album_key": album_key, "album_title": album_key.split("::")[-1], "path": path, "track_number": number,
            "disc_number": 1, "title": title, "tagged_disc_number": None, "total_discs": "1"}


def test_each_albums_folder_comes_with_its_album_and_disc_in_edition_order(monkeypatch):
    monkeypatch.setattr("os.walk", lambda *_a, **_k: pytest.fail("no folder is walked"))
    monkeypatch.setattr("os.listdir", lambda *_a, **_k: pytest.fail("no folder is listed"))
    rows = [
        _row("harbor::tidal atlas cd1", r"X:\Music\Harbor Band\Tidal Atlas (CD1)\01 - South Reef.flac", 1, "South Reef"),
        _row("harbor::tidal atlas cd1", r"X:\Music\Harbor Band\Tidal Atlas (CD1)\02 - Low Light.flac", 2, "Low Light"),
        _row("harbor::tidal atlas cd2", r"X:\Music\Harbor Band\Tidal Atlas (CD2)\01 - Far Shore.flac", 1, "Far Shore"),
    ]
    connection = Connection(rows)

    review = folder_review_for(connection, 4, [{"album_key": "harbor::tidal atlas cd2", "disc_number": 2},
                                                {"album_key": "harbor::tidal atlas cd1", "disc_number": 1}])

    [(query, params)] = connection.statements
    assert params == {"library_id": 4, "album_keys": ["harbor::tidal atlas cd2", "harbor::tidal atlas cd1"]}
    assert "album_key = any(" in query and "scan_cache_stale is false" in query
    assert [(row["album_key"], row["disc_number"], row["folder_path"], [t["path"] for t in row["tracks"]])
            for row in review] == [
        ("harbor::tidal atlas cd1", 1, r"X:\Music\Harbor Band\Tidal Atlas (CD1)", [rows[0]["path"], rows[1]["path"]]),
        ("harbor::tidal atlas cd2", 2, r"X:\Music\Harbor Band\Tidal Atlas (CD2)", [rows[2]["path"]]),
    ]
    assert [row["album_title"] for row in review] == ["tidal atlas cd1", "tidal atlas cd2"]
    assert review[0]["tracks"][1] == {"path": rows[1]["path"], "track_number": 2, "disc_number": 1,
                                      "title": "Low Light", "tagged_disc_number": None, "total_discs": "1"}


def test_an_album_in_two_folders_gives_one_row_per_folder_and_no_keys_read_nothing():
    rows = [_row("a", "/m/Band/Album/01 - One.flac", 1, "One"), _row("a", "/hoard/Album (more)/02 - Two.flac", 2, "Two")]
    review = folder_review_for(Connection(rows), 1, [{"album_key": "a", "disc_number": 1}])
    assert [(row["folder_path"], row["disc_number"]) for row in review] == [("/hoard/Album (more)", 1),
                                                                            ("/m/Band/Album", 1)]

    connection = Connection(rows)
    assert folder_review_for(connection, 1, []) == [] and connection.statements == []


def test_folder_sources_groups_disc_folders_into_their_album_folder():
    tracks = [{"path": "/m/Band/Album/CD1/01 - One.flac"}, {"path": "/m/Band/Album/CD2/01 - Two.flac"},
              {"path": "/hoard/Album/03 - Three.flac"}]
    assert [source["folder_path"] for source in folder_sources(tracks)] == ["/hoard/Album", "/m/Band/Album"]
