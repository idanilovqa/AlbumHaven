"""Finding an album's best Discogs edition, and the job that does (Delivery 4). Invented releases; nothing
calls Discogs."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from music_app.services.discogs_album_editions import (
    MAX_ALBUMS_PER_JOB,
    MAX_REQUESTS,
    SEEN_KEPT,
    VERSIONS_PAGE,
    ArtistListing,
    DiscogsAlbumEditionsProcessor,
    ProviderPause,
    _answer,
    _go_on,
    _Search,
    find_edition,
)
from music_app.services.discogs_album_editions_postgres import _with_copy
from music_app.services.discogs_edition_display import edition_info, with_bonus_tracks
from music_app.services.discogs_edition_scoring import (
    SCORER_VERSION,
    release_songs,
    suggestion_evidence,
    suggestion_order,
)
from tests.py.test_discogs_edition_scoring import SONGS, album, on_media, release

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
OTHER = [("Iron", 100), ("Copper", 90), ("Tin", 400), ("Zinc", 333)]


class Discogs:
    """Answers from what it is given and counts every request."""

    def __init__(self, releases=None, *, listing=(), found=(), versions=None, down=None):
        self.releases, self.listing, self.found = releases or {}, list(listing), list(found)
        self.versions, self.down, self.calls = versions or {}, down, []
        self.barcodes = {}

    def _answer(self, call, **answer):
        self.calls.append(call)
        return {"classification": self.down} if self.down else {"classification": "complete", **answer}

    def release(self, release_id):
        if release_id not in self.releases and not self.down:
            self.calls.append(("release", release_id))
            return {"classification": "not_found"}
        return self._answer(("release", release_id), release=self.releases.get(release_id))

    def artist_releases(self, artist_id, *, max_pages):
        return self._answer(("listing", artist_id), releases=self.listing)

    def search_releases(self, *, limit, **fields):
        return self._answer(("search", tuple(sorted(fields))),
                            releases=self.barcodes.get(fields["barcode"], []) if "barcode" in fields else self.found)

    def master_versions(self, master_id, *, page=1):
        versions = self.versions.get(master_id, [])
        return self._answer(("versions", master_id) if page == 1 else ("versions", master_id, page),
                            versions=versions[(page - 1) * VERSIONS_PAGE:page * VERSIONS_PAGE], total=len(versions))


class TitleOnly(Discogs):
    """Finds releases by a title alone, never by the artist asked for."""

    def search_releases(self, *, limit, **fields):
        answer = super().search_releases(limit=limit, **fields)
        return answer if "artist" not in fields else {**answer, "releases": []}


class MusicBrainz:
    def __init__(self, discogs_release_id=None, classification="complete"):
        self.answer = {"classification": classification, "discogs_release_id": discogs_release_id}

    def lookup_release_discogs_id(self, _release_mbid):
        return self.answer


def edition(release_id, songs=SONGS, *, master=None, **extra):
    return {**release(songs, **extra), "id": release_id, "master_id": master}


def find(local, discogs, *, artist=42, musicbrainz=None):
    return find_edition(local, discogs=discogs, listing=ArtistListing(discogs, artist), musicbrainz=musicbrainz)


def test_the_release_musicbrainz_links_settles_an_exact_album_with_one_request():
    discogs = Discogs({600: edition(600, master=9)})
    answer = find(album(release_mbid="r"), discogs, musicbrainz=MusicBrainz(600))
    assert (answer["state"], answer["edition"]["release"]["id"], answer["others"]) == ("matched", 600, [])
    assert discogs.calls == [("release", 600)]


def test_the_edition_in_the_library_is_picked_over_the_masters_main_release():
    local = album(known={"barcode": "12345678905", "country": "GB", "formats": ["CD"], "year": "1998"})
    main = edition(600, master=9, year=2011, country="Japan", formats=[{"name": "Vinyl", "qty": "1"}])
    own = edition(601, master=9, country="UK", formats=[{"name": "CD", "qty": "1"}],
                  identifiers=[{"type": "Barcode", "value": "12345678905"}])
    discogs = Discogs({600: main, 601: own}, listing=[
        {"id": 9, "kind": "master", "main_release": 600, "title": "Tidewater"},
        {"id": 700, "kind": "release", "main_release": None, "title": "Another Album"}],
        versions={9: [{"id": 600, "format": "LP", "country": "Japan", "year": "2011"},
                      {"id": 601, "format": "CD", "country": "UK", "year": "1998"}]})
    answer = find(local, discogs)
    assert answer["edition"]["release"]["id"] == 601
    assert [other["id"] for other in answer["others"]] == [600]
    assert ("release", 700) not in discogs.calls and discogs.calls.count(("release", 600)) == 1


def test_without_an_artist_the_album_is_searched_and_a_title_alone_needs_its_credit():
    credited = Discogs({600: edition(600)}, found=[{"id": 600, "title": "Vela Coast - Tidewater"}])
    assert find(album(), credited, artist=None)["state"] == "matched"
    stranger = edition(600, artists=[{"id": 5, "name": "Someone Else"}])

    assert find(album(), TitleOnly({600: stranger}, found=[{"id": 600, "title": "Someone Else - Tidewater"}]),
                artist=None)["state"] == "not_found"
    assert find(album(), TitleOnly({600: edition(600)}, found=[{"id": 600, "title": "Vela Coast - Tidewater"}]),
                artist=None)["state"] == "matched"


def test_the_closest_edition_is_partial_and_another_album_of_the_same_title_is_nothing():
    listing = [{"id": 600, "kind": "release", "main_release": None, "title": "Tidewater"}]
    assert find(album(), Discogs({600: edition(600, SONGS[:3])}, listing=listing))["state"] == "partial"
    answer = find(album(), Discogs({600: edition(600, OTHER)}, listing=listing))
    assert (answer["state"], answer["edition"], answer["others"], answer["unclear"]) == (
        "not_found", None, [], "Discogs lists this title with other tracks")


def test_finding_nothing_says_discogs_lacks_the_album_only_when_nothing_of_the_title_was_left():
    assert find(album(), Discogs())["unclear"] is None

    assert find(album(title=""), Discogs())["unclear"], "a title Discogs cannot be asked for"
    assert find(album(), Discogs(listing=[{"id": 700, "kind": "release", "main_release": None, "title": "Tidewater"}])
                )["unclear"] is None, "a release Discogs removed is no release"


def test_an_album_discogs_lacks_says_what_was_asked_and_the_closest_releases_seen():
    found = [{"id": 700, "title": "Vela Coast - Harbor Lights", "year": "1997"},
             {"id": 701, "title": "Someone Else - Tidewater", "year": "2004"}]
    local = album(release_mbid="r", known={"barcode": "0 12345 67890 5"})
    answer = find(local, TitleOnly(found=found), musicbrainz=MusicBrainz())
    searched = answer["searched"]
    assert (answer["lacks"], answer["left"], searched["closest"]) == ("album", None, None)
    assert searched["asked"] == [
        "the Discogs link of its MusicBrainz release", "the barcode 012345678905", "the artist's page on Discogs",
        "“Tidewater” by Vela Coast", "“Tidewater” by any artist", "“Harbour Lights” and “Lantern Hill” as songs by Vela Coast"]
    assert searched["seen"] == [], "neither was read: an artist or a title alone suggests nothing"


def test_a_release_is_suggested_by_its_songs_whoever_it_is_by_and_the_counts_are_stored_with_it():
    def seen(songs, title="Tidewater"):
        stranger = {**edition(600, songs, artists=[{"id": 5, "name": "Someone Else"}]), "title": title}
        answer = find(album(), TitleOnly({600: stranger}, found=[{"id": 600, "title": f"Someone Else - {title}"}]))
        assert answer["lacks"] == "album"
        return [(item["id"], item["songs"], item["fits"], item["why"]) for item in answer["searched"]["seen"]]

    assert seen(SONGS) == [(600, {"agreeing": 4, "files": 4}, ["4 of your 4 tracks"], "By another artist")]
    assert seen(SONGS[:3]) == [(600, {"agreeing": 3, "files": 4}, ["3 of your 4 tracks"], "By another artist")]
    assert seen(SONGS[:2]) == seen(OTHER) == []
    assert seen([(title, seconds + 40) for title, seconds in SONGS]) == [], "the same titles at other lengths"


def test_a_release_found_by_words_of_the_title_alone_is_no_suggestion():
    found = [{"id": 710, "title": "Someone Else - Tidewater Blues", "year": "2001"},
             {"id": 711, "title": "Another Band - Tidewater", "year": "2010"}, {"id": 712, "title": "Tidewater Sessions"}]
    answer = find(album(), TitleOnly(found=found))
    assert answer["lacks"] == "album" and answer["searched"]["seen"] == []


def test_only_songs_make_a_suggestion_and_the_artist_and_the_year_explain_it():
    dated = album(known={"year": "1998"})

    def evidence(songs, *, local=dated, artist="Someone Else", artist_id=5):
        read = edition(600, songs, artists=[{"id": artist_id, "name": artist}])
        return suggestion_evidence(local, ("Vela Coast",), release_songs(local, read), artist=artist, release=read)

    assert evidence(OTHER, artist="Vela Coast") is None, "the artist and the year alone suggest nothing"
    assert evidence(SONGS[:2], artist="Vela Coast") is None, "nor with half of the songs"
    assert evidence(SONGS) == ["4 of your 4 tracks", "Released in 1998"]
    assert evidence(SONGS, local=album()) == ["4 of your 4 tracks"]
    assert evidence(SONGS[:3], artist="Vela Coast") == ["3 of your 4 tracks", "Same artist", "Released in 1998"]
    # The matched Discogs artist by id, under a name the library does not know.
    assert evidence(SONGS, local=album(discogs_artist_id=42), artist="В. Берег", artist_id=42) == [
        "4 of your 4 tracks", "Same artist"]


def test_the_songs_of_the_reading_that_holds_the_most_files_count():
    assert release_songs(album(), edition(600, [*OTHER, *SONGS])) == {"agreeing": 4, "files": 4}
    # Without lengths a title counts only on a disc of as many songs as the files.
    unmeasured = on_media([(title, 0) for title, _seconds in SONGS])
    assert release_songs(album(), unmeasured) == {"agreeing": 4, "files": 4}
    assert release_songs(album(), {"tracks": []}) == {"agreeing": 0, "files": 4}


def test_suggestions_are_ordered_by_songs_then_artist_then_year():
    def suggested(agreeing, *more):
        return {"songs": {"agreeing": agreeing, "files": 4}, "fits": [f"{agreeing} of your 4 tracks", *more]}

    ordered = [suggested(4, "Same artist", "Released in 1998"), suggested(4, "Same artist"), suggested(4, "Released in 1998"),
               suggested(4), suggested(3, "Same artist", "Released in 1998")]
    assert sorted(reversed(ordered), key=suggestion_order) == ordered


def test_what_an_earlier_step_noted_without_its_songs_is_not_kept():
    _right, discogs = many_editions({}, place=48, versions={"year": "1980"}, others=SONGS[:3])
    left = find(album(), discogs)["left"]
    old = {"id": 700, "title": "Harbor Lights", "artist": "Vela Coast", "year": "1997", "why": "Another title"}
    kept = {**old, "id": 701, "songs": {"agreeing": 3, "files": 4}, "fits": ["3 of your 4 tracks"]}
    left["searched"]["seen"] = [{**old, "fits": ["Same artist", "3 of your 4 tracks"]}, kept]
    search = _Search(album(), discogs)
    _go_on(search, left)
    assert search.closest() == [kept]


def test_the_closest_releases_are_few_and_a_found_album_keeps_none():
    search = _Search(album(), Discogs())
    for number in range(700, 710):
        search.note(edition(number), titled=True)
    assert len(search.closest()) == SEEN_KEPT
    matched = find(album(known_release_ids=[600]), Discogs({600: edition(600)}))
    assert matched["state"] == "matched" and "searched" not in matched


def test_a_search_is_complete_only_when_every_release_of_the_title_was_compared():
    assert find(album(), Discogs())["lacks"] == "album", "nothing of the title: nothing is left"
    refused = find(album(title=""), Discogs())
    assert (refused["lacks"], refused["left"]) == (None, None), "asking again would not help"
    masters = {9: [{"id": number, "format": "CD", "year": str(number)} for number in range(1000, 1040)]}
    listing = [{"id": 9, "kind": "master", "main_release": 1000, "title": "Tidewater"}]
    others = {number: edition(number, OTHER, master=9) for number in range(1000, 1040)}
    answer = find(album(), Discogs(others, listing=listing, versions=masters))
    assert answer["lacks"] is None and answer["left"]["tasks"]
    masters[9] = masters[9][:3]
    assert find(album(), Discogs(others, listing=listing, versions=masters))["lacks"] == "edition"
    # Another artist's albums of the title are no releases left to compare.
    strangers = [{"id": number, "title": f"Band {number} - Tidewater"} for number in range(700, 709)]
    assert find(album(), TitleOnly(found=strangers))["lacks"] == "album"
    own = [{"id": number, "title": "Vela Coast - Tidewater"} for number in range(1000, 1009)]
    answer = find(album(), Discogs(others, found=own))
    assert answer["lacks"] is None and answer["left"] and answer["unclear"]


def test_an_album_musicbrainz_links_to_discogs_is_not_missing_there_whatever_its_tracks():
    answer = find(album(release_mbid="r"), Discogs({600: edition(600, OTHER)}), musicbrainz=MusicBrainz(600))
    assert (answer["state"], answer["lacks"], answer["searched"]["closest"]["id"]) == ("not_found", "edition", 600)
    versions = {9: [{"id": 600, "format": "LP"}, {"id": 601, "format": "CD"}]}
    answer = find(album(release_mbid="r"), Discogs({600: edition(600, OTHER, master=9), 601: edition(601, master=9)},
                                                   versions=versions), musicbrainz=MusicBrainz(600))
    assert (answer["state"], answer["edition"]["release"]["id"]) == ("matched", 601), "the link names another version"


def test_a_video_version_is_no_edition_left_to_compare_and_the_artists_own_release_is_read_first():
    versions = {9: [{"id": 600, "format": "CD"}, {"id": 601, "format": "DVD-Video", "major_formats": ["DVD"]}]}
    found = [{"id": 600, "title": "Vela Coast - Tidewater", "master_id": 9}]
    discogs = Discogs({600: edition(600, OTHER, master=9)}, found=found, versions=versions)
    assert find(album(), discogs, artist=None)["lacks"] == "edition"
    strangers = [{"id": number, "title": f"Band {number} - Tidewater"} for number in range(700, 709)]
    late = TitleOnly({600: edition(600)}, found=[*strangers, {"id": 600, "title": "Vela Coast - Tidewater"}])
    assert find(album(), late, artist=None)["state"] == "matched"


def test_the_versions_of_a_release_found_by_its_title_are_compared_too():
    """A search names one release of a master: with other tracks, the album can still be another version of it."""
    discogs = Discogs({600: edition(600, OTHER, master=9), 601: edition(601, master=9)},
                      found=[{"id": 600, "title": "Vela Coast - Tidewater", "master_id": 9}],
                      versions={9: [{"id": 600, "format": "LP"}, {"id": 601, "format": "CD"}]})
    answer = find(album(), discogs, artist=None)
    assert (answer["state"], answer["edition"]["release"]["id"]) == ("matched", 601)


def many_editions(right, *, place, versions, songs=SONGS, others=SONGS, **facts):
    """A master of 49 versions where the album's own stands at ``place`` of the version list."""
    ids = [600 + index for index in range(49)]
    releases = {release_id: edition(release_id, others, master=9) for release_id in ids}
    releases[ids[place]] = edition(ids[place], songs, master=9, **right)
    listed = [{"id": release_id, "format": "CD", "country": "US", "year": str(1980 + index % 7), **versions}
              for index, release_id in enumerate(ids)]
    listed[place].update(facts)
    return ids[place], Discogs(releases, listing=[
        {"id": 9, "kind": "master", "main_release": 600, "title": "Tidewater"}], versions={9: listed})


@pytest.mark.parametrize("place", [1, 24, 48])
def test_the_right_one_of_49_editions_is_found_by_what_musicbrainz_says_of_its_release(place):
    # The version list tells it apart: the only one of its year, country and format.
    known = {"country": "GB", "year": "1998", "formats": ["Vinyl"]}
    right, discogs = many_editions({"country": "UK", "year": 1998, "formats": [{"name": "Vinyl", "qty": "1"}]},
                                   place=place, versions={}, format="LP", country="UK", year="1998")
    assert find(album(known=known), discogs)["edition"]["release"]["id"] == right
    # The version list tells nothing, the barcode does: Discogs is asked for it.
    right, discogs = many_editions({"identifiers": [{"type": "Barcode", "value": "012345678905"}]},
                                   place=place, versions={})
    discogs.barcodes = {"012345678905": [{"id": right, "title": "Vela Coast - Tidewater"}]}
    answer = find(album(known={"barcode": "0 12345 67890 5"}), discogs)
    assert answer["edition"]["release"]["id"] == right
    assert len(discogs.calls) == 2, "the search and the release"


def test_a_barcode_discogs_does_not_know_or_gives_another_album_changes_nothing():
    listing = [{"id": 600, "kind": "release", "main_release": None, "title": "Tidewater"}]
    for named in ([], [{"id": 700, "title": "Someone Else - Another Album"}]):
        discogs = Discogs({600: edition(600), 700: edition(700, OTHER)}, listing=listing)
        discogs.barcodes = {"12345678905": named}
        assert find(album(known={"barcode": "12345678905"}), discogs)["edition"]["release"]["id"] == 600
        assert ("release", 700) not in discogs.calls


def test_with_only_the_tracks_to_go_by_different_editions_are_read_until_one_is_exact():
    # Every pressing of six years lacks a song; the seventh year's, thirteenth in the list, has it.
    right, discogs = many_editions({}, place=6, versions={}, others=SONGS[:3])
    answer = find(album(), discogs)
    assert (answer["edition"]["release"]["id"], answer["edition"]["fit"]) == (right, "exact")
    assert len(discogs.calls) <= MAX_REQUESTS + 1


def test_an_edition_that_may_have_a_better_one_says_how_many_were_not_compared():
    _right, discogs = many_editions({}, place=48, versions={"year": "1980"}, others=SONGS[:3])
    answer = find(album(), discogs)
    read = sum(call[0] == "release" for call in discogs.calls)
    assert answer["state"] == "partial"
    assert {"key": "not_compared", "agrees": None, "text": f"{49 - read} other editions are not compared yet"} \
        in answer["edition"]["reasons"]
    certain = find(album(), Discogs({600: edition(600, master=9)}, listing=discogs.listing,
                                    versions={9: [{"id": 600, "format": "CD"}]}))
    assert "not_compared" not in {reason["key"] for reason in certain["edition"]["reasons"]}


def finish(local, discogs, **options):
    """Every step until the comparison ends: its answers."""
    answers = [find(local, discogs, **options)]
    while answers[-1]["left"]:
        assert len(answers) < 60, "a comparison ends"
        assert "searched" not in answers[-1], "nothing is said of what was compared until it ended"
        stored = json.loads(json.dumps(answers[-1]["left"]))  # As the stored row gives it back.
        before = len(discogs.calls)
        answers.append(find({**local, "resume": stored}, discogs, **options))
        assert len(discogs.calls) - before <= MAX_REQUESTS
    return answers


def test_an_edition_no_step_found_is_missing_only_once_all_of_them_were_compared():
    _right, discogs = many_editions({}, place=48, versions={"year": "1980"}, songs=SONGS[:3], others=SONGS[:3])
    answers = finish(album(), discogs)
    assert len(answers) > 2 and [answer["lacks"] for answer in answers] == [None] * (len(answers) - 1) + ["edition"]
    last = answers[-1]
    assert (last["state"], last["edition"]["fit"], last["searched"]["compared"]) == ("partial", "partial", 49)
    closest = last["searched"]["closest"]
    assert closest["id"] == last["edition"]["release"]["id"] == 600
    assert closest["differs"] == ["1 of your 4 tracks is not on it: Lantern Hill"]
    assert [(row["change"], row["position"], row["title"]) for row in closest["tracks"]] == [("absent", "4", "Lantern Hill")]
    assert closest["album_differs"] == [] and closest["fits"][:2] == ["3 of your 4 tracks", "Same artist"]
    assert closest["songs"] == {"agreeing": 3, "files": 4} == last["edition"]["reasons"][0]["songs"]
    assert all(other["songs"] == closest["songs"] for other in last["others"])
    assert "not_compared" not in {reason["key"] for reason in last["edition"]["reasons"]}
    assert len(last["others"]) == 4 and closest["id"] not in {other["id"] for other in last["others"]}
    read = [call[1] for call in discogs.calls if call[0] == "release" and call[1] != 600]
    assert sorted(read) == list(range(601, 649)), "each other edition is read once over all steps"


def test_a_closest_edition_discogs_removed_between_two_steps_leaves_the_album_on_discogs():
    _right, discogs = many_editions({}, place=48, versions={"year": "1980"}, songs=OTHER, others=OTHER)
    first = find(album(), discogs)
    stored, compared = first["left"], first["left"]["searched"]["compared"]
    discogs.releases = {}
    while (last := find({**album(), "resume": stored}, discogs))["left"]:
        stored = last["left"]
    assert (last["state"], last["lacks"]) == ("not_found", "edition") and last["unclear"]
    assert last["searched"]["closest"] is None and last["searched"]["compared"] == compared - 1


def test_the_right_edition_is_found_in_a_later_step_and_ends_the_comparison():
    right, discogs = many_editions({}, place=48, versions={"year": "1980"}, others=SONGS[:3])
    answers = finish(album(), discogs)
    assert len(answers) > 1 and (answers[-1]["state"], answers[-1]["edition"]["release"]["id"]) == ("matched", right)
    assert (answers[-1]["lacks"], answers[-1]["left"]) == (None, None) and "searched" not in answers[-1]


def test_versions_beyond_the_first_page_are_compared_too():
    versions = [{"id": 1000 + place, "format": "CD", "year": "1998"} for place in range(VERSIONS_PAGE + 20)]
    releases = {item["id"]: edition(item["id"], OTHER, master=9) for item in versions}
    listing = [{"id": 9, "kind": "master", "main_release": 1000, "title": "Tidewater"}]
    discogs = Discogs(releases, listing=listing, versions={9: versions})
    last = finish(album(), discogs)[-1]
    assert (last["state"], last["lacks"], last["searched"]["compared"]) == ("not_found", "edition", VERSIONS_PAGE + 20)
    assert ("versions", 9, 2) in discogs.calls
    releases[1000 + VERSIONS_PAGE + 19] = edition(1000 + VERSIONS_PAGE + 19, master=9)
    assert finish(album(), Discogs(releases, listing=listing, versions={9: versions}))[-1]["state"] == "matched"


def test_every_release_of_the_title_is_reached_whatever_named_it():
    listing = [{"id": 2000 + place, "kind": "release", "main_release": None, "title": "Tidewater"}
               for place in range(9)]
    listing += [{"id": 10 + place, "kind": "master", "main_release": 3000 + place * 10, "title": "Tidewater"}
                for place in range(4)]
    versions = {10 + place: [{"id": 3000 + place * 10 + each, "format": "CD"} for each in range(3)]
                for place in range(4)}
    found = [{"id": 4000 + place, "title": "Vela Coast - Tidewater"} for place in range(5)]
    ids = {item["id"] for item in listing if item["kind"] == "release"} | {item["id"] for item in found} | {
        version["id"] for listed in versions.values() for version in listed}
    masters = {version["id"]: master for master, listed in versions.items() for version in listed}
    releases = {release_id: edition(release_id, OTHER, master=masters.get(release_id)) for release_id in ids}
    last = finish(album(canonical_name="Vela Coast Band"), Discogs(releases, listing=listing, found=found,
                                                                   versions=versions))[-1]
    assert (last["lacks"], last["searched"]["compared"]) == ("edition", len(ids))


def test_files_that_only_lack_tracks_and_an_album_in_one_file_miss_no_edition():
    listing = [{"id": 600, "kind": "release", "main_release": None, "title": "Tidewater"}]
    fewer = find(album(SONGS[:3]), Discogs({600: edition(600)}, listing=listing))
    assert fewer["edition"] and (fewer["lacks"], fewer["left"]) == (None, None)
    whole = find(album([("Tidewater", 930)]), Discogs({600: edition(600)}, listing=listing))
    assert (whole["lacks"], whole["left"]) == (None, None) and whole["unclear"]


def stored(files, **extra):
    """An album as its statement reads it and the songs of its one copy, by title and length."""
    row = {"title": "Tidewater", "local_name": "Vela Coast", "corrected_title": None, "corrected_album_artist": None,
           "canonical_name": None, "release_mbid": None, "release_signals": None, "release_media": None,
           "matched_tracks": None, "known_release_ids": [], "searched_signature": None, "scorer_version": None,
           "asks": True, "known": None, **extra}
    return row, [{"id": number, "title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                 for number, (title, seconds) in enumerate(files, start=1)]


MEDIA = [{"position": 1, "tracks": [{"position": number, "title": title, "length": seconds * 1000}
                                    for number, (title, seconds) in enumerate(SONGS, start=1)]}]


@pytest.mark.parametrize("files", [[("Tidewater", 930)], [("Side A", 450), ("Side B", 480)]])
@pytest.mark.parametrize("songs", [{"release_mbid": "m", "release_media": MEDIA},
                                   {"matched_tracks": release()["tracks"], "known_release_ids": [600]}])
def test_an_album_in_one_file_or_a_few_is_compared_by_the_songs_inside(files, songs):
    row, held = stored(files, **songs)
    inside = _with_copy(row, held)
    assert [(track["title"], track["duration_seconds"], track["track_number"]) for track in inside["tracks"]] == [
        (title, seconds, number) for number, (title, seconds) in enumerate(SONGS, start=1)]
    listing = [{"id": 600, "kind": "release", "main_release": None, "title": "Tidewater"}]
    answer = find(inside, Discogs({600: edition(600)}, listing=listing))
    assert answer["edition"]["fit"] == "exact" and not answer.get("unclear")
    # A CUE sheet or a split lists the songs: they are read, not the release's.
    row, held = stored([(f"My {title}", seconds) for title, seconds in SONGS], **songs)
    assert _with_copy(row, held)["tracks"][0]["title"] == "My Harbour Lights"


def test_corrections_are_compared_unless_the_certain_discogs_release_is_what_they_come_from():
    def compared(**extra):
        row, held = stored([("harbor lites", 200)], corrected_title="Tidewater", corrected_album_artist="Vela Coast",
                           **{"title": "tide water", "local_name": "vela", "known_release_ids": [600], **extra})
        found = _with_copy(row, [{**held[0], "corrected_title": "Harbour Lights", "corrected_track_number": 1}])
        assert (found["search_title"], found["search_artist"]) == ("Tidewater", "Vela Coast")
        return found["title"], found["local_name"], found["tracks"][0]["title"]

    shown, tags = ("Tidewater", "Vela Coast", "Harbour Lights"), ("tide water", "vela", "harbor lites")
    assert compared(known_release_ids=[]) == shown
    assert compared(release_mbid="m", release_signals=["durations"]) == shown, "corrected from MusicBrainz"
    assert compared() == tags
    assert compared(release_mbid="m", release_signals=["musicbrainz_tracklist_malformed"]) == tags


def test_a_release_whose_title_only_resembles_the_albums_is_not_the_album():
    listing = [{"id": 600, "kind": "release", "main_release": None, "title": "Tidewater Live"}]
    answer = find(album(), Discogs({600: {**edition(600, OTHER), "title": "Tidewater Live"}}, listing=listing))
    assert answer["lacks"] == "album"
    assert answer["searched"]["seen"] == [], "its songs are not the album's"


def test_an_album_costs_a_bounded_number_of_requests_however_many_editions_there_are():
    asked = []
    for count in (3, 400):
        listing = [{"id": 1000 + index, "kind": "master", "main_release": 2000 + index, "title": "Tidewater"}
                   for index in range(count)]
        versions = {1000 + index: [{"id": 5000 + index * 500 + place, "format": "CD"} for place in range(count)]
                    for index in range(count)}
        discogs = Discogs({2000 + index: edition(2000 + index, OTHER) for index in range(count)}, listing=listing,
                          found=[{"id": 3000 + index, "title": "Vela Coast - Tidewater"} for index in range(count)],
                          versions=versions)
        find(album(), discogs)
        asked.append(len(discogs.calls))
    assert max(asked) <= MAX_REQUESTS + 1, "and one listing for the whole job"


@pytest.mark.parametrize("down", ["rate_limited", "invalid_response"])
def test_a_provider_that_does_not_answer_stops_the_comparison(down):
    with pytest.raises(ProviderPause) as pause:
        find(album(), Discogs(down=down))
    assert pause.value.classification == down


class Repository:
    def __init__(self, albums, waits=False):
        self.albums, self.recorded, self.finished, self.queued = albums, [], [], []
        self.waits, self.waiting, self.corrected = waits, [], False

    def claim_due_job(self, **_options):
        return {"id": 5, "attempt_count": 1, "local_artist_id": 3}

    def load_albums(self, *, limit, **_options):
        return self.albums[:limit], self.waits

    def record(self, **values):
        self.recorded.append(values)

    def finish(self, **values):
        self.finished.append(values)

    def enqueue(self, **values):
        self.queued.append(values)
        return 1

    def corrected_meanwhile(self, job_id):
        assert self.finished, "asked once the job has ended"
        return self.corrected

    def wait_for_copies(self, **values):
        self.waiting.append(values)


def process(repository, discogs):
    return DiscogsAlbumEditionsProcessor(repository=repository, discogs=discogs, now=lambda: NOW).process_next(
        worker_id="w")


def test_a_job_records_each_album_and_asks_for_the_artists_listing_once():
    discogs = Discogs({600: edition(600)}, listing=[
        {"id": 600, "kind": "release", "main_release": None, "title": "Tidewater"}])
    repository = Repository([album(discogs_artist_id=42)] * 3)
    result = process(repository, discogs)
    assert (result["state"], result["asked"], result["found"], result["local_artist_id"]) == ("succeeded", 3, 3, 3)
    assert len(repository.recorded) == 3 and discogs.calls.count(("listing", 42)) == 1
    assert repository.queued == [], "nothing is left to compare"
    repository.corrected = True
    process(repository, discogs)
    assert [item["local_artist_id"] for item in repository.queued] == [3], "corrected while the job ran"


def test_a_corrected_title_and_artist_are_searched_with_while_the_files_own_tags_are_compared():
    corrected = album(title="Untitled 3", local_name="Quiet Harbour", search_title="Tidewater",
                      search_artist="Vela Coast")
    discogs = Discogs({600: {**edition(600), "title": "Tidewater"}},
                      found=[{"id": 600, "title": "Vela Coast - Tidewater"}])
    answer = find(corrected, discogs)
    assert "“Tidewater” by Vela Coast" in answer["searched"]["asked"]
    assert answer["edition"] is None and answer["lacks"] == "album", "its own correction proves no release"
    shown = find(album(title="Tidewater", local_name="Vela Coast"), discogs)
    assert shown["edition"]["release"]["id"] == 600


def test_an_album_not_fully_compared_goes_on_in_another_job_also_without_an_artist():
    _right, discogs = many_editions({}, place=48, versions={"year": "1980"}, others=SONGS[:3])
    for target in ({"local_artist_id": 3}, {"local_album_id": 7}):
        repository = Repository([album(discogs_artist_id=42)])
        repository.claim_due_job = lambda target=target, **_options: {"id": 5, "attempt_count": 1, **target}
        process(repository, discogs)
        [queued] = repository.queued
        assert {key: queued[key] for key in target} == target and queued["reason"] == "discogs_editions_continue"


def test_a_large_discography_goes_on_in_another_job():
    repository = Repository([album(known_release_ids=[600])] * (MAX_ALBUMS_PER_JOB + 3))
    process(repository, Discogs({600: edition(600)}))
    assert len(repository.recorded) == MAX_ALBUMS_PER_JOB
    assert [item["local_artist_id"] for item in repository.queued] == [3]


def test_an_album_whose_copies_are_not_told_apart_yet_keeps_the_job_and_holds_no_other_album_back():
    for count, later in ((1, True), (MAX_ALBUMS_PER_JOB, False)):
        repository = Repository([album(known_release_ids=[600])] * count, waits=True)
        result = process(repository, Discogs({600: edition(600)}))
        assert (result["processed"], result["state"], len(repository.recorded)) == (True, "waiting", count)
        assert not repository.finished and not repository.queued, "the same job goes on"
        assert (repository.waiting[0]["retry_at"] > NOW) is later, "at once while more albums are left"


def test_an_outage_keeps_what_was_recorded_and_retries_the_rest_later():
    repository = Repository([album(known_release_ids=[600])])
    result = process(repository, Discogs(down="rate_limited"))
    assert (result["state"], result["classification"]) == ("retry_wait", "rate_limited")
    assert repository.recorded == [] and repository.finished[0]["retry_at"] > NOW


def test_one_release_discogs_cannot_serve_does_not_hold_back_the_other_albums():
    class Broken(Discogs):
        def release(self, release_id):
            return {"classification": "invalid_response"} if release_id == 666 else super().release(release_id)

    repository = Repository([album(known_release_ids=[666]), album(known_release_ids=[600])])
    result = process(repository, Broken({600: edition(600)}))
    assert len(repository.recorded) == 1 and result["state"] == "retry_wait"
    assert (result["found"], result["local_artist_id"]) == (1, 3), "what was found still names the artist"


BONUS = [("Night Ferry", 210), ("Breakwater", 190)]


def test_files_of_two_editions_are_the_one_edition_with_bonus_tracks_from_the_other():
    local = album(SONGS + BONUS)
    for place, track in enumerate(local["tracks"]):
        track["id"] = 100 + place
    listing = [{"id": release_id, "kind": "release", "main_release": None, "title": "Tidewater"}
               for release_id in (600, 601, 602)]
    releases = {600: edition(600), 601: edition(601, SONGS + BONUS[:1], year=2004),
                602: edition(602, SONGS[:3] + BONUS[1:])}
    answer = find(local, Discogs(releases, listing=listing))
    assert (answer["state"], answer["lacks"], answer["left"]) == ("matched", None, None)
    assert answer["edition"]["release"]["id"] == 601, "the edition that holds most of the files"
    assert answer["edition"]["bonus"] == [
        {"id": 602, "title": "Tidewater", "year": "1998", "tracks": [{"id": 105, "title": "Breakwater"}]}]
    assert "1 more track is a bonus track from another edition" in [
        reason["text"] for reason in answer["edition"]["reasons"]]
    # A file no edition holds stays a file Discogs has no edition for.
    alone = find(local, Discogs({600: edition(600), 601: releases[601]}, listing=listing[:2]))
    assert (alone["state"], alone["lacks"]) == ("partial", "edition") and "bonus" not in alone["edition"]


def test_bonus_tracks_are_found_on_an_edition_read_in_an_earlier_step():
    local = album(SONGS + BONUS)
    first = _Search(local, Discogs({601: edition(601, SONGS + BONUS[:1])}))
    first.consider(601)
    left = _answer_left(first)
    assert left["holders"] == [{"id": 601, "title": "Tidewater", "year": "1998", "unpaired": [5]}]
    later = find({**local, "resume": {**left, "tasks": [["release", 602, True]]}},
                 Discogs({601: edition(601, SONGS + BONUS[:1]), 602: edition(602, SONGS[:3] + BONUS[1:])}))
    assert later["state"] == "matched" and [item["id"] for item in later["edition"]["bonus"]] == [602]


def _answer_left(search):
    search.tasks = [["release", 602, True]]
    return json.loads(json.dumps(_answer(search)["left"]))


def test_an_album_whose_bonus_track_is_no_longer_one_of_its_songs_is_compared_again():
    row, held = stored(SONGS + BONUS)
    compared = _with_copy(row, held)
    answered = {**row, "searched_signature": compared["signature"], "scorer_version": SCORER_VERSION, "asks": False}
    bonus = [{"id": 602, "title": "Tidewater", "year": "1998", "tracks": [{"id": held[-1]["id"], "title": "Breakwater"}]}]
    assert not _with_copy({**answered, "bonus": bonus}, held)["due"]
    # A scan gave the same file a new row: the stored bonus names a track that is gone.
    rescanned = held[:-1] + [{**held[-1], "id": 99}]
    assert _with_copy({**answered, "bonus": bonus}, rescanned)["due"]
    assert not _with_copy(answered, rescanned)["due"], "without bonus tracks nothing names a track"


def test_an_older_scorers_answer_is_compared_again_without_counting_as_edited():
    row, held = stored(SONGS)
    compared = _with_copy(row, held)
    answered = {**row, "searched_signature": compared["signature"], "scorer_version": SCORER_VERSION, "asks": False}
    assert (_with_copy(answered, held)["due"], _with_copy(answered, held)["edited"]) == (False, False)
    older = _with_copy({**answered, "scorer_version": SCORER_VERSION - 1}, held)
    assert (older["due"], older["current"], older["edited"]) == (True, False, False), "its label stays until replaced"
    retitled = _with_copy(answered, [{**held[0], "title": "Another Song"}, *held[1:]])
    assert (retitled["due"], retitled["edited"]) == (True, True), "an edit takes the label back"


def test_album_details_places_bonus_tracks_under_one_heading_linking_their_edition():
    placed = [{"path": "a.flac", "section": "LOCAL EXTRAS", "local_extra": True},
              {"path": "b.flac", "edition_disc": {"number": 2, "title": ""}}]
    bonus = [{"path": "a.flac", "discogs_release_id": 602}, {"path": "b.flac", "discogs_release_id": 602},
             {"path": "c.flac", "discogs_release_id": 603}]
    named = [{"path": path, "section": "BONUS", "release_set": True, "edition_discogs_release_id": release_id}
             for path, release_id in (("a.flac", 602), ("c.flac", 603))]
    # MusicBrainz' own place for a file stands.
    assert with_bonus_tracks(placed, bonus, section="BONUS", released=False) == [placed[1], *named]
    # On an album matched to a MusicBrainz release, only the files that release leaves over are named.
    assert with_bonus_tracks(placed, bonus, section="BONUS", released=True) == [placed[1], named[0]]
    assert with_bonus_tracks(placed, None, section="BONUS", released=False) == placed
    info = edition_info({"state": "matched", "fit": "strong", "score": 80, "id": 601, "title": "Tidewater", "bonus": [
        {"id": 602, "title": "Tidewater", "year": "2004", "tracks": [{"id": 9, "title": "Night Ferry"}]}]})
    assert info["bonus"] == [{"id": 602, "title": "Tidewater", "year": "2004", "tracks": ["Night Ferry"]}]
    stored = {"state": "matched", "fit": "exact", "score": 90, "id": 601, "title": "Tidewater"}
    differs = {"state": "release", "exact": False}
    assert edition_info(stored, decision=differs)["note"] == "fits_better"
    assert edition_info({**stored, "bonus": info["bonus"] and [
        {"id": 602, "title": "Tidewater", "tracks": []}]}, decision=differs)["note"] is None


def test_a_regular_release_musicbrainz_links_is_no_edition_of_an_instrumental_album():
    discogs = Discogs({600: release()})
    linked = {**album(title="Tidewater (Instrumentals)"), "release_mbid": "mb", "discogs_artist_id": None}
    search = _Search(linked, discogs)
    search.consider(600, linked=True)
    assert search.editions == [] and search.compared == 1 and not search.fits()


class Kept:
    """A job of two albums of one master; keeps what is recorded."""

    def __init__(self):
        self.masters, self.answers, self.ended = [], [], []

    def claim_due_job(self, **_kwargs):
        return {"id": 1, "attempt_count": 0, "local_artist_id": 5}

    def load_albums(self, **_kwargs):
        return [{**album(id=number), "year_master_id": 77} for number in (1, 2)], False

    def record_master(self, master_id, year, *, observed_at):
        self.masters.append((master_id, year))

    def record(self, *, album, **_kwargs):
        self.answers.append(album["id"])

    def finish(self, *, state, **_kwargs):
        self.ended.append(state)

    def corrected_meanwhile(self, _job_id):
        return False


def test_a_masters_year_is_asked_for_once_and_an_unanswered_one_makes_the_job_wait():
    class Masters(Discogs):
        def master_year(self, master_id):
            return self._answer(("master", master_id), year=1998)

    kept, discogs = Kept(), Masters()
    assert DiscogsAlbumEditionsProcessor(repository=kept, discogs=discogs, now=lambda: NOW).process_next(
        worker_id="w")["state"] == "succeeded"
    assert kept.masters == [(77, 1998)] and kept.answers == [1, 2] and discogs.calls.count(("master", 77)) == 1
    kept = Kept()
    assert DiscogsAlbumEditionsProcessor(repository=kept, discogs=Masters(down="provider_unavailable"),
                                         now=lambda: NOW).process_next(worker_id="w")["state"] == "retry_wait"
    assert kept.masters == kept.answers == []


def test_a_masters_year_is_read_and_none_when_discogs_writes_zero():
    from music_app.services.discogs_metadata import DiscogsMetadataClient

    for written, year in ((1998, 1998), ("1998", 1998), (0, None), (None, None)):
        client = DiscogsMetadataClient(lambda path, _params: {"/masters/77": {"id": 77, "year": written}}[path])
        assert client.master_year(77) == {"classification": "complete", "year": year}


REORDERED = SONGS[1:] + SONGS[:1]


def test_a_reissue_in_another_order_is_not_the_edition_while_another_holds_the_files_in_their_order():
    # The version list names the reissue first; nothing but the tracks tells the two apart.
    reissue = edition(600, REORDERED, master=9, year=2026, country="Japan")
    own = edition(601, [(title, 0) for title, _seconds in SONGS], master=9, year=2013)
    listing = [{"id": 9, "kind": "master", "main_release": 600, "title": "Tidewater"}]
    versions = {9: [{"id": 600, "format": "CD"}, {"id": 601, "format": "CD"}]}
    answer = find(album(), Discogs({600: reissue, 601: own}, listing=listing, versions=versions))
    assert (answer["state"], answer["edition"]["release"]["id"]) == ("matched", 601)
    assert [other["id"] for other in answer["others"]] == [600]


def test_an_edition_in_another_order_does_not_end_the_comparison_and_is_the_edition_when_no_other_fits():
    reissue = edition(600, REORDERED, master=9)
    search = _Search(album(), Discogs({600: reissue}))
    search.consider(600)
    search.tasks = [["release", 601, True]]
    assert not search.own() and not search.fits(), "the versions left are still compared"
    left = json.loads(json.dumps(_answer(search)["left"]))
    assert left["tasks"] == [["release", 601, True]]
    later = find({**album(), "resume": left}, Discogs({600: reissue, 601: edition(601, OTHER)}))
    assert (later["state"], later["edition"]["release"]["id"], later["left"], later["lacks"]) == (
        "matched", 600, None, None)
    assert {"key": "order", "agrees": False, "text": "Its tracks are in another order"} in later["edition"]["reasons"]


def test_the_release_with_musicbrainz_barcode_is_the_edition_of_its_cd_though_it_adds_a_dvd():
    known = {"barcode": "12345678905", "country": "GB", "year": "2013", "formats": ["CD", "DVD-Video"]}
    own = {**on_media(identifiers=[{"type": "Barcode", "value": "12345678905"}], year=2013), "id": 601, "master_id": 9}
    discogs = Discogs({600: edition(600, REORDERED, master=9, year=2026, country="Japan"), 601: own},
                      listing=[{"id": 9, "kind": "master", "main_release": 600, "title": "Tidewater"}],
                      versions={9: [{"id": 600, "format": "CD"}, {"id": 601, "format": "CD"}]})
    discogs.barcodes = {"12345678905": [{"id": 601, "title": "Vela Coast - Tidewater"}]}
    answer = find(album(known=known), discogs)
    assert (answer["edition"]["release"]["id"], answer["edition"]["fit"], answer["edition"]["disc_position"]) == (
        601, "exact", 1)
    assert len(discogs.calls) == 2, "the barcode's release settles it"


def test_an_edition_that_holds_every_file_is_closer_than_one_in_their_order_that_lacks_one():
    # Both only partly fit: the box holds the four files among others, the short one lacks a file.
    box = edition(600, [("Iron", 100), *REORDERED, ("Copper", 90), ("Tin", 400), ("Zinc", 333)])
    short = edition(601, SONGS[:3])
    listing = [{"id": release_id, "kind": "release", "main_release": None, "title": "Tidewater"}
               for release_id in (600, 601)]
    answer = find(album(), Discogs({600: box, 601: short}, listing=listing))
    assert (answer["edition"]["release"]["id"], answer["lacks"], answer["left"]) == (600, None, None)


def test_nothing_is_matched_while_the_edition_found_may_not_be_the_files_own():
    # Two editions hold the files with tracks the files lack, a third with another edition's bonus track: none ends it.
    local = album(SONGS + BONUS)
    longer, bonus = edition(600, SONGS + BONUS + OTHER), {601: edition(601, SONGS + BONUS[:1]),
                                                           602: edition(602, SONGS[:3] + BONUS[1:])}
    for releases in ({600: longer}, bonus):
        search = _Search(local, Discogs(releases))
        for release_id in releases:
            search.consider(release_id)
        search.tasks = [["release", 603, True]]
        answer = _answer(search)
        assert not search.fits() and (answer["state"], answer["left"]["tasks"]) == ("partial", [["release", 603, True]])
        assert "bonus" not in answer["edition"]
        # The edition left is the files' own.
        resumed = {**local, "resume": json.loads(json.dumps(answer["left"]))}
        later = find(resumed, Discogs({**releases, 603: edition(603, SONGS + BONUS)}))
        assert (later["state"], later["edition"]["release"]["id"], later["edition"]["fit"]) == ("matched", 603, "exact")


def test_a_release_counted_by_its_own_credit_is_not_listed_as_another_artists():
    search = _Search(album(), TitleOnly({600: edition(600)}, found=[{"id": 600, "title": "Somebody Else - Tidewater"}]))
    _answer_after_title_search(search)
    assert search.compared == 1 and search.seen == {}


def _answer_after_title_search(search):
    from music_app.services.discogs_album_editions import _search_titles

    _search_titles(search)


def test_an_album_due_only_for_its_masters_year_is_not_compared_again():
    discogs, masters = Discogs({600: edition(600)}), []
    discogs.master_year = lambda master_id: {"classification": "complete", "year": 1998}
    repository = Repository([album(discogs_artist_id=42, year_master_id=9, year_only=True)])
    repository.record_master = lambda master_id, year, *, observed_at: masters.append((master_id, year))
    assert process(repository, discogs)["state"] == "succeeded"
    assert masters == [(9, 1998)] and (repository.recorded, discogs.calls) == ([], [])


def test_a_known_release_in_another_order_still_has_the_artists_page_read_for_the_files_own():
    reissue, own = edition(600, REORDERED), edition(601)
    listing = [{"id": 601, "kind": "release", "main_release": None, "title": "Tidewater"}]
    answer = find(album(known_release_ids=[600]), Discogs({600: reissue, 601: own}, listing=listing))
    assert (answer["state"], answer["edition"]["release"]["id"]) == ("matched", 601)


def test_an_edition_with_tracks_the_files_lack_ends_the_comparison_after_enough_other_editions():
    from music_app.services.discogs_album_editions import _ENOUGH_READ

    fuller = edition(600, [*SONGS, ("Hidden Song", 100), ("Another Hidden", 120)])
    search = _Search(album(), Discogs({600: fuller}))
    search.consider(600)
    assert search.editions[0]["fit"] == "partial" and search.editions[0]["holds_all"]
    search.tasks = [["release", 601, True]]
    assert not search.fits()
    search.read.update(range(1000, 1000 + _ENOUGH_READ))
    assert search.fits() and _answer(search)["left"] is None
    # Not beside a certain edition in another order: the files' own may still come.
    search.remaining = MAX_REQUESTS
    search.discogs.releases[602] = edition(602, REORDERED)
    search.consider(602)
    assert not search.fits() and _answer(search)["state"] == "partial"


def test_a_master_that_does_not_answer_holds_no_comparison_back_and_is_asked_once_a_job():
    discogs = Discogs({600: edition(600)}, listing=[{"id": 600, "kind": "release", "main_release": None,
                                                    "title": "Tidewater"}])
    asked = []

    def master_year(master_id):
        asked.append(master_id)
        return {"classification": "invalid_response"}

    discogs.master_year = master_year
    repository = Repository([album(discogs_artist_id=42, year_master_id=9), album(discogs_artist_id=42, year_master_id=9)])
    repository.record_master = lambda *_args, **_kwargs: pytest.fail("no year was read")
    assert process(repository, discogs)["state"] == "succeeded", "the year is asked for when the artist is queued again"
    assert asked == [9] and len(repository.recorded) == 2


def titled(release_id, title, songs=SONGS, **extra):
    return {**edition(release_id, songs, **extra), "title": title}


class SongsOnly(Discogs):
    """Finds releases by a song's title, never by the album's."""

    def search_releases(self, *, limit, **fields):
        answer = super().search_releases(limit=limit, **fields)
        return answer if "track" in fields else {**answer, "releases": []}


def test_an_album_discogs_titles_otherwise_is_found_by_one_of_its_songs():
    found = [{"id": 700, "title": "Vela Coast - Song Book"}, {"id": 600, "title": "Vela Coast - Tide Watter Tales"}]
    discogs = SongsOnly({600: titled(600, "Tide Watter Tales"), 700: titled(700, "Song Book", OTHER)}, found=found)
    answer = find(album(), discogs, artist=None)
    assert (answer["state"], answer["edition"]["release"]["id"], answer["edition"]["fit"]) == ("matched", 600, "exact")
    assert discogs.calls.count(("search", ("artist", "track"))) == 1, "the first song names it"
    # The same songs under another artist are no proof.
    stranger = titled(600, "Tide Watter Tales", artists=[{"id": 5, "name": "Someone Else"}])
    assert find(album(), SongsOnly({600: stranger}, found=found[1:]), artist=None)["lacks"] == "album"


def test_an_album_titled_in_another_language_is_found_on_the_artists_page_nearest_its_year_first():
    listing = [{"id": 700, "kind": "release", "main_release": None, "title": "Older", "year": "1971"},
               {"id": 701, "kind": "release", "main_release": None, "title": "Undated", "year": None},
               {"id": 9, "kind": "master", "main_release": 600, "title": "Дальний берег", "year": "1999"}]
    five = [*SONGS, ("Night Ferry", 215)]
    abroad = [(f"ЖЗЙ {letter}", seconds) for letter, (_title, seconds) in zip("АБВГД", five)]
    # Credited in its own script: the matched Discogs artist by id.
    own = titled(600, "Дальний берег", abroad, master=9, artists=[{"id": 42, "name": "Вела Берег"}])
    discogs = Discogs({600: own, 700: titled(700, "Older", OTHER), 701: titled(701, "Undated", OTHER)}, listing=listing)
    answer = find(album(five, discogs_artist_id=42), discogs)
    assert (answer["state"], answer["edition"]["release"]["id"], answer["lacks"]) == ("matched", 600, None)
    assert [call for call in discogs.calls if call[0] == "release"] == [("release", 600)]


def test_an_album_is_missing_only_once_the_artists_other_releases_were_compared_over_several_steps():
    listing = [{"id": 700 + place, "kind": "release", "main_release": None, "title": f"Other {place}",
                "year": str(1998 + place)} for place in range(30)]
    releases = {item["id"]: titled(item["id"], item["title"], OTHER) for item in listing}
    answers = finish(album(), Discogs(releases, listing=listing))
    assert [answer["lacks"] for answer in answers] == [None] * (len(answers) - 1) + ["album"] and len(answers) >= 3
    releases[729] = titled(729, "Far Shore")
    assert finish(album(), Discogs(releases, listing=listing))[-1]["edition"]["release"]["id"] == 729
    # However large the discography is, the releases read of it are bounded.
    many = Discogs({}, listing=[{**listing[0], "id": 1000 + place} for place in range(300)])
    assert finish(album(), many)[-1]["lacks"] == "album"
    assert sum(call[0] == "release" for call in many.calls) == 40


def test_the_same_songs_at_other_lengths_under_another_title_lead_to_the_edition_that_fits():
    listing = [{"id": 9, "kind": "master", "main_release": 600, "title": "Far Shore", "year": "1998"}]
    other = titled(600, "Far Shore", [(title, seconds + 40 * (-1) ** place) for place, (title, seconds) in enumerate(SONGS)],
                   master=9)
    versions = {9: [{"id": 600, "format": "CD"}, {"id": 601, "format": "CD"}]}
    discogs = Discogs({600: other, 601: titled(601, "Far Shore", master=9)}, listing=listing, versions=versions)
    assert finish(album(), discogs)[-1]["edition"]["release"]["id"] == 601
    alone = finish(album(), Discogs({600: other}, listing=listing, versions={9: versions[9][:1]}))[-1]
    assert (alone["lacks"], alone["searched"]["closest"]["id"]) == ("edition", 600), "Discogs has the album"


def test_a_certain_release_another_job_found_counts_however_discogs_titles_it():
    answer = find(album(known_release_ids=[600]), Discogs({600: titled(600, "Дальний берег")}))
    assert (answer["state"], answer["edition"]["release"]["id"]) == ("matched", 600)


def test_an_edition_without_the_karaoke_copies_does_not_end_the_comparison():
    copies = [(f"{title} (Instrumental)", seconds) for title, seconds in SONGS]
    listing = [{"id": release_id, "kind": "release", "main_release": None, "title": "Tidewater"} for release_id in (600, 601)]
    songs, both = edition(600), edition(601, SONGS + copies)
    alone = find(album(SONGS + copies), Discogs({600: songs}, listing=listing[:1]))
    assert (alone["state"], alone["lacks"], alone["edition"]["aside"]) == ("matched", None, 4)
    answer = find(album(SONGS + copies), Discogs({600: songs, 601: both}, listing=listing))
    assert (answer["edition"]["release"]["id"], answer["edition"]["aside"]) == (601, 0)
