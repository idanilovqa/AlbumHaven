"""The whole Discogs release a lookup found (0405): credits, label, date and how the local tracks
pair with its tracks, read from the one release request the lookup already makes."""
from __future__ import annotations

from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import lookup_album
from music_app.services.musicbrainz_discogs_fallback import search_certain_release

TRACKS = [("Opening", 200), ("Middle", 250), ("Closing", 300)]


def _payload(tracks=TRACKS, positions=None):
    positions = positions or [f"A{number}" for number in range(1, len(tracks) + 1)]
    return {
        "title": "Kingdom", "year": 2010, "master_id": 501, "country": "Germany", "released": "2010-03-00",
        "genres": ["Rock"], "styles": ["Prog Rock", "Art Rock"],
        "labels": [{"id": 31, "name": "Quiet Label", "catno": "QL 001"}, {"name": "no id"}],
        "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ["LP", "Album"], "text": "Gatefold"}],
        "artists": [{"id": 42, "name": "Vela (3)", "anv": "", "join": ""}],
        "extraartists": [{"id": 77, "name": "Ann Writer", "anv": "A. Writer", "role": "Written-By", "tracks": "A1, A3"},
                         {"id": 78, "name": "Bo Mixer", "anv": "", "role": "Mixed By", "tracks": ""}],
        "identifiers": [],
        "tracklist": [{"position": position, "type_": "track", "title": title,
                       "duration": f"{seconds // 60}:{seconds % 60:02d}",
                       "extraartists": [{"id": 79, "name": "Cy Composer", "anv": "", "role": "Music By"}]
                       if position == positions[1] else []}
                      for position, (title, seconds) in zip(positions, tracks)],
    }


def _client(payload=None, *, hits=1):
    calls = []

    def get_json(path, params):
        calls.append((path, dict(params)))
        if path == "/database/search":
            return {"results": [{"id": 600 + number, "title": "Vela - Kingdom"} for number in range(hits)]}
        return payload or _payload()

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def _album(tracks=TRACKS, **extra):
    return {"id": 7, "title": "Kingdom", "year": 2010, "local_name": "Vela", "canonical_name": None, **extra,
            "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                       for number, (title, seconds) in enumerate(tracks, start=1)]}


def test_the_release_keeps_its_credits_labels_formats_country_and_date():
    release = _client().release(600)["release"]
    assert release["extraartists"] == [
        {"id": 77, "name": "Ann Writer", "anv": "A. Writer", "role": "Written-By", "tracks": "A1, A3"},
        {"id": 78, "name": "Bo Mixer", "anv": None, "role": "Mixed By", "tracks": None}]
    assert [track["extraartists"] for track in release["tracks"]] == [
        [], [{"id": 79, "name": "Cy Composer", "anv": None, "role": "Music By"}], []]
    assert (release["genres"], release["styles"], release["country"]) == (["Rock"], ["Prog Rock", "Art Rock"],
                                                                          "Germany")
    assert release["labels"] == [{"id": 31, "name": "Quiet Label", "catno": "QL 001"},
                                 {"id": None, "name": "no id", "catno": None}]
    assert release["formats"] == [{"name": "Vinyl", "qty": 1, "descriptions": ["LP", "Album"], "text": "Gatefold"}]
    assert release["released"] == "2010-03"
    assert release["images"] == []


def test_the_release_keeps_where_its_images_are_and_their_sizes_the_primary_first():
    images = [{"type": "secondary", "uri": "https://img.example/back.jpg", "uri150": "https://img.example/back-150.jpg",
               "width": 600, "height": 590},
              {"type": "primary", "uri": "https://img.example/front.jpg", "uri150": "", "width": "1200", "height": None},
              {"type": "secondary", "uri": ""}, "noise"]
    assert _client({**_payload(), "images": images}).release(600)["release"]["images"] == [
        {"type": "primary", "url": "https://img.example/front.jpg", "thumb_url": None, "width": 1200, "height": None},
        {"type": "secondary", "url": "https://img.example/back.jpg", "thumb_url": "https://img.example/back-150.jpg",
         "width": 600, "height": 590}]
    many = _client({**_payload(), "images": images[:1] * 200}).release(600)["release"]["images"]
    assert len(many) == 60, "bounded"


def test_discogs_various_is_stored_as_various_artists():
    release = _client({**_payload(), "artists": [{"id": 194, "name": "Various", "anv": "", "join": ""}]}).release(600)
    assert [artist["name"] for artist in release["release"]["artists"]] == ["Various Artists"]
    assert [artist["name"] for artist in _client().release(600)["release"]["artists"]] == ["Vela"]


def test_a_release_date_keeps_only_what_discogs_knows():
    from music_app.services.discogs_metadata import release_date
    assert [release_date(value) for value in ("1999-03-07", "1999-03-00", "1999-00-00", "1999", "", "?", None)] == [
        "1999-03-07", "1999-03", "1999", "1999", None, None, None]


def test_a_found_album_names_every_pair_of_local_and_discogs_tracks():
    found = search_certain_release(_album(), artist_name="Vela", barcode=None, discogs=_client())["album"]
    assert (found["disc_position"], found["match_quality"]) == (None, "order_exact")
    assert "track_list" in found["signals"]
    assert found["track_pairing"] == [
        {"disc_number": 1, "track_number": number, "release_disc": 1, "release_position": number,
         "length_delta_s": pair["length_delta_s"], "joined": False, "position": f"A{number}"}
        for number, pair in zip((1, 2, 3), found["track_pairing"])]


def test_a_reordered_album_pairs_each_local_track_with_its_discogs_track():
    local = [TRACKS[1], TRACKS[0], TRACKS[2]]
    found = search_certain_release(_album(local), artist_name="Vela", barcode=None, discogs=_client())["album"]
    assert found["match_quality"] == "reordered"
    assert [(pair["track_number"], pair["position"]) for pair in found["track_pairing"]] == [
        (1, "A2"), (2, "A1"), (3, "A3")]


def test_one_disc_of_a_two_disc_release_pairs_with_that_disc():
    tracks = [("Other", 100), ("Else", 150), ("Third", 180), *TRACKS]
    payload = _payload(tracks, positions=["1-1", "1-2", "1-3", "2-1", "2-2", "2-3"])
    found = search_certain_release(_album(), artist_name="Vela", barcode=None, discogs=_client(payload))["album"]
    assert found["disc_position"] == 2
    assert [(pair["release_disc"], pair["release_position"], pair["position"]) for pair in found["track_pairing"]] == [
        (2, 1, "2-1"), (2, 2, "2-2"), (2, 3, "2-3")]


def test_a_found_release_is_refreshed_with_one_request_while_it_still_fits():
    discogs = _client()
    result = lookup_album(_album(known_release_id=600), discogs=discogs)
    assert result["classification"] == "found"
    assert result["album"]["discogs_release_id"] == 600 and result["album"]["track_pairing"]
    assert discogs.calls == [("/releases/600", {})]


def test_a_found_release_that_no_longer_fits_is_searched_again():
    discogs = _client(_payload([("Else", 90), ("Other", 400), ("Third", 30)]))
    result = lookup_album(_album(known_release_id=600), discogs=discogs)
    assert result["classification"] == "not_found"
    assert discogs.calls[0] == ("/releases/600", {})
    # The artist and title, the title alone, then free text.
    assert [bool(params.get("release_title") or params.get("q")) for path, params in discogs.calls
            if path == "/database/search" and params["type"] == "release" and not params.get("track")] == [True] * 3


def test_the_release_request_is_the_only_one_a_found_album_costs():
    discogs = _client()
    search_certain_release(_album(), artist_name="Vela", barcode=None, discogs=discogs)
    assert [path for path, _params in discogs.calls] == ["/database/search", "/releases/600"]


def test_discogs_is_searched_by_the_title_without_its_disc_and_edition_words():
    discogs = _client()
    search_certain_release({**_album(), "title": "Kingdom [Deluxe Edition] (Disc 2)"}, artist_name="Vela",
                           barcode=None, discogs=discogs)
    assert discogs.calls[0] == ("/database/search", {**discogs.calls[0][1], "release_title": "Kingdom"})


def test_an_artist_record_keeps_the_country_its_profile_states():
    """Discogs stands in for MusicBrainz in the Gallery header: the artist's country is the one its
    profile clearly states, from the one artist request the identity job already makes."""
    stated = DiscogsMetadataClient(lambda _path, _params: {
        "name": "Vela (3)", "profile": "Progressive folk band from Sweden. Later they toured Japan.", "aliases": []})
    unclear = DiscogsMetadataClient(lambda _path, _params: {
        "name": "Vela (3)", "profile": "Played across Europe and Japan.", "aliases": []})

    assert stated.artist(42)["artist"]["country"] == "SE"
    assert unclear.artist(42)["artist"]["country"] is None


def test_a_suites_index_entry_lists_its_sub_tracks_named_suite_numeral_and_song():
    payload = _payload()
    payload["tracklist"] = [
        {"position": "1", "type_": "track", "title": "Opening", "duration": "3:20"},
        {"position": "2", "type_": "index", "title": "Cedar Suite", "duration": "16:40", "sub_tracks": [
            {"position": "2.a", "type_": "track", "title": "I. Roots", "duration": "4:00"},
            {"position": "2.b", "type_": "track", "title": "II - Bark", "duration": "3:20"},
            {"position": "2.c", "type_": "track", "title": "Leaves", "duration": "4:20"},
            {"position": "2.d", "type_": "track", "title": "4: Crown", "duration": "5:00"}]},
        {"position": "3", "type_": "track", "title": "Closing", "duration": "5:00"}]
    tracks = _client(payload).release(600)["release"]["tracks"]
    assert [(track["position"], track["title"], track["length"]) for track in tracks] == [
        ("1", "Opening", 200000), ("2.a", "Cedar Suite - I - Roots", 240000), ("2.b", "Cedar Suite - II - Bark", 200000),
        ("2.c", "Cedar Suite - III - Leaves", 260000), ("2.d", "Cedar Suite - IV - Crown", 300000),
        ("3", "Closing", 300000)]
