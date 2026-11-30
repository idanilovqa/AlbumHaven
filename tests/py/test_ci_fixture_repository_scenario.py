import json

import pytest

from tests.py.test_ci_fixture_loader import _load_fixture_loader_module


DATABASE_URL = "postgresql://album_haven_migrator_f_123@localhost/album_haven_ci_f_123"


def _scenarios(tmp_path, overrides):
    path = tmp_path / "fixture-scenarios.json"
    path.write_text(json.dumps({"looseTracks": {"profile": "functional-core", "exceptionOverrides": overrides}}),
                    encoding="utf-8")
    return path


class _Connection:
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
            self.tracks if "from library.local_tracks" in sql else [])
        return self

    def fetchall(self):
        return self.rows


@pytest.mark.parametrize("loaded", [True, False])
def test_repository_scenario_seeds_one_exception_override_per_loaded_fixture_track(tmp_path, monkeypatch, loaded):
    loader = _load_fixture_loader_module()
    path = _scenarios(tmp_path, [{"trackRef": "track-one", "exceptionType": "Non-album rarity"},
                                 {"trackRef": "track-two", "exceptionType": "Interview"}])
    connection = _Connection([("track-one", 11, "/owned/one.mp3"), ("track-two", 12, "/owned/two.mp3")]
                             if loaded else [("track-one", 11, "/owned/one.mp3")])
    monkeypatch.setattr(loader, "validate_connected_identity", lambda *_args: None)
    kwargs = dict(fixture_root=tmp_path / "unused", profile="functional-core", scenario="looseTracks",
                  database_url=DATABASE_URL, connect=lambda _url: connection, repository_scenarios_path=path)
    if not loaded:
        with pytest.raises(ValueError, match="not fully loaded"):
            loader.load_fixture_scenario(**kwargs)
        assert not any("insert into" in sql for sql, _ in connection.operations)
        return
    loader.load_fixture_scenario(**kwargs)
    inserts = [params for sql, params in connection.operations if "insert into library.exception_overrides" in sql]
    assert inserts == [
        (7, 11, "/owned/one.mp3", json.dumps({"exception_type": "Non-album rarity"})),
        (7, 12, "/owned/two.mp3", json.dumps({"exception_type": "Interview"})),
    ]


@pytest.mark.parametrize("overrides", [
    [],
    [{"trackRef": "track-one"}],
    [{"trackRef": "track-one", "exceptionType": "Interview"}, {"trackRef": "track-one", "exceptionType": "Interview"}],
])
def test_repository_scenario_rejects_incomplete_definitions_before_connecting(tmp_path, overrides):
    loader = _load_fixture_loader_module()
    with pytest.raises(ValueError):
        loader.load_fixture_scenario(
            fixture_root=tmp_path, profile="functional-core", scenario="looseTracks", database_url=DATABASE_URL,
            connect=lambda _url: pytest.fail("incomplete scenario connected"),
            repository_scenarios_path=_scenarios(tmp_path, overrides),
        )


def test_checked_in_loose_tracks_scenario_names_unique_functional_core_tracks():
    loader = _load_fixture_loader_module()
    definition = json.loads(loader.REPOSITORY_SCENARIOS_PATH.read_text(encoding="utf-8"))["looseTracks"]
    refs = [override["trackRef"] for override in definition["exceptionOverrides"]]
    assert definition["profile"] == "functional-core"
    assert len(refs) == len(set(refs)) == 19
