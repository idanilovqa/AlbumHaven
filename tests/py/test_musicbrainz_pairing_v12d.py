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
