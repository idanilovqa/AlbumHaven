from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

from music_app.routes.musicbrainz_enrichment_asgi import (
    load_problematic_artist_items,
    project_artist_problems_into_problematic_files,
)


def _actor(*, owner=True):
    return SimpleNamespace(
        account_id=3,
        current_library_id=1,
        library_relationships=(SimpleNamespace(library_id=1, is_primary_owner=owner),),
    )


def _request(rows, *, owner=True, fail=False):
    def list_artist_attention(*, include_gallery_artist=True, limit, after_id, problems_only):
        assert include_gallery_artist is False, "Problematic Files never loads the Gallery alias map"
        assert problems_only is True and after_id == 0, "one SQL page of problem artists"
        if fail:
            raise RuntimeError("database unavailable")
        return rows[:limit]

    service = SimpleNamespace(list_artist_attention=list_artist_attention)
    return SimpleNamespace(
        state=SimpleNamespace(current_actor=_actor(owner=owner)),
        app=SimpleNamespace(state=SimpleNamespace(
            musicbrainz_enrichment_api_service=service,
            config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"},
            logger=logging.getLogger("test"),
        )),
    )


ALBUMS = [
    {"key": "album-b", "name": "Bravo", "album_artist": "Zed"},
    {"key": "album-k", "name": "Kingdom of the Night", "album_artist": "Axxis"},
]
ROWS = [
    {"local_artist_id": 7, "local_artist_name": "Axxis", "unresolved_reason": "MBID: Multiple matches",
     "problem_occurrence_id": 19, "local_album_count": 12, "evidence_summary": "private detail"},
    {"local_artist_id": 8, "local_artist_name": "Matched", "unresolved_reason": None,
     "problem_occurrence_id": None},
]


def _page(request):
    return load_problematic_artist_items(request, limit=50)


def test_owner_sees_artist_rows_merged_by_name_without_reordering_album_rows():
    payload = {"items": [dict(item) for item in ALBUMS], "count": 2}

    project_artist_problems_into_problematic_files(payload, _page(_request(ROWS)))

    assert [item["key"] for item in payload["items"]] == [
        "musicbrainz-artist:7", "album-b", "album-k",
    ]
    # The same row the client's summary validation accepts
    # (tests/js/runtime/musicbrainz-problematic-files.test.js).
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "musicbrainz" / "problematic-artist-summary-item.json"
    assert payload["items"][0] == json.loads(fixture.read_text(encoding="utf-8"))
    assert payload["count"] == 3


def test_owner_reads_seeded_artist_rows_without_the_background_enrichment_service(monkeypatch):
    request = _request(ROWS)
    request.app.state.musicbrainz_enrichment_api_service = None
    monkeypatch.setattr(
        "music_app.routes.musicbrainz_enrichment_asgi.MusicBrainzEnrichmentPostgresRepository",
        lambda config: SimpleNamespace(list_artist_attention=lambda **page: ROWS[:page["limit"]]),
    )

    assert [item["key"] for item in _page(request)] == [
        "musicbrainz-artist:7"
    ]


def test_non_owners_and_failures_leave_the_existing_payload_unchanged():
    for request in (_request(ROWS, owner=False), _request(ROWS, fail=True)):
        payload = {"items": [dict(item) for item in ALBUMS], "count": 2}
        project_artist_problems_into_problematic_files(payload, _page(request))
        assert payload == {"items": ALBUMS, "count": 2}


def test_bounded_first_page_carries_artist_rows_so_every_filter_is_ready_at_once():
    payload = {"items": [dict(item) for item in ALBUMS], "count": 2, "complete": False}

    project_artist_problems_into_problematic_files(payload, _page(_request(ROWS)))

    assert [item["key"] for item in payload["items"]] == [
        "musicbrainz-artist:7", "album-b", "album-k",
    ]
    assert payload["count"] == 3


def test_preloaded_artist_rows_are_merged_without_another_query():
    payload = {"items": [dict(item) for item in ALBUMS], "count": 2}
    items = _page(_request(ROWS))

    project_artist_problems_into_problematic_files(payload, artist_items=items)

    assert [item["key"] for item in payload["items"]] == [
        "musicbrainz-artist:7", "album-b", "album-k",
    ]


def test_an_artist_musicbrainz_lacks_also_carries_the_has_no_info_label():
    """C2: An automatic contribution flag reads "MusicBrainz has no info"."""
    flagged = [{**ROWS[0], "unresolved_reason": "MBID: Not found", "musicbrainz_has_no_info": True}]

    items = _page(_request(flagged))

    assert items[0]["problem_reasons"] == ["MBID: Not found", "MusicBrainz has no info"]
    assert _page(_request(ROWS))[0]["problem_reasons"] == ["MBID: Multiple matches"]


def test_the_attention_query_reads_only_automatic_artist_contribution_flags():
    from music_app.services.musicbrainz_enrichment_postgres import _ATTENTION_FIELDS, _artist_attention_sql

    sql = " ".join(_artist_attention_sql().split())
    assert "musicbrainz_has_no_info" in _ATTENTION_FIELDS
    assert "from library.musicbrainz_contribution_flags flags" in sql
    assert "flags.target_kind = 'artist'" in sql and "flags.source = 'automatic'" in sql
    assert "flags.library_id = attention.library_id" in sql
    assert "flags.local_artist_id = attention.local_artist_id" in sql
