import json

import pytest

from tests.py.test_ci_fixture_loader import _load_fixture_loader_module


DATABASE_URL = "postgresql://album_haven_migrator_f_123@localhost/album_haven_ci_f_123"
SCENARIO = {
    "looseAlbums": {
        "profile": "synthetic-large-library",
        "albumExceptionOverrides": [
            {"exceptionType": "Interview", "albumRefs": ["album-a"]},
            {"exceptionType": "Non-album rarity", "albumRefs": ["album-b"]},
        ],
        "expectedLooseTracks": 3,
        "expectedArtistLooseTracks": {"Artist A": 2},
    },
}
TRACKS = [("album-a", "Artist A", 11, "/a/1.mp3"), ("album-a", "Artist A", 12, "/a/2.mp3"),
          ("album-b", "Artist B", 21, "/b/1.mp3")]


class Connection:
    def __init__(self, tracks):
        self.tracks = tracks
        self.operations = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params):
        self.operations.append((sql, params))
        self.rows = [(7,)] if "from library.libraries" in sql else (
            self.tracks if "from library.local_albums" in sql else [])
        return self

    def fetchall(self):
        return self.rows


def _run(tmp_path, monkeypatch, tracks, **overrides):
    loader = _load_fixture_loader_module()
    scenarios = tmp_path / "fixture-scenarios.json"
    scenarios.write_text(json.dumps({"looseAlbums": {**SCENARIO["looseAlbums"], **overrides}}), encoding="utf-8")
    connection = Connection(tracks)
    prepared = []
    monkeypatch.setattr(loader, "validate_connected_identity", lambda conn, url: None)
    monkeypatch.setattr(loader, "prepare_relation_projection", prepared.append)
    loader.load_fixture_scenario(
        fixture_root=tmp_path, profile="synthetic-large-library", scenario="looseAlbums",
        database_url=DATABASE_URL, connect=lambda _url: connection, repository_scenarios_path=scenarios,
    )
    return connection, prepared


def test_album_scenario_marks_every_track_of_each_album_loose_then_publishes_projections(tmp_path, monkeypatch):
    connection, prepared = _run(tmp_path, monkeypatch, TRACKS)
    inserts = [params for sql, params in connection.operations if "insert into library.exception_overrides" in sql]
    assert [(track_id, key, json.loads(payload)) for _library, track_id, key, payload in inserts] == [
        (11, "/a/1.mp3", {"exception_type": "Interview"}),
        (12, "/a/2.mp3", {"exception_type": "Interview"}),
        (21, "/b/1.mp3", {"exception_type": "Non-album rarity"}),
    ]
    assert prepared == [DATABASE_URL]


@pytest.mark.parametrize("failure", ["missing-album", "track-count", "artist-count"])
def test_album_scenario_writes_nothing_unless_the_loaded_albums_match(tmp_path, monkeypatch, failure):
    tracks = TRACKS[:2] if failure == "missing-album" else TRACKS
    overrides = {"expectedLooseTracks": 4} if failure == "track-count" else (
        {"expectedArtistLooseTracks": {"Artist A": 3}} if failure == "artist-count" else {})
    with pytest.raises(ValueError):
        _run(tmp_path, monkeypatch, tracks, **overrides)


def test_album_scenario_rejects_another_profile_before_connecting(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="another profile"):
        _run(tmp_path, monkeypatch, TRACKS, profile="functional-core")
