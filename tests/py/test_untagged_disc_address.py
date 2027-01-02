"""A track with no disc tag is disc 1 unless another track of its album carries one; then it is
disc 0, sorted after the tagged discs, on the medium after the highest tagged disc."""
from __future__ import annotations

from music_app.services.musicbrainz_track_order import pair_tracks
from music_app.services.tracklist_sections import local_discs, local_disc_number, local_medium, untagged_disc


def _tracks(*discs):
    return [{"title": f"Song {disc}-{number}", "disc_number": disc, "track_number": number, "duration_seconds": 100}
            for disc, count in discs for number in range(1, count + 1)]


def test_an_album_without_disc_tags_keeps_its_untagged_tracks_on_disc_1():
    tracks = _tracks((None, 3))
    assert untagged_disc(track["disc_number"] for track in tracks) == 1
    assert [len(disc) for disc in local_discs(tracks)] == [3]
    assert local_disc_number(None, 1) == local_disc_number(0, 1) == 1


def test_untagged_tracks_beside_a_tagged_disc_are_their_own_disc_0_after_it():
    tracks = _tracks((None, 2), (1, 3))
    untagged = untagged_disc(track["disc_number"] for track in tracks)

    assert untagged == 0
    assert [[track["disc_number"] for track in disc] for disc in local_discs(tracks)] == [[1, 1, 1], [None, None]]
    assert (local_disc_number(None, untagged), local_disc_number(0, untagged), local_disc_number(1, untagged)) == (0, 0, 1)
    assert (local_medium(1, [1, None]), local_medium(0, [1, None]), local_medium(2, [1, 2])) == (0, 1, 1)


def test_a_reordered_pairing_addresses_untagged_tracks_as_disc_0():
    local = [track for disc in local_discs(_tracks((None, 2), (1, 2))) for track in disc]
    remote = {"media": [{"position": 1, "tracks": [
        {"position": n, "title": f"Song 1-{3 - n}", "length": 100000} for n in (1, 2)]},
        {"position": 2, "tracks": [{"position": n, "title": f"Song None-{n}", "length": 100000} for n in (1, 2)]}]}

    paired = pair_tracks(local, remote)

    assert paired["quality"] == "reordered"
    assert [(item["disc_number"], item["track_number"], item["release_disc"], item["release_position"])
            for item in paired["pairing"]] == [(1, 1, 1, 2), (1, 2, 1, 1), (0, 1, 2, 1), (0, 2, 2, 2)]


def test_the_album_view_finds_the_untagged_tracks_stored_display_rows():
    from music_app.services.library_browse_postgres import _apply_musicbrainz_track_artists, _apply_track_sections

    album = {"album_artist": "Band", "musicbrainz_release": {"track_artists": [
        {"disc_number": 0, "track_number": 1, "artist": "Guest"}]},
        "track_rows": [{"disc_number": 1, "track_number": 1}, {"disc_number": None, "track_number": 1}]}

    _apply_musicbrainz_track_artists(album)
    _apply_track_sections(album, [{"disc_number": 0, "track_number": 1, "section": "Original Score"}])

    assert [(row.get("secondary_artist"), row.get("section")) for row in album["track_rows"]] == [
        (None, None), ("Guest", "Original Score")]


def test_a_pseudo_release_title_reaches_an_untagged_disc_on_the_medium_after_the_tagged_ones():
    from music_app.services.track_transliteration import _musicbrainz_titles

    tracks = [{"disc_number": 1, "track_number": 1, "title": "Один"}, {"disc_number": None, "track_number": 1,
                                                                         "title": "Два"}]
    stored = {"match_quality": "order_exact", "disc_position": 1, "media": [
        {"position": 1, "tracks": [{"position": 1, "title": "Odin"}]},
        {"position": 2, "tracks": [{"position": 1, "title": "Dva"}]}]}

    assert _musicbrainz_titles(tracks, stored) == {(1, 1): "Odin", (0, 1): "Dva"}
