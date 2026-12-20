"""Part of an edition beside other songs, a constant speed shift, and two swapped tracks (matcher 11).

Part album: from three files, the edition tracks the files hold in order decide it even beside local songs the
edition lacks (those are local extras; the album is flagged as holding fewer tracks than the edition); the same
files in another order are only a suggestion the user decides. Speed: every length off by one factor between 0.95
and 1.05 (a PAL or tape speed shift), agreeing within 0.5 %, fits. Swaps: two tracks in each other's places, or
with each other's titles, proven by their lengths, match; the reorder or retitle is proposed, never applied. An
album holding an edition's tracks in order beside its own extras confirms its artist when the edition is most
of it. Hand-built tracklists; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals, certain_albums
from music_app.services.musicbrainz_release_identity import certainty_marker
from music_app.services.musicbrainz_track_order import pair_tracks
from tests.py.test_musicbrainz_every_edition import _local
from tests.py.test_musicbrainz_partial_and_extra_editions import GROUP, _decided

TITLES = [f"Harbour Song {name}" for name in ("Alpha", "Bravo", "Cedar", "Delta", "Ember", "Fable", "Gale", "Heron",
                                              "Iris", "Juniper")]
SECONDS = [201, 233, 178, 244, 262, 190, 305, 221, 199, 257]


def _signals(local, titles=TITLES, seconds=SECONDS):
    return album_signals(local, {"first_release_date": "1972", "tracks": [
        {"title": title, "length": length * 1000} for title, length in zip(titles, seconds)]})


def _some(indexes, extras=()):
    """Edition tracks at ``indexes`` in that order, then the (title, seconds) ``extras``."""
    return _local([TITLES[index] for index in indexes] + [title for title, _ in extras],
                  [SECONDS[index] for index in indexes] + [length for _, length in extras])


# Rule 3: part of an edition beside songs the edition lacks ----------------------------------------------

def test_part_of_an_edition_in_order_beside_local_songs_decides_it_flagged_as_partial():
    local = _some([0, 1, 2, 4, 6], extras=[("Night Ferry", 140), ("Last Lantern", 166)])
    signals = _signals(local)
    assert {"incomplete", "partial_copy", "track_list"} <= signals
    assert _decided(signals)["state"] == "release"


def test_two_edition_songs_or_an_album_mostly_of_other_songs_never_decide():
    two = _some([0, 4], extras=[("Night Ferry", 140)])
    assert "incomplete" not in _signals(two)
    mostly_other = _some([0, 1, 2], extras=[(f"Night Ferry {number}", 140 + number) for number in range(4)])
    assert "incomplete" not in _signals(mostly_other)


def test_part_of_an_edition_in_another_order_is_only_a_suggestion():
    local = _some([4, 0, 2, 6])
    signals = _signals(local)
    assert "reordered_tracks" in signals and "incomplete" not in signals
    decided = _decided(signals)
    # The album keeps its release group; which edition it is stays the user's choice.
    assert (decided["state"], decided["release_group_mbid"], decided["release_mbid"]) == ("release_group", GROUP, None)
    assert decided["suggestion"] == {"release_group_mbid": GROUP, "title_agreement": "exact"}


# Rule 4: a constant speed shift ----------------------------------------------------------------------

def _shifted(factors, extras=(("Harbour Song Alpha (Demo)", 150), ("Harbour Song Bravo (Live)", 170))):
    """The first eight edition tracks, each length divided by its factor, then bonus versions."""
    return _local(TITLES[:8] + [title for title, _ in extras],
                  [round(length / factor, 1) for length, factor in zip(SECONDS[:8], factors)]
                  + [length for _, length in extras])


def test_every_length_off_by_one_factor_fits_as_a_speed_shift():
    # The same count compares titles alone; an edition beside bonus files pairs by lengths too.
    signals = _signals(_shifted([0.96] * 8), TITLES[:8], SECONDS[:8])
    assert {"speed_shifted", "superset", "bonus_extras"} <= signals
    assert _decided(signals)["state"] == "release"
    # Kept as a cautious decision: its lengths fit only at another speed.
    assert certainty_marker("release", signals) == ("cautious", ["bonus_extras", "speed_shifted"])


def test_factors_that_disagree_or_fall_outside_five_percent_are_no_speed_shift():
    mixed = _shifted([0.96 if index % 2 else 0.98 for index in range(8)])
    assert not {"speed_shifted", "superset"} & _signals(mixed, TITLES[:8], SECONDS[:8])
    too_far = _shifted([0.92] * 8)
    assert not {"speed_shifted", "superset"} & _signals(too_far, TITLES[:8], SECONDS[:8])


# Rule 5: two swapped tracks, and most of an album confirming its artist -------------------------------

def _swap(values, first, second):
    values = list(values)
    values[first], values[second] = values[second], values[first]
    return values


def _release():
    return {"media": [{"position": 1, "tracks": [{"position": number, "title": title, "length": length * 1000}
                                                 for number, (title, length) in enumerate(zip(TITLES, SECONDS), 1)]}]}


def test_two_tracks_in_each_others_places_match_and_their_order_is_proposed():
    local = _local(_swap(TITLES, 3, 6), _swap(SECONDS, 3, 6))
    signals = _signals(local)
    assert certain_albums([{"mbid": "a", "albums": [{"level": "strong", "signals": sorted(signals)}]}])
    paired = pair_tracks(local["tracks"], _release())
    assert paired["quality"] == "reordered"
    assert {(pair["track_number"], pair["release_position"]) for pair in paired["pairing"]} >= {(4, 7), (7, 4)}


def test_two_tracks_with_each_others_titles_their_lengths_in_place_match_and_are_retitled():
    local = _local(_swap(TITLES, 3, 6), SECONDS)
    signals = _signals(local)
    assert certain_albums([{"mbid": "a", "albums": [{"level": "strong", "signals": sorted(signals)}]}])
    paired = pair_tracks(local["tracks"], _release())
    # Paired in place by their lengths: each file's title is then corrected from the edition.
    assert {(pair["track_number"], pair["release_position"]) for pair in paired["pairing"]} >= {(4, 4), (7, 7)}


def test_an_edition_with_extras_confirms_its_artist_only_when_it_is_most_of_the_album():
    def certain(signals):
        return bool(certain_albums([{"mbid": "a", "albums": [{"level": "strong", "signals": sorted(signals)}]}]))

    most = _some(range(8), extras=[("Harbour Song Alpha (Demo)", 140), ("Harbour Song Bravo (Live)", 166)])
    titles, seconds = TITLES[:8], SECONDS[:8]
    signals = _signals(most, titles, seconds)
    assert "bonus_extras" in signals and certain(signals)
    half = _some(range(4), extras=[(f"{TITLES[index]} (Demo)", 140 + index) for index in range(4)])
    signals = _signals(half, TITLES[:4], SECONDS[:4])
    assert "bonus_extras" in signals and not certain(signals)
