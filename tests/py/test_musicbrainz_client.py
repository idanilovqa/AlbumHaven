from __future__ import annotations

import importlib
from urllib.parse import parse_qs, urlparse

import pytest


ARTIST_ID = "00000000-0000-4000-8000-000000000001"


def _client_api():
    try:
        return importlib.import_module("music_app.services.musicbrainz_client")
    except ModuleNotFoundError:
        pytest.fail("MusicBrainz artist client is not implemented yet", pytrace=False)


def test_client_normalizes_configured_base_url_and_builds_exact_artist_url():
    api = _client_api()
    calls = []

    def get_json(url, _user_agent, **_kwargs):
        calls.append(url)
        return {"id": ARTIST_ID, "name": "Fixture Artist", "type": "Group"}, {
            "status": "network",
            "http_status": 200,
            "cache_hit": False,
        }

    client = api.MusicBrainzClient(
        base_url=" https://mirror.test/custom/ws/2/// ",
        user_agent="AlbumHaven/Test",
        get_json=get_json,
    )

    result = client.lookup_artist(ARTIST_ID)

    assert calls == [
        f"https://mirror.test/custom/ws/2/artist/{ARTIST_ID}?fmt=json&inc=aliases%2Bgenres%2Btags%2Burl-rels"
    ]
    assert result["classification"] == "matched"
    assert result["artist"]["source_url"] == f"https://musicbrainz.org/artist/{ARTIST_ID}"
    assert api.artist_url(ARTIST_ID) == f"https://musicbrainz.org/artist/{ARTIST_ID}"


def test_artist_url_rejects_non_artist_or_invalid_identifiers():
    api = _client_api()
    for invalid in ("", "not-an-mbid", f"release/{ARTIST_ID}", "00000000-0000-0000-0000-000000000000"):
        assert api.artist_url(invalid) is None


def test_search_paginates_to_the_configured_bounds_and_returns_deterministic_candidates():
    api = _client_api()
    calls = []
    pages = {
        0: {"count": 5, "offset": 0, "artists": [{"id": "00000000-0000-4000-8000-000000000003", "name": "Same", "score": 90}]},
        2: {"count": 5, "offset": 2, "artists": [
            {"id": "00000000-0000-4000-8000-000000000002", "name": "Same", "score": 100},
            {"id": "00000000-0000-4000-8000-000000000001", "name": "Same", "score": 100},
        ]},
    }

    def get_json(url, _user_agent, **_kwargs):
        calls.append(url)
        query = parse_qs(urlparse(url).query)
        return pages[int(query["offset"][0])], {"status": "network", "http_status": 200, "cache_hit": False}

    client = api.MusicBrainzClient(
        base_url="https://mirror.test/ws/2",
        user_agent="AlbumHaven/Test",
        get_json=get_json,
        search_page_size=2,
        max_search_pages=2,
        max_candidates=3,
    )

    result = client.search_artists("Same")

    assert [parse_qs(urlparse(url).query)["offset"] for url in calls] == [["0"], ["2"]]
    assert [candidate["mbid"] for candidate in result["candidates"]] == [
        "00000000-0000-4000-8000-000000000001",
        "00000000-0000-4000-8000-000000000002",
        "00000000-0000-4000-8000-000000000003",
    ]
    assert result["classification"] == "complete"
    assert result["truncated"] is True


def test_search_requires_every_bounded_page_before_classifying_not_found():
    api = _client_api()
    responses = iter((
        ({"count": 3, "offset": 0, "artists": []}, {"status": "network", "http_status": 200, "cache_hit": False}),
        (None, {"status": "http_503", "http_status": 503, "cache_hit": False}),
    ))
    client = api.MusicBrainzClient(
        base_url="https://mirror.test/ws/2",
        user_agent="AlbumHaven/Test",
        get_json=lambda *_args, **_kwargs: next(responses),
        search_page_size=2,
        max_search_pages=2,
    )

    result = client.search_artists("Missing")

    assert result["classification"] == "provider_unavailable"
    assert result["candidates"] == []


def test_lookup_classifies_transport_failures_without_erasing_status():
    api = _client_api()
    cases = (
        ({"status": "http_404", "http_status": 404}, "not_found"),
        ({"status": "http_429", "http_status": 429}, "rate_limited"),
        ({"status": "http_503", "http_status": 503}, "provider_unavailable"),
        ({"status": "timeout"}, "provider_unavailable"),
        ({"status": "invalid_response"}, "invalid_response"),
    )
    for metadata, expected in cases:
        client = api.MusicBrainzClient(
            base_url="https://mirror.test/ws/2",
            user_agent="AlbumHaven/Test",
            get_json=lambda *_args, _metadata=metadata, **_kwargs: (None, _metadata),
        )
        result = client.lookup_artist(ARTIST_ID)
        assert result["classification"] == expected
        assert result["transport"] == metadata


def test_direct_404_after_a_search_hit_is_mirror_catch_up_not_not_found():
    api = _client_api()
    client = api.MusicBrainzClient(
        base_url="https://mirror.test/ws/2",
        user_agent="AlbumHaven/Test",
        get_json=lambda *_args, **_kwargs: (
            None,
            {"status": "http_404", "http_status": 404, "cache_hit": False},
        ),
    )

    result = client.lookup_artist(ARTIST_ID, discovered_by_search=True)

    assert result["classification"] == "catch_up_pending"
    assert result["transport"]["http_status"] == 404


def test_artist_projection_is_bounded_normalized_and_keeps_all_review_tags_with_votes():
    api = _client_api()
    payload = {
        "id": ARTIST_ID,
        "name": "  Änglagård  ",
        "sort-name": "Anglagard",
        "type": "Group",
        "country": "SE",
        "aliases": [
            {"name": "Anglagard", "locale": "en", "primary": True, "type": "Artist name"},
            {"name": " ÄNGLAGÅRD ", "locale": "sv", "primary": True, "type": "Artist name"},
        ],
        "tags": [
            {"name": " Progressive Rock ", "count": 12},
            {"name": "mellotron", "count": 4},
            {"name": "progressive rock", "count": 2},
            {"name": "Moody", "count": 0},
            {"name": "noise", "count": -2},
        ],
        "genres": [
            {"name": "Progressive Rock", "count": 12},
            {"name": "Symphonic Rock", "count": 0},
        ],
    }

    projected = api.project_artist(payload, max_aliases=8, max_tags=8, max_genres=8)

    assert projected == {
        "mbid": ARTIST_ID,
        "canonical_name": "Änglagård",
        "sort_name": "Anglagard",
        "artist_type": "Group",
        "disambiguation": None,
        "country_code": "SE",
        "area_mbid": None,
        "area_name": None,
        "preferred_native_name": "Änglagård",
        "source_url": f"https://musicbrainz.org/artist/{ARTIST_ID}",
        "aliases": [
            {"name": "Anglagard", "normalized_name": "anglagard", "locale": "en", "primary": True},
            {"name": "ÄNGLAGÅRD", "normalized_name": "änglagård", "locale": "sv", "primary": True},
        ],
        "tags": [
            {"name": "Progressive Rock", "normalized_name": "progressive rock", "vote_count": 14},
            {"name": "mellotron", "normalized_name": "mellotron", "vote_count": 4},
            {"name": "Moody", "normalized_name": "moody", "vote_count": 0},
            {"name": "noise", "normalized_name": "noise", "vote_count": -2},
        ],
        "genres": [
            {"name": "Progressive Rock", "normalized_name": "progressive rock", "vote_count": 12},
            {"name": "Symphonic Rock", "normalized_name": "symphonic rock", "vote_count": 0},
        ],
        "discogs_artist_id": None,
    }


def test_an_artist_with_only_an_area_carries_its_name_and_mbid_for_the_split_label():
    """0257: a city or region area stands in where MusicBrainz names no country."""
    api = _client_api()
    area_id = "00000000-0000-4000-8000-0000000000c1"
    projected = api.project_artist({"id": ARTIST_ID, "name": "Avelok", "area": {"id": area_id, "name": " Crale ", "type": "City"}})
    assert (projected["country_code"], projected["area_name"], projected["area_mbid"]) == (None, "Crale", area_id)
    candidate = api._candidate({"id": ARTIST_ID, "name": "Avelok", "area": {"id": area_id, "name": "Crale"}})
    assert (candidate["area_name"], candidate["area_mbid"]) == ("Crale", area_id)
    # Negative: no area, or an area without a name, carries nothing; a malformed id is dropped.
    assert api.project_artist({"id": ARTIST_ID, "name": "Avelok"})["area_name"] is None
    assert "area_name" not in api._candidate({"id": ARTIST_ID, "name": "Avelok", "area": {"id": area_id}})
    assert api.project_artist({"id": ARTIST_ID, "name": "Avelok", "area": {"id": "nope", "name": "Crale"}})["area_mbid"] is None


def test_artist_projection_rejects_wrong_entity_shape():
    api = _client_api()
    assert api.project_artist({"id": ARTIST_ID, "title": "This is a release, not an artist"}) is None
    assert api.project_artist({"id": "not-an-mbid", "name": "Artist"}) is None


def test_display_genres_prefers_positive_votes_then_normalized_name_and_limits_to_three():
    api = _client_api()
    genres = [
        {"name": "Z Rock", "normalized_name": "z rock", "vote_count": 5},
        {"name": "Art Rock", "normalized_name": "art rock", "vote_count": 5},
        {"name": "Metal", "normalized_name": "metal", "vote_count": 9},
        {"name": "Folk", "normalized_name": "folk", "vote_count": 2},
        {"name": "Ambient", "normalized_name": "ambient", "vote_count": 0},
        {"name": "Noise", "normalized_name": "noise", "vote_count": -1},
    ]

    assert api.select_display_genres(genres) == ["Metal", "Art Rock", "Z Rock"]


def test_display_genres_uses_zero_vote_fallback_only_when_no_positive_genre_exists():
    api = _client_api()
    assert api.select_display_genres([
        {"name": "Zeuhl", "normalized_name": "zeuhl", "vote_count": 0},
        {"name": "Art Rock", "normalized_name": "art rock", "vote_count": 0},
        {"name": "Noise", "normalized_name": "noise", "vote_count": -1},
    ]) == ["Art Rock", "Zeuhl"]
    assert api.select_display_genres([
        {"name": "Noise", "normalized_name": "noise", "vote_count": -1},
    ]) == ["Genre unavailable"]


def test_default_client_transport_never_negative_caches_identity_lookups():
    from music_app.services import musicbrainz_client, musicbrainz_http

    assert musicbrainz_client.default_get_json.func is musicbrainz_http.get_json
    assert musicbrainz_client.default_get_json.keywords == {"cache_failures": False}


def _discogs(resource, *, relation_type="discogs", ended=False):
    return {"type": relation_type, "target-type": "url", "ended": ended, "url": {"resource": resource}}


@pytest.mark.parametrize(
    ("relations", "expected"),
    [
        ([_discogs("https://www.discogs.com/artist/82730")], 82730),
        ([_discogs("https://www.discogs.com/artist/82730-The-Beatles")], 82730),
        ([_discogs("http://discogs.com/artist/82730/")], 82730),
        ([_discogs("https://www.discogs.com/artist/82730"), _discogs("https://www.discogs.com/artist/82730-The-Beatles")], 82730),
        ([_discogs("https://www.discogs.com/artist/82730"), _discogs("https://www.discogs.com/artist/1")], None),
        ([_discogs("https://www.discogs.com/artist/82730", ended=True)], None),
        ([_discogs("https://www.discogs.com/artist/82730", relation_type="allmusic")], None),
        ([_discogs("https://www.discogs.com/label/82730")], None),
        ([_discogs("https://www.discogs.com/artist/0")], None),
        ([_discogs("https://www.discogs.com.evil.example/artist/82730")], None),
        ([_discogs("https://evil.example/www.discogs.com/artist/82730")], None),
        ([_discogs("javascript:alert(1)//www.discogs.com/artist/82730")], None),
        ([{"type": "discogs", "url": "https://www.discogs.com/artist/82730"}], None),
        (None, None),
    ],
)
def test_discogs_artist_id_comes_only_from_one_current_discogs_artist_url_rel(relations, expected):
    from music_app.services.musicbrainz_client import discogs_artist_id

    assert discogs_artist_id(relations) == expected


def test_projected_artist_carries_the_discogs_artist_id():
    from music_app.services.musicbrainz_client import project_artist

    artist = project_artist({
        "id": "b10bbbfc-cf9e-42e0-be17-e2c3e1d2600d", "name": "The Beatles",
        "relations": [_discogs("https://www.discogs.com/artist/82730")],
    })
    assert artist["discogs_artist_id"] == 82730


@pytest.mark.parametrize("method,key", [
    ("lookup_release", "release"), ("lookup_release_group", "release_group"), ("lookup_release_tracklist", "release"),
])
def test_a_merged_mbid_names_the_entity_it_now_points_to(method, key):
    requested = "00000000-0000-4000-8000-0000000000a1"
    target = "00000000-0000-4000-8000-0000000000a2"
    client = _client_api().MusicBrainzClient(
        base_url="http://127.0.0.1:5050/ws/2", user_agent="AlbumHaven/test",
        get_json=lambda _url, _agent, **_kwargs: ({"id": target, "title": "Merged"}, {"status": "network"}))

    found = getattr(client, method)(requested)[key]

    # The matcher keys stored groups and releases by the id it asked for.
    assert (found["id"], found["canonical_id"]) == (requested, target)


def test_a_release_groups_credit_is_asked_for_only_when_wanted():
    asked = []
    credit = [{"name": "Band", "joinphrase": "", "artist": {"id": "00000000-0000-4000-8000-0000000000a3", "name": "Band"}}]
    client = _client_api().MusicBrainzClient(
        base_url="http://127.0.0.1:5050/ws/2", user_agent="AlbumHaven/test",
        get_json=lambda url, _agent, **_kwargs: asked.append(url) or ({"title": "Album", "artist-credit": credit}, {}))
    group = "00000000-0000-4000-8000-0000000000a1"

    plain = client.lookup_release_group(group)["release_group"]
    credited = client.lookup_release_group(group, artist_credit=True)["release_group"]

    assert "artist-credits" not in asked[0] and "artist_credit" not in plain
    assert "artist-credits" in asked[1]
    assert credited["artist_credit"][0]["artist_name"] == "Band"


def test_a_release_groups_tags_come_with_its_genres_in_the_same_lookup():
    asked = []
    payload = {"title": "Album", "genres": [{"name": "jazz", "count": 3}],
               "tags": [{"name": "fusion", "count": 2}, {"name": "jazz", "count": 3}, {"name": "", "count": 9},
                        {"name": "seen live", "count": 1}]}
    client = _client_api().MusicBrainzClient(
        base_url="http://127.0.0.1:5050/ws/2", user_agent="AlbumHaven/test",
        get_json=lambda url, _agent, **_kwargs: asked.append(url) or (payload, {}))

    group = client.lookup_release_group("00000000-0000-4000-8000-0000000000a1")["release_group"]

    assert len(asked) == 1 and "inc=genres+tags+series-rels" in asked[0]
    assert group["tags"] == [{"name": "jazz", "count": 3}, {"name": "fusion", "count": 2},
                             {"name": "seen live", "count": 1}]
    assert group["genres"] == [{"name": "jazz", "count": 3}]


def test_a_disc_toc_from_track_lengths_is_looked_up_fuzzily_on_the_configured_mirror():
    api = _client_api()
    asked = []
    payload = {"releases": [
        {"id": "00000000-0000-4000-8000-00000000d001", "title": "Harbour Lights", "media": [
            {"position": 1, "format": "CD", "track-count": 2, "tracks": [
                {"position": 1, "title": "Opening", "length": 181000},
                {"position": 2, "title": "[data track]", "length": 1000},
                {"position": 3, "title": "Closing", "length": 240000}]}]},
        {"id": "not-an-mbid", "title": "Broken"}]}
    client = api.MusicBrainzClient(
        base_url="http://127.0.0.1:5050/ws/2/", user_agent="AlbumHaven/Test",
        get_json=lambda url, _agent, **_kwargs: asked.append(url) or (payload, {"status": "network"}))

    result = client.lookup_disc_toc([181.0, 240.2])

    url = urlparse(asked[0])
    assert (url.netloc, url.path) == ("127.0.0.1:5050", "/ws/2/discid/-")
    # 75 frames a second, the first track at frame 150, the lead-out after the last.
    assert parse_qs(url.query)["toc"] == ["1+2+31740+150+13725"]
    assert parse_qs(url.query)["inc"] == ["recordings"]
    assert result == {"classification": "complete", "releases": [
        {"id": "00000000-0000-4000-8000-00000000d001", "title": "Harbour Lights", "media": [
            {"position": 1, "tracks": [{"position": 1, "title": "Opening", "length": 181000},
                                       {"position": 2, "title": "Closing", "length": 240000}]}]}]}


@pytest.mark.parametrize(("seconds", "transport", "classification"), [
    ([], {}, "invalid_request"), ([181.0, 0], {}, "invalid_request"),
    ([181.0], {"status": "network", "http_status": 503}, "provider_unavailable"),
    ([181.0], {"status": "network", "http_status": 404}, "not_found"),
])
def test_a_disc_toc_without_lengths_or_answer_is_classified(seconds, transport, classification):
    api = _client_api()
    client = api.MusicBrainzClient(user_agent="AlbumHaven/Test", get_json=lambda *_a, **_k: (None, transport))
    assert client.lookup_disc_toc(seconds)["classification"] == classification


def test_list_genres_reads_one_page_of_the_official_genre_list():
    api = _client_api()
    calls = []

    def get_json(url, _user_agent, **_kwargs):
        calls.append(url)
        return {"genre-count": 2, "genres": [
            {"id": "18797864-41b0-4602-8241-adbee761774c", "name": "2 tone", "disambiguation": ""},
            {"id": "not-an-mbid", "name": "broken"},
            {"id": "db325bd7-ae64-40bd-966a-a3af3cef8bb9", "name": "2-step", "aliases": [{"name": "two-step"}]},
        ]}, {"status": "network", "http_status": 200, "cache_hit": False}

    client = api.MusicBrainzClient(base_url="https://mirror.test/ws/2", user_agent="AlbumHaven/Test", get_json=get_json)

    result = client.list_genres(offset=100, limit=100)

    assert calls == ["https://mirror.test/ws/2/genre/all?fmt=json&limit=100&offset=100"]
    assert result == {"classification": "complete", "count": 2, "genres": [
        {"id": "18797864-41b0-4602-8241-adbee761774c", "name": "2 tone", "disambiguation": "", "aliases": []},
        {"id": "db325bd7-ae64-40bd-966a-a3af3cef8bb9", "name": "2-step", "disambiguation": "", "aliases": ["two-step"]},
    ]}


def test_list_genres_reports_a_failed_page():
    api = _client_api()
    client = api.MusicBrainzClient(user_agent="AlbumHaven/Test",
                                   get_json=lambda *_args, **_kwargs: (None, {"status": "network", "http_status": 503}))

    assert client.list_genres(offset=0, limit=100)["classification"] != "complete"


def test_the_release_browse_keeps_each_releases_group_first_release_date():
    """The browse already includes each release's group: its first-release date dates the group, not
    the release a title search happened to find."""
    api = _client_api()
    page = {"release-count": 1, "releases": [{
        "id": "00000000-0000-4000-8000-0000000000a1", "title": "Harbour Lights", "date": "1986",
        "release-group": {"id": "00000000-0000-4000-8000-0000000000b1", "first-release-date": "1967-09-01"},
        "media": [{"position": 1, "track-count": 10}]}]}
    client = api.MusicBrainzClient(base_url="https://mirror.test/ws/2", user_agent="AlbumHaven/Test",
                                   get_json=lambda *_args, **_kwargs: (page, {"status": "network"}))
    [release] = client.browse_release_discs(ARTIST_ID)["releases"]
    assert (release["date"], release["release_group_first_release_date"]) == ("1986", "1967-09-01")


def test_a_recording_search_by_title_alone_lists_each_release_the_recordings_are_on_once():
    asked = []
    group = {"id": "00000000-0000-4000-8000-0000000000b1", "title": "Lantern Gate"}
    va = [{"name": "Various Artists", "artist": {"id": "00000000-0000-4000-8000-0000000000b9", "name": "Various Artists"}}]
    release = {"id": "00000000-0000-4000-8000-0000000000b2", "title": "Lantern Gate", "date": "2001",
               "track-count": 12, "release-group": group, "artist-credit": va}
    payload = {"recordings": [{"id": "00000000-0000-4000-8000-0000000000c1", "title": "Glass Stairwell",
                               "releases": [release, {**release, "id": "00000000-0000-4000-8000-0000000000b3"}]},
                              {"id": "00000000-0000-4000-8000-0000000000c2", "title": "Glass Stairwell",
                               "releases": [release]}]}
    client = _client_api().MusicBrainzClient(
        base_url="http://127.0.0.1:5050/ws/2", user_agent="AlbumHaven/test",
        get_json=lambda url, _agent, **_kwargs: asked.append(url) or (payload, {}))

    found = client.search_recording_releases('Glass "Stairwell"')

    query = parse_qs(urlparse(asked[0]).query)
    assert query["query"] == ['recording:"Glass \\"Stairwell\\""']
    assert [item["id"] for item in found["releases"]] == [release["id"], "00000000-0000-4000-8000-0000000000b3"]
    assert found["releases"][0] == {"id": release["id"], "title": "Lantern Gate", "date": "2001", "track_count": 12,
                                    "release_group_id": group["id"], "release_group_title": "Lantern Gate",
                                    "credits": [{"name": "Various Artists", "artist_mbid": va[0]["artist"]["id"],
                                                 "artist_name": "Various Artists"}]}
    assert client.search_recording_releases("  ")["classification"] == "invalid_request"
