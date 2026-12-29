"""Matcher 12: an album no title search finds is found by a few of its songs searched as recordings, through
the release they share (soundtracks and Various Artists compilations above all)."""
from __future__ import annotations

from music_app.services.musicbrainz_enrichment import _Mirror
from music_app.services.musicbrainz_release_identity import _recording_sample_release, sampled_titles

SONGS = [("Intro", 60), ("Glass Stairwell", 200), ("Lower Ground Floor", 240), ("Fire Exit Blues", 180),
         ("Night Porter", 220), ("Lantern Gate Reprise", 90)]
GROUP = "00000000-0000-4000-8000-0000000000d1"
ALBUM_RELEASE, OTHER_RELEASE = "00000000-0000-4000-8000-0000000000d2", "00000000-0000-4000-8000-0000000000d3"


def _album(songs=SONGS, title="Lantern Gate Soundtrack"):
    return {"id": 7, "title": title, "year": 2004,
            "tracks": [{"title": song, "track_number": n, "disc_number": 1, "duration_seconds": seconds}
                       for n, (song, seconds) in enumerate(songs, 1)]}


class Client:
    get_json = None

    def __init__(self, songs=SONGS):
        self.asked = []
        self.songs = songs

    def search_recording_releases(self, title):
        self.asked.append(("search", title))
        listed = {"id": ALBUM_RELEASE, "title": "Lantern Gate (Music From the Film)", "date": "2004",
                  "track_count": len(self.songs), "release_group_id": GROUP, "release_group_title": "Lantern Gate",
                  "credits": []}
        other = {**listed, "id": OTHER_RELEASE, "title": "Best of Stairwells", "track_count": 18,
                 "release_group_id": "00000000-0000-4000-8000-0000000000d4"}
        return {"classification": "complete", "releases": [listed] + ([other] if title == "Glass Stairwell" else [])}

    def lookup_release_tracklist(self, release_id):
        self.asked.append(("lookup", release_id))
        return {"classification": "complete", "release": {"id": release_id, "media": [{"position": 1, "tracks": [
            {"position": n, "title": song, "length": seconds * 1000, "recording_id": None}
            for n, (song, seconds) in enumerate(self.songs, 1)]}]}}


def test_a_few_distinctive_songs_are_sampled_longest_first_and_generic_ones_never():
    assert sampled_titles(_album()) == ["Lantern Gate Reprise", "Lower Ground Floor", "Glass Stairwell",
                                        "Fire Exit Blues"]
    assert sampled_titles(_album([("Intro", 60), ("Track 2", 60), ("Outro", 60)])) == []


def test_the_release_the_sampled_songs_share_decides_the_album_on_its_whole_tracklist():
    client = Client()
    result, release = _recording_sample_release(_album(), _Mirror(client, 20), {})
    assert (result["state"], result["release_mbid"], result["release_group_mbid"]) == ("release", ALBUM_RELEASE, GROUP)
    assert "recording_sample" in result["signals"] and release["id"] == ALBUM_RELEASE
    # Four searches and the shared release's tracklist; the release only one song is on is never fetched.
    assert [kind for kind, _value in client.asked] == ["search"] * 4 + ["lookup"]


def test_a_shared_release_whose_tracklist_differs_decides_nothing():
    client = Client([(song, seconds + 90) for song, seconds in SONGS[:3]] + [("Other", 100), ("Songs", 100)])
    result, release = _recording_sample_release(_album(), _Mirror(client, 20), {})
    assert result is None and release is None


def test_an_album_without_two_distinctive_songs_is_not_searched():
    client = Client()
    assert _recording_sample_release(_album([("Intro", 60), ("Glass Stairwell", 200)]), _Mirror(client, 20), {}) \
        == (None, None)
    assert client.asked == []


def test_only_albums_left_unresolved_are_sampled_a_few_a_job_and_another_credit_is_flagged():
    from music_app.services.musicbrainz_release_identity import _sample_unresolved
    albums = [_album(), {**_album(), "id": 8}, {**_album(), "id": 9}]
    results = [{"local_album_id": 7, "state": "unresolved", "diagnostic": "no_title_match", "signals": []},
               {"local_album_id": 8, "state": "release_group", "diagnostic": None, "signals": ["track_count"]},
               {"local_album_id": 9, "state": "unresolved", "diagnostic": "budget_exhausted", "signals": []}]
    releases = {}
    _sample_unresolved(albums, results, releases, _Mirror(Client(), 40), credited=lambda release: False)
    assert results[0]["state"] == "release" and "artist_differs" in results[0]["signals"]
    assert ALBUM_RELEASE in releases
    assert results[1]["state"] == "release_group" and results[2]["diagnostic"] == "budget_exhausted"
    results[0] = {"local_album_id": 7, "state": "unresolved", "diagnostic": "tracks_differ", "signals": []}
    _sample_unresolved(albums, results, {}, _Mirror(Client(), 40), credited=lambda release: True)
    assert "artist_differs" not in results[0]["signals"]


def test_a_credit_whose_initials_spell_the_local_name_is_the_artists_own():
    from music_app.services.musicbrainz_release_identity import credit_initials_name
    credit = [{"name": "Orin Barrow Kale", "artist_mbid": "00000000-0000-4000-8000-0000000000e1",
               "artist_name": "Orin Barrow Kale", "join_phrase": ""}]
    assert credit_initials_name("OBK", credit)
    assert credit_initials_name("O.B.K.", credit)
    assert credit_initials_name("OBK/OBK", credit)
    assert not credit_initials_name("OBK/XYZ", credit)
    assert not credit_initials_name("OB", credit)
    assert not credit_initials_name("Orin", credit)
    joined = [{"name": "Orin", "artist_name": "Orin", "join_phrase": ", "},
              {"name": "Barrow", "artist_name": "Barrow", "join_phrase": " & "},
              {"name": "Kale", "artist_name": "Kale", "join_phrase": ""}]
    assert credit_initials_name("OBK", joined)
    from music_app.services.musicbrainz_release_identity import _names_artist
    assert _names_artist("OBK", credit, None, {}, aliases=False)


BOX = {"id": "00000000-0000-4000-8000-0000000000f1", "title": "Harbour Nights", "date": "2008", "track_count": 5,
       "release_group_id": "00000000-0000-4000-8000-0000000000f2", "release_group_title": "Harbour Nights",
       "credits": []}
BOX_MEDIA = [{"position": 1, "tracks": [{"position": 1, "title": "First Night, Part 1", "length": 2528000}]},
             {"position": 2, "tracks": [{"position": 1, "title": "First Night, Part 2", "length": 3220000}]},
             {"position": 3, "tracks": [{"position": 1, "title": "Second Night, Part 1", "length": 4105000}]},
             {"position": 4, "tracks": [{"position": 1, "title": "Second Night, Part 2", "length": 2588000},
                                        {"position": 2, "title": "Encore", "length": 300000}]}]


def _night(discs, songs):
    return {"id": 11, "title": "Harbour Nights: Second Night", "year": 2008,
            "tracks": [{"title": title, "track_number": n, "disc_number": disc, "duration_seconds": seconds}
                       for n, (disc, title, seconds) in enumerate(zip(discs, *zip(*songs)), 1)]}


def test_an_album_holding_two_discs_of_a_box_by_their_numbers_is_that_box_its_other_discs_missing():
    from music_app.services.musicbrainz_release_identity import _release_or_disc
    album = _night([3, 4, 4], [("Second Night, Part 1", 4104), ("Second Night, Part 2", 2586), ("Encore", 299)])
    evidence = _release_or_disc(album, BOX, {"id": BOX["id"], "media": BOX_MEDIA}, "partial")
    assert {"box_set_discs", "incomplete", "track_list", "durations"} <= evidence["signals"]
    assert evidence["level"] == "strong" and evidence["disc"] is None
    # A disc whose songs differ, or files on discs the box numbers otherwise, are not.
    wrong = _night([3, 4, 4], [("Second Night, Part 1", 4104), ("Other Song", 2586), ("Encore", 299)])
    assert "box_set_discs" not in (_release_or_disc(wrong, BOX, {"id": BOX["id"], "media": BOX_MEDIA}, "partial")
                                   or {"signals": set()})["signals"]
    moved = _night([1, 2, 2], [("Second Night, Part 1", 4104), ("Second Night, Part 2", 2586), ("Encore", 299)])
    assert "box_set_discs" not in (_release_or_disc(moved, BOX, {"id": BOX["id"], "media": BOX_MEDIA}, "partial")
                                   or {"signals": set()})["signals"]


def test_one_song_is_its_singles_album_version_where_album_song_and_release_share_the_title():
    from music_app.services.musicbrainz_release_identity import _decision
    album = {"id": 21, "title": "Glass Tide", "year": 2018,
             "tracks": [{"title": "Glass Tide", "track_number": 1, "disc_number": None, "duration_seconds": 521}]}

    def decided(remote, title="exact"):
        from music_app.services.musicbrainz_evidence import album_signals
        tracks = [{"position": n, "title": t, "length": s * 1000} for n, (t, s) in enumerate(remote, 1)]
        evidence = {"title": title, "group": {"id": "00000000-0000-4000-8000-0000000000a1"},
                    "release_id": "00000000-0000-4000-8000-0000000000a2", "disc": None, "level": "agree",
                    "signals": {"track_list"} | album_signals(album, {"tracks": tracks}),
                    "remote": {"first_release_date": "2023", "tracks": tracks}}
        return _decision(album, evidence)

    single = [("Glass Tide (Album Version)", 506), ("Glass Tide (Radio Edit)", 222), ("Other Song", 310)]
    result = decided(single)
    assert result["state"] == "release" and {"album_version", "incomplete"} <= set(result["signals"])
    # A single's other edit, a length off by more than 3 %, or another release title decide nothing.
    assert decided([("Glass Tide (7\" Version)", 512), ("Other Song", 310)])["state"] == "unresolved"
    assert decided([("Glass Tide (Album Version)", 480), ("Other Song", 310)])["state"] == "unresolved"
    assert decided(single, title="contains")["state"] != "release"


def test_a_boxset_part_is_a_stored_diagnostic():
    from music_app.services.musicbrainz_release_identity import DIAGNOSTICS
    assert "boxset_part_of_local_albums" in DIAGNOSTICS, "stored with its decision, not dropped"


class _ArtistSearch:
    def __init__(self, names):
        self.names, self.calls = names, []

    def call(self, method, *args, **_kwargs):
        self.calls.append((method, args))
        return {"classification": "complete", "candidates": [{"canonical_name": name} for name in self.names]}


def test_an_album_confirming_the_artist_by_its_initials_renames_the_local_artist_unless_that_name_is_an_artist():
    from music_app.services.musicbrainz_release_identity import artist_rename
    credit = [{"name": "Orin Barrow Kale", "artist_mbid": "00000000-0000-4000-8000-0000000000e1",
               "artist_name": "Orin Barrow Kale", "join_phrase": ""}]
    results = [{"local_album_id": 7, "state": "release", "release_mbid": "rel"},
               {"local_album_id": 8, "state": "unresolved", "release_mbid": None}]
    releases = {"rel": {"id": "rel", "artist_credit": credit}}
    assert artist_rename("OBK", results, releases, _ArtistSearch(["Orin Barrow Kale"])) == {
        "local_name": "OBK", "credit_name": "Orin Barrow Kale",
        "artist_mbid": "00000000-0000-4000-8000-0000000000e1", "confirmed_by_album_id": 7}
    # MusicBrainz has an artist named exactly as the local one: no rename.
    assert artist_rename("OBK", results, releases, _ArtistSearch(["OBK"])) is None
    assert artist_rename("OBK/OBK", results, releases, _ArtistSearch(["OBK"])) is None

    class _Spent:
        def call(self, *_args, **_kwargs):
            return None
    assert artist_rename("OBK", results, releases, _Spent()) is False
    # A credit the local name already is, or no decided album, renames nothing and asks nothing.
    quiet = _ArtistSearch([])
    assert artist_rename("Orin Barrow Kale", results, releases, quiet) is None
    assert artist_rename("OBK", results[1:], releases, quiet) is None and quiet.calls == []


def test_one_song_opening_a_release_of_the_next_year_by_its_exact_title_and_length_is_that_release():
    from music_app.services.musicbrainz_release_identity import _decision
    album = {"id": 22, "title": "Wren Harbour", "year": 2023,
             "tracks": [{"title": "Wren Harbour", "track_number": 1, "disc_number": None, "duration_seconds": 1119}]}

    def decided(remote, released="2024-02-16", year=2023):
        tracks = [{"position": n, "title": t, "length": s * 1000} for n, (t, s) in enumerate(remote, 1)]
        evidence = {"title": "exact", "group": {"id": "00000000-0000-4000-8000-0000000000b1"},
                    "release_id": "00000000-0000-4000-8000-0000000000b2", "disc": None, "level": "strong",
                    "signals": {"track_list", "year"}, "remote": {"first_release_date": released, "tracks": tracks}}
        return _decision({**album, "year": year}, evidence)

    versions = [("Wren Harbour", 1119), ("Wren Harbour (Instrumental)", 1119), ("Wren Harbour (Vocals Only)", 650)]
    result = decided(versions)
    assert result["state"] == "release" and "incomplete" in result["signals"]
    # The same year, two years apart, a length 2 s off, or the song second on the release decide nothing.
    assert decided(versions, year=2024)["state"] != "release"
    assert decided(versions, year=2022)["state"] != "release"
    assert decided([("Wren Harbour", 1121), *versions[1:]])["state"] != "release"
    assert decided([versions[2], *versions[:2]])["state"] != "release"


def test_albums_past_the_few_a_job_samples_wait_for_the_next_job_instead_of_being_called_missing():
    from music_app.services import musicbrainz_release_identity as identity
    count = identity._MAX_SAMPLED_ALBUMS + 2
    # The first few have no song to search by; the next ones are found by their songs once a job reaches them.
    albums = [{**_album([("Intro", 60), ("Outro", 200)] if number <= identity._MAX_SAMPLED_ALBUMS else SONGS), "id": number}
              for number in range(1, count + 1)]
    results = [identity._unresolved(album, "no_title_match") for album in albums]
    identity._sample_unresolved(albums, results, {}, _Mirror(Client(), 40), credited=lambda release: True)
    assert [result["diagnostic"] for result in results] == \
        ["no_title_match"] * identity._MAX_SAMPLED_ALBUMS + ["budget_exhausted"] * 2

    # The next job asks the waiting ones first.
    waiting = albums[-2:]
    results = [identity._unresolved(album, "no_title_match") for album in waiting]
    identity._sample_unresolved(waiting, results, {}, _Mirror(Client(), 40), credited=lambda release: True)
    assert [result["state"] for result in results] == ["release", "release"]


def test_an_album_the_credit_searches_did_not_reach_waits_unless_its_songs_found_it():
    from music_app.services import musicbrainz_release_identity as identity
    albums = [{**_album([("Intro", 60), ("Outro", 200)]), "id": 1}, {**_album(), "id": 2}]
    results = [identity._unresolved(album, "no_title_match") for album in albums]
    identity._sample_unresolved(albums, results, {}, _Mirror(Client(), 40), credited=lambda release: True, unasked=[0, 1])
    assert [(result["state"], result["diagnostic"]) for result in results] == [
        ("unresolved", "budget_exhausted"), ("release", None)]


def test_an_album_whose_tags_name_neither_artist_nor_album_never_takes_a_release_titled_like_the_placeholder():
    from music_app.services import musicbrainz_release_identity as identity

    class Titled(Client):
        def search_releases(self, title, **_options):
            self.asked.append(("releases", title))
            return {"classification": "complete", "releases": [
                {"id": ALBUM_RELEASE, "title": "Unknown Album", "date": "2004", "track_count": 0,
                 "release_group_id": GROUP, "release_group_title": "Unknown Album", "credits": []}]}

    client = Titled()
    result, release = identity._credited_release({"id": 7, "title": "Unknown Album", "year": 2004, "tracks": []},
                                                 "Various Artists", _Mirror(client, 20))
    assert result["diagnostic"] == "no_title_match" and release is None and client.asked == []


def test_an_undecided_album_of_remixes_keeps_why_it_is_undecided():
    # Compared with no release at all, it was called another version of one: neither its turn nor "missing" was kept.
    from music_app.services import musicbrainz_release_identity as identity
    remixes = _album([(f"{song} (Night Remix)", seconds) for song, seconds in SONGS[1:5]], title="Lantern Gate Remixes")
    for diagnostic in ("budget_exhausted", "no_title_match"):
        outcome = identity._complete([remixes], [identity._unresolved(remixes, diagnostic)], _Mirror(Client(), 40), {})
        assert [result["diagnostic"] for result in outcome["albums"]] == [diagnostic]


def test_few_songs_alone_under_another_title_and_credit_wait_unless_the_year_agrees():
    from music_app.services.musicbrainz_release_identity import _sample_unresolved, certainty_marker

    def decided(songs, year):
        results = [{"local_album_id": 7, "state": "unresolved", "diagnostic": "no_title_match", "signals": []}]
        _sample_unresolved([{**_album(songs, title="Evening Works"), "year": year}], results, {},
                           _Mirror(Client(songs), 40), credited=lambda release: False)
        return results[0]["state"], certainty_marker(results[0]["state"], results[0]["signals"])
    assert decided(SONGS[1:5], 1990) == ("release", ("owner_check", ["artist_differs"]))
    assert decided(SONGS[1:5], 2004) == ("release", (None, None))
    assert decided(SONGS, 1990) == ("release", (None, None))
