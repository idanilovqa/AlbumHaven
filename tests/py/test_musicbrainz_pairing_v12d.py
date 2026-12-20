"""Matcher 12, fourth feedback batch: suites, no-match rules and confident matches."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals


def _local(titles, seconds=200):
    return [{"title": title, "track_number": number, "duration_seconds": seconds}
            for number, title in enumerate(titles, 1)]


def test_titles_that_share_only_their_numbers_after_a_shared_head_never_agree():
    local = _local([f"Other song {n}" for n in range(1, 7)])
    remote = [{"title": title} for title in ("Night One", "Night Two", "Night Three", "Night Four", "Night Five",
                                             "Night Six")]
    assert "track_list" not in album_signals({"tracks": local}, {"tracks": remote})
    # The same heads with songs after the number still agree on the songs.
    local = _local([f"Harbour Suite {n}: {song}" for n, song in enumerate(("Tide", "Gulls", "Pier"), 1)])
    remote = [{"title": f"Harbour Suite, Part {n}: {song}"} for n, song in enumerate(("Tide", "Gulls", "Pier"), 1)]
    assert "track_list" in album_signals({"tracks": local}, {"tracks": remote})


SUITE_LOCAL = [("Prologue", 180), ("Cedar Suite I - Roots", 240), ("Cedar Suite II - Bark", 200),
               ("Cedar Suite III - Leaves", 260), ("Cedar Suite IV - Crown", 300), ("Epilogue", 210)]


def _release(tracks):
    return {"media": [{"position": 1, "tracks": [{"position": n, "title": title, "length": seconds * 1000}
                                                 for n, (title, seconds) in enumerate(tracks, 1)]}]}


def _files(tracks):
    return [{"title": title, "track_number": n, "disc_number": 1, "duration_seconds": seconds}
            for n, (title, seconds) in enumerate(tracks, 1)]


def test_a_suites_parts_pair_with_the_one_release_track_naming_it_when_their_lengths_add_up():
    from music_app.services.musicbrainz_track_order import pair_tracks
    release = _release([("Prologue", 180), ("Cedar Suite", 1001), ("Epilogue", 210)])
    paired = pair_tracks(_files(SUITE_LOCAL), release)
    assert [(entry["track_number"], entry["release_position"], entry["joined"]) for entry in paired["pairing"]] == [
        (1, 1, False), (2, 2, "merged"), (3, 2, "merged"), (4, 2, "merged"), (5, 2, "merged"), (6, 3, False)]
    assert {entry["length_delta_s"] for entry in paired["pairing"][1:5]} == {-1.0}
    assert paired["quality"] == "order_exact"
    signals = album_signals({"tracks": _files(SUITE_LOCAL)}, {"tracks": release["media"][0]["tracks"]})
    assert {"track_list", "track_count"} <= signals and "tracks_differ" not in signals


def test_one_file_holding_a_whole_suite_pairs_with_the_releases_parts_and_lengths_must_add_up():
    from music_app.services.musicbrainz_track_order import pair_tracks
    joined = [("Prologue", 180), ("Cedar Suite", 1001), ("Epilogue", 210)]
    paired = pair_tracks(_files(joined), _release(SUITE_LOCAL))
    assert [(entry["track_number"], entry["release_position"], entry["joined"]) for entry in paired["pairing"]] == [
        (1, 1, False), (2, 2, "split"), (3, 6, False)]
    # A suite part's sum far from the file's length is not that suite.
    paired = pair_tracks(_files([("Prologue", 180), ("Cedar Suite", 700), ("Epilogue", 210)]), _release(SUITE_LOCAL))
    assert all(entry["joined"] != "split" for entry in paired["pairing"])


def test_an_instrumental_album_and_the_regular_one_never_agree_by_title_either_way():
    from music_app.services.musicbrainz_evidence import title_agreement
    assert title_agreement("Lantern Gate - The Instrumentals", "Lantern Gate") is None
    assert title_agreement("Lantern Gate", "Lantern Gate (instrumental)") is None
    assert title_agreement("Lantern Gate (Instrumental)", "Lantern Gate - The Instrumentals") is not None
    assert title_agreement("Lantern Gate", "Lantern Gate (Deluxe)") is not None


def test_an_album_of_one_or_two_songs_is_decided_only_on_its_titles():
    from music_app.services.musicbrainz_release_identity import _decision
    group = {"id": "00000000-0000-4000-8000-0000000000f1", "title": "Lantern Gate"}

    def decided(titles, signals):
        album = {"id": 1, "title": "Lantern Gate", "tracks": [{"title": title, "duration_seconds": 200}
                                                             for title in titles]}
        return _decision(album, {"title": "exact", "group": group, "signals": set(signals), "level": "strong",
                                 "release_id": "00000000-0000-4000-8000-0000000000f2"})["state"]

    assert decided(["Glass Song"], {"durations", "year", "track_count"}) == "unresolved"
    assert decided(["Glass Song", "Other Song"], {"durations", "year", "track_count"}) == "unresolved"
    assert decided(["Glass Song"], {"track_list", "track_count", "year"}) == "release"
    assert decided(["A", "B", "C"], {"durations", "year", "track_count"}) == "release_group"
