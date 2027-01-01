"""The owner's "Not on Discogs" (Problematic Files, "Discogs: Missing the album" and "... the edition")."""
from __future__ import annotations

import pytest

from music_app.routes import discogs_albums_asgi
from music_app.services.private_route_boundary import private_action_for_route
from tests.py.test_musicbrainz_enrichment_asgi import actor_with, app_for
from tests.py.test_musicbrainz_lookup_asgi import Service, request

PATH = "/api/discogs/albums/not-on-discogs"
REVIEW = "library.metadata_matches.review"


@pytest.fixture
def asked(monkeypatch):
    calls = []
    monkeypatch.setattr(discogs_albums_asgi, "keep_off_discogs",
                        lambda _config, key, *, missing, actor_account_id:
                        calls.append((key, missing, actor_account_id)) or key != "gone")
    return calls


def test_the_owner_keeps_an_album_off_discogs(asked):
    app = app_for(actor_with(REVIEW), Service())
    assert private_action_for_route("POST", PATH) == REVIEW
    assert request(app, "POST", PATH, json_body={"album_key": "a::b", "missing": "edition"}) == (
        200, {"dismissed": True})
    assert asked == [("a::b", "edition", 7)]
    assert request(app, "POST", PATH, json_body={"album_key": "gone", "missing": "album"})[0] == 404
    for body in ({}, {"album_key": "a::b"}, {"album_key": "a::b", "missing": "artist"}, *(
            {"album_key": key, "missing": "album"} for key in (" ", 5, "x" * 1025))):
        assert request(app, "POST", PATH, json_body=body)[0] == 400
    assert len(asked) == 2


def test_only_the_library_owner_may(asked):
    assert request(app_for(actor_with(REVIEW, owner=False), Service()), "POST", PATH,
                   json_body={"album_key": "a::b", "missing": "album"})[0] == 403
    assert asked == []


def test_a_database_failure_is_a_readable_503(monkeypatch):
    def fail(*_args, **_options):
        raise RuntimeError("private detail")

    monkeypatch.setattr(discogs_albums_asgi, "keep_off_discogs", fail)
    status, payload = request(app_for(actor_with(REVIEW), Service()), "POST", PATH, json_body={
        "album_key": "a", "missing": "album"})
    assert status == 503 and "private detail" not in str(payload)
