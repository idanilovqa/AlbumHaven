"""Suite naming in the Edits Queue's proposed titles (G10): the suite name is kept from whichever side has it,
each song's own title comes from the source (fixing typos), "Part" reads "Something, Part I", number words stay,
"Something 1" reads "Something I", and a letter index ("A)") is never proposed.

Each fixture copies one library album's shape (named by its album id); every name in it is invented.
Hand-built tracklists; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_correction_kinds import compare_album

ORDER_EXACT = {"match_quality": "order_exact", "pairing": {}}


def _album(local, remote):
    return {"title": "Album", "artist_name": "Band", "release_title": "Album", "release_credit": "Band",
            "media": [{"position": 1, "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                                 for index, title in enumerate(remote, start=1)]}],
            "tracks": [{"disc_number": 1, "track_number": index, "title": title, "artist": "Band"}
                       for index, title in enumerate(local, start=1)],
            "pairing": ORDER_EXACT}


def _titles(album):
    """Each track's title once the proposed title rows apply."""
    proposed = {row["track_number"]: row["proposed_value"] for row in compare_album(album)["rows"]
                if row["field"] == "title"}
    return [proposed.get(track["track_number"], track["title"]) for track in album["tracks"]]


def test_416349_a_letter_index_reads_part_and_part_names_keep_their_comma_form():
    local = ["Vanishing Lines Part I", "Vanishing Lines Part II", "Narrow Coast", "Second Lantern",
             "The Heiress Part I - My Heiress", "The Heiress Part II - Rain From The Tower",
             "Gameboard Part I - The Opening Move", "Gameboard Part II - The Departure"]
    remote = ["Vanishing Lines, Part I", "Vanishing Lines, Part II", "Narrow Coast", "Second Lantern",
              "The Heiress A) My Heiress", "The Heiress B) Rain From the Tower",
              "Gameboard A) The Opening Move", "Gameboard B) The Departure"]
    assert _titles(_album(local, remote)) == [
        "Vanishing Lines, Part I", "Vanishing Lines, Part II", "Narrow Coast", "Second Lantern",
        "The Heiress, Part I - My Heiress", "The Heiress, Part II - Rain From the Tower",
        "Gameboard, Part I - The Opening Move", "Gameboard, Part II - The Departure"]


def test_418068_a_part_prefix_stays_and_the_song_takes_the_sources_spelling():
    local = ["Overture", "Part 1: Grey Morning", "Part 2: A Signal", "Part 3: Down In The Clay",
             "Part 4: Compelety Lost", "Encore (hidden track)"]
    remote = ["Overture", "Grey Morning", "A Signal", "Down in the Clay", "Completely Lost", "Encore (hidden track)"]
    assert _titles(_album(local, remote)) == [
        "Overture", "Part 1: Grey Morning", "Part 2: A Signal", "Part 3: Down in the Clay",
        "Part 4: Completely Lost", "Encore (hidden track)"]


def test_3190_number_words_and_the_shared_suite_name_stay_in_front_of_the_sources_song():
    local = ["One: Hedgehog Caught - Hedgehog - A Motif", "One: Hedgehog Caught - Waiting For The Rain",
             "Two: Hedgehog Runs - Noon Shadow", "Two: Hedgehog Runs - Gift of the Lamp",
             "Three: Hedgehog Awake - Endles Supply", "Three: Hedgehog Awake - Hedgehog - A Close"]
    remote = ["Hedgehog: A Motif", "Waiting for the Rain", "Noon Shadow", "Gift of the Lamp",
              "Endless Supply", "Hedgehog: A Close"]
    assert _titles(_album(local, remote)) == [
        "One: Hedgehog Caught - Hedgehog: A Motif", "One: Hedgehog Caught - Waiting for the Rain",
        "Two: Hedgehog Runs - Noon Shadow", "Two: Hedgehog Runs - Gift of the Lamp",
        "Three: Hedgehog Awake - Endless Supply", "Three: Hedgehog Awake - Hedgehog: A Close"]


def test_406043_a_richer_local_suite_title_stays_whole_with_the_sources_spelling_of_the_suite():
    # The release names only the suite ("Feast in a Hill-Top Castle"); the tags hold its movements.
    local = ["I - Nova Arca", "II - Feast In A Hill-Top Castle - i - The Baker And The Grey Hen",
             "II - Feast In A Hill-Top Castle - ii - Winged Things", "III - Strands", "IV - Ropes"]
    remote = ["Nova Arca", "Feast in a Hill-Top Castle", "Feast in a Hill-Top Castle", "Strands", "Ropes"]
    assert _titles(_album(local, remote)) == [
        "I - Nova Arca", "II - Feast in a Hill-Top Castle - i - The Baker And The Grey Hen",
        "II - Feast in a Hill-Top Castle - ii - Winged Things", "III - Strands", "IV - Ropes"]


def test_a_bare_number_reads_roman_and_a_letter_index_is_never_proposed():
    local = ["Lighthouse 1", "Lighthouse 2", "Harbour"]
    remote = ["Lighthouse A) Dusk", "Lighthouse B) Dawn", "Harbour"]
    titles = _titles(_album(local, remote))
    assert titles == ["Lighthouse, Part I - Dusk", "Lighthouse, Part II - Dawn", "Harbour"]
    assert not any(")" in title for title in titles)
    assert _titles(_album(["Lighthouse 1", "Lighthouse 2"], ["Lighthouse 1", "Lighthouse 2"])) == [
        "Lighthouse I", "Lighthouse II"]


def test_numbered_track_prefixes_and_a_shared_band_prefix_are_not_suites():
    # "1. Song" is a track number in the title, and "Band - Song" a shared prefix: the source's titles win.
    assert _titles(_album(["1. Harbour", "2. Lantern"], ["Harbour", "Lantern"])) == ["Harbour", "Lantern"]
    assert _titles(_album(["Band - Harbour", "Band - Lantern"], ["Harbour", "Lantern"])) == ["Harbour", "Lantern"]
    # A single index in front is no suite either.
    assert _titles(_album(["One: Harbour", "Lantern"], ["Harbour", "Lantern"])) == ["Harbour", "Lantern"]
