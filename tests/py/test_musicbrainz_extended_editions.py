"""Which discs of an edition are the main album, read from the release group's editions (matcher 17): a later disc
is a bonus disc only when the discs before it already hold every song of the standard edition and it holds none of
them; a disc MusicBrainz titles as a bonus stays one. Names, ids and lengths invented."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import edition_main_discs, main_disc_count

SONGS = ["Saltmarsh Opening", "Lantern Tide", "Grey Heron", "Pier Lights", "Low Water", "Ferry Bell", "Harbour Wall",
         "Night Crossing"]
EXTRAS = ["Tin Whistle Sketch", "Rope Walk", "Cold Slipway", "Unsent Postcard"]


def _id(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def _tracks(titles, *, recordings=True, base=0):
    return [{"position": index, "title": title, "length": 180000 + 1000 * index,
             "recording_id": _id(base + _number(title)) if recordings else _id(900000 + base + _number(title))}
            for index, title in enumerate(titles, start=1)]


def _number(title):
    # A stable number per title, so one song has one recording wherever it is listed.
    return (SONGS + EXTRAS + [f"{song} (live)" for song in SONGS]).index(title) + 1


def _edition(number, *discs, status="Official", date="2001-03-05", own_recordings=False):
    return {"id": _id(number), "status": status, "date": date,
            "media": [{"position": position, "tracks": _tracks(titles, recordings=not own_recordings)}
                      for position, titles in enumerate(discs, start=1)]}


def _matched(edition, *titles):
    return {"id": edition["id"], "media": [{"position": position, "title": title, "tracks": medium["tracks"]}
                                           for position, (medium, title) in enumerate(zip(edition["media"], titles), 1)]}


STANDARD = _edition(1, SONGS)


def _main(edition, *titles, editions=None, local=None):
    titles = titles or (None,) * len(edition["media"])
    return edition_main_discs(editions or [STANDARD, edition], _matched(edition, *titles), local or len(edition["media"]))


def test_an_edition_spreading_the_albums_songs_over_two_discs_has_two_main_discs():
    extended = _edition(2, SONGS[:5] + EXTRAS[:2], SONGS[5:] + EXTRAS[2:])
    assert _main(extended) == {"main_disc_count": 2, "source": "extended_edition"}


def test_a_second_disc_of_other_songs_after_the_whole_album_is_a_bonus_disc():
    deluxe = _edition(3, SONGS, EXTRAS)
    assert _main(deluxe) == {"main_disc_count": 1, "source": "standard_edition_songs"}


def test_a_disc_of_live_versions_of_the_albums_songs_is_a_bonus_disc():
    live = _edition(4, SONGS, [f"{song} (live)" for song in SONGS[:4]])
    assert _main(live) == {"main_disc_count": 1, "source": "standard_edition_songs"}


def test_the_same_songs_as_the_editions_own_recordings_are_still_the_albums_songs():
    # A remaster lists its own recordings: the titles carry it.
    remaster = _edition(5, SONGS[:4], SONGS[4:], own_recordings=True)
    assert _main(remaster) == {"main_disc_count": 2, "source": "extended_edition"}


def test_a_disc_titled_as_a_bonus_stays_one_whatever_it_holds():
    titled = _edition(6, SONGS[:6], SONGS[6:] + EXTRAS)
    assert _main(titled, None, "Bonus CD") == {"main_disc_count": 1, "source": "medium_titles"}
    assert _main(titled, None, "Bonus Disc")["main_disc_count"] == 1


def test_a_standard_edition_of_two_discs_keeps_both_and_a_third_disc_of_other_songs_is_the_bonus():
    double = _edition(7, SONGS[:4], SONGS[4:])
    triple = _edition(8, SONGS[:4], SONGS[4:], EXTRAS)
    assert _main(triple, editions=[double, triple]) == {"main_disc_count": 2, "source": "standard_edition_songs"}
    assert _main(double, editions=[double, triple]) is None, "the standard edition itself: the other rules count it"


def test_the_standard_edition_is_the_earliest_official_one_of_the_fewest_discs():
    sampler = _edition(9, SONGS[:3], status="Promotion", date="2000-12-01")
    extended = _edition(10, SONGS[:5], SONGS[5:])
    assert _main(extended, editions=[sampler, STANDARD, extended]) == {
        "main_disc_count": 2, "source": "extended_edition"}
    # Against the three-song sampler alone, disc 2 would hold none of its songs after disc 1 held them all.
    assert _main(extended, editions=[sampler, extended]) == {"main_disc_count": 1, "source": "standard_edition_songs"}


def test_no_answer_without_the_editions_or_when_the_local_discs_are_not_the_editions():
    extended = _edition(11, SONGS[:5], SONGS[5:])
    assert edition_main_discs([], _matched(extended, None, None), 2) is None
    assert edition_main_discs([STANDARD], _matched(extended, None, None), 2) is None, "the edition is not listed"
    assert _main(extended, local=3) is None
    assert _main(_edition(12, SONGS)) is None


def test_every_source_the_rule_names_is_one_the_stored_decision_accepts():
    import re
    from pathlib import Path

    migrations = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
    last = [path.read_text(encoding="utf-8") for path in sorted(migrations.glob("*.sql"))
            if "local_album_musicbrainz_releases_main_disc_source_check check" in path.read_text(encoding="utf-8")][-1]
    accepted = set(re.findall(r"'(\w+)'", last.split("main_disc_source in (", 1)[1].split("));", 1)[0]))
    named = {_main(_edition(2, SONGS[:5], SONGS[5:]))["source"], _main(_edition(3, SONGS, EXTRAS))["source"],
             _main(_edition(6, SONGS[:6], SONGS[6:]), None, "Bonus CD")["source"]}
    assert named == {"extended_edition", "standard_edition_songs", "medium_titles"} and named <= accepted
    assert {"single_disc", "fewest_discs", "original_release"} <= accepted


def test_the_editions_answer_wins_over_the_fewest_discs_and_falls_back_to_them():
    extended = _edition(13, SONGS[:5], SONGS[5:])
    discs = [[{"title": title} for title in SONGS[:5]], [{"title": title} for title in SONGS[5:]]]
    assert main_disc_count(discs, original=None, matched=_matched(extended, None, None), fewest_discs=1,
                           editions=[STANDARD, extended]) == {"main_disc_count": 2, "source": "extended_edition"}
    assert main_disc_count(discs, original=None, matched=_matched(extended, None, None), fewest_discs=1) == {
        "main_disc_count": 1, "source": "fewest_discs"}
    assert main_disc_count(discs[:1], original=None, matched=None, editions=[STANDARD, extended]) == {
        "main_disc_count": 1, "source": "single_disc"}
