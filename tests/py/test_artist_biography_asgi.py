"""The Artist info panel's biography route."""
from __future__ import annotations

from music_app.routes import artist_biography_asgi
from music_app.services.private_route_boundary import private_action_for_route
from tests.py.test_musicbrainz_enrichment_asgi import actor_with, app_for
from tests.py.test_musicbrainz_lookup_asgi import Service, request

PATH = "/api/artists/biography"
BROWSE = "library.browse.read"


def test_the_panel_reads_one_artist_for_whoever_may_browse(monkeypatch):
    asked = []
    monkeypatch.setattr(artist_biography_asgi, "read_artist_biography",
                        lambda _config, artist: asked.append(artist) or {"name": artist, "text": "A band."})
    app = app_for(actor_with(BROWSE), Service())
    assert private_action_for_route("GET", PATH) == BROWSE
    assert request(app, "GET", f"{PATH}?artist=Vela%20Coast") == (
        200, {"biography": {"name": "Vela Coast", "text": "A band."}})
    assert asked == ["Vela Coast"]
    assert request(app, "GET", PATH)[0] == 400
    assert request(app, "GET", f"{PATH}?artist={'x' * 1025}")[0] == 400


def test_a_database_failure_is_a_readable_503(monkeypatch):
    def fail(_config, _artist):
        raise RuntimeError("private detail")

    monkeypatch.setattr(artist_biography_asgi, "read_artist_biography", fail)
    status, payload = request(app_for(actor_with(BROWSE), Service()), "GET", f"{PATH}?artist=Vela")
    assert status == 503 and "private detail" not in str(payload)
