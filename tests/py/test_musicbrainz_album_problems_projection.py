"""Albums MusicBrainz has no release of, in the library owner's Problematic Files (Delivery 2, S5)."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

from music_app.routes.musicbrainz_enrichment_asgi import (
    load_problematic_album_items,
    project_album_problem_into_problematic_detail,
    project_album_problems_into_problematic_files,
)

LABEL = "MBID: Album not found"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "musicbrainz" / "problematic-album-summary-item.json"
CAROUSEL = {"album_key": "lantern", "album_title": "…Фонарь Ветров…", "year": 2004, "cover_path": None,
            "local_artist_id": 9, "artist_name": "K.L.(Кирилл Лунин)"}
LANTERNS = {"album_key": "lanterns", "album_title": "...And the Lanterns Followed Us", "year": 1995, "cover_path": None,
         "local_artist_id": 4, "artist_name": "Larkspur Profundo"}


def _request(rows, *, owner=True, fail=False, calls=None):
    def list_album_attention(*, album_key=None, library_id=None):
        if calls is not None:
            calls.append(album_key)
        if fail:
            raise RuntimeError("database unavailable")
        return [row for row in rows if album_key is None or row["album_key"] == album_key]

    actor = SimpleNamespace(account_id=3, current_library_id=1,
                            library_relationships=(SimpleNamespace(library_id=1, is_primary_owner=owner),))
    return SimpleNamespace(
        state=SimpleNamespace(current_actor=actor),
        app=SimpleNamespace(state=SimpleNamespace(
            musicbrainz_enrichment_api_service=SimpleNamespace(list_album_attention=list_album_attention),
            config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}, logger=logging.getLogger("test"))),
    )


def _payload():
    return {"items": [{"key": "lanterns::year::1995", "name": "...And the Lanterns Followed Us",
                       "problem_reasons": ["Missing cover art"]},
                      {"key": "zed", "name": "Zed", "problem_reasons": ["Missing year"]}], "count": 2}


def test_a_listed_album_gains_the_label_and_an_unlisted_one_becomes_its_own_row_by_name():
    payload = _payload()

    project_album_problems_into_problematic_files(_request([CAROUSEL, LANTERNS]), payload)

    assert [item["key"] for item in payload["items"]] == ["lanterns::year::1995", "zed", "musicbrainz-album:lantern"]
    lanterns = payload["items"][0]
    assert (lanterns["problem_reasons"], lanterns["musicbrainz_album_key"]) == (["Missing cover art", LABEL], "lanterns")
    # The same row the client's summary validation accepts (musicbrainz-lookups.test.js).
    assert payload["items"][2] == json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert payload["count"] == 3
    assert "musicbrainz_album_key" not in payload["items"][1]


def test_the_label_is_never_added_twice():
    payload = _payload()
    payload["items"][0]["problem_reasons"].append(LABEL)
    project_album_problems_into_problematic_files(_request([LANTERNS]), payload)
    assert payload["items"][0]["problem_reasons"] == ["Missing cover art", LABEL]
    assert payload["count"] == 2


def test_non_owners_and_failures_leave_the_payload_unchanged():
    for request in (_request([CAROUSEL, LANTERNS], owner=False), _request([CAROUSEL, LANTERNS], fail=True)):
        payload = _payload()
        project_album_problems_into_problematic_files(request, payload)
        assert payload == _payload()


def test_preloaded_album_rows_are_merged_without_another_query():
    items = load_problematic_album_items(_request([CAROUSEL]))
    payload = _payload()
    project_album_problems_into_problematic_files(_request([], fail=True), payload, items)
    assert payload["items"][-1]["key"] == "musicbrainz-album:lantern"


def test_a_loaded_album_detail_keeps_its_label_and_only_that_album_is_read():
    calls = []
    detail = {"key": "lanterns::year::1995", "problem_reasons": ["Missing cover art"]}
    project_album_problem_into_problematic_detail(_request([LANTERNS], calls=calls), detail)
    assert detail["problem_reasons"] == ["Missing cover art", LABEL]
    assert calls == ["lanterns"]

    other = {"key": "zed", "problem_reasons": ["Missing year"]}
    project_album_problem_into_problematic_detail(_request([LANTERNS]), other)
    assert other == {"key": "zed", "problem_reasons": ["Missing year"]}

    stranger = {"key": "lanterns", "problem_reasons": []}
    project_album_problem_into_problematic_detail(_request([LANTERNS], owner=False), stranger)
    assert stranger == {"key": "lanterns", "problem_reasons": []}


def test_the_album_problem_reads_take_the_opener_s_library_and_do_not_look_it_up():
    from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository

    asked = {}
    request = _request([LANTERNS])
    request.app.state.musicbrainz_enrichment_api_service.list_album_attention = (
        lambda **options: asked.update(options) or [])
    load_problematic_album_items(request, album_key="lanterns")
    assert asked == {"album_key": "lanterns", "library_id": 1}

    class Connection:
        statements = []

        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return False

        def execute(self, sql, params):
            self.statements.append((" ".join(str(sql).split()), params))
            return SimpleNamespace(fetchall=lambda: [])

    repository = MusicBrainzEnrichmentPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}, connect=lambda _url: Connection())
    repository.list_album_attention(album_key="lanterns", library_id=1)
    given, Connection.statements = Connection.statements, []
    assert len(given) == 2
    for sql, params in given:
        assert "bootstrap_owners" not in sql and "library.libraries" not in sql
        assert sql.startswith("with active_library as (select %(library_id)s::bigint as library_id)")
        assert params["library_id"] == 1 and params["album_key"] == "lanterns"
    # A caller that names no library still reads the local library.
    repository.list_album_attention(album_key="lanterns")
    assert all("app.bootstrap_owners" in sql for sql, _params in Connection.statements)


def test_the_album_attention_query_reads_only_automatic_missing_album_flags_of_present_albums():
    from music_app.services.musicbrainz_enrichment_postgres import _ALBUM_ATTENTION_SQL

    sql = " ".join(_ALBUM_ATTENTION_SQL.split())
    assert "flags.target_kind = 'album'" in sql and "flags.source = 'automatic'" in sql
    assert "flags.reason = 'missing_from_musicbrainz'" in sql
    assert "from library.local_tracks tracks" in sql


def test_the_first_album_s_preloaded_detail_keeps_the_label_the_filter_reads():
    # The client spreads initial_detail over the summary row, problem_reasons included.
    payload = {**_payload(), "initial_detail": {"key": "lanterns::year::1995", "problem_reasons": ["Missing cover art"]}}

    project_album_problems_into_problematic_files(_request([LANTERNS]), payload)

    assert payload["initial_detail"]["problem_reasons"] == ["Missing cover art", LABEL]


def test_an_album_with_extra_local_tracks_carries_that_label_in_the_mbid_family():
    extra = "MBID: Extra local tracks"
    payload = _payload()

    project_album_problems_into_problematic_files(
        _request([{**LANTERNS, "labels": [extra]}, {**CAROUSEL, "labels": [LABEL, extra]}]), payload)

    by_key = {item["key"]: item for item in payload["items"]}
    assert by_key["lanterns::year::1995"]["problem_reasons"] == ["Missing cover art", extra]
    assert by_key["musicbrainz-album:lantern"]["problem_reasons"] == [LABEL, extra]
