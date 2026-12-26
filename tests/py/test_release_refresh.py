"""The release feeds' reading rules: which albums are kept, their genre, one identity per album, shop editions."""
from __future__ import annotations

from datetime import date

from music_app.services import release_refresh
from music_app.services.release_identity import release_identity_key

TODAY = date(2026, 12, 26)


def _release(group: str, artist: str, name: str, day: str, **changes) -> dict:
    return {
        "artist_credit_name": artist, "artist_mbids": [f"artist-{artist}"], "caa_id": 7, "caa_release_mbid": f"rel-{group}",
        "release_date": day, "release_group_mbid": group, "release_group_primary_type": "Album",
        "release_mbid": f"rel-{group}", "release_name": name, "release_tags": [], **changes,
    }


def _fetch(releases, listeners, tags):
    def fetch(url, body=None):
        if "fresh-releases" in url:
            return {"payload": {"releases": releases}}
        if url.endswith("/popularity/artist"):
            return [{"artist_mbid": mbid, "total_user_count": listeners.get(mbid, 0)} for mbid in body["artist_mbids"]]
        return [
            {"artist_mbid": mbid, "tag": {"artist": [{"tag": tag, "count": 9 - index} for index, tag in enumerate(tags.get(mbid, []))]}}
            for mbid in url.split("artist_mbids=")[1].split(",")
        ]
    return fetch


def test_same_album_from_two_feeds_has_one_identity_and_different_albums_do_not():
    assert release_identity_key("Pain of Salvation", "The Deep End") == release_identity_key(
        "Pain Of Salvation", "THE DEEP END (Gatefold black 2LP)")
    assert release_identity_key("Sigur Rós", "Ágætis byrjun") == release_identity_key("Sigur Ros", "Agaetis byrjun")
    assert release_identity_key("The Doors", "The Doors (60th Anniversary)") == release_identity_key("Doors", "The Doors")
    assert release_identity_key("Haken", "Fauna") != release_identity_key("Haken", "Affinity")
    assert release_identity_key("John Maus", "Mausoleum 1") != release_identity_key("John Maus", "Mausoleum 2")


def test_listenbrainz_keeps_albums_and_eps_with_a_wanted_genre_only():
    releases = [
        _release("g1", "Airbag", "While Evading Attackers", "2027-01-15"),
        _release("g2", "Known", "Out Now", "2026-12-01"),
        _release("g3", "Obscure", "Out Now Too", "2026-12-01"),
        _release("g4", "Airbag", "A Single", "2027-01-20", release_group_primary_type="Single"),
        _release("g5", "Airbag", "Live Thing", "2027-01-21", release_group_secondary_type="Live"),
        _release("g6", "Rapper", "Bars", "2027-01-22"),
        _release("g7", "Airbag", "Live in Oslo", "2027-01-23"),
        _release("g8", "Various Artists", "Sampler", "2027-01-24"),
        _release("g9", "Month Only", "Later", "2027-02", caa_id=None),
    ]
    listeners = {"artist-Known": 5000, "artist-Obscure": 10}
    tags = {"artist-Airbag": ["progressive rock"], "artist-Known": ["heavy metal"], "artist-Obscure": ["rock"],
            "artist-Rapper": ["hip hop", "rock"], "artist-Month Only": ["afrobeat"]}
    result = {row["title"]: row for row in release_refresh.listenbrainz_releases(_fetch(releases, listeners, tags), TODAY)}
    assert set(result) == {"While Evading Attackers", "Out Now", "Later"}
    upcoming = result["While Evading Attackers"]
    assert (upcoming["genre"], upcoming["release_date"], upcoming["date_precision"]) == ("Prog", date(2027, 1, 15), "day")
    assert upcoming["cover_url"] == "https://coverartarchive.org/release/rel-g1/7.jpg"
    assert result["Out Now"]["genre"] == "Metal"
    assert (result["Later"]["genre"], result["Later"]["date_precision"], result["Later"]["cover_url"]) == ("World", "month", "")


def test_a_studio_album_with_live_bonus_tracks_is_not_live_but_a_concert_is():
    studio = [{"title": f"Song {n}"} for n in range(8)] + [{"title": "Song 1 (live)"}, {"title": "Song 2 (Live in Oslo)"}]
    concert = [{"title": f"Song {n} (live)"} for n in range(6)] + [{"title": "Intro"}]
    assert release_refresh.is_live_release(studio) is False
    assert release_refresh.is_live_release(concert) is True
    assert release_refresh.is_live_release([]) is False


def test_release_details_reads_tracks_lengths_and_label():
    tracks, label = release_refresh.release_details({
        "label-info": [{"label": None}, {"label": {"name": "Karisma"}}],
        "media": [{"position": 1, "tracks": [{"position": 1, "title": "One", "length": 61500},
                                             {"position": 2, "title": "Two", "recording": {"length": 120000}}]},
                  {"position": 2, "tracks": [{"position": 1, "title": "Three", "length": None}]}],
    })
    assert label == "Karisma"
    assert tracks == [
        {"disc": 1, "position": 1, "title": "One", "length_seconds": 62},
        {"disc": 1, "position": 2, "title": "Two", "length_seconds": 120},
        {"disc": 2, "position": 1, "title": "Three", "length_seconds": None},
    ]


def test_shop_products_become_editions_of_one_album_and_merchandise_is_left_out():
    shop = {"shop": "InsideOut", "base": "https://shop.example"}
    product = lambda title, kind, handle, **more: {  # noqa: E731
        "title": title, "product_type": kind, "handle": handle, "vendor": "V", "published_at": "2026-12-01T10:00:00+01:00",
        "tags": [], "images": [{"src": "https://cdn.example/a.jpg"}], "body_html": "<p>Out on January 30, 2027.</p>", **more,
    }
    links = release_refresh.shopify_links(shop, {"products": [
        product("Pain Of Salvation - THE DEEP END (Gatefold black 2LP)", "Vinyl", "deep-end-2lp", tags=["Pre-Order"]),
        product("Pain Of Salvation - The Deep End (Ltd. CD Digipak)", "CD", "deep-end-cd"),
        product("Pain Of Salvation - The Deep End T-Shirt", "Shirt", "deep-end-shirt"),
        product("Old Band - Old Album (CD)", "CD", "old", published_at="2026-01-01T10:00:00+01:00"),
    ]}, TODAY)
    assert [link["url"] for link in links] == ["https://shop.example/products/deep-end-2lp", "https://shop.example/products/deep-end-cd"]
    assert links[0]["identity_key"] == links[1]["identity_key"] == release_identity_key("Pain of Salvation", "The Deep End")
    assert links[0]["edition_key"] != links[1]["edition_key"]
    assert (links[0]["format"], links[0]["preorder"], links[0]["release_date"]) == ("2LP", True, date(2027, 1, 30))
    assert (links[1]["format"], links[1]["preorder"], links[1]["listed_date"]) == ("CD", False, date(2026, 12, 1))


def test_one_failing_or_refusing_source_does_not_stop_the_others():
    class Catalog:
        def __init__(self):
            self.recorded, self.links = {}, []
        def upsert_releases(self, releases):
            return len(list(releases))
        def upsert_shop_links(self, links):
            self.links += list(links)
            return len(self.links)
        def releases_needing_details(self, limit):
            return []
        def record_refresh(self, source, *, status, error_class="", item_count=0):
            self.recorded[source] = status

    def fetch(url, body=None):
        if "listenbrainz" in url:
            raise OSError("network down")
        if "nuclearblast" in url:
            raise release_refresh.SourceRefused("nuclearblast")
        return {"products": []}

    import logging

    catalog = Catalog()
    summary = release_refresh.refresh_releases(
        {}, logger=logging.getLogger("test"), catalog=catalog, fetch=fetch, today=TODAY, pause=lambda _seconds: None)
    assert summary["listenbrainz"] == "failed" and catalog.recorded["listenbrainz"] == "failed"
    assert catalog.recorded["shop:Nuclear Blast"] == "refused"
    assert catalog.recorded["shop:GEP"] == "ok" and catalog.recorded["musicbrainz-details"] == "ok"
