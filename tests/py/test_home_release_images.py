"""The pictures of Home's releases, reviews and shop editions are read with the app's own settings."""
import asyncio
from types import SimpleNamespace

import pytest

from music_app.routes import home_releases_asgi as routes


def _request(config):
    # The sign-in settings, which the route's catalog uses, name no user agent: reading a picture with them failed.
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config=config, auth_policy_config={})))


@pytest.mark.parametrize("preview", [True, False])
def test_a_picture_is_fetched_under_the_apps_name(monkeypatch, preview):
    seen = []

    def fetch(url, *, config=None, user_agent=None):
        seen.append((url, user_agent or config["MUSICBRAINZ_USER_AGENT"]))
        return b"picture", "image/jpeg"

    monkeypatch.setattr(routes, "fetch_remote_cover_bytes", fetch)
    url = f"https://covers.example.test/{preview}.jpg"
    response = asyncio.run(routes._image(_request({"MUSICBRAINZ_USER_AGENT": "AlbumHaven/test"}), url, preview=preview))
    assert (response.status_code, response.body, response.media_type) == (200, b"picture", "image/jpeg")
    assert seen == [(url, "AlbumHaven/test")]


def test_a_picture_its_site_does_not_give_is_a_plain_failure(monkeypatch):
    monkeypatch.setattr(routes, "fetch_remote_cover_bytes", lambda *_args, **_kwargs: (None, None))
    request = _request({"MUSICBRAINZ_USER_AGENT": "AlbumHaven/test"})
    assert asyncio.run(routes._image(request, "https://covers.example.test/gone.jpg", preview=True)).status_code == 502
    assert asyncio.run(routes._image(request, "", preview=True)).status_code == 404
