"""A long classical album compared with many same-titled releases costs a bounded amount of work.

The matcher compares every file with every release track of every edition. Each comparison is cheap only
while what a title or a pair of titles says is worked out once: without that, one much recorded work
kept a process busy for half an hour."""
from __future__ import annotations

import sys

from music_app.services import musicbrainz_enrichment as enrichment

FILES = 40
KEYS = ("C major", "D minor", "E-flat major", "F-sharp minor", "G major")


def _title(number: int, wording: str = "") -> str:
    return f"Lantern Sonata No. {number // 4 + 1} in {KEYS[number % 5]}, Op. {number + 11}: {'I' * (number % 3 + 1)}. Vale{wording}"


def _group(number: int) -> dict[str, object]:
    return {"id": f"group-{number}", "title": "Lantern Sonatas", "first_release_date": f"{1950 + number}"}


class _Mirror:
    """Every group has one edition of the album's length with another wording and other lengths."""

    remaining = 10_000

    def call(self, name, group_id, **_options):
        number = int(group_id.split("-")[1])
        tracks = [{"position": place + 1, "title": _title(place, f" ({number % 3} players)"),
                   "length": (200 + 40 * ((place + number) % 7)) * 1000} for place in range(FILES)]
        if name == "release_group_tracks":
            return {"tracks": tracks, "release_id": f"release-{number}", "other_releases": False}
        return {"releases": [{"id": f"release-{number}", "date": f"{1950 + number}",
                              "media": [{"position": 1, "tracks": tracks}]}]}


def _calls(groups: int) -> int:
    """Python function calls made while one album is compared with ``groups`` release groups."""
    album = {"id": 900001, "title": "Lantern Sonatas", "year": 0,
             "tracks": [{"title": _title(place), "track_number": place + 1, "disc_number": 1,
                         "duration_seconds": 1000 + place} for place in range(FILES)]}
    first = _group(0)
    evidence = {"title": "exact", "group": first, "remote": {"first_release_date": first["first_release_date"]},
                "signals": set(), "level": None, "release_id": None, "disc": None,
                "alternatives": [(_group(number), "exact") for number in range(1, groups)]}
    calls = 0

    def count(_frame, event, _argument):
        nonlocal calls
        calls += event == "call"

    before = sys.getprofile()
    sys.setprofile(count)
    try:
        assert enrichment._fetch_tracks(evidence, album, _Mirror()) is True
    finally:
        sys.setprofile(before)
    return calls


def test_a_long_album_against_many_editions_stays_cheap_per_pair_of_titles():
    few, many = _calls(4), _calls(24)
    pairs = FILES * FILES

    assert few <= 4 * 100 * pairs
    # A further group is compared a few times over, each pair of titles at a few calls.
    assert (many - few) / 20 <= 40 * pairs, (few, many)


def test_titles_in_full_are_counted_only_where_the_ranks_before_them_tie(monkeypatch):
    counted = []
    monkeypatch.setattr(enrichment, "_titles_in_full", lambda trial, _album: counted.append(trial) or trial["full"])
    album = {"title": "Lantern Sonatas", "tracks": [{"title": "Vale"}]}

    def trial(signals: set[str], full: int, date: str) -> dict[str, object]:
        return {"title": "exact", "group": {"title": "Lantern Sonatas", "first_release_date": date},
                "remote": {"tracks": [{"title": "Vale"}]}, "signals": signals, "level": "agree", "full": full}

    agreeing, differing = {"track_list", "track_count"}, {"tracks_differ"}
    assert enrichment._preferred(trial(agreeing, 0, "1990"), trial(differing, 1, "1950"), album)
    assert not enrichment._preferred(trial(differing, 1, "1950"), trial(agreeing, 0, "1990"), album)
    assert counted == []

    # At equal rank: more titles in full, then the group first released earliest.
    assert enrichment._preferred(trial(agreeing, 1, "1990"), trial(agreeing, 0, "1950"), album)
    assert enrichment._preferred(trial(agreeing, 1, "1950"), trial(agreeing, 1, "1990"), album)
    assert not enrichment._preferred(trial(agreeing, 1, "1950"), trial(agreeing, 1, "1950"), album)
