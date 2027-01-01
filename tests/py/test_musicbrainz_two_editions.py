"""An album folder holding two editions of an album, or two parts MusicBrainz lists as two releases, is matched
part by part; and among release groups of one title the one whose lengths fit best is the album's."""
from __future__ import annotations

from music_app.services import musicbrainz_enrichment as enrichment, musicbrainz_release_identity as identity
from music_app.services.musicbrainz_enrichment import _Mirror
from music_app.services.musicbrainz_leftovers import album_leftovers

LONG = [("Copper Tide", 201), ("Willow Stair", 188), ("North Lantern Road", 254), ("Ferry in the Fog", 232),
        ("Paper Harbour", 176), ("Slow Ember", 305), ("The Glass Weir", 219), ("Moth and Lamp", 243)]
SHORT = [("Copper Tide", 202), ("Slow Ember", 304), ("Weir Overture", 97), ("Willow Stair", 189)]
ARTIST = "00000000-0000-4000-8000-00000000fe01"


def _id(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def _files(songs, folder, first_id, disc=None):
    return [{"id": first_id + n, "title": title, "track_number": n, "disc_number": disc, "duration_seconds": seconds,
             "folder": folder} for n, (title, seconds) in enumerate(songs, 1)]


def _album(*parts, title="Harbour", year=1998):
    return {"id": 900501, "title": title, "year": year, "tracks": [track for part in parts for track in part]}


def _edition(number, songs, *, date="1998", group=700, title="Harbour", timed=True):
    return {"id": _id(number), "title": title, "date": date, "release_group_id": _id(group),
            "artist_credit": [{"name": "Fen Arbour", "artist_name": "Fen Arbour", "artist_mbid": ARTIST, "join_phrase": ""}],
            "media": [{"position": 1, "format": "CD", "tracks": [
                {"position": n, "title": song, "length": seconds * 1000 if timed else None, "recording_id": None}
                for n, (song, seconds) in enumerate(songs, 1)]}]}


class Mirror:
    remaining = 50

    def __init__(self, groups, found=()):
        self.groups, self.found, self.asked = groups, found, []

    def call(self, method, *args, **kwargs):
        self.asked.append((method, *args))
        if method == "release_group_editions":
            return {"classification": "complete", "releases": self.groups.get(args[0], [])}
        if method == "search_recordings":
            return {"classification": "complete", "recordings": [
                {"title": args[0], "release_mbids": [release["id"] for release in self.found]}]}
        if method == "lookup_release_tracklist":
            return {"classification": "complete", "release": next(r for r in self.found if r["id"] == args[0])}
        raise AssertionError(method)


# Two editions in two folders ----------------------------------------------------------------------------

def test_two_editions_in_two_folders_are_told_apart_the_larger_first():
    album = _album(_files(LONG, "2001 - Extended", 10), _files(SHORT, "1996 - Original", 30))
    main, aside = identity.editions_by_folder(album)
    assert [track["title"] for track in main["tracks"]] == [title for title, _seconds in LONG]
    assert [track["id"] for track in aside[0]] == [31, 32, 33, 34]
    # In track order, however the files are listed.
    shuffled = {**album, "tracks": album["tracks"][::-1]}
    assert [track["id"] for track in identity.editions_by_folder(shuffled)[1][0]] == [31, 32, 33, 34]


def test_one_album_in_two_folders_is_not_two_editions():
    numbered_on = _files(SHORT, "Side B", 30)
    for track in numbered_on:
        track["track_number"] += len(LONG)
    other_songs = [("Quarry Bells", 150), ("Last Boat Home", 160), ("Reel One", 170)]
    for album in (_album(_files(LONG, "Side A", 10), numbered_on),
                  # Another album's songs, or the album's second disc.
                  _album(_files(LONG, "One", 10), _files(other_songs, "Two", 30)),
                  _album(_files(LONG, "CD1", 10, disc=1), _files(SHORT, "CD2", 30, disc=2)),
                  _album(_files(LONG, "One", 10))):
        assert identity.editions_by_folder(album) == (album, [])


def test_the_second_edition_is_found_among_the_groups_editions():
    # The 1998 edition lists all four of its songs, one of them no part of the extended edition.
    album = _album(_files(LONG, "2001 - Extended", 10), _files(SHORT, "1996 - Original", 30))
    main, aside = identity.editions_by_folder(album)
    extended, original = _edition(1, LONG, date="2001"), _edition(2, [*SHORT, ("Night Ferry", 120)], date="1996")
    [entry] = album_leftovers({**main, "editions_aside": aside}, extended, [ARTIST],
                              Mirror({_id(700): [extended, original]}))
    assert (entry["outcome"], entry["release_mbid"], entry["track_ids"]) == ("other_edition", _id(2), [31, 32, 33, 34])


def test_a_second_copy_of_the_matched_edition_leaves_nothing_over():
    copy = [(title, seconds + 1) for title, seconds in LONG[:3]]
    album = _album(_files(LONG, "FLAC", 10), _files(copy, "MP3", 30))
    main, aside = identity.editions_by_folder(album)
    release = _edition(1, LONG)
    assert album_leftovers({**main, "editions_aside": aside}, release, [ARTIST], Mirror({_id(700): [release]})) == []


def test_only_the_songs_of_a_second_edition_the_release_lacks_are_left_when_no_edition_has_it():
    album = _album(_files(LONG, "2001 - Extended", 10), _files(SHORT, "1996 - Original", 30))
    main, aside = identity.editions_by_folder(album)
    release = _edition(1, LONG)
    [entry] = album_leftovers({**main, "editions_aside": aside}, release, [ARTIST], Mirror({_id(700): [release]}))
    assert (entry["outcome"], entry["track_ids"]) == ("none", [33])


# A second part listed as a release of its own --------------------------------------------------------------

PART_TWO = [("Quarry Bells", 150), ("Last Boat Home", 160), ("Night Ferry", 170), ("Lamp Oil", 180), ("Slack Water", 190)]


def _second_part(listed, **edition):
    album = _album(_files(LONG, "CD1", 10, disc=1), _files(PART_TWO, "CD2", 30, disc=2))
    part_two = _edition(9, listed, group=701, title="Harbour (Part Two)", **edition)
    return album_leftovers(album, _edition(1, LONG), [ARTIST], Mirror({_id(700): []}, found=[part_two]))[0]


def test_a_second_part_whose_release_lists_no_lengths_is_found_by_every_title_in_place():
    entry = _second_part(PART_TWO, timed=False)
    assert (entry["outcome"], entry["release_mbid"]) == ("own_release", _id(9))
    assert entry["signals"] == ["lengths_unknown", "track_list"]
    # Another order, another count or another song is no such release.
    for listed in (PART_TWO[::-1], [*PART_TWO, ("Coda", 60)], [*PART_TWO[:4], ("Coda", 60)]):
        assert _second_part(listed, timed=False)["outcome"] == "none"


def test_lengths_that_disagree_are_never_unknown():
    assert _second_part([(title, seconds + 30) for title, seconds in PART_TWO])["outcome"] == "none"


# Release groups of one title ------------------------------------------------------------------------------

def _evidence(number, group, songs, signals):
    return {"title": "partial", "group": {"id": _id(group), "title": "Harbour Meditation"}, "level": "strong",
            "remote": {"first_release_date": "1998", "tracks": [{"title": t, "length": s * 1000} for t, s in songs]},
            "signals": signals, "release_id": _id(number)}


def _rival(editions_a, editions_b, title="partial"):
    album = _album(_files(LONG, "One", 10))
    best = _evidence(1, 700, [(t, s + 5) for t, s in LONG], {"track_list", "track_count", "durations", "year"})
    other = ({"id": _id(701), "title": "Harbour Meditation", "first_release_date": "2006"}, title)
    mirror = Mirror({_id(700): editions_a, _id(701): editions_b})
    return enrichment._better_fitting_group(album, best, [other], mirror), mirror


def test_among_groups_of_one_title_the_best_length_fit_wins_over_the_tags_year():
    off, fits = _edition(1, [(t, s + 5) for t, s in LONG]), _edition(2, LONG, date="2006", group=701)
    chosen, _mirror = _rival([off], [fits])
    assert (chosen["release_id"], chosen["group"]["id"]) == (_id(2), _id(701))


def test_a_groups_best_edition_speaks_for_it_not_the_one_first_compared():
    off, own = _edition(1, [(t, s + 5) for t, s in LONG]), _edition(3, LONG, date="2004")
    fits = _edition(2, LONG, date="2006", group=701)
    assert _rival([off, own], [fits])[0] is None


def test_a_group_of_another_title_or_fitting_alike_changes_nothing():
    off, fits = _edition(1, [(t, s + 5) for t, s in LONG]), _edition(2, LONG, date="2006", group=701)
    assert _rival([off], [fits], title="fuzzy")[0] is None
    assert _rival([off], [_edition(2, [(t, s + 5) for t, s in LONG], group=701)])[0] is None


def test_an_album_whose_lengths_all_fit_asks_nothing():
    album = _album(_files(LONG, "One", 10))
    best = _evidence(1, 700, LONG, {"track_list", "track_count", "durations"})
    mirror = Mirror({})
    other = ({"id": _id(701), "title": "Harbour Meditation"}, "partial")
    assert enrichment._better_fitting_group(album, best, [other], mirror) is None and mirror.asked == []


def _sibling(own, theirs, *, folder="Harbour", year=1998, group_year="1998", contested=False):
    """The group chosen for LONG between its own ("1975", all lengths fitting) and a sibling of ``group_year``."""
    best = _evidence(1, 700, own[0], {"track_list", "track_count", "durations"})
    best["group"]["first_release_date"] = "1975"
    other = ({"id": _id(701), "title": "Harbour Meditation", "first_release_date": group_year}, "partial")
    mirror = Mirror({_id(700): [_edition(1 + 10 * n, songs, date=date, timed=songs[0][1] is not None)
                                for n, (songs, date) in enumerate(own[1])],
                     _id(701): [_edition(2, theirs, date=group_year, group=701)]})
    chosen = enrichment._better_fitting_group(
        _album(_files(LONG, folder, 10), year=year), best, [other], mirror, contested=contested)
    return chosen and chosen["group"]["id"], len(mirror.asked)


def test_an_album_of_the_sibling_group_s_year_leaves_an_undated_release_of_the_original_s():
    undated = (LONG, [(LONG, None)])
    assert _sibling(undated, LONG) == (_id(701), 2)
    assert _sibling(undated, LONG, year=None, folder="Fen Arbour/1998 - Harbour") == (_id(701), 2)


def test_the_original_s_group_keeps_an_album_of_its_year_a_reissue_of_that_year_and_other_lengths():
    again = [(title, seconds + 9) for title, seconds in LONG]
    # An original beside its re-recording asks nothing.
    assert _sibling((LONG, [(LONG, "1975")]), again, year=1975) == (None, 0)
    # A folder naming both years says nothing against the original.
    assert _sibling((LONG, [(LONG, "1975")]), LONG, year=1975, folder="1998 - Harbour") == (None, 0)
    assert _sibling((LONG, [(LONG, "1975"), (LONG, "1998")]), LONG)[0] is None
    assert _sibling((LONG, [(LONG, "1975")]), again)[0] is None
    assert _sibling((LONG, [(LONG, "1975")]), LONG, year=None)[0] is None


def test_an_edition_of_the_albums_year_with_other_lengths_does_not_keep_it_from_the_sibling_group():
    """The original's group lists the re-recording undated, and under the album's year the original's own lengths."""
    original = [(title, seconds + 9) for title, seconds in LONG]
    assert _sibling((LONG, [(LONG, None), (original, "1998"), (original, "1975")]), LONG) == (_id(701), 2)
    # An edition of that year fitting as well as the sibling is a reissue of the album; one listing no lengths may be
    # one, so it keeps the album where it is.
    alike, untimed = [(title, seconds + 1) for title, seconds in LONG], [(title, None) for title, _seconds in LONG]
    for reissue in (alike, untimed):
        assert _sibling((LONG, [(LONG, None), (reissue, "1998")]), LONG)[0] is None
    # Within 3 s but fitting worse than the sibling, it is not.
    worse = [(title, seconds + 2) for title, seconds in LONG]
    assert _sibling((LONG, [(LONG, None), (worse, "1998")]), LONG)[0] == _id(701)
    # The original album itself stays, also when the re-recording's album holds the same group.
    group = (LONG, [(original, None), (LONG, "1998"), (LONG, "1975")])
    assert _sibling(group, original, year=1975) == (None, 0)
    assert _sibling(group, original, year=1975, contested=True)[0] is None


def test_an_album_of_another_year_stays_when_no_group_began_in_it():
    """A reissue, or a wrong year tag, in the right group: asked again, it keeps its release."""
    for own in ((LONG, [(LONG, None)]), (LONG, [(LONG, "1975")]), (LONG, [(LONG, None), (LONG, "1998")])):
        for shared in (False, True):  # Whether an album of another year and other lengths holds the group too.
            assert _sibling(own, LONG, group_year="1984", contested=shared)[0] is None
            best = _evidence(1, 700, own[0], {"track_list", "track_count", "durations"})
            alone = Mirror({_id(700): [_edition(1, LONG, date=None)]})
            assert enrichment._better_fitting_group(
                _album(_files(LONG, "Harbour", 10)), best, [], alone, contested=shared) is None


def test_two_recordings_in_one_group_are_each_compared_with_its_sibling():
    near = [(title, seconds + 2) for title, seconds in LONG]
    assert _sibling((near, [(near, "1975")]), LONG, year=2004) == (None, 0)
    assert _sibling((near, [(near, "1975")]), LONG, year=2004, contested=True) == (_id(701), 2)
    old, new = _album(_files(LONG, "One", 10), year=1975), _album(_files([(t, s + 9) for t, s in LONG], "Two", 30), year=2013)
    assert enrichment.other_recordings(old, new) and enrichment.other_recordings(new, old)
    assert not enrichment.other_recordings(old, {**new, "year": 1975})
    assert not enrichment.other_recordings(old, {**old, "year": 2013})


def test_a_year_in_an_albums_own_title_is_not_the_year_it_is_from():
    def years(title, folder, year=None):
        return enrichment.named_years(_album(_files(SHORT, folder, 10), title=title, year=year))
    assert years("1984", "Fen Arbour/1984") == set()
    assert years("1984", "Fen Arbour/1998 - 1984") == {1998}
    assert years("1984", "Fen Arbour/1984 - 1984") == {1984}
    assert years("Harbour 2001", "Harbour 2001 (1998)", 1999) == {1998, 1999}
    assert years("1984", "Fen Arbour/1984", 1998) == {1998}


def test_every_contested_album_of_one_title_asks_each_of_its_groups_once():
    from music_app.services.musicbrainz_client import MusicBrainzClient
    from tests.py.musicbrainz_test_mirror import OK

    asked = []

    def get_json(url, _agent, **_kwargs):
        asked.append(url)
        group = next(number for number in range(700, 706) if _id(number) in url)
        return {"release-count": 1, "releases": [{
            "id": _id(group - 600), "title": "Harbour", "date": "1975", "status": "Official", "media": [
                {"position": 1, "format": "CD", "track-count": len(LONG), "tracks": [
                    {"position": n, "title": title, "length": (seconds + group - 700) * 1000}
                    for n, (title, seconds) in enumerate(LONG, 1)]}]}]}, OK

    mirror = _Mirror(MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json), 90)
    albums = [_album(_files([(title, seconds + 9 * n) for title, seconds in LONG], "Harbour", 10), year=1975 + n)
              for n in range(5)]
    contested = [any(enrichment.other_recordings(album, other) for other in albums) for album in albums]
    assert contested == [True] * 5
    others = [({"id": _id(number), "title": "Harbour", "first_release_date": "1960"}, "exact") for number in range(701, 706)]
    for album in albums:
        best = _evidence(100, 700, LONG, {"track_list", "track_count", "durations"})
        best["title"] = "exact"
        enrichment._better_fitting_group(album, best, others, mirror, contested=True)
    # The chosen group and three of its five rivals, however many albums contest it.
    assert len(asked) == len(set(asked)) == 4


# Which edition the second one is, and when an album is split at all -----------------------------------------

def _second_edition(*editions):
    album = _album(_files(LONG, "2001 - Extended", 10), _files(SHORT, "1996 - Original", 30))
    main, aside = identity.editions_by_folder(album)
    release = _edition(1, LONG, date="2001")
    # A group's browse names no group on its editions.
    browsed = [{key: value for key, value in edition.items() if key != "release_group_id"} for edition in editions]
    [entry] = album_leftovers({**main, "editions_aside": aside}, release, [ARTIST],
                              Mirror({_id(700): [release, *browsed]}))
    assert entry["release_group_mbid"] == _id(700)
    return entry["outcome"], entry["release_mbid"], entry["disc_position"]


def test_a_second_edition_is_the_one_listing_its_songs_in_order_before_one_fitting_their_lengths():
    shuffled = _edition(2, [SHORT[2], SHORT[0], SHORT[3], SHORT[1], ("Coda", 60)], date="1994")
    untimed = _edition(3, [*SHORT, ("Night Ferry", 120)], date="1996", timed=False)
    otherwise_timed = _edition(4, [(t, s + 6) for t, s in [*SHORT, ("Night Ferry", 120)]], date="1974")
    assert _second_edition(shuffled, otherwise_timed, untimed) == ("other_edition", _id(3), None)


def test_a_second_edition_that_is_one_disc_exactly_is_that_disc():
    longer = _edition(2, [*SHORT, ("Night Ferry", 120)], date="1990")
    boxed = _edition(3, SHORT, date="1996")
    boxed["media"] = [_edition(4, LONG)["media"][0], {**boxed["media"][0], "position": 2}]
    assert _second_edition(longer, boxed) == ("edition_disc", _id(3), 2)


def _outcome(albums, whole_unpaired):
    """What a resolve of the whole album, then of its larger edition, returns."""
    [album] = albums
    split = len(album["tracks"]) == len(LONG)
    unpaired = 0 if split else whole_unpaired
    pairing = [{"local_track_id": track["id"], "disc_number": 1, "track_number": track["track_number"]}
               for track in album["tracks"][:len(album["tracks"]) - unpaired]]
    release = _id(1 if split else 2)
    return {"classification": "complete", "release_groups": {}, "releases": {release: {"id": release}},
            "albums": [{"local_album_id": album["id"], "state": "release", "release_mbid": release,
                        "edition": {"track_pairing": pairing}}]}


def test_an_album_is_split_only_when_no_release_holds_every_file(monkeypatch):
    album = _album(_files(LONG, "CD1", 10), _files(SHORT, "CD2", 30))
    for whole_unpaired, release in ((0, _id(2)), (3, _id(1))):
        monkeypatch.setattr(identity, "_resolve_folded",
                            lambda _context, albums, _mirror, unpaired=whole_unpaired: _outcome(albums, unpaired))
        outcome = identity._resolve({}, [album], None)
        assert outcome["albums"][0]["release_mbid"] == release
        assert bool(outcome["albums"][0].get("editions_aside")) == (whole_unpaired > 0)
        assert release in outcome["releases"]


def test_a_group_lacking_one_of_the_files_never_wins_on_its_lengths():
    # The chosen release lists every song and no lengths; the other group's times the songs, one of them missing.
    untimed = _edition(1, LONG, timed=False)
    shorter = _edition(2, LONG[:-1], date="2006", group=701)
    album = _album(_files(LONG, "One", 10))
    best = _evidence(1, 700, [], {"track_list", "track_count", "lengths_unknown"})
    best["remote"]["tracks"] = [{"title": title, "length": None} for title, _seconds in LONG]
    other = ({"id": _id(701), "title": "Harbour Meditation"}, "partial")
    whole = _edition(3, LONG, date="2006", group=701)
    for edition, chosen in ((shorter, None), (whole, _id(3))):
        found = enrichment._better_fitting_group(album, best, [other], Mirror({_id(700): [untimed], _id(701): [edition]}))
        assert (found and found["release_id"]) == chosen


def test_the_groups_titled_alike_are_kept_when_another_pass_finds_the_release(monkeypatch):
    # Beside its siblings an album's release may be found by a release's own title: its evidence is new, the
    # groups titled like it are the same.
    off = _edition(1, [(t, s + 5) for t, s in LONG])
    fits = _edition(2, LONG, date="2006", group=701)
    groups = [{"id": _id(number), "title": "Harbour", "first_release_date": date}
              for number, date in ((700, "1998"), (701, "2006"))]
    mirror = Mirror({_id(700): [off], _id(701): [fits]}, found=[off, fits])
    browse = {"classification": "complete", "titles": [], "groups": groups}
    asked = mirror.call
    monkeypatch.setattr(mirror, "call", lambda method, *args, **kwargs: browse if method == "browse_release_group_titles"
                        else {"classification": "not_found"} if method == "release_group_tracks" else asked(method, *args))

    def by_release_title(candidate, _albums, _names, _mirror):
        candidate["albums"][0] = {**_evidence(1, 700, [(t, s + 5) for t, s in LONG],
                                              {"track_list", "track_count", "durations", "year"}), "title": "exact"}

    monkeypatch.setattr(identity, "_match_release_titles", by_release_title)
    for name in ("_compare_tracks", "_match_tracks_alone", "_match_box_set_discs", "_match_by_track_titles"):
        monkeypatch.setattr(identity, name, lambda *_args: None)
    monkeypatch.setattr(identity, "_search_unmatched_titles", lambda *_args: {})
    monkeypatch.setattr(identity, "_complete", lambda _albums, results, *_args, **_kwargs: {"albums": results})
    outcome = identity._resolve_folded({"artist_mbid": ARTIST, "local_name": "Fen Arbour"},
                                       [_album(_files(LONG, "One", 10))], mirror)
    assert outcome["albums"][0]["release_mbid"] == _id(2)


def test_groups_whose_editions_fit_alike_are_told_apart_by_their_first_year_never_the_tags():
    signals = {"track_list", "track_count", "durations"}
    first, later = _evidence(1, 700, LONG, signals), _evidence(2, 701, LONG, signals | {"year"})
    first["group"]["first_release_date"], later["group"]["first_release_date"] = "1994", "2006"
    album = _album(_files(LONG, "One", 10), year=2006)
    assert enrichment._preferred(first, later, album)
    # A better tracklist still comes first.
    looser = {**first, "signals": {"track_list", "track_count"}}
    assert enrichment._preferred(later, looser, album)
