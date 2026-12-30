"""The badges of the web pages under the album art: which site has one of its own."""
from pathlib import Path

import pytest

from music_app.services.album_research_postgres import web_page_links
from music_app.services.music_sites import MUSIC_SITES, site_badge

ICONS = Path(__file__).resolve().parents[2] / "music_app" / "static" / "images" / "icons"


@pytest.mark.parametrize("host, name", [
    ("metal-archives.com", "Metal Archives"), ("bandcamp.com", "Bandcamp"), ("artist.bandcamp.com", "Bandcamp"),
    ("ru.wikipedia.org", "Wikipedia")])
def test_a_known_site_and_its_subdomains_have_its_name_and_icon(host, name):
    badge = site_badge(host)
    assert badge["name"] == name and badge["icon"].startswith("/static/images/icons/")


@pytest.mark.parametrize("host", ["notbandcamp.com", "bandcamp.com.tapes.example", "bandcamp.example", "tapes.example", "com"])
def test_a_lookalike_and_an_unknown_site_go_by_their_host(host):
    assert site_badge(host) == {"name": host}


@pytest.mark.parametrize("host", MUSIC_SITES)
def test_every_known_site_has_its_icon_file_and_the_notice_names_it(host):
    icon = MUSIC_SITES[host][1]
    assert (ICONS / icon).stat().st_size > 0
    if not icon.startswith("service-"):
        assert icon in (ICONS / "SERVICE-FAVICONS-NOTICE.txt").read_text(encoding="utf-8")


def test_known_sites_come_first_each_once_and_never_beside_the_same_services_own_link():
    pages = [{"url": f"https://{host}/a", "site": host} for host in (
        "tapes.example", "discogs.com", "a.bandcamp.com", "bandcamp.com", "vinyl.example", "vgmdb.net", "reviews.example")]

    def names(*providers):
        return [link["name"] for link in web_page_links(pages, [{"provider": provider, "url": ""} for provider in providers])]

    assert names("discogs") == ["Bandcamp", "VGMdb", "tapes.example"]
    assert names() == ["Discogs", "Bandcamp", "VGMdb"]
