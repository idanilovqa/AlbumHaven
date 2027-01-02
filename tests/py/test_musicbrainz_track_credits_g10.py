"""Per-track artists in the Edits Queue's proposed tags come from the release's track credits (G10). Where a
track's credit only repeats the release's and its recording names another artist, the recording's credit is the
track's artist. Each fixture copies one library album's shape (named by its album id); every name is invented.
Hand-built tracklists; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_correction_kinds import compare_album

ORDER_EXACT = {"match_quality": "order_exact", "pairing": {}}
LEAD = [{"name": "Hollow Pines", "artist_mbid": "00000000-0000-4000-8000-000000000001", "join_phrase": ""}]
GUEST = [{"name": "Murmel", "artist_mbid": "00000000-0000-4000-8000-000000000002", "join_phrase": ""}]
VARIOUS = [{"name": "Various Artists", "artist_mbid": "89ad4ac3-39f7-470e-963a-56509c546377", "join_phrase": ""}]


def _album(album_artist, release_credit, tracks):
    """``tracks``: (title, local artist, track credit, recording credit or None)."""
    return {"title": "Promo", "artist_name": album_artist, "release_title": "Promo",
            "release_credit": "".join(part["name"] + part["join_phrase"] for part in release_credit),
            "release_credit_parts": release_credit, "pairing": ORDER_EXACT,
            "media": [{"position": 1, "tracks": [
                {"position": number, "title": title, "artist_credit": credit,
                 **({"recording_artist_credit": recording} if recording is not None else {})}
                for number, (title, _artist, credit, recording) in enumerate(tracks, start=1)]}],
            "tracks": [{"disc_number": 1, "track_number": number, "title": title, "artist": artist}
                       for number, (title, artist, _credit, _recording) in enumerate(tracks, start=1)]}


def _artist_rows(album):
    return [(row["field"], row["track_number"], row["proposed_value"]) for row in compare_album(album)["rows"]
            if row["field"] in ("artist", "album_artist")]


def test_3193_a_recording_credited_to_another_artist_keeps_that_tracks_artist_and_the_split_album_artist():
    # Every track credit says the lead band; tracks 2 and 3's recordings credit the guest band, as the tags do.
    album = _album("Hollow Pines / Murmel", LEAD, [
        ("Cold Lantern", "Hollow Pines", LEAD, LEAD), ("Snare", "Murmel", LEAD, GUEST),
        ("The Stools", "Murmel", LEAD, GUEST), ("Last Wind", "Hollow Pines", LEAD, LEAD)])
    assert _artist_rows(album) == []


def test_3193_a_recording_credit_corrects_a_track_tagged_with_the_lead_band():
    album = _album("Hollow Pines / Murmel", LEAD, [
        ("Cold Lantern", "Hollow Pines", LEAD, LEAD), ("Snare", "Hollow Pines", LEAD, GUEST),
        ("The Stools", "Murmel", LEAD, GUEST)])
    assert _artist_rows(album) == [("artist", 2, "Murmel")]


def test_4376_a_compilation_gives_each_track_its_own_credited_artist():
    duo = [{"name": "Ada Wood", "artist_mbid": "00000000-0000-4000-8000-000000000003", "join_phrase": " & "},
           {"name": "Ben May", "artist_mbid": "00000000-0000-4000-8000-000000000004", "join_phrase": ""}]
    album = _album("Hollow Pines", VARIOUS, [
        ("To The Edge", "Hollow Pines", duo, None), ("Rain", "Hollow Pines", LEAD, None),
        ("We Can Glide", "Hollow Pines", LEAD, None)])
    assert _artist_rows(album) == [("album_artist", 0, "Various Artists"), ("artist", 1, "Ada Wood & Ben May")]


def test_1089155_a_track_credit_naming_a_featured_guest_is_proposed_per_track():
    featured = [{**LEAD[0], "join_phrase": " & "}, {**GUEST[0]}]
    album = _album("Various Artists", LEAD, [
        ("Freedom", "Hollow Pines", LEAD, None), ("Calm", "Hollow Pines feat Murmel", featured, None)])
    assert ("artist", 2, "Hollow Pines & Murmel") in _artist_rows(album)
    assert ("artist", 1, "Hollow Pines") not in _artist_rows(album)


def test_the_tracklist_lookup_keeps_each_recordings_credit():
    payload = {"id": "00000000-0000-4000-8000-0000000000aa", "title": "Promo", "artist-credit": [
        {"name": "Hollow Pines", "joinphrase": "", "artist": {"id": LEAD[0]["artist_mbid"], "name": "Hollow Pines"}}],
        "media": [{"position": 1, "tracks": [{"title": "Snare", "length": 1000, "artist-credit": [
            {"name": "Hollow Pines", "joinphrase": "", "artist": {"id": LEAD[0]["artist_mbid"], "name": "Hollow Pines"}}],
            "recording": {"id": "00000000-0000-4000-8000-0000000000bb", "title": "Snare", "artist-credit": [
                {"name": "Murmel", "joinphrase": "", "artist": {"id": GUEST[0]["artist_mbid"], "name": "Murmel"}}]}}]}]}
    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="test",
                               get_json=lambda url, agent: (payload, {"status": 200}))
    (track,) = client.lookup_release_tracklist(payload["id"])["release"]["media"][0]["tracks"]
    assert [part["name"] for part in track["recording_artist_credit"]] == ["Murmel"]
    assert [part["name"] for part in track["artist_credit"]] == ["Hollow Pines"]
