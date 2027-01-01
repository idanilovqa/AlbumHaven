"""What saving a pasted release would do: it matches the album, differs from it, or is another album."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_album_info import release_check
from tests.py.test_musicbrainz_album_info import CREDIT, GROUP, OTHER_RELEASE, RELEASE, Client, _group, _verify

SONGS = ("Copper Lantern|Paper Boats|Winter Harbour|Glass Meadow|Quiet Engine|Seven Candles|Salt Road|Northern Letter|"
         "Hollow Tree|Last Ferry|Amber Coast|Silver Rain").split("|")
OTHERS = ("Granite|Oxide|Mercury Fields|Static Bloom|Vertigo Line|Neon Orchard|Black Kite|Signal Lost|Turbine|Parallax|"
          "Undertow|Zero Hour").split("|")
LENGTHS = [200 + 17 * n % 97 + n * 3 for n in range(1, 30)]
OTHER_LENGTHS = [length + 61 + n % 3 * 23 for n, length in enumerate(LENGTHS)]


def _files(titles, lengths=LENGTHS):
    return [{"disc_number": 1, "track_number": n, "title": title, "duration_seconds": length}
            for n, (title, length) in enumerate(zip(titles, lengths), start=1)]


def _disc(titles, lengths=LENGTHS, position=1):
    return {"position": position, "track_count": len(titles), "tracks": [
        {"position": n, "title": title, "length": length * 1000}
        for n, (title, length) in enumerate(zip(titles, lengths), start=1)]}


def _edition(*discs, mbid=RELEASE):
    return {"id": mbid, "canonical_id": mbid, "title": "Copper Lantern", "date": "1998", "status": "Official",
            "release_group_id": GROUP, "artist_credit": CREDIT, "media": list(discs)}


def _outcome(files, *discs):
    return release_check(files, [_edition(*discs)])["outcome"]


@pytest.mark.parametrize("files,discs", [
    (_files(SONGS), [_disc(SONGS)]),
    (_files(SONGS), [_disc(SONGS[::-1], LENGTHS[:12][::-1])]),
    (_files([f"Track {n}" for n in range(1, 13)]), [_disc(SONGS)]),
    (_files(SONGS), [_disc(SONGS, [0] * 12)]),
    (_files(SONGS[:11]), [_disc(SONGS)]),
], ids=["the same album", "in another order", "files without titles", "no lengths known", "one bonus track more"])
def test_a_release_every_file_pairs_with_matches(files, discs):
    checked = release_check(files, [_edition(*discs)])
    assert (checked["outcome"], checked["matching"]) == ("match", len(files))


@pytest.mark.parametrize("files,discs", [
    (_files([*SONGS[:8], *OTHERS[:4]]), [_disc(SONGS)]),
    (_files(SONGS), [_disc(SONGS, [*LENGTHS[:10], 900, 950])]),
    (_files(SONGS[:9]), [_disc(SONGS)]),
    (_files(SONGS), [_disc(SONGS[:9])]),
    (_files([*SONGS[:6], *OTHERS[:6]]), [_disc(SONGS, [*LENGTHS[:6], *OTHER_LENGTHS[6:12]])]),
    (_files(["Copper Lantern"], [sum(LENGTHS[:12])]), [_disc(SONGS)]),
    (_files(SONGS[:8]), [_disc(OTHERS[:8], OTHER_LENGTHS), _disc(SONGS[:8], position=2)]),
    (_files(SONGS), []),
    (_files(SONGS), [_disc(OTHERS)]),
], ids=["four other songs", "two lengths off", "three bonus tracks more", "files hold three more", "half shared",
        "the whole album in one file", "one disc of a set", "no track list", "same count and lengths, other titles"])
def test_a_release_that_is_neither_asks(files, discs):
    assert _outcome(files, *discs) == "differs"


@pytest.mark.parametrize("files,discs", [
    (_files(SONGS), [_disc(OTHERS, OTHER_LENGTHS)]),
    (_files(SONGS), [_disc([*OTHERS[:7], SONGS[2]], OTHER_LENGTHS)]),
    (_files(["Intro", *SONGS[:8], "Outro"]), [_disc(["Intro", *OTHERS[:8], "Outro"], OTHER_LENGTHS)]),
    (_files([*SONGS[:3], *OTHERS[:9]]), [_disc(SONGS, [*LENGTHS[:3], *OTHER_LENGTHS[3:12]])]),
    (_files(SONGS[:2]), [_disc(OTHERS[:2], OTHER_LENGTHS)]),
], ids=["nothing shared", "one title shared", "only Intro and Outro", "a quarter shared", "another single"])
def test_a_release_nothing_fits_is_another_album(files, discs):
    assert _outcome(files, *discs) == "different"


def test_the_differences_name_both_sides_of_each_place():
    files = _files([*SONGS[:2], "Winter Harbour", *SONGS[3:9]])
    titles = [*SONGS[:2], "Night Train North", *SONGS[3:11]]
    lengths = [*LENGTHS[:2], 412, LENGTHS[3], 700, *LENGTHS[5:11]]
    checked = release_check(files, [_edition(_disc(titles, lengths))])

    assert (checked["outcome"], checked["local_count"], checked["remote_count"], checked["matching"]) == (
        "differs", 9, 11, 7)
    assert checked["differences"] == [
        {"disc": 1, "track": 3, "local": {"title": "Winter Harbour", "seconds": LENGTHS[2]},
         "release": {"title": "Night Train North", "seconds": 412}},
        {"disc": 1, "track": 5, "local": {"title": "Quiet Engine", "seconds": LENGTHS[4]},
         "release": {"title": "Quiet Engine", "seconds": 700}},
        {"disc": 1, "track": 10, "local": None, "release": {"title": "Last Ferry", "seconds": LENGTHS[9]}},
        {"disc": 1, "track": 11, "local": None, "release": {"title": "Amber Coast", "seconds": LENGTHS[10]}},
    ]


def test_a_matching_release_lists_no_differences_but_a_bonus_track():
    assert release_check(_files(SONGS), [_edition(_disc(SONGS))])["differences"] == []
    assert [row["release"]["title"] for row in release_check(_files(SONGS[:11]), [_edition(_disc(SONGS))])["differences"]] \
        == ["Silver Rain"]


def test_a_video_disc_beside_the_songs_misses_no_file():
    video = {**_disc(OTHERS, OTHER_LENGTHS, position=2), "format": "DVD-Video"}
    checked = release_check(_files(SONGS), [_edition(_disc(SONGS), video)])
    assert (checked["outcome"], checked["remote_count"], checked["differences"]) == ("match", 12, [])


def test_files_without_a_number_are_each_listed():
    files = [{**track, "track_number": None} for track in _files([*SONGS[:4], *OTHERS[:2]])]
    listed = [row["local"]["title"] for row in release_check(files, [_edition(_disc(SONGS))])["differences"]
              if row["local"]]
    assert sorted(listed) == sorted(OTHERS[:2])


def test_a_group_is_judged_by_its_closest_edition_with_no_further_request():
    far = _edition(_disc(OTHERS, OTHER_LENGTHS), mbid=OTHER_RELEASE)
    near = _edition(_disc([*SONGS[:6], *OTHERS[:6]], [*LENGTHS[:6], *OTHER_LENGTHS[6:12]]))
    checked = release_check(_files(SONGS), [far, near])
    assert (checked["outcome"], checked["matching"]) == ("differs", 6)
    assert release_check(_files(SONGS), [far, {**far, "id": RELEASE}])["outcome"] == "different"

    client = Client(groups={GROUP: _group()}, editions={GROUP: [far, near]})
    assert _verify(GROUP, client, tracks=_files(SONGS))["check"]["matching"] == 6
    assert [kind for kind, _mbid in client.calls] == ["group", "editions"]


def test_verifying_leaves_what_a_save_stores_as_it_was():
    client = Client(groups={GROUP: _group()}, releases={RELEASE: _edition(_disc(SONGS))})
    result = _verify(RELEASE, client, tracks=_files(SONGS))
    assert result["check"]["outcome"] == "match"
    assert all("local_track_id" not in pair for pair in result["decision"]["edition"]["track_pairing"])
