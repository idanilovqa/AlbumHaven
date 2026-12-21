"""G8: a local track title that holds the source's whole and says more ("Interlude - Glass" for the release's
"Interlude") is the richer one: it stays, with only the source's spelling of the part both hold. Each fixture
copies one library album's shape (named by its album id); every name is invented. Hand-built tracklists; nothing
calls MusicBrainz."""
from __future__ import annotations

from music_app.services.musicbrainz_correction_kinds import compare_album

ORDER_EXACT = {"match_quality": "order_exact", "pairing": {}}
CREDIT = [{"name": "Hollow Pines", "artist_name": "Hollow Pines", "join_phrase": ""}]


def _titles(pairs, credit=CREDIT):
    album = {"title": "Window", "artist_name": "Hollow Pines", "release_title": "Window",
             "release_credit": "Hollow Pines", "release_credit_parts": CREDIT, "pairing": ORDER_EXACT,
             "media": [{"position": 1, "tracks": [{"position": number, "title": remote, "artist_credit": credit}
                                                  for number, (_local, remote) in enumerate(pairs, start=1)]}],
             "tracks": [{"disc_number": 1, "track_number": number, "title": local, "artist": "Hollow Pines"}
                        for number, (local, _remote) in enumerate(pairs, start=1)]}
    return {row["track_number"]: row["proposed_value"] for row in compare_album(album)["rows"]
            if row["field"] == "title"}


def test_414392_419576_a_richer_local_title_stays_and_takes_only_the_sources_spelling():
    assert _titles([("Interlude - Glass", "Interlude"), ("Interlude - Timber", "Interlude"),
                    ("Homecoming (with the Murmel choir)", "Homecoming")]) == {}
    # The part both hold is respelled as the source writes it; what only the files say stays.
    assert _titles([("Shadow Of The Moon - Reprise", "Shadow of the Moon")]) == {1: "Shadow of the Moon - Reprise"}


def test_a_title_holding_the_source_elsewhere_or_a_shorter_one_is_still_proposed():
    # A track number in front is no richer title, nor is a title the source says more of.
    assert _titles([("01 Ironvale", "Ironvale"), ("Steel", "Steel Gate")]) == {1: "Ironvale", 2: "Steel Gate"}
    # A featured artist the files add follows its own rule: dropped where the track's credit names them.
    featured = [{"name": "Murmel", "artist_name": "Murmel", "join_phrase": ""}]
    album_rows = _titles([("Hedgehog (feat. Murmel)", "Hedgehog")], credit=featured)
    assert album_rows == {1: "Hedgehog"}
