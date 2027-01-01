"""Who a stored Discogs release credits, read from the release the reader keeps: no database, no request."""
from __future__ import annotations

from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.discogs_release_credits import credit_roles, release_credits


def _release(extraartists=(), track_credits=None):
    """A release as the reader stores it, read from an invented Discogs answer."""
    track_credits = track_credits or {}
    payload = {
        "title": "Harbour Lights", "year": 1984, "artists": [{"id": 40, "name": "Fixture Band", "anv": "", "join": ""}],
        "extraartists": list(extraartists), "identifiers": [],
        "tracklist": [{"position": position, "type_": "track", "title": f"Song {position}", "duration": "3:00",
                       "extraartists": track_credits.get(position, [])} for position in ("A1", "A2", "A3", "B1")]}
    return DiscogsMetadataClient(lambda path, params: payload).release(900)["release"]


def test_a_release_credit_is_on_the_whole_release():
    credits = release_credits(_release([{"id": 71, "name": "Robin Example", "anv": "", "role": "Drums", "tracks": ""}]))
    assert credits == [{"artist_id": 71, "name": "Robin Example", "credited_as": "Robin Example", "role": "Drums",
                        "roles": ["Drums"], "positions": None}]


def test_a_track_credit_names_its_track_and_follows_the_release_credits():
    credits = release_credits(_release(
        [{"id": 71, "name": "Robin Example", "anv": "", "role": "Drums", "tracks": ""}],
        {"A2": [{"id": 72, "name": "Casey Sample", "anv": "", "role": "Saxophone"}]}))
    assert [(credit["artist_id"], credit["positions"]) for credit in credits] == [(71, None), (72, ["A2"])]


def test_the_name_as_credited_is_kept_beside_the_artists_main_name():
    credits = release_credits(_release([
        {"id": 73, "name": "Morgan Fixture (2)", "anv": "M. Fixture", "role": "Bass", "tracks": ""}]))
    assert (credits[0]["name"], credits[0]["credited_as"]) == ("Morgan Fixture", "M. Fixture")


def test_a_role_list_is_one_role_each_and_keeps_the_text_as_given():
    credits = release_credits(_release([
        {"id": 74, "name": "Ada North", "anv": "", "role": "Vocals, Guitar [Lead, Rhythm], Written-By", "tracks": ""}]))
    assert credits[0]["role"] == "Vocals, Guitar [Lead, Rhythm], Written-By"
    assert credits[0]["roles"] == ["Vocals", "Guitar [Lead, Rhythm]", "Written-By"]
    assert credit_roles(None) == []


def test_a_release_credit_for_some_tracks_names_each_of_them():
    credits = release_credits(_release([
        {"id": 75, "name": "Bo Mixer", "anv": "", "role": "Piano", "tracks": "A1, A3"},
        {"id": 76, "name": "Cy Composer", "anv": "", "role": "Cello", "tracks": "A2 to B1"},
        {"id": 77, "name": "Dee Guest", "anv": "", "role": "Flute", "tracks": "A3 to C9, B1"}]))
    assert [credit["positions"] for credit in credits] == [["A1", "A3"], ["A2", "A3", "B1"], ["A3 to C9", "B1"]]


def test_a_credit_without_a_discogs_artist_is_left_out():
    release = {"tracks": [], "extraartists": [{"id": None, "name": "Unknown", "role": "Drums"},
                                              {"id": 78, "name": "", "role": "Drums"}]}
    assert release_credits(release) == []
