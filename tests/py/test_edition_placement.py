"""Where an edition's own songs stand in a local album: after the main track list, inside it, or nowhere."""
from __future__ import annotations

import pytest

from music_app.services.edition_placement import edition_placement, plain_edition, settled_placement
from music_app.services.musicbrainz_release_identity import backfill_edition_placement

MAIN = ["Copper Tide", "Willow Stair", "Slow Ember"]


def _release(name, *discs, title="Quiet Harbour", recordings=None, **more):
    """A stored release (0408); songs share a recording by title unless ``recordings`` names a set of its own."""
    return {"release_mbid": name, "title": title, **more, "tracks": {
        f"{disc}:{position}": [f"{recordings or 'first'}/{song}", song]
        for disc, songs in enumerate(discs, 1) for position, song in enumerate(songs, 1)}}


def _files(release, *, without=()):
    """The album's files, each paired with the release's track of its own place."""
    return [{"disc_number": disc, "track_number": position, "release_disc": disc, "release_position": position}
            for disc, position in (map(int, place.split(":")) for place, (_id, song) in release["tracks"].items()
                                   if song not in without)]


def _placed(edition, *others, pairing=None, disc=None):
    return edition_placement([edition, *others], release_mbid=edition["release_mbid"], disc_position=disc,
                             pairing=_files(edition) if pairing is None else pairing)


PLAIN = _release("plain", MAIN)


@pytest.mark.parametrize(("discs", "expected"), [
    # At the end of the only disc.
    ([[*MAIN, "Night Ferry", "Glass Weir"]], ("after", [(1, 4), (1, 5)])),
    # On a disc of their own.
    ([MAIN, ["Night Ferry", "Glass Weir"]], ("after", [(2, 1), (2, 2)])),
    # At the end of the main disc and on one of their own.
    ([[*MAIN, "Night Ferry"], ["Glass Weir"]], ("after", [(1, 4), (2, 1)])),
    # Their own disc comes first: the main list is still whole.
    ([["Night Ferry"], MAIN], ("after", [(1, 1)])),
    # Between two songs of the main list.
    ([["Copper Tide", "Night Ferry", "Willow Stair", "Slow Ember"]], ("inside", [(1, 2)])),
    # One after the list does not excuse one inside it.
    ([["Copper Tide", "Night Ferry", "Willow Stair", "Slow Ember", "Glass Weir"]], ("inside", [(1, 2), (1, 5)])),
    ([MAIN], ("none", [])),
])
def test_the_place_of_an_editions_own_songs(discs, expected):
    assert _placed(_release("deluxe", *discs), PLAIN) == expected


def test_a_remaster_of_the_same_songs_has_none_of_its_own():
    assert _placed(_release("remaster", MAIN, recordings="2011"), PLAIN) == ("none", [])


@pytest.mark.parametrize("bonus", ["Copper Tide (demo)", "Copper Tide (live)", "Copper Tide (acoustic version)",
                                   # No word tells this one apart: the main list has the song once.
                                   "Copper Tide"])
def test_another_recording_of_a_main_song_is_the_editions_own(bonus):
    edition = _release("deluxe", MAIN, recordings="2011")
    edition["tracks"]["1:4"] = ["2011/again", bonus]
    assert _placed(edition, PLAIN) == ("after", [(1, 4)])


def test_a_main_song_is_found_by_its_recording_before_any_by_its_title():
    # The new recording comes first; the main list's own recording closes the album.
    edition = _release("deluxe", ["Copper Tide", "Willow Stair", "Slow Ember", "Copper Tide"])
    edition["tracks"]["1:1"][0] = "2011/again"
    assert _placed(edition, PLAIN) == ("inside", [(1, 1)])


def test_only_the_songs_the_album_holds_count():
    edition = _release("deluxe", [*MAIN, "Night Ferry", "Glass Weir"])
    assert _placed(edition, PLAIN, pairing=_files(edition, without={"Night Ferry"})) == ("after", [(1, 5)])
    assert _placed(edition, PLAIN, pairing=_files(edition, without={"Night Ferry", "Glass Weir"})) == ("none", [])


def test_the_places_are_the_files_own():
    edition = _release("deluxe", MAIN, ["Night Ferry"])
    files = _files(edition)
    files[-1].update(disc_number=1, track_number=4)
    assert _placed(edition, PLAIN, pairing=files) == ("after", [(1, 4)])


def test_untagged_songs_beside_a_tagged_disc_keep_a_disc_of_their_own():
    # Disc 0 is not disc 1: song 1 of each is another file.
    edition = _release("deluxe", MAIN, ["Night Ferry"])
    files = _files(edition)
    files[-1].update(disc_number=0)
    assert _placed(edition, PLAIN, pairing=files) == ("after", [(0, 1)])


def test_an_album_of_the_bonus_disc_alone_has_no_main_list_to_follow():
    edition = _release("deluxe", MAIN, ["Night Ferry", "Glass Weir"])
    files = [file for file in _files(edition) if file["disc_number"] == 2]
    assert _placed(edition, PLAIN, pairing=files, disc=2) == ("inside", [(2, 1), (2, 2)])


@pytest.mark.parametrize("releases", [
    [],
    # Only editions are listed: nothing says which songs the album had.
    [_release("deluxe", [*MAIN, "Night Ferry"], title="Quiet Harbour (Deluxe Edition)")],
    # The matched release is not among those listed, or is listed without its songs.
    [PLAIN],
    [PLAIN, _release("deluxe")],
])
def test_nothing_is_guessed(releases):
    files = _files(_release("deluxe", [*MAIN, "Night Ferry"]))
    assert edition_placement(releases, release_mbid="deluxe", disc_position=None, pairing=files) == (None, [])
    assert settled_placement(releases, release_mbid="deluxe", disc_position=None, pairing=files) in (None, (None, []))


def test_an_album_with_no_paired_file_is_not_judged():
    assert _placed(_release("deluxe", MAIN), PLAIN, pairing=[]) == (None, [])


def _first(*releases):
    return (plain_edition(list(releases)) or {}).get("release_mbid")


def test_the_plain_edition_is_the_first_official_release_that_names_no_edition():
    deluxe = _release("deluxe", [*MAIN, "Night Ferry"], date="1998-04-01", status="Official",
                      disambiguation="deluxe edition")
    plain = _release("plain", MAIN, date="1998-04-01", status="Official")
    promo = _release("promo", MAIN[:1], date="1998-01", status="Promotion")
    later = _release("later", MAIN[:2], date="2005", status="Official")
    undated = _release("undated", MAIN[:2], status="Official")
    assert _first(deluxe, later, undated, promo, plain) == "plain"
    assert _first(_release("named", MAIN, title="Quiet Harbour (Limited Edition)", date="1990"), plain) == "plain"


def test_of_one_years_releases_and_of_undated_ones_the_shortest_is_plain():
    longer = _release("longer", [*MAIN, "Night Ferry"], date="1998", status="Official")
    plain = _release("plain", MAIN, date="1998-09-21", status="Official")
    assert _first(longer, plain) == "plain"
    assert _first(_release("longer", [*MAIN, "Night Ferry"]), _release("plain", MAIN)) == "plain"


def test_a_release_without_songs_is_never_the_plain_one():
    assert _first(_release("empty"), PLAIN) == "plain" and _first(_release("empty")) is None


def _settled(edition, *others):
    return settled_placement([edition, *others], release_mbid="deluxe", disc_position=None, pairing=_files(edition))


def test_stored_releases_settle_it_only_where_every_plain_one_gives_the_same_answer():
    named = _release("deluxe", [*MAIN, "Night Ferry"], title="Quiet Harbour (Deluxe Edition)")
    assert _settled(named, PLAIN, _release("again", MAIN, recordings="1999")) == ("after", [(1, 4)])
    # One plain release has the song too, so it depends on which came first.
    assert _settled(named, PLAIN, _release("japan", [*MAIN, "Night Ferry"])) is None
    assert _settled(_release("deluxe", [*MAIN, "Night Ferry"]), PLAIN) is None
    assert _settled(_release("deluxe", MAIN), PLAIN) == ("none", [])
    # No date can make one of these plain.
    assert _settled(named) == (None, [])
    assert settled_placement([PLAIN], release_mbid="deluxe", disc_position=None, pairing=_files(named)) is None


class _Repository:
    def __init__(self, *groups):
        self.groups, self.finished = groups, None

    def edition_placement_batch(self, *, limit, observed_at):
        return {"library_id": 7, "groups": self.groups}

    def finish_edition_placement_batch(self, **finished):
        self.finished = finished


def _group(name, releases, edition):
    return {"release_group_mbid": name, "releases": releases, "albums": [
        {"album_key": f"{name}-album", "release_mbid": "deluxe", "disc_position": None, "track_pairing": _files(edition)}]}


def test_the_pass_browses_only_the_groups_the_stored_releases_leave_open():
    longer = _release("deluxe", [*MAIN, "Night Ferry"])
    repository = _Repository(_group("same", [_release("deluxe", MAIN), PLAIN], _release("deluxe", MAIN)),
                             _group("open", [longer, PLAIN], longer), _group("gone", [], longer),
                             _group("later", [], longer))

    class Client:
        asked = []

        def release_group_editions(self, mbid):
            self.asked.append(mbid)
            return {"open": {"classification": "complete", "releases": [
                {"id": name, "title": "Quiet Harbour", "date": date, "status": "Official", "media": [
                    {"position": 1, "tracks": [{"position": n, "title": song} for n, song in enumerate(songs, 1)]}]}
                for name, date, songs in (("deluxe", "2004", [*MAIN, "Night Ferry"]), ("plain", "1998", MAIN))]},
                    "gone": {"classification": "not_found"}}.get(mbid, {"classification": "timeout"})

    backfill_edition_placement(repository, Client(), observed_at=None)

    assert Client.asked == ["open", "gone", "later"]
    assert [(row["album_key"], row["placement"], row["own_tracks"]) for row in repository.finished["placements"]] == [
        ("same-album", "none", []), ("open-album", "after", [(1, 4)])]
    assert (repository.finished["checked"], repository.finished["after"], repository.finished["completed"]) == (
        3, "gone", False), "an unanswered group is asked again by the next batch"
