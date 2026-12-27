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


def test_a_small_edition_the_album_holds_whole_at_its_start_is_chosen_with_the_rest_as_extras():
    album = _album(SONGS[:2] + [("Pier Demo", 280), ("Rope Demo", 290), ("Tide Demo", 300)])
    whole = _edition("whole", SONGS[:2])
    assert closest_edition(album, [whole])["id"] == "whole"
    # Not one song, nor songs of other lengths, nor songs further on, nor an edition with one more song.
    assert closest_edition(album, [_edition("one", SONGS[:1])]) is None
    assert closest_edition(album, [_edition("longer", [(title, seconds + 9) for title, seconds in SONGS[:2]])]) is None
    assert closest_edition(album, [_edition("later", [("Rope Demo", 290), ("Tide Demo", 300)])]) is None
    assert closest_edition(album, [_edition("more", SONGS[:3])]) is None


def test_an_edition_the_album_opens_with_may_spell_one_song_in_five_otherwise():
    extras = [(f"Extra {number}", 300 + number) for number in range(8)]
    whole = _edition("whole", [("Aquelume", 200), *SONGS[1:5]])
    assert closest_edition(_album([("Akelume", 200), *SONGS[1:5], *extras]), [whole])["id"] == "whole"
    # Its length must agree, and a second song under another title is one too many.
    assert closest_edition(_album([("Akelume", 209), *SONGS[1:5], *extras]), [whole]) is None
    assert closest_edition(_album([("Akelume", 200), ("Other", 210), *SONGS[2:5], *extras]), [whole]) is None


def test_one_run_of_track_numbers_says_what_the_album_opens_with_where_only_later_files_name_a_disc():
    album = _album(SONGS + [(f"Extra {number}", 300 + number) for number in range(8)])
    for track in album["tracks"]:
        track["disc_number"] = 2 if track["track_number"] > 7 else None
    whole = _edition("whole", SONGS)
    assert closest_edition(album, [whole])["id"] == "whole"
    album["tracks"][-1]["track_number"] = 1
    assert closest_edition(album, [whole]) is None, "a number twice is no one run"


def test_the_same_songs_and_lengths_in_another_order_are_one_track_list():
    from music_app.services.musicbrainz_evidence import album_signals

    def signals(songs):
        return album_signals(_album(songs), {"tracks": _edition("other", SONGS)["media"][0]["tracks"]})

    moved = [SONGS[3], SONGS[0], SONGS[5], SONGS[1], SONGS[4], SONGS[2]]
    assert {"track_list", "track_count", "durations"} <= signals(moved)
    assert "durations" not in signals([(title, seconds + 9 * (-1) ** seconds) for title, seconds in
                                      [(title, seconds + n % 2) for n, (title, seconds) in enumerate(moved)]]), "lengths that differ do not"
    assert "durations" not in signals([moved[0], *moved[:5]]), "nor one song twice in place of another"


def test_the_songs_of_an_edition_the_album_opens_with_pair_with_it_in_order():
    from music_app.services.musicbrainz_track_order import pair_tracks

    tracks = _album(SONGS[:2] + [("Pier Demo", 280), ("Rope Demo", 290), ("Tide Demo", 300)])["tracks"]
    paired = pair_tracks(tracks, _edition("whole", SONGS[:2]))
    assert (paired["quality"], len(paired["pairing"]), paired["unpaired"]) == ("order_exact", 2, [2, 3, 4])
    assert pair_tracks(tracks, _edition("more", SONGS[:3]))["quality"] == "ambiguous"
