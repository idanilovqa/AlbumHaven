"""The isolated E2E app screens passwords against its own provider fixture, never the public service.

FTC-PATH-VIS-002 (run 50608192195): with no range template set, invitation acceptance called
api.pwnedpasswords.com from CI and its 3 s screening deadline ran out under load.
"""

from __future__ import annotations

import os
import tempfile
from urllib.parse import urlsplit
from urllib.request import build_opener

import pytest

from music_app.services import auth_breached_passwords
from music_app.services.auth_breached_passwords import HibpRangePasswordChecker
from tests.e2e.support import isolatedLibraryApp


@pytest.fixture
def restored_environment():
    saved = dict(os.environ)
    saved_tempdir = tempfile.tempdir
    yield
    os.environ.clear()
    os.environ.update(saved)
    tempfile.tempdir = saved_tempdir


def test_isolated_environment_points_password_screening_at_the_loopback_provider_fixture(
    tmp_path, restored_environment,
):
    isolatedLibraryApp.configure_isolated_environment(
        tmp_path, "postgresql://album_haven_app@localhost/album_haven_fake_e2e", 5252,
    )

    template = os.environ["ALBUM_HAVEN_HIBP_RANGE_URL_TEMPLATE"]
    assert template == "http://127.0.0.1:5252/range/{}"
    # The checker's own validator accepts it, and it never leaves loopback.
    assert auth_breached_passwords._validate_range_url_template(template) == template
    parsed = urlsplit(template.format("ABCDE"))
    assert (parsed.hostname, parsed.port, parsed.path) == ("127.0.0.1", 5252, "/range/ABCDE")


def test_fixture_range_body_parses_as_padding_that_matches_no_password():
    body = isolatedLibraryApp.hibp_range_fixture_body()

    suffixes = auth_breached_passwords._parse_range_response(body)
    assert len(suffixes) >= 2
    assert {count for _suffix, count in suffixes} == {0}


def test_provider_fixture_serves_the_range_and_the_checker_reports_not_breached(
    tmp_path, restored_environment,
):
    cover_path = tmp_path / "fixture.jpg"
    cover_path.write_bytes(b"fixture-image")
    service = isolatedLibraryApp.ProviderFixtureService(0, [{
        "cover_id": "fixture",
        "staged_path": str(cover_path),
        "other_art_staged_path": str(cover_path),
        "artist": "Fixture Artist",
        "album": "Fixture Album",
        "year": 2024,
        "width": 1200,
        "height": 1200,
    }])
    service.start()
    try:
        port = service._server.server_address[1]
        isolatedLibraryApp.configure_isolated_environment(
            tmp_path, "postgresql://album_haven_app@localhost/album_haven_fake_e2e", port,
        )
        # The production transport's own opener and validation, run in this process so the test does not
        # depend on interpreter start-up time; the template comes from the environment, as in the app.
        checker = HibpRangePasswordChecker(
            opener=build_opener(auth_breached_passwords._RejectRedirects()).open,
        )
        # The member password FTC-PATH-VIS-002 enrolls, and one the public service lists as breached.
        assert checker("Cobalt Orchard 47! Glass River") is False
        assert checker("password") is False
    finally:
        service.stop()
