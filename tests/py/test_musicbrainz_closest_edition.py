"""An album found with no single edition of its own takes the edition closest to its files."""
from music_app.services.musicbrainz_release_identity import closest_edition


def _album(songs):
    return {"id": 7, "title": "Lantern Harbour", "year": 1990,
            "tracks": [{"title": title, "track_number": number, "disc_number": 1, "duration_seconds": seconds}
                       for number, (title, seconds) in enumerate(songs, 1)]}


def _edition(mbid, songs, *, title="Lantern Harbour", date="1990"):
    return {"id": mbid, "title": title, "date": date,
            "media": [{"position": 1, "tracks": [{"position": number, "title": song, "length": seconds * 1000}
                                                 for number, (song, seconds) in enumerate(songs, 1)]}]}


SONGS = [("Quiet Pier", 200), ("Salt Lamps", 210), ("Northern Rope", 220), ("Tide Clock", 230),
         ("Gull Choir", 240), ("Last Ferry", 250)]


def test_the_edition_holding_the_most_of_the_files_is_chosen_then_the_nearest_track_count():
    album = _album(SONGS + [("Live Encore", 300)])
    short = _edition("short", SONGS[:4])
    long = _edition("long", SONGS + [("Demo One", 100), ("Demo Two", 110), ("Demo Three", 120)], date="2005")
    near = _edition("near", SONGS + [("Demo One", 100)], date="2010")
    assert closest_edition(album, [short, long, near])["id"] == "near"
    assert closest_edition(album, [short, long])["id"] == "long"


def test_the_album_release_is_chosen_over_a_release_combining_it_with_another():
    album = _album(SONGS[:5])
    combined = _edition("combined", SONGS[:5] + [("Other Album Song", 200)], title="Lantern Harbour / Other Album",
                        date="1988")
    own = _edition("own", SONGS[:4] + [("Bonus Mix", 180), ("Gull Choir", 240)], date="1995")
    assert closest_edition(album, [combined, own])["id"] == "own"


def test_an_edition_sharing_under_half_of_the_files_is_none():
    album = _album(SONGS)
    assert closest_edition(album, [_edition("few", SONGS[:2] + [("Else", 100), ("More", 100)])]) is None


def test_a_closest_edition_is_a_cautious_decision():
    from music_app.services.musicbrainz_release_identity import certainty_marker
    assert certainty_marker("release", {"track_list", "closest_edition"}) == ("cautious", ["closest_edition"])
