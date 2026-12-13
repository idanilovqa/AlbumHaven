from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest


def test_file_does_not_use_flask_fixture_or_app_context():
    text = Path(__file__).read_text(encoding="utf-8")

    assert "tests.py." + "flask_fixtures" not in text
    assert "app." + "app_context(" not in text


@pytest.mark.parametrize(
    "dependencies",
    [
        pytest.param({}, id="missing-all"),
        pytest.param(
            {
                "logger": SimpleNamespace(info=lambda *args, **kwargs: None),
                "library_state": {"file_cache": {}},
            },
            id="missing-config",
        ),
        pytest.param(
            {
                "config": {},
                "library_state": {"file_cache": {}},
            },
            id="missing-logger",
        ),
        pytest.param(
            {
                "config": {},
                "logger": SimpleNamespace(info=lambda *args, **kwargs: None),
            },
            id="missing-library-state",
        ),
    ],
)
def test_apply_cover_selection_requires_explicit_dependencies(dependencies):
    from music_app.routes.api_cover_helpers import apply_cover_selection_for_tracks

    with pytest.raises(ValueError, match="config, logger, and library_state"):
        apply_cover_selection_for_tracks(set(), **dependencies)


def test_apply_cover_path_wrapper_forwards_linked_remote_cover_fields(monkeypatch):
    from music_app.routes import api_cover_helpers

    captured = {}

    def capture(track_paths, **kwargs):
        captured.update(track_paths=track_paths, **kwargs)
        return [], None

    monkeypatch.setattr(api_cover_helpers, "apply_cover_selection_for_tracks", capture)
    logger = object()
    library_state = {"file_cache": {}}

    result = api_cover_helpers.apply_cover_path_for_tracks(
        {r"D:\\Music\\Album\\01.flac"},
        None,
        remote_cover_url="https://i.scdn.co/image/fixture",
        remote_cover_thumbnail_url="https://i.scdn.co/image/fixture-small",
        remote_cover_source="spotify",
        remote_cover_source_label="Spotify",
        remote_cover_album_url="https://open.spotify.com/album/fixture",
        remote_cover_width=1400,
        remote_cover_height=1400,
        config={"TESTING": True},
        logger=logger,
        library_state=library_state,
    )

    assert result == ([], None)
    assert captured == {
        "track_paths": {r"D:\\Music\\Album\\01.flac"},
        "cover_path": None,
        "remote_cover_url": "https://i.scdn.co/image/fixture",
        "remote_cover_thumbnail_url": "https://i.scdn.co/image/fixture-small",
        "remote_cover_source": "spotify",
        "remote_cover_source_label": "Spotify",
        "remote_cover_album_url": "https://open.spotify.com/album/fixture",
        "remote_cover_width": 1400,
        "remote_cover_height": 1400,
        "config": {"TESTING": True},
        "logger": logger,
        "library_state": library_state,
        "cover_revision": None,
        "selected_local_cover_source_path": None,
        "schedule_cache_update": True,
        "include_problematic_album": True,
        "manual_selection": True,
        "local_cover_dimensions": None,
        "selected_local_cover_source_path": None,
    }


def test_cover_selection_does_not_build_global_problematic_files_payload(
    monkeypatch, tmp_path
):
    from music_app.routes import api_cover_helpers

    track_path = str(tmp_path / "song.mp3")
    library_state = {
        "albums": [],
        "file_cache": {track_path: {"path": track_path}},
    }
    monkeypatch.setattr(
        api_cover_helpers,
        "build_problematic_albums_payload",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("Cover selection must not build the global Problematic Files payload")
        ),
        raising=False,
    )
    monkeypatch.setattr(
        api_cover_helpers,
        "find_albums_by_track_paths_in_albums",
        lambda *_args: [{"key": "album-1"}],
    )
    detail_calls = []
    monkeypatch.setattr(
        api_cover_helpers,
        "build_problematic_album_detail_payload",
        lambda album_key, **_kwargs: detail_calls.append(album_key)
        or {"key": album_key},
    )

    updated_albums, updated_problematic_album = (
        api_cover_helpers.apply_cover_selection_for_tracks(
            {track_path},
            remote_cover_url="https://images.example/cover.jpg",
            config={"TESTING": True},
            logger=object(),
            library_state=library_state,
            schedule_cache_update=False,
        )
    )

    assert updated_albums == [{"key": "album-1"}]
    assert updated_problematic_album == {"key": "album-1"}
    assert detail_calls == ["album-1"]


@pytest.mark.parametrize("selection, expected", [
    ([{"kind": "local", "path": "album/cover.jpg"}], str(Path("album/cover.jpg"))),
    ([], None),
])
def test_a_committed_ordered_selection_is_published_to_the_running_library(selection, expected):
    # Runs the real service: a stub hid an argument it no longer accepts, so every changed save answered 503.
    from music_app.routes.api_cover_helpers import publish_ordered_cover_selection_for_tracks

    path = "album/01.flac"
    library_state = {"file_cache": {path: {"cover_path": "album/old.jpg"}}, "albums": []}

    revision = "a" * 64 if selection else None

    publish_ordered_cover_selection_for_tracks(library_state, {path}, selection, cover_revision=revision)

    assert library_state["file_cache"][path]["cover_path"] == expected
    assert library_state["file_cache"][path].get("cover_revision") == revision
