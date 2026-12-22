"""A reorder is proposed only when it is proven (matcher 12): every file pairs with the one release track its
name and length fit. A file another release track of the same title fits as well (two recordings 1 s apart)
leaves the order unproven: "ambiguous", no reorder. Titles and lengths invented."""
from __future__ import annotations

from music_app.services.musicbrainz_track_order import pair_tracks


def _files(*tracks):
    return [{"id": index, "title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": index}
            for index, (title, seconds) in enumerate(tracks, 1)]


def _release(*tracks):
    return {"media": [{"position": 1, "tracks": [{"position": index, "title": title, "length": seconds * 1000}
                                                 for index, (title, seconds) in enumerate(tracks, 1)]}]}


COMPILATION = [("Harbour Dawn", 201), ("Copper Bell", 177), ("Glass Orchard", 243), ("Copper Bell", 178),
               ("Linen Sky", 156), ("Tin Parade", 219)]


def test_files_in_another_order_each_fitting_one_release_track_are_reordered():
    files = _files(("Tin Parade", 219), ("Glass Orchard", 243), ("Harbour Dawn", 201))
    assert pair_tracks(files, _release(*COMPILATION))["quality"] == "reordered"


def test_negative_a_file_two_same_titled_release_tracks_fit_leaves_the_order_unproven():
    files = _files(("Tin Parade", 219), ("Copper Bell", 177), ("Harbour Dawn", 201))
    assert pair_tracks(files, _release(*COMPILATION))["quality"] == "ambiguous"
