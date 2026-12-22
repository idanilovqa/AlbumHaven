"""Release-group evidence from every edition of the group, not only the closest release.

The closest release by track count can carry other titles (an English edition of a Swedish
album) or count a DVD's tracks as audio; a single local disc can be one disc of a two-disc
edition. Hand-built groups; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_enrichment import _fetch_tracks
from music_app.services.musicbrainz_evidence import album_level

GROUP = "6b0e2f4c-1d3a-4c5e-8f70-000000000001"
CLOSEST = "6b0e2f4c-1d3a-4c5e-8f70-0000000000b1"
FITTING = "6b0e2f4c-1d3a-4c5e-8f70-0000000000b2"
BOX = "6b0e2f4c-1d3a-4c5e-8f70-0000000000b3"
TITLES = ["Vela Morning", "Harbour Lights", "Cedar Hall", "Lantern Field", "Quiet Water", "Amber Road"]
SECONDS = [241, 198, 305, 222, 267, 189]


def _local(titles=TITLES, seconds=SECONDS):
    return {"title": "Vela", "tracks": [{"title": title, "duration_seconds": length, "disc_number": 1,
                                         "track_number": number}
                                        for number, (title, length) in enumerate(zip(titles, seconds), start=1)]}


def _tracks(titles, seconds=SECONDS):
    return [{"position": number, "title": title, "length": length * 1000}
            for number, (title, length) in enumerate(zip(titles, seconds), start=1)]


class _Mirror:
    remaining = 100

    def __init__(self, closest, editions):
        self.closest, self.editions, self.calls = closest, editions, []

    def call(self, method, *args, **kwargs):
        self.calls.append(method)
        if method == "release_group_tracks":
            return self.closest if not kwargs.get("exclude") else {"classification": "not_found", "tracks": []}
        if method == "release_group_editions":
            return {"classification": "complete", "releases": self.editions}
        raise AssertionError(method)


def _evidence():
    return {"title": "exact", "group": {"id": GROUP}, "remote": {"first_release_date": "1972"},
            "signals": set(), "level": album_level("exact", set()), "release_id": None, "disc": None}


def test_when_the_closest_release_is_not_certain_every_edition_of_the_group_is_compared():
    english = [f"English {index}" for index in range(6)]
    closest = {"classification": "complete", "release_id": CLOSEST, "other_releases": True,
               "tracks": [{"title": track["title"], "length": track["length"]} for track in _tracks(english)]}
    editions = [{"id": CLOSEST, "media": [{"position": 1, "tracks": _tracks(english)}]},
                {"id": FITTING, "media": [{"position": 1, "tracks": _tracks(TITLES)}]}]
    evidence = _evidence()
    assert _fetch_tracks(evidence, _local(), _Mirror(closest, editions)) is True
    assert (evidence["release_id"], evidence["disc"]) == (FITTING, None)
    assert {"track_list", "track_count"} <= evidence["signals"]


def test_a_certain_closest_release_never_browses_the_group():
    closest = {"classification": "complete", "release_id": CLOSEST, "other_releases": True,
               "tracks": [{"title": track["title"], "length": track["length"]} for track in _tracks(TITLES)]}
    mirror = _Mirror(closest, [])
    evidence = _evidence()
    assert _fetch_tracks(evidence, _local(), mirror) is True
    assert evidence["release_id"] == CLOSEST and "release_group_editions" not in mirror.calls


def test_a_single_local_disc_is_compared_with_each_disc_of_a_multi_disc_edition():
    other = [f"Other {index}" for index in range(6)]
    closest = {"classification": "complete", "release_id": BOX, "other_releases": False,
               "tracks": [{"title": track["title"], "length": track["length"]} for track in _tracks(other + TITLES)]}
    editions = [{"id": BOX, "media": [{"position": 1, "tracks": _tracks(other)},
                                      {"position": 2, "tracks": _tracks(TITLES)}]}]
    evidence = _evidence()
    assert _fetch_tracks(evidence, _local(), _Mirror(closest, editions)) is True
    assert (evidence["release_id"], evidence["disc"]) == (BOX, 2)
    # The negative: an edition whose tracks differ is never taken.
    editions = [{"id": BOX, "media": [{"position": 1, "tracks": _tracks(other)},
                                      {"position": 2, "tracks": _tracks(other)}]}]
    evidence = _evidence()
    _fetch_tracks(evidence, _local(), _Mirror(closest, editions))
    assert evidence["release_id"] == BOX and evidence["disc"] is None
    assert not {"track_list", "track_count"} <= evidence["signals"]


def test_the_closest_release_counts_audio_media_only():
    browsed = [{"id": FITTING, "date": "2014", "status": "Official",
                "media": [{"format": "CD", "track-count": 12}, {"format": "DVD-Video", "track-count": 15}]},
               {"id": CLOSEST, "date": "2014", "status": "Official", "media": [{"format": "Digital Media", "track-count": 10}]}]

    def get_json(url, _agent):
        if "/release?" in url:
            return {"releases": browsed}, {}
        return {"media": [{"format": "CD", "tracks": [{"title": "Vela", "length": 200000}]}]}, {}

    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    assert client.release_group_tracks(GROUP, track_count=12)["release_id"] == FITTING


# Local copies ------------------------------------------------------------------------------

def _copy_album(first, second):
    return {"title": "Vela", "tracks": first + second}


def test_an_untagged_copy_of_disc_1_is_a_copy_and_copy_titles_may_differ_by_a_guest_or_a_spelling():
    from music_app.services.musicbrainz_release_identity import fold_copies

    tagged = _local()["tracks"]
    untagged = [{**track, "disc_number": None} for track in tagged]
    untagged[1]["title"] = "Harbour Lights (feat. Amberline)"
    untagged[3]["title"] = "Lantern Feild"
    untagged[3]["duration_seconds"] += 4
    folded = fold_copies(_copy_album(tagged, untagged))
    assert len(folded["tracks"]) == 6 and len(folded["copies"]) == 6


def test_copies_of_another_part_or_past_5_seconds_are_never_folded():
    from music_app.services.musicbrainz_release_identity import fold_copies

    tagged = [{**track, "title": f"Vela Suite Part {number}"} for number, track in enumerate(_local()["tracks"], 1)]
    other_part = [dict(track) for track in tagged]
    other_part[0]["title"] = "Vela Suite Part 3"
    assert len(fold_copies(_copy_album(tagged, other_part))["tracks"]) == 12
    longer = [{**track, "duration_seconds": track["duration_seconds"] + 9} for track in tagged]
    assert len(fold_copies(_copy_album(tagged, longer))["tracks"]) == 12


# Album signals beyond equal tracklists ---------------------------------------------------------

def _signals(local, titles, seconds=SECONDS):
    from music_app.services.musicbrainz_evidence import album_signals

    return album_signals(local, {"tracks": [{"title": title, "length": length * 1000}
                                            for title, length in zip(titles, seconds)]})


def test_an_edition_with_extra_local_tracks_in_order_is_certain_and_the_extras_stay_local():
    local = _local(TITLES[:3] + ["Bonus Alpha"] + TITLES[3:] + ["Bonus Beta"], SECONDS[:3] + [150] + SECONDS[3:] + [160])
    signals = _signals(local, TITLES)
    assert {"superset", "track_list", "durations"} <= signals
    # The negative: the edition's songs out of order are not this album.
    swapped = _local([TITLES[1], TITLES[0], *TITLES[2:], "Bonus Alpha", "Bonus Beta"],
                     [SECONDS[1], SECONDS[0], *SECONDS[2:], 150, 160])
    assert "superset" not in _signals(swapped, TITLES)
    # A single of three of the album's songs is not the album: an edition holds at least half of it.
    assert "superset" not in _signals(local, TITLES[:3], SECONDS[:3])


def test_most_of_an_edition_in_order_is_an_incomplete_copy_of_it():
    titles = [*TITLES, "Night Ferry", "Last Lantern", "Cedar Coda", "Amber Reprise"]
    seconds = [*SECONDS, 201, 233, 178, 144]
    local = _local([titles[index] for index in (0, 1, 2, 3, 5, 6, 7, 8)], [seconds[index] for index in (0, 1, 2, 3, 5, 6, 7, 8)])
    assert "incomplete" in _signals(local, titles, seconds) and "partial_copy" not in _signals(local, titles, seconds)
    # Under 80 % of the edition, out of its own places, it is a partial copy.
    local = _local(titles[4:], seconds[4:])
    assert {"incomplete", "partial_copy"} <= _signals(local, titles, seconds)


def test_wider_title_forms_count_only_where_every_position_fits_within_3_seconds():
    local = _local(["Project Blue: a. Vela Morning", "The Harbour Lights", "Cedar Hall (feat. Amberline)",
                    "Lantern Fields", "Elements I - Quiet Water", "Amber Road"])
    assert "track_list" in _signals(local, TITLES)
    # A title inside the other with its own length counts on its own (matcher 12), so every length is off here.
    longer = _local([track["title"] for track in local["tracks"]], [length + 9 for length in SECONDS])
    assert "track_list" not in _signals(longer, TITLES)


def test_placeholder_or_other_script_titles_are_decided_by_every_length_alone():
    untitled = _local([f"Track {number:02d}" for number in range(1, 7)])
    assert {"track_list", "lengths_only"} <= _signals(untitled, TITLES)
    cyrillic = _local(["Утро", "Огни гавани", "Кедровый зал", "Поле фонарей", "Тихая вода", "Янтарная дорога"])
    assert "lengths_only" in _signals(cyrillic, TITLES)
    # A length 4 s off, or fewer than four tracks, decides nothing.
    off = _local([f"Track {number:02d}" for number in range(1, 7)], [*SECONDS[:5], SECONDS[5] + 4])
    assert "lengths_only" not in _signals(off, TITLES)
    three = _local([f"Track {number:02d}" for number in range(1, 4)], SECONDS[:3])
    assert "lengths_only" not in _signals(three, TITLES[:3], SECONDS[:3])
    # Usable names in the same script still lead: other songs are never decided by length.
    assert "lengths_only" not in _signals(_local([f"Other {n}" for n in range(6)]), TITLES)


# Another same-titled release group ----------------------------------------------------------

def test_when_no_edition_of_the_group_is_certain_another_same_titled_group_is_compared():
    other_group, soundtrack = "6b0e2f4c-1d3a-4c5e-8f70-000000000002", "6b0e2f4c-1d3a-4c5e-8f70-0000000000b4"
    english = [f"English {index}" for index in range(6)]
    closest = {"classification": "complete", "release_id": CLOSEST, "other_releases": False,
               "tracks": [{"title": track["title"], "length": track["length"]} for track in _tracks(english)]}

    class Mirror(_Mirror):
        def call(self, method, *args, **kwargs):
            if method == "release_group_editions" and args[0] == other_group:
                self.calls.append(method)
                return {"classification": "complete", "releases": [
                    {"id": soundtrack, "media": [{"position": 1, "tracks": _tracks(TITLES)}]}]}
            return super().call(method, *args, **kwargs)

    evidence = {**_evidence(), "alternatives": [({"id": other_group, "title": "Vela: Original Soundtrack"}, "partial")]}
    assert _fetch_tracks(evidence, _local(), Mirror(closest, [{"id": CLOSEST, "media": [
        {"position": 1, "tracks": _tracks(english)}]}])) is True
    assert (evidence["group"]["id"], evidence["release_id"], evidence["title"]) == (other_group, soundtrack, "partial")


# Album title forms ---------------------------------------------------------------------------

def test_a_soundtrack_descriptor_a_volume_spelling_a_leading_article_or_a_disc_prefix_is_no_title_difference():
    from music_app.services.musicbrainz_evidence import title_agreement

    assert title_agreement("Harbour Town - Music From the Motion Picture - Vol. 2", "Harbour Town, Volume 2") == "exact"
    assert title_agreement("Vela no Basho Original Soundtrack", "Vela no Basho") == "exact"
    assert title_agreement("Lady In Amber", "The Lady in Amber") == "exact"
    assert title_agreement("CD 2 - Live at the Harbour", "Live at the Harbour") == "exact"
    # An article never leaves a letter or two standing for the title.
    assert title_agreement("A-Z", "Z") != "exact"
    # Another volume stays another album.
    assert title_agreement("Harbour Town - Music From the Motion Picture - Vol. 2", "Harbour Town, Volume 3") is None


def test_the_video_side_of_a_hybrid_disc_is_no_audio_medium():
    from music_app.services.musicbrainz_client import _is_audio_medium

    assert not _is_audio_medium({"format": "DVDplus (DVD-Video side)", "track-count": 13})
    assert _is_audio_medium({"format": "DVDplus (CD side)", "track-count": 12})
    assert not _is_audio_medium({"format": "DualDisc (DVD-Video side)", "track-count": 4})


def test_an_edition_matching_the_files_exactly_outranks_an_original_year_edition_with_a_bonus_track():
    # The original year breaks ties between editions that fit the files equally well; an edition
    # with a track no file holds fits worse than one that lists exactly the files.
    from music_app.services.musicbrainz_release_identity import preferred_release

    original = {"id": CLOSEST, "date": "1972-03-01", "title": "Vela",
                "media": [{"position": 1, "tracks": _tracks(TITLES + ["Bonus Hour"], SECONDS + [300])}]}
    exact = {"id": FITTING, "date": "1975-05-02", "title": "Vela",
             "media": [{"position": 1, "tracks": _tracks(TITLES)}]}
    album = _local()
    assert preferred_release(album, original, [original, exact], ("", ""), original_year=1972) == exact
    assert preferred_release(album, exact, [original, exact], ("", ""), original_year=1972) is None
    # Fitting equally well, the original year still comes first.
    reissue = {**exact, "id": BOX, "date": "1975-05-02"}
    first = {**exact, "date": "1972-03-01"}
    assert preferred_release(album, reissue, [reissue, first], ("", ""), original_year=1972) == first


def test_one_folder_numbered_across_two_discs_is_in_place_on_the_two_disc_edition():
    # Files numbered 1-6 in one folder hold a two-disc edition's 3 + 3 tracks in their own order,
    # as much as a one-medium edition's 6: the original year then decides.
    from music_app.services.musicbrainz_release_identity import preferred_release

    digital = {"id": CLOSEST, "title": "Vela", "media": [{"position": 1, "tracks": _tracks(TITLES)}]}
    two_discs = {"id": FITTING, "date": "1972-03-01", "title": "Vela",
                 "media": [{"position": 1, "tracks": _tracks(TITLES[:3], SECONDS[:3])},
                           {"position": 2, "tracks": _tracks(TITLES[3:], SECONDS[3:])}]}
    album = {**_local(), "tracks": [{**track, "disc_number": None} for track in _local()["tracks"]]}
    assert preferred_release(album, digital, [digital, two_discs], ("", ""), original_year=1972) == two_discs


def test_the_albums_own_group_keeps_its_every_edition_search_after_a_joined_group_ranks_higher():
    """The album's own group's closest release titles its songs in another script; a joined group
    ("Night Lights / Vela", two albums in one) holds them all in order among its other songs and ranks
    higher. Every edition of the album's own group is still compared, and its edition with these
    titles decides."""
    translated = [f"Песня номер {index} = Distant Song {index}" for index in range(1, 7)]
    joined = "6b0e2f4c-1d3a-4c5e-8f70-000000000002"
    joined_release = "6b0e2f4c-1d3a-4c5e-8f70-0000000000c1"
    groups = {
        # A vinyl pressing a few seconds off on every side.
        GROUP: [{"id": CLOSEST, "media": [{"position": 1, "tracks": _tracks(
            translated, [seconds + (4 if index % 2 else -5) for index, seconds in enumerate(SECONDS)])}]},
                {"id": FITTING, "media": [{"position": 1, "tracks": _tracks(TITLES)}]}],
        joined: [{"id": joined_release, "media": [{"position": 1, "tracks": _tracks(
            ["Night One", "Night Two", *TITLES], [200, 210, *SECONDS])}]}],
    }

    class GroupsMirror:
        remaining = 100

        def call(self, method, group_id, **kwargs):
            editions = groups[group_id]
            if method == "release_group_editions":
                return {"classification": "complete", "releases": editions}
            assert method == "release_group_tracks", method
            first = editions[0]
            if kwargs.get("exclude"):
                return {"classification": "not_found", "tracks": []}
            return {"classification": "complete", "release_id": first["id"], "other_releases": False,
                    "tracks": [{"title": track["title"], "length": track["length"]}
                               for track in first["media"][0]["tracks"]]}

    evidence = {**_evidence(), "alternatives": [({"id": joined, "title": "Night Lights / Vela",
                                                  "first_release_date": "1995"}, "partial")]}
    assert _fetch_tracks(evidence, {**_local(), "year": 1972}, GroupsMirror()) is True
    assert (evidence["group"]["id"], evidence["release_id"]) == (GROUP, FITTING)
    assert {"track_list", "track_count"} <= evidence["signals"]


def test_lengths_that_agree_only_at_another_speed_never_outrank_the_dated_edition():
    # Two editions with the album's titles and count: an undated one whose lengths all fit at one other speed,
    # and a dated one whose lengths fit at no single speed. Neither lists the files' lengths, so they fit
    # equally and the dated (earliest) edition wins.
    from music_app.services.musicbrainz_release_identity import preferred_release

    album = _local(seconds=[round(length * 1.02, 1) for length in SECONDS])
    undated = {"id": CLOSEST, "date": "", "title": "Vela", "media": [{"position": 1, "tracks": _tracks(TITLES)}]}
    dated = {"id": FITTING, "date": "2003-07-01", "title": "Vela",
             "media": [{"position": 1, "tracks": _tracks(TITLES, [241, 202, 305, 226, 267, 189])}]}
    assert preferred_release(album, undated, [undated, dated], ("", "")) == dated
    assert preferred_release(album, dated, [undated, dated], ("", "")) is None


def test_a_releases_video_disc_never_costs_it_the_exact_listing():
    # The release first chosen comes from its tracklist, video media included; the group's editions
    # come from the browse, audio media only. A one-item DVD beside the CD is no track the files miss:
    # the original-year edition with the album's title keeps the album against an undated or
    # other-titled edition listing the same songs.
    from music_app.services.musicbrainz_release_identity import preferred_release

    cd = {"position": 1, "format": "CD", "tracks": _tracks(TITLES)}
    chosen = {"id": CLOSEST, "date": "1972-03-01", "title": "Vela",
              "media": [cd, {"position": 2, "format": "DVD-Video", "tracks": [{"position": 1, "title": "Vela Land"}]}]}
    browsed = {**chosen, "media": [cd]}
    undated = {"id": FITTING, "title": "Velarama", "media": [{"position": 1, "tracks": _tracks(TITLES)}]}
    retitled = {"id": BOX, "date": "1972-03-01", "title": "Wela", "media": [{"position": 1, "tracks": _tracks(TITLES)}]}
    album = _local()
    assert preferred_release(album, chosen, [browsed, undated, retitled], ("", ""), original_year=1972) is None


def _fit_editions():
    # A later reissue whose lengths fit the files, and the original-year edition timed several seconds off
    # on every track (another mastering): the files are the reissue.
    closer = {"id": FITTING, "date": "2002-06-01", "title": "Vela", "media": [{"position": 1, "tracks": _tracks(TITLES)}]}
    original = {"id": CLOSEST, "date": "1972-03-01", "title": "Vela",
                "media": [{"position": 1, "tracks": _tracks(TITLES, [s + 8 for s in SECONDS])}]}
    return closer, original


def test_lengths_that_fit_outrank_an_original_year_edition_timed_otherwise():
    from music_app.services.musicbrainz_release_identity import preferred_release

    closer, original = _fit_editions()
    album = _local()
    assert preferred_release(album, original, [original, closer], ("", ""), original_year=1972) == closer
    assert preferred_release(album, closer, [original, closer], ("", ""), original_year=1972) is None


def test_an_original_year_edition_listing_no_lengths_never_beats_one_whose_lengths_fit():
    from music_app.services.musicbrainz_release_identity import preferred_release

    closer, _ = _fit_editions()
    unknown = {"id": CLOSEST, "date": "1972", "title": "Vela",
               "media": [{"position": 1, "tracks": [{**track, "length": None} for track in _tracks(TITLES)]}]}
    album = _local()
    assert preferred_release(album, unknown, [unknown, closer], ("", ""), original_year=1972) == closer
    assert preferred_release(album, closer, [unknown, closer], ("", ""), original_year=1972) is None


def test_a_later_edition_chosen_on_fit_still_shows_the_groups_original_year():
    from datetime import datetime, timezone

    from music_app.services import musicbrainz_release_identity_postgres as storage
    from music_app.services.musicbrainz_release_identity import preferred_release

    closer, original = _fit_editions()
    chosen = preferred_release(_local(), original, [original, closer], ("", ""), original_year=1972)
    groups = {GROUP: {"id": GROUP, "first_release_date": "1972-03-01"}}
    album = {"local_album_id": 900341, "local_title": "Vela", "local_year": 2002, "state": "release",
             "release_group_mbid": GROUP, "release_mbid": chosen["id"]}
    row = storage._album_row(album, groups, {chosen["id"]: chosen}, datetime(2026, 12, 21, tzinfo=timezone.utc))
    assert (row["original_year"], row["edition_year"], row["edition_kind"]) == (1972, None, None)


def _timed(edition_id, date, offsets, titles=TITLES, seconds=SECONDS):
    return {"id": edition_id, "date": date, "title": "Vela", "media": [{"position": 1, "tracks": [
        {**track, "length": None if offset is None else track["length"] + offset * 1000}
        for track, offset in zip(_tracks(titles, seconds), offsets)]}]}


def test_more_files_within_3_s_outrank_an_edition_whose_lengths_agree_less_closely():
    # Long tracks: the original-year edition has five files to the second and one track 22 s off; a
    # reissue's lengths agree (within 1 % of each long track), every one 4.5 s off: the files are the original's.
    from music_app.services.musicbrainz_release_identity import preferred_release

    seconds = [610, 540, 720, 480, 655, 590]
    original = _timed(CLOSEST, "1972-03-01", [0, 0, 0, 0, 0, 22], seconds=seconds)
    reissue = _timed(FITTING, "2003", [4.5] * 6, seconds=seconds)
    album = _local(seconds=seconds)
    assert preferred_release(album, reissue, [reissue, original], ("", ""), original_year=1972) == original
    assert preferred_release(album, original, [reissue, original], ("", ""), original_year=1972) is None


def test_every_file_within_3_s_outranks_an_original_year_edition_with_one_file_off():
    from music_app.services.musicbrainz_release_identity import preferred_release

    original, undated = _timed(CLOSEST, "1972-03-01", [0, 0, 0, 0, 0, 5]), _timed(FITTING, "", [1] * 6)
    album = _local()
    assert preferred_release(album, original, [original, undated], ("", ""), original_year=1972) == undated


def test_a_track_listing_no_length_is_no_evidence_against_the_edition():
    # Ten tracks: the original lists nine lengths, all to the second, and none for one track; a reissue
    # lists every length, two of them 5 s off: nine files within 3 s against eight.
    from music_app.services.musicbrainz_release_identity import preferred_release

    titles = [f"{word} Song" for word in ("Rain", "Kiln", "Moth", "Dune", "Fern", "Gale", "Husk", "Isle", "Jade", "Knot")]
    seconds = [200 + 13 * n for n in range(10)]
    original = _timed(CLOSEST, "1972-03-01", [0, 0, None, 0, 0, 0, 0, 0, 0, 0], titles, seconds)
    reissue = _timed(FITTING, "2002-06-01", [0, 5, 0, 0, 5, 0, 0, 0, 0, 0], titles, seconds)
    album = _local(titles, seconds)
    assert preferred_release(album, reissue, [reissue, original], ("", ""), original_year=1972) == original


def test_among_equal_fits_the_closer_median_then_the_original_year_decides():
    from music_app.services.musicbrainz_release_identity import preferred_release

    album = _local()
    close, closer = _timed(CLOSEST, "1972-03-01", [2.4] * 6), _timed(FITTING, "2002-06-01", [1] * 6)
    assert preferred_release(album, close, [close, closer], ("", ""), original_year=1972) == closer
    original, reissue = _timed(CLOSEST, "1972-03-01", [1] * 6), _timed(FITTING, "2002-06-01", [1] * 6)
    assert preferred_release(album, reissue, [reissue, original], ("", ""), original_year=1972) == original


def test_medians_within_a_second_of_the_best_fit_alike_and_the_original_year_decides():
    # Rounding and rip differences move a median by tenths of a second: no reason for a reissue.
    from music_app.services.musicbrainz_release_identity import preferred_release

    album = _local()
    original, reissue = _timed(CLOSEST, "1972-03-01", [1] * 6), _timed(FITTING, "2026-06-01", [0] * 6)
    for first in (original, reissue):
        chosen = preferred_release(album, first, [reissue, original], ("", ""), original_year=1972) or first
        assert chosen == original
    # Measured from the best edition: 0 and 0.9 s fit alike, 1.8 s does not, though it is near the second.
    middle, far = _timed(BOX, "1980", [0.9] * 6), _timed(CLOSEST, "1972-03-01", [1.8] * 6)
    for editions in ([far, middle, reissue], [reissue, middle, far], [middle, far, reissue]):
        assert (preferred_release(album, far, editions, ("", ""), original_year=1972) or far) == middle
    # More files within 3 s still come first, however near the medians.
    fewer = _timed(CLOSEST, "1972-03-01", [0, 0, 0, 0, 0, 5])
    assert preferred_release(album, fewer, [fewer, middle], ("", ""), original_year=1972) == middle


def test_a_year_only_date_and_a_full_date_of_that_year_are_alike_early():
    # "2007" is no later than "2007-12-04": the release first chosen keeps it; an earlier year still wins.
    from music_app.services.musicbrainz_release_identity import preferred_release

    album = _local()
    year_only, dated = _timed(CLOSEST, "2007", [1] * 6), _timed(FITTING, "2007-12-04", [1] * 6)
    assert preferred_release(album, year_only, [dated, year_only], ("", "")) is None
    assert preferred_release(album, dated, [dated, year_only], ("", "")) is None
    earlier = _timed(BOX, "2006", [1] * 6)
    assert preferred_release(album, dated, [dated, earlier], ("", "")) == earlier
