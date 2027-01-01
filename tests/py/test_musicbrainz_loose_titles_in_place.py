"""Badly tagged copies of a release (matcher 12): the same count, every length in place within 3 s or 3 % and
most names agreeing loosely in their places (a shared word stem, an inflected ending aside, or a near reading of
a Japanese title). That release's tracklist, marked "loose_titles"; the titles are then ordinary title
corrections. A release listing no lengths needs every name read alike from Japanese. Titles, readings and
lengths invented."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import _stems, album_signals


def _local(*tracks):
    return {"title": "Album", "tracks": [{"title": title, "duration_seconds": seconds, "track_number": index}
                                         for index, (title, seconds) in enumerate(tracks, 1)]}


def _remote(*tracks):
    return {"track_count": len(tracks), "tracks": [{"title": title, "length": seconds and seconds * 1000}
                                                   for title, seconds in tracks]}


PAIRS = [("Morning at Brindle Quay", 141, "Brindle Quay Overture", 142),
         ("The Copperwick Letter", 207, "Copperwick Reply", 205),
         ("Lanterns over Halvey", 96, "Halvey Night Song", 98),
         ("Saltmarsh Promise", 233, "Saltmarsh Waltz", 230),
         ("Thimbleton Rag", 178, "Thimbleton Stomp", 180),
         ("Wrenfield Road", 264, "Wrenfield Fair", 262),
         ("Ashgrove Interlude", 61, "Ashgrove Reprise", 62),
         ("Kestrel's Climb", 189, "Kestrel Hymn", 187),
         ("Ballad of Norrow", 305, "Norrow Lament", 301),
         ("Quillmoor", 120, "Departure", 122),
         ("Pennant Street", 150, "Glassblower", 151),
         ("Farewell Brindle", 99, "Brindle Coda", 100)]
LOCAL = _local(*[(local, seconds) for local, seconds, _remote_title, _length in PAIRS])
REMOTE = _remote(*[(remote, length) for _local_title, _seconds, remote, length in PAIRS])


def test_most_names_agreeing_loosely_with_every_length_in_place_are_the_tracklist():
    signals = album_signals(LOCAL, REMOTE)
    assert {"track_list", "loose_titles", "track_count"} <= signals and "tracks_differ" not in signals


def test_stems_meet_across_an_inflected_ending():
    assert _stems("Дорога к Мельнику") & _stems("Дорога Мельника") == {"dorog", "melni"}
    assert _stems("Огни Кедрограда") & _stems("Над Кедроградом") == {"kedro"}


def test_near_japanese_readings_in_place_are_the_tracklist_when_the_release_has_no_lengths():
    # A typo ("Hosizara Dinsya") and kanji read another way ("Ikebana" for 生花): near, not equal, readings.
    local = _local(("Hosizara Dinsya", 233), ("Shiroi Kumo Ikebana", 229))
    remote = _remote(("星空電車", 0), ("白い雲生花", 0))
    assert {"track_list", "loose_titles"} <= album_signals(local, remote)


def test_negative_a_length_past_three_percent_few_names_or_another_count_are_no_tracklist():
    stretched = _local(*[(track["title"], track["duration_seconds"] + 12) for track in LOCAL["tracks"]])
    assert "loose_titles" not in album_signals(stretched, REMOTE)
    renamed = _local(*[(f"Other Song {index}", track["duration_seconds"])
                       for index, track in enumerate(LOCAL["tracks"], 1)])
    assert "loose_titles" not in album_signals(renamed, REMOTE)
    shorter = _local(*[(track["title"], track["duration_seconds"]) for track in LOCAL["tracks"][:-1]])
    assert "loose_titles" not in album_signals(shorter, REMOTE)


def test_negative_without_lengths_a_shared_word_or_one_unread_name_decides_nothing():
    words = _local(("Edge of Dusk", 250), ("Northern Caravan", 241))
    assert "loose_titles" not in album_signals(words, _remote(("Edge of the Shore", 0), ("Northern Caravan Suite", 0)))
    unread = _remote(("星空電車", 0), ("夜の光", 0))
    assert "loose_titles" not in album_signals(_local(("Hosizara Dinsya", 233), ("Shiroi Kumo Ikebana", 229)),
                                               unread)
