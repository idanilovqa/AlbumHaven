"""Cover searches and Cover Look Up use an album's names as they are corrected now."""
from __future__ import annotations

import pytest

from music_app.services import cover_lookup_tasks as tasks
from music_app.services import cover_refresh_execution as execution
from music_app.services import musicbrainz_correction_display as display

CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://nowhere"}
NAMES = {"display_title": "Amber Cedars", "display_artist": "Amberline Trio", "display_year": "1992", "artist_corrected": True}


@pytest.mark.parametrize("corrected, searched", [
    (None, ("Amberline", "Amber Cedar", 2004)), (NAMES, ("Amberline Trio", "Amber Cedars", 1992))])
def test_the_background_search_asks_by_the_corrected_names(monkeypatch, tmp_path, corrected, searched):
    asked = []
    monkeypatch.setattr(execution.cover_refresh_provider, "ensure_best_cover_for_folder",
                        lambda **query: asked.append((query["artist"], query["album"], query["year"])) or (None, False, {}))
    execution.execute_cover_job(
        job={"folder": tmp_path, "album_id": 3, "artist": "Amberline", "album": "Amber Cedar", "year": 2004, "corrected_names": corrected},
        image_extensions={".jpg"}, user_agent="Tests/1.0", cover_cache=None, force_search=False, allow_apple_web_fallback=False,
        allow_apple_web_fallback_when_has_cover=False, negative_cache_ttl_seconds=None)
    assert asked == [searched]


class Connection:
    def __init__(self, rows):
        self.rows, self.reads = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, _sql, values):
        self.reads.append(values["album_ids"])
        return self

    def fetchall(self):
        return self.rows


def test_corrected_names_are_one_read_for_all_albums_and_a_failed_read_is_no_undo():
    connection = Connection([{"id": 3, "display_title": "Amber Cedars", "display_artist": None, "display_year": None}])
    assert display.corrected_names(CONFIG, [5, 3, None, 3], connect=lambda _url: connection) == {3: {"display_title": "Amber Cedars"}}
    assert connection.reads == [[3, 5]]

    def broken(_url):
        raise OSError("down")

    failed = display.corrected_names(CONFIG, [3], connect=broken)
    assert failed is None and display.with_corrected_names({"album_id": 3, **NAMES}, failed) == {"album_id": 3, **NAMES}


def test_an_undone_correction_goes_and_a_credited_name_stays():
    assert display.with_corrected_names({"id": 3, "name": "Amber Cedar", **NAMES}, {}) == {"id": 3, "name": "Amber Cedar"}
    assert display.with_corrected_names({"id": 3, "display_artist": "Credited"}, {}) == {"id": 3, "display_artist": "Credited"}
    assert display.with_corrected_names({"album_id": 3}, {3: NAMES}) == {"album_id": 3, **NAMES}


def test_album_details_say_that_the_shown_artist_is_a_correction():
    album = {"name": "Amber Cedar", "album_artist": "Amberline"}
    display._apply_shown_rows(album, [{"field": "album_artist", "proposed_value": "Amberline Trio"}])
    assert (album["display_artist"], album["artist_corrected"]) == ("Amberline Trio", True)


def test_the_notification_list_names_its_albums_as_corrected_now(monkeypatch):
    reads = []
    monkeypatch.setattr(tasks, "corrected_names", lambda _config, ids: reads.append(ids) or {3: NAMES})
    listed = tasks._with_names_as_corrected_now(
        [{"id": "a", "album_payload": {"album_id": 3}}, {"id": "b", "album_payload": {"album_id": 4, "display_title": "Undone"}}, {"id": "c"}], CONFIG)
    assert listed == [{"id": "a", "album_payload": {"album_id": 3, **NAMES}}, {"id": "b", "album_payload": {"album_id": 4}}, {"id": "c"}]
    assert reads == [[3, 4]]
