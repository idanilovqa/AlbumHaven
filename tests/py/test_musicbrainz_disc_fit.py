"""One disc of a larger edition competes on its lengths as a whole edition does: a matching track count never
beats a better fit, and an equal fit never moves an album to a set."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from music_app.services import musicbrainz_enrichment as enrichment, musicbrainz_release_identity as identity
from music_app.services.edition_title_normalization import title_with_edition
from music_app.services.musicbrainz_client import MusicBrainzClient
from tests.py.musicbrainz_test_mirror import OK
from tests.py.test_musicbrainz_two_editions import LONG, Mirror, _album, _evidence, _files, _id

BONUS = [("Quarry Bells", 150), ("Last Boat Home", 160), ("Night Ferry", 170)]


def _shift(songs, seconds, count=None):
    return [(title, length + (seconds if count is None or n < count else 0)) for n, (title, length) in enumerate(songs)]


def _edition(number, *discs, date="1998", title="Harbour"):
    return {"id": _id(number), "title": title, "date": date, "release_group_id": _id(700), "artist_credit": [],
            "media": [{"position": position, "format": "CD", "tracks": [
                {"position": n, "title": song, "length": seconds and seconds * 1000, "recording_id": None}
                for n, (song, seconds) in enumerate(songs, 1)]} for position, songs in enumerate(discs, 1)]}


ALBUM = _album(_files(LONG, "One", 10))
OFF = _edition(1, _shift(LONG, 30, count=2), date="2023")


def _better(*editions, current=OFF, album=ALBUM, year=1998):
    found = identity.better_fitting_disc(album, current, [current, *editions], year)
    return found and (found[0]["id"], found[1])


def test_a_disc_fitting_every_file_beats_an_edition_of_the_albums_count():
    assert _better(_edition(2, LONG, BONUS)) == (_id(2), 1)
    assert _better(_edition(2, BONUS, LONG)) == (_id(2), 2)


def test_an_equal_fit_keeps_the_edition_with_no_disc_missing():
    fits = _edition(1, LONG, date="2023")
    assert _better(_edition(2, LONG, BONUS), current=fits) is None
    # As many files within 3 s and medians within a second: alike.
    near = _edition(1, _shift(LONG, 1), date="2023")
    assert _better(_edition(2, LONG, BONUS), current=near) is None
    assert _better(_edition(2, _shift(LONG, 30, count=2), BONUS)) is None


INSTRUMENTALS = [(f"{title} (instrumental)", seconds) for title, seconds in LONG]


def _tagged(title="Harbour (Instrumental)", year=1998, songs=INSTRUMENTALS, **more):
    return {**_album(_files(songs, "One", 10)), "title": title, "year": year, **more}


def test_an_original_bonus_disc_beats_a_later_reissue_under_another_title_at_the_same_lengths():
    reissue = _edition(1, INSTRUMENTALS, date="2023", title="Harbour Night Mixes Instrumental")
    original = _edition(2, LONG, INSTRUMENTALS)
    assert _better(original, current=reissue, album=_tagged()) == (_id(2), 2)
    # The files are the reissue's by their year, title or edition tag; or no edition of the original year has the disc.
    assert _better(original, current=reissue, album=_tagged(year=2023)) is None
    assert _better(original, current=reissue, album=_tagged("Harbour Night Mixes (Instrumental)")) is None
    assert _better(original, current=reissue, album=_tagged(edition="Night Mixes, Instrumental")) is None
    assert _better(_edition(2, LONG, INSTRUMENTALS, date="2005"), current=reissue, album=_tagged()) is None
    # A plain album stays whole: its later remaster has no disc missing.
    remaster = _edition(1, LONG, date="2023", title="Harbour Remastered")
    assert _better(_edition(2, LONG, BONUS), current=remaster, album=_tagged("Harbour", songs=LONG)) is None


@pytest.mark.parametrize("edition, disc", [("Instrumental", 2), ("", 1)])
def test_an_album_whose_edition_tag_alone_says_instrumental_is_the_instrumental_disc(edition, disc):
    """Plain song titles at the same lengths on both discs: only the edition tag tells which disc the files are."""
    artist, both = _id(900), _edition(2, LONG, INSTRUMENTALS)
    both["media"][1]["title"] = "Bonus Instrumental CD"
    reissue = _edition(1, INSTRUMENTALS, date="2023", title="Harbour Night Mixes Instrumental")
    for medium in [*both["media"], *reissue["media"]]:
        medium["track-count"] = len(medium["tracks"])
    credit = [{"name": "Vela", "joinphrase": "", "artist": {"id": artist, "name": "Vela"}}]
    listed = [{**one, "status": "Official", "release-group": {"id": _id(700), "title": "Harbour"},
               "artist-credit": credit} for one in (both, reissue)]
    group = {"id": _id(700), "title": "Harbour", "primary-type": "Album", "first-release-date": "1998",
             "artist-credit": credit, "relations": []}

    def get_json(url, _agent, **_options):
        path, query = urlparse(url).path, parse_qs(urlparse(url).query)
        if path.endswith("/release-group") and "artist" in query:
            return {"release-group-count": 1, "release-groups": [group]}, OK
        if path.endswith(f"/release-group/{_id(700)}"):
            return group, OK
        for one in listed:
            if path.endswith(f"/release/{one['id']}"):
                return one, OK
        if path.endswith("/release") and "query" not in query:
            return {"release-count": len(listed), "releases": listed}, OK
        return {"releases": [], "release-groups": [], "recordings": [], "artists": []}, OK

    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    [album] = identity.resolve_album_releases({
        "artist_mbid": artist, "canonical_name": "Vela", "local_name": "Vela",
        "albums": [_tagged("Harbour", songs=LONG, edition=edition)]}, client=client)["albums"]
    assert (album["state"], album["release_mbid"], album["disc_position"]) == ("release", _id(2), disc)
    assert {pair["release_disc"] for pair in album["edition"]["track_pairing"]} == {disc}


@pytest.mark.parametrize("discs, signals, state", [
    (4, {"artist_differs"}, "unresolved"),
    (3, {"artist_differs"}, "release"),  # One disc more: a bonus disc the release lacks.
    (4, set(), "release"),  # A certain release keeps the album.
])
def test_an_uncertain_release_without_a_song_of_two_discs_decides_nothing(discs, signals, state):
    tracks = [{"id": 10 * disc + number, "disc_number": disc, "track_number": number, "title": f"Song {disc}.{number}",
               "duration_seconds": 200} for disc in range(1, discs + 1) for number in (1, 2, 3)]
    album = {"id": 5, "title": "Harbour Trials", "tracks": tracks}
    result = {"local_album_id": 5, "state": "release", "release_mbid": _id(1), "signals": sorted(
        {"track_list", "durations", "superset", *signals, *({"renamed_track", "bonus_extras"} if signals else ())}),
        "edition": {"track_pairing": [{"local_track_id": track["id"]} for track in tracks[:6]]}}
    identity._drop_half_decision([album], result)
    assert result["state"] == state
    if state == "unresolved":
        assert result["diagnostic"] == "tracks_differ" and not result.get("release_mbid")


def test_a_disc_lacking_a_file_the_edition_holds_never_wins():
    assert _better(_edition(2, LONG[:-1], BONUS)) is None


def test_a_disc_of_other_songs_or_of_another_version_never_wins():
    assert _better(_edition(2, BONUS, _shift(BONUS, 5))) is None
    # Live takes at the very lengths of the files' instrumentals.
    album = _album(_files([(f"{title} (instrumental)", seconds) for title, seconds in LONG], "One", 10))
    current = _edition(1, [(f"{title} (instrumental)", seconds + 30) for title, seconds in LONG])
    assert _better(_edition(2, [(f"{title} (live)", seconds) for title, seconds in LONG], BONUS),
                   current=current, album=album) is None


def test_among_discs_fitting_alike_the_original_year_then_the_earliest_comes_first():
    late, original, first = (_edition(number, LONG, BONUS, date=date)
                             for number, date in ((2, "2011"), (3, "1998-06"), (4, "1990")))
    assert _better(late, first, original) == (_id(3), 1)
    assert _better(late, first) == (_id(4), 1)
    # The better fit first, whatever the years.
    assert _better(_edition(3, _shift(LONG, 30, count=1), BONUS, date="1998"), late) == (_id(2), 1)


class Lookup(Mirror):
    """A mirror whose release lookups may fail."""
    fails = False

    def call(self, method, *args, **kwargs):
        if method == "lookup_release_tracklist" and self.fails:
            return None
        return super().call(method, *args, **kwargs)


def test_the_disc_is_the_albums_release_and_its_own_disc():
    set_ = _edition(2, BONUS, LONG)
    for fails, release, disc in ((False, _id(2), 2), (True, _id(1), None)):
        mirror = Lookup({_id(700): [OFF, set_]}, found=[set_])
        mirror.fails = fails
        result = {"release_group_mbid": _id(700), "disc_position": None, "signals": ["track_list", "track_count"]}
        identity._choose_edition(ALBUM, result, OFF, mirror, {}, {}, ("", ""), original_year=1998)
        assert (result["release_mbid"], result["disc_position"]) == (release, disc)
        if not fails:
            assert len(result["edition"]["track_pairing"]) == len(LONG)
            assert result["edition"]["unpaired_release_positions"] == []


def test_a_groups_own_disc_speaks_for_it_against_another_group():
    # The other group's edition fits better than this group's whole editions, but not than its set's disc.
    other = ({"id": _id(701), "title": "Harbour Meditation"}, "partial")
    best = _evidence(1, 700, _shift(LONG, 30, count=3), {"track_list", "track_count", "year"})
    rival = _edition(5, _shift(LONG, 30, count=1), date="2006")
    mirror = Mirror({_id(700): [_edition(1, _shift(LONG, 30, count=3)), _edition(2, LONG, BONUS)], _id(701): [rival]})
    assert enrichment._better_fitting_group(ALBUM, best, [other], mirror) is None
    alone = Mirror({_id(700): [_edition(1, _shift(LONG, 30, count=3))], _id(701): [rival]})
    assert enrichment._better_fitting_group(ALBUM, best, [other], alone)["release_id"] == _id(5)


def test_files_set_aside_never_stay_on_a_result_without_its_release():
    # The release chosen could not be read: the album has no sets, and no raw files reach the stored result.
    result = {"local_album_id": 900501, "state": "release", "release_mbid": _id(1), "editions_aside": [ALBUM["tracks"]]}
    unresolved = {"local_album_id": 900501, "state": "unresolved", "editions_aside": [ALBUM["tracks"]]}
    outcome = {"classification": "complete", "albums": [result, unresolved], "releases": {}}
    identity._add_leftovers({}, [ALBUM], outcome, None)
    assert [(album["leftovers"], "editions_aside" in album) for album in outcome["albums"]] == [([], False)] * 2


@pytest.mark.parametrize("title", [
    "Quiet Harbour [Deluxe Edition] (Disc 2)", title_with_edition("Quiet Harbour (Disc 2)", "Deluxe Edition")])
def test_an_edition_and_its_disc_are_found_from_the_title_or_the_edition_tag(title):
    songs = ("Amber", "Cedar", "Lantern")
    tracks = [{"id": number, "title": song, "track_number": number, "disc_number": 1, "duration_seconds": 200}
              for number, song in enumerate(songs, 1)]
    medium = {"position": 2, "tracks": [{"position": number, "title": song, "length": 200_000}
                                        for number, song in enumerate(songs, 1)]}
    plain = {"id": "plain", "date": "1994", "disambiguation": "", "media": [medium]}
    deluxe = {"id": "deluxe", "date": "2011", "disambiguation": "deluxe edition", "media": [medium]}

    assert identity.named_edition_disc({"title": title, "tracks": tracks}, [plain, deluxe]) == (deluxe, 2)
    assert identity.named_edition_disc({"title": "Quiet Harbour (Disc 2)", "tracks": tracks}, [plain, deluxe]) is None
