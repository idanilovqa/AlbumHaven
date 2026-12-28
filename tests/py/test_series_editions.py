"""Which local edition of an album a series shows, and which release of a group is its original: the rules alone."""
from __future__ import annotations

from datetime import datetime, timezone

from music_app.services.musicbrainz_release_identity import group_original, read_due_originals
from music_app.services.series_editions import hidden_editions

NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
SERIES, LIST, GROUP = "series", "list", "group"
SONGS = ["Harbour Lights", "Slow Tide", "Copper Bell", "Night Ferry", "Lantern Row", "Salt and Rope"]


def _songs(titles, seconds=200, disc=1):
    return [[disc, number, title, seconds] for number, title in enumerate(titles, start=1)]


def _original(titles, seconds=200):
    return [[1, number, title, seconds * 1000] for number, title in enumerate(titles, start=1)]


def _album(album_id, titles, *, original=None, label=None, series=((SERIES, None),), seconds=200,
           categories=()):
    return {"album_id": album_id, "release_group_mbid": GROUP, "label": label, "songs": _songs(titles, seconds),
            "original": original, "categories": list(categories), "memberships": [{"series_mbid": mbid, "release_mbid": release}
                                                  for mbid, release in series]}


def _shown(*albums, series=SERIES):
    hidden = {row["album_id"]: row["shown_album_id"] for row in hidden_editions(albums) if row["series_mbid"] == series}
    shown = [album["album_id"] for album in albums if album["album_id"] not in hidden]
    assert set(hidden.values()) <= set(shown), "a hidden edition always names one that is shown"
    return shown


def test_the_edition_with_the_originals_songs_is_shown_whatever_its_label_or_id():
    original = _original(SONGS)
    other = _album(1, [*SONGS[:3], "Paper Boats"], original=original)
    first = _album(2, SONGS, original=original, label="North Version")
    assert _shown(other, first) == [2]
    # Without the original the album's own facts decide: no edition label first.
    assert _shown(_album(1, [*SONGS[:3], "Paper Boats"]), _album(2, SONGS, label="North Version")) == [1]


def test_an_edition_with_every_original_song_and_more_is_nearer_than_one_that_misses_some():
    original = _original(SONGS)
    assert _shown(_album(1, SONGS[:5], original=original),
                  _album(2, [*SONGS, "Demo One", "Demo Two", "Demo Three"], original=original)) == [2]
    assert _shown(_album(1, [*SONGS, "Demo One"], original=original), _album(2, SONGS, original=original)) == [2]


def test_songs_of_another_length_are_farther_and_a_song_titled_otherwise_is_known_by_its_place_and_length():
    original = _original(SONGS)
    assert _shown(_album(1, SONGS, original=original, seconds=260), _album(2, SONGS, original=original)) == [2]
    remastered = [*SONGS[:5], "Salt and Rope (2011 Remaster)"]
    assert _shown(_album(1, SONGS[:5], original=original), _album(2, remastered, original=original)) == [2]


def test_without_an_original_no_label_then_more_songs_then_the_lowest_id():
    assert _shown(_album(1, SONGS, label="Deluxe"), _album(2, SONGS[:4])) == [2]
    assert _shown(_album(1, SONGS[:4]), _album(2, SONGS)) == [2]
    assert _shown(_album(3, SONGS), _album(2, SONGS), _album(5, SONGS)) == [2]


def test_two_copies_of_one_edition_show_the_first_of_them():
    original = _original(SONGS)
    copies = [_album(album_id, SONGS, original=original, label="North Version") for album_id in (9, 4)]
    assert _shown(*copies, _album(1, SONGS[:3], original=original)) == [4]


def test_a_series_that_names_a_release_shows_that_releases_album_and_a_list_beside_it_the_original():
    original = _original(SONGS)
    listed, named = (LIST, None), (SERIES, "south-release")
    north = _album(1, SONGS, original=original, series=(listed, (SERIES, None)))
    south = _album(2, SONGS[:4], original=original, series=(listed, named))
    copy = _album(3, SONGS[:4], original=original, series=(listed, named))
    assert _shown(north, south, copy) == [2]
    assert _shown(north, south, copy, series=LIST) == [1]
    # A series that names both releases means both.
    both = _album(4, SONGS, original=original, series=((SERIES, "north-release"),))
    assert _shown(south, both) == [2, 4]


def test_a_hidden_edition_has_the_sources_of_every_nearer_one():
    def behind(*albums, series=SERIES):
        return {row["album_id"]: row["behind"] for row in hidden_editions(albums) if row["series_mbid"] == series}

    original = _original(SONGS)
    hoard = _album(1, SONGS, original=original, categories=["hoard"])
    main = _album(2, SONGS[:5], original=original)
    new = _album(3, SONGS[:4], original=original, categories=["new_arrivals"])
    assert behind(new, main, hoard) == {2: ["hoard"], 3: ["hoard", "main_library"]}
    # Where the series names releases, each named one's albums are by themselves, and every other edition is after all.
    named = [_album(album_id, SONGS[:4], original=original, series=((SERIES, release),), categories=[source])
             for album_id, release, source in ((4, "south", "hoard"), (5, "south", "new_arrivals"), (6, "east", "hoard"))]
    assert behind(main, *named) == {5: ["hoard"], 2: ["hoard", "new_arrivals"]}


def _release(mbid, date, titles, status="Official"):
    return {"id": mbid, "date": date, "status": status, "media": [{"position": 1, "tracks": [
        {"position": number, "title": title, "length": 200_000} for number, title in enumerate(titles, start=1)]}]}


def test_a_groups_original_is_its_earliest_official_release_with_a_track_list():
    north = _release("b", "1971-04-15", SONGS)
    found = group_original([
        _release("a", "1971-04-15", SONGS[:4]), north, _release("c", "1971", SONGS[:2]),
        _release("d", "1970-01-01", SONGS[:2], status="Bootleg"), _release("e", None, SONGS[:2]),
        _release("f", "1969-01-01", [])])
    assert found == {"release_mbid": "b", "tracks": [[1, number, title, 200_000]
                                                     for number, title in enumerate(SONGS, start=1)]}
    assert group_original([]) == {"release_mbid": None, "tracks": []}


class _Repository:
    def __init__(self, *groups):
        self.groups, self.stored = list(groups), {}

    def due_group_originals(self, *, limit):
        return [group for group in self.groups if group not in self.stored][:limit]

    def store_group_originals(self, originals, *, observed_at):
        self.stored.update(originals)


class _Client:
    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    def release_group_editions(self, mbid):
        self.asked.append(mbid)
        return self.answers.get(mbid) or {"classification": "complete", "releases": [_release(mbid, "1971", SONGS)]}


def test_each_waiting_group_is_browsed_once_a_gone_one_too_and_an_unanswered_one_again():
    repository = _Repository("one", "gone", "down", "later")
    client = _Client(gone={"classification": "not_found"}, down={"classification": "rate_limited"})
    assert read_due_originals(repository, client, observed_at=NOW) == {"groups": 2}
    assert repository.stored["gone"] == {"release_mbid": None, "tracks": []}
    assert read_due_originals(repository, client, observed_at=NOW) is None, "nothing answered, nothing stored"
    client.answers.pop("down")
    assert read_due_originals(repository, client, observed_at=NOW) == {"groups": 2}
    assert read_due_originals(repository, client, observed_at=NOW) is None
    assert client.asked == ["one", "gone", "down", "down", "down", "later"]


def test_one_pass_asks_for_one_batch_however_many_groups_wait():
    client = _Client()
    assert read_due_originals(_Repository(*(f"group-{index}" for index in range(5000))), client,
                              observed_at=NOW) == {"groups": 20}
    assert len(client.asked) == 20
