"""An album detail in Problematic Files reads the album's MusicBrainz problem only when it may have one.

The detail's keyed look at the persisted index says whether a current item carries no MusicBrainz label; only then
are the problem's reads left out. A labelled item, an album marked for the next index pass, an index that is not
ready and an album the index does not list all keep the reads.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.routes import api_read_asgi_routes as routes
from music_app.services import problematic_index
from tests.e2e.support import isolatedPostgres

KEY = "rel-cedar"


class _Connection:
    def __init__(self, row):
        self._row = row

    def execute(self, _sql, _params=None):
        return SimpleNamespace(fetchone=lambda: self._row)


def _repository(url="postgresql://fixture"):
    # The test environment switches the index off; these tests read it.
    return SimpleNamespace(_config={problematic_index.ENABLED_KEY: "1"}, _use_shared_connection_pool=True,
                           _database_url=url)


@pytest.mark.parametrize("row, expected", [
    ({"missing": False, "musicbrainz_unlabelled": True}, {"musicbrainz_unlabelled": True}),
    ({"missing": False, "musicbrainz_unlabelled": False}, {}),
    # A reader of an older statement, or a fake of it: the index did not say.
    ({"missing": False}, {}),
    (None, {}),
])
def test_the_index_look_tells_its_caller_only_of_a_current_unlabelled_item(row, expected):
    answer = {}
    problematic_index.listed_as_missing(_repository(), KEY, _Connection(row), answer)
    assert answer == expected


def _route_reads(monkeypatch, route, unlabelled):
    read = []

    class Repository:
        def __init__(self, _config):
            pass

        def build_problematic_file_detail_payload(self, album_key, *, answer=None):
            if unlabelled:
                answer["musicbrainz_unlabelled"] = True
            return {"key": album_key, "problem_reasons": ["Missing year"]}

    monkeypatch.setattr(routes, "_is_postgres_utility_projection_request", lambda _request: True)
    monkeypatch.setattr(routes, "_app_config", lambda _request: {})
    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(routes, "_project_album_payload_for_request", lambda _request, payload, **_options: payload)
    monkeypatch.setattr(routes, "project_album_problem_into_problematic_detail",
                        lambda _request, _payload: read.append("problem"))
    monkeypatch.setattr(routes, "project_correction_into_problematic_detail",
                        lambda _request, _payload: read.append("correction"))
    request = SimpleNamespace(query_params={"album_key": KEY})
    response = (routes.utilities_problematic_file_detail(request, KEY) if route == "path"
                else routes.utilities_problematic_file_detail_query(request))
    assert response.status_code == 200
    return read


@pytest.mark.parametrize("index_readable", [True, False])
def test_a_loose_group_has_no_album_label_to_read_whether_or_not_the_index_answers(monkeypatch, index_readable):
    from music_app.services import library_browse_postgres as browse

    monkeypatch.setattr(problematic_index, "refresh", lambda _repository: index_readable)
    monkeypatch.setattr(problematic_index, "indexed_loose_group_detail", lambda _repository, key: {"key": key})
    key = browse._problematic_loose_group_key("root 1, folder a")
    answer: dict = {}
    if index_readable:
        repository = object.__new__(browse.PostgresLibraryBrowseRepository)
        assert repository.build_problematic_file_detail_payload(key, answer=answer) == {"key": key}
    else:
        # The fallback that follows reads the database: only the answer, set before it, is checked here.
        class Stop(Exception):
            pass

        def stop(*_args, **_kwargs):
            raise Stop

        monkeypatch.setattr(problematic_index, "duplicate_results_readable", stop)
        with pytest.raises(Stop):
            object.__new__(browse.PostgresLibraryBrowseRepository).build_problematic_file_detail_payload(
                key, answer=answer)
    assert answer == {"musicbrainz_unlabelled": True}


@pytest.mark.parametrize("route", ["path", "query"])
def test_a_detail_whose_current_item_has_no_label_skips_the_problem_reads_and_keeps_the_correction(
        monkeypatch, route):
    assert _route_reads(monkeypatch, route, unlabelled=True) == ["correction"]


@pytest.mark.parametrize("route", ["path", "query"])
def test_a_detail_the_index_did_not_clear_reads_the_problem_as_before(monkeypatch, route):
    assert _route_reads(monkeypatch, route, unlabelled=False) == ["problem", "correction"]


def _live_answer(setup_url):
    answer = {}
    with isolatedPostgres._connect(setup_url) as connection:
        assert problematic_index.listed_as_missing(_repository(setup_url), KEY, connection, answer) is False
    return answer


def _item(setup_url, album_id, item):
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            """insert into library.problematic_index_items
                 (library_id, item_key, album_id, sort_name, sort_artist, sort_year, sort_key, search_text, item)
               select id, %s, %s, 'a', 'a', '1993', %s, 'a', %s::jsonb from library.libraries
               where name = 'Local Library'
               on conflict (library_id, item_key) do update set item = excluded.item, album_id = excluded.album_id""",
            (KEY, album_id, KEY, item))


def _state(setup_url, version, status):
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            """insert into library.problematic_index_state (library_id, builder_version, status)
               select id, %s, %s from library.libraries where name = 'Local Library'
               on conflict (library_id) do update set builder_version = excluded.builder_version,
                 status = excluded.status""", (version, status))
        connection.execute("delete from library.problematic_index_dirty_albums")


def _mark(setup_url, album_id):
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "select library.mark_problematic_album_dirty(id, %s) from library.libraries where name = 'Local Library'",
            (album_id,))


def test_live_only_a_current_unlabelled_item_clears_the_problem_reads(monkeypatch):
    from tests.py.test_musicbrainz_release_identity_postgres import _seed

    setup_url, _repository_, _ids, albums = _seed(monkeypatch)
    monkeypatch.setattr(problematic_index, "_UNAVAILABLE_DATABASES", set())
    plain = '{"key": "rel-cedar", "problem_reasons": ["Missing year"]}'
    current = problematic_index.BUILDER_VERSION

    _item(setup_url, albums["cedar"], plain)
    _state(setup_url, current, "ready")
    assert _live_answer(setup_url) == {"musicbrainz_unlabelled": True}

    # Another album's mark, or the loose tracks' (album 0), says nothing about this item.
    for other in (albums["harbor"], None):
        _mark(setup_url, other)
    assert _live_answer(setup_url) == {"musicbrainz_unlabelled": True}
    # Marked for the next pass: the item may be behind.
    _mark(setup_url, albums["cedar"])
    assert _live_answer(setup_url) == {}

    for version, status in ((current, "building"), ("0", "ready")):
        _state(setup_url, version, status)
        assert _live_answer(setup_url) == {}

    _state(setup_url, current, "ready")
    for labelled in ('{"problem_reasons": ["Missing year", "MBID: Album not found"]}',
                     '{"problem_reasons": ["Missing year"], "musicbrainz_artist_undecided": {}}',
                     '{"problem_reasons": [], "musicbrainz_research": {"verdict": "not_sure"}}',
                     '{"problem_reasons": ["MBID: Album not found"], "musicbrainz_album_key": "rel-cedar", "musicbrainz_link": {}}'):
        _item(setup_url, albums["cedar"], labelled)
        assert _live_answer(setup_url) == {}

    # The link an unmatched album offers comes with the album's row: alone it is no label.
    _item(setup_url, albums["cedar"],
          '{"problem_reasons": ["Missing year"], "musicbrainz_album_key": "rel-cedar", "musicbrainz_link": {"state": null}}')
    assert _live_answer(setup_url) == {"musicbrainz_unlabelled": True}

    # An item of no album cannot be checked against the marks.
    _item(setup_url, None, plain)
    assert _live_answer(setup_url) == {}
