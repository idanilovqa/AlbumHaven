"""`GET /album-covers`: the covers of the albums a page names, and what it refuses before any read."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.py.test_duplicate_copy_review_api import http_get
from tests.py.test_read_route_request_overhead import _LIBRARY_ID, _TOKEN, _measure, read_app  # noqa: F401 (fixture)


def _repository(monkeypatch, routes):
    asked = []

    class Repository:
        def __init__(self, _config):
            pass

        def load_album_covers(self, album_ids, *, library_id):
            asked.append((list(album_ids), library_id))
            return [{"album_id": album_id, "cover_revision": f"r{album_id}", "selected_covers_loaded": False}
                    for album_id in album_ids]

    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", Repository)
    return asked


def test_the_covers_are_read_once_in_the_actors_own_library_and_rechecked(read_app, monkeypatch):
    app, routes, resolver = read_app
    asked = _repository(monkeypatch, routes)

    def run(count):
        asked.clear()
        counts, body = _measure(app, resolver, "/album-covers?ids=" + ",".join(str(1 + index) for index in range(count)))
        assert asked == [(list(range(1, count + 1)), _LIBRARY_ID)]
        assert [cover["album_id"] for cover in body["covers"]] == list(range(1, count + 1))
        return counts

    # Perimeter: one resolution in one hop. Route: the read, the re-check and the projection in one hop.
    assert run(1) == run(routes.ALBUM_COVERS_LIMIT) == {"resolutions": 2, "hops": 2}


@pytest.mark.parametrize("ids", ["", "0", "-1", "a", "1,,2", "1.5", "%D9%A1", "9223372036854775808"])
def test_an_unusable_list_of_albums_is_refused_before_any_read(read_app, monkeypatch, ids):
    app, routes, _resolver = read_app
    asked = _repository(monkeypatch, routes)

    status, _body = asyncio.run(http_get(app, f"/album-covers?ids={ids}", _TOKEN))

    assert (status, asked) == (400, [])


def test_more_albums_than_one_request_may_name_are_refused(read_app, monkeypatch):
    app, routes, _resolver = read_app
    asked = _repository(monkeypatch, routes)
    ids = ",".join(str(1 + index) for index in range(routes.ALBUM_COVERS_LIMIT + 1))

    status, _body = asyncio.run(http_get(app, f"/album-covers?ids={ids}", _TOKEN))

    assert (status, asked) == (400, [])


def test_the_largest_address_leaves_half_of_4_kb_for_the_rest_of_the_request(read_app):
    _app, routes, _resolver = read_app

    page = Path("music_app/static/js/runtime/gallery-refresh-and-status.js").read_text(encoding="utf-8")
    assert f"const ALBUM_COVERS_LIMIT = {routes.ALBUM_COVERS_LIMIT};" in page, "the page asks for as many"
    assert len("/album-covers?ids=" + ",".join([str(2**63 - 1)] * routes.ALBUM_COVERS_LIMIT)) <= 2048


def test_the_covers_need_the_gallerys_own_right():
    from music_app.services.private_route_boundary import private_action_for_route

    assert private_action_for_route("GET", "/album-covers") == private_action_for_route("GET", "/view-data")
