"""Discogs-only albums: a Discogs release is compared on the same path as a
MusicBrainz one, and every proposal names Discogs as its source."""
from __future__ import annotations

import pytest

from music_app.services.discogs_correction_source import discogs_remote
from music_app.services.musicbrainz_correction_kinds import compare_album

RELEASE = {
    "id": 4401, "title": "Fixture Harbour", "release_year": "1999",
    "artists": [{"id": 11, "name": "Robin Example (2)", "anv": None, "join": "&"},
                {"id": 12, "name": "Fixture Strings", "anv": "The Strings", "join": ""}],
    "tracks": [
        {"position": "1-1", "disc": 1, "title": "Sail Out", "length": 200000, "artists": [], "section": None},
        {"position": "1-2", "disc": 1, "title": "Low Tide", "length": 180000,
         "artists": [{"id": 13, "name": "Casey Sample", "anv": None, "join": ""}], "section": None},
        {"position": "2-1", "disc": 2, "title": "Harbour Lights", "length": 240000, "artists": [], "section": None},
    ],
}


def test_a_discogs_release_takes_the_comparers_own_shape():
    remote = discogs_remote(RELEASE)

    assert remote["source"] == "discogs"
    assert remote["release_title"] == "Fixture Harbour"
    # Discogs's "(2)" is no part of a name; its join phrases gain their spaces; a name variation is the credit.
    assert remote["release_credit_parts"] == [
        {"name": "Robin Example", "artist_name": "Robin Example", "join_phrase": " & ", "discogs_artist_id": 11},
        {"name": "The Strings", "artist_name": "Fixture Strings", "join_phrase": "", "discogs_artist_id": 12}]
    assert remote["release_credit"] == "Robin Example & The Strings"
    assert [(medium["position"], [(track["position"], track["title"]) for track in medium["tracks"]])
            for medium in remote["media"]] == [(1, [(1, "Sail Out"), (2, "Low Tide")]), (2, [(1, "Harbour Lights")])]
    # A track credits its own artists, else the release's.
    assert [part["name"] for part in remote["media"][0]["tracks"][1]["artist_credit"]] == ["Casey Sample"]
    assert [part["name"] for part in remote["media"][0]["tracks"][0]["artist_credit"]] == ["Robin Example", "The Strings"]


def test_a_discogs_comparison_proposes_like_musicbrainz_and_names_its_source():
    # Every song pairs and agrees on title and length: the album is certainly this release, so its title applies.
    album = {**discogs_remote(RELEASE), "title": "fixture harbour", "artist_name": "Robin Example & The Strings",
             "pairing": {"match_quality": "order_exact", "pairing": {}},
             "tracks": [{"disc_number": 1, "track_number": 1, "title": "sail out", "duration_seconds": 200,
                         "artist": "Robin Example & The Strings"},
                        {"disc_number": 1, "track_number": 2, "title": "Low Tide", "duration_seconds": 180,
                         "artist": "Casey Sample"},
                        {"disc_number": 2, "track_number": 1, "title": "Harbour Lights", "duration_seconds": 240,
                         "artist": "Robin Example & The Strings"}]}

    result = compare_album(album)

    assert [(row["field"], row["proposed_value"], row["mode"], row["source"]) for row in result["rows"]] == [
        ("album", "Fixture Harbour", "auto", "discogs"), ("title", "Sail Out", "auto", "discogs")]


def test_discogs_various_is_proposed_as_various_artists_and_the_songs_keep_their_artists():
    release = {**RELEASE, "artists": [{"id": 194, "name": "Various", "anv": "V/A", "join": ""}],
               "tracks": RELEASE["tracks"][:1]}
    album = {**discogs_remote(release), "title": "Fixture Harbour", "artist_name": "Robin Example",
             "pairing": {"match_quality": "order_exact", "pairing": {}},
             "tracks": [{"disc_number": 1, "track_number": 1, "title": "Sail Out", "duration_seconds": 200,
                         "artist": "Robin Example"}]}
    assert album["release_credit"] == "Various Artists"
    assert [(row["field"], row["proposed_value"]) for row in compare_album(album)["rows"]] == [
        ("album_artist", "Various Artists")]
    assert not compare_album({**album, "artist_name": "Various Artists"})["rows"]


def test_a_musicbrainz_comparison_names_musicbrainz():
    album = {"title": "Album", "artist_name": "Band", "release_title": "ALBUM", "release_credit": "Band",
             "media": [], "tracks": []}

    assert {row["source"] for row in compare_album(album)["rows"]} == {"musicbrainz"}


def _modes(album):
    result = compare_album(album)
    return result["review_whole"], [(row["field"], row["kind"], row["mode"]) for row in result["rows"]]


def _compared(local, remote, source):
    album = {"title": "Fixture Harbour", "artist_name": "Fixture Band", "release_title": "Fixture Harbour",
             "release_credit": "Fixture Band", "pairing": {"match_quality": "order_exact", "pairing": {}},
             "media": [{"position": 1, "tracks": [{"position": index, "title": title,
                                                   "artist_credit": [{"name": "Fixture Band"}]}
                                                  for index, title in enumerate(remote, start=1)]}],
             "tracks": [{"disc_number": 1, "track_number": index, "title": title, "artist": "Fixture Band"}
                        for index, title in enumerate(local, start=1)]}
    return album if source == "musicbrainz" else {**album, "source": source}


def test_a_discogs_release_applies_and_holds_back_exactly_as_a_musicbrainz_one():
    """Discogs stands in for MusicBrainz: a typo applies by itself, a new title waits, and an album
    whose titles mostly change waits whole, whichever provider the release came from."""
    ordinary = (["sail out", "Low Tide", "Old Name"] + [f"Song {n}" for n in range(1, 8)],
                ["Sail Out", "Low Tide", "Completely Different"] + [f"Song {n}" for n in range(1, 8)])
    half_changed = (["the painted ones", "The Window", "Lanterns Of The River", "Row Row Row"],
                    ["The Painted Ones", "Only at First Light", "The Sailor", "Row Row Row"])
    for local, remote in (ordinary, half_changed):
        assert _modes(_compared(local, remote, "discogs")) == _modes(_compared(local, remote, "musicbrainz"))
    assert _modes(_compared(*ordinary, "discogs")) == (False, [("title", "case", "auto"), ("title", "track_title", "review")])
    assert _modes(_compared(*half_changed, "discogs"))[0] is True


def _stored_discogs_row(local, remote, remote_seconds):
    """One Discogs-only album as the compare query returns it: no MusicBrainz decision, so no stored pairing."""
    return {"state": None, "discogs_release_id": 4402, "discogs_title": "Fixture Harbour",
            "discogs_artists": [{"id": 11, "name": "Fixture Band", "anv": None, "join": ""}],
            "discogs_tracks": [{"position": str(index), "disc": 1, "title": title, "artists": [], "section": None,
                                "length": None if seconds is None else seconds * 1000}
                               for index, (title, seconds) in enumerate(zip(remote, remote_seconds), start=1)],
            "title": "Fixture Harbour", "artist_name": "Fixture Band", "proposals": [],
            "tracks": [{"disc_number": 1, "track_number": index, "title": title, "artist": "Fixture Band",
                        "duration_seconds": 200 + index}
                       for index, title in enumerate(local, start=1)]}


def test_a_discogs_release_proposes_a_new_title_for_the_track_its_length_pairs_in_place():
    """A Discogs release has no stored pairing: listing the album's tracks place by place, each keeping its
    title or its length, it pairs by position as a MusicBrainz release in exact order does, so a new title
    waits for approval. A renamed track whose length is unknown or differs pairs with nothing."""
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    local = ["sail out", "Old Name"] + [f"Song {n}" for n in range(3, 11)]
    remote = ["Sail Out", "Completely Different"] + [f"Song {n}" for n in range(3, 11)]
    lengths = [200 + n for n in range(1, 11)]
    rows = compare_stored_album(_stored_discogs_row(local, remote, lengths))["rows"]
    assert [(row["track_number"], row["kind"], row["proposed_value"]) for row in rows] == [
        (1, "case", "Sail Out"), (2, "track_title", "Completely Different")]
    for unknown_or_other in (None, 330):
        rows = compare_stored_album(_stored_discogs_row(local, remote, [201, unknown_or_other, *lengths[2:]]))["rows"]
        assert [(row["track_number"], row["kind"]) for row in rows] == [(1, "case")], unknown_or_other


def test_a_discogs_release_of_another_track_count_pairs_nothing_by_position():
    """One track more or less than the album: no position pairing, so only agreeing titles pair."""
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    local = ["sail out", "Old Name"] + [f"Song {n}" for n in range(3, 11)]
    for remote, lengths in (
            (["Sail Out", "Completely Different"] + [f"Song {n}" for n in range(3, 11)] + ["Bonus Hour"],
             [200 + n for n in range(1, 11)] + [400]),
            (["Sail Out", "Completely Different"] + [f"Song {n}" for n in range(3, 10)],
             [200 + n for n in range(1, 10)])):
        rows = compare_stored_album(_stored_discogs_row(local, remote, lengths))["rows"]
        assert [(row["track_number"], row["kind"]) for row in rows] == [(1, "case")], len(remote)


def _translated_row(**extra):
    """An album matched by its lengths to a release under titles of another language, by another artist name."""
    local = ["Harbour", "Window", "Lantern", "Winter", "Bridge", "Garden", "Mirror", "Thunder"]
    remote = ["Puerto", "Ventana", "Farol", "Invierno", "Puente", "Jardin", "Espejo", "Trueno"]
    row = _stored_discogs_row(local, remote, [200 + n for n in range(1, 9)])
    return {**row, "discogs_title": "Puerto Ficticio (Deluxe Edition)", "state": "release_group", "proposals": [
        {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "2004", "proposed_value": "1998",
         "kind": "original_year", "extra": False}],
        "discogs_artists": [{"id": 11, "name": "Fixture Band Orchestra", "anv": None, "join": ""}],
        "discogs_match_quality": "order_exact", "discogs_track_pairing": [
            {"disc_number": 1, "track_number": n, "release_disc": 1, "release_position": n} for n in range(1, 9)], **extra}


def test_a_match_under_translated_titles_proposes_no_title_and_every_other_value():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    marked = compare_stored_album(_translated_row(discogs_translated=True))
    unmarked = compare_stored_album(_translated_row(discogs_translated=False))
    titles = {"album", "edition", "title"}
    assert titles <= {row["field"] for row in unmarked["rows"]}
    assert not titles & {row["field"] for row in marked["rows"]}

    def others(result):
        return {(row["field"], row["track_number"], row["proposed_value"]) for row in result["rows"]
                if row["field"] not in titles}

    assert others(marked) == others(unmarked) == {
        ("year", 0, "1998"), ("album_artist", 0, "Fixture Band Orchestra"),
        *(("artist", n, "Fixture Band Orchestra") for n in range(1, 9))}
    # Titles that say nothing do not send the album to review whole, and prove no other artist either.
    assert marked["review_whole"] is False
    assert {row["mode"] for row in marked["rows"] if row["field"] in ("artist", "album_artist")} == {"review"}


def test_a_match_under_translated_titles_leaves_a_title_known_from_the_files_name_alone():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    row = _translated_row(discogs_translated=True)
    row["tracks"][0]["from_names"] = ["title"]
    assert not [change for change in compare_stored_album(row)["rows"] if change["field"] == "title"]


def test_one_place_failing_both_title_and_length_pairs_no_track_by_position():
    """Every other place agrees, but one renamed track's length differs too: no position pairing at all, so a
    second renamed track whose length does agree is not proposed either."""
    from music_app.services.discogs_correction_source import discogs_pairing

    tracks = [{"disc_number": 1, "track_number": n, "title": f"Song {n}", "duration_seconds": 200 + n} for n in range(1, 5)]
    media = [{"position": 1, "tracks": [{"position": n, "title": title, "length": seconds * 1000}
                                        for n, (title, seconds) in enumerate(
                                            [("Song 1", 201), ("Renamed", 202), ("Other", 330), ("Song 4", 204)],
                                            start=1)]}]
    assert discogs_pairing(tracks, media) is None
    media[0]["tracks"][2]["length"] = 203_000
    assert discogs_pairing(tracks, media) == {"match_quality": "order_exact", "pairing": {}}


def test_an_album_musicbrainz_decided_only_to_a_release_group_takes_its_found_discogs_release_and_keeps_the_groups_year():
    """MusicBrainz knows the album's release group but no release; a Discogs release certainly is the album: its tracks
    are compared as for a Discogs-only album, and the group's original year is still proposed."""
    from music_app.services.musicbrainz_corrections_postgres import _DISCOGS_RELEASE, compare_stored_album

    local = ["sail out"] + [f"Song {n}" for n in range(2, 6)]
    remote = ["Sail Out"] + [f"Song {n}" for n in range(2, 6)]
    year = {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "2004", "proposed_value": "1998",
            "kind": "original_year", "extra": False}
    row = {**_stored_discogs_row(local, remote, [200 + n for n in range(1, 6)]), "state": "release_group",
           "proposals": [year]}
    rows = compare_stored_album(row)["rows"]
    assert {(row["field"], row["track_number"], row["proposed_value"]) for row in rows} == {
        ("year", 0, "1998"), ("title", 1, "Sail Out")}
    # The compare query takes the Discogs release unless MusicBrainz has a release of its own.
    assert "musicbrainz.state = 'release'" in _DISCOGS_RELEASE and "'release_group'" not in _DISCOGS_RELEASE


def test_a_lone_disc_of_a_discogs_release_takes_no_disc_number_unless_the_library_holds_another():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    row = _stored_discogs_row(["Prologue", "Night", "Own Song"], ["Prologue", "Night"], [200, 200, 200])
    row["discogs_tracks"].append({"disc": 2, "title": "Overture", "artists": [], "length": 200000})
    for track in row["tracks"]:
        track["disc_number"] = None

    def numbers(**extra):
        return [(change["track_number"], change["proposed_value"]) for change in compare_stored_album({**row, **extra})["rows"]
                if change["field"] == "disc_number"]

    assert numbers() == []
    assert numbers(other_discogs_discs_local=True) == [(1, "1"), (2, "1"), (3, "1")]


BOX_DISCS = {1: ["Prologue", "Night"], 2: ["Overture", "March"]}


def _box_disc(position, tag, titles, *, title="Ballet Evenings", matched=True):
    """An album of ``titles``, all tagged disc ``tag``, matched to disc ``position`` of a box set of two."""
    row = {**_stored_discogs_row(titles, [], []), "title": title, "discogs_title": "The Fixture Box"}
    row["discogs_tracks"] = [{"disc": disc, "title": song, "artists": [], "length": 200000 + place * 1000}
                             for disc, songs in BOX_DISCS.items() for place, song in enumerate(songs, start=1)]
    for track in row["tracks"]:
        track["disc_number"] = tag
    if matched:
        row.update(discogs_disc_position=position, discogs_match_quality="order_exact", discogs_track_pairing=[
            {"disc_number": tag or 1, "track_number": place, "release_disc": position, "release_position": place}
            for place in (1, 2)])
    return row


def _box_changes(row):
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    return {(change["field"], change["track_number"], change["proposed_value"], change["mode"])
            for change in compare_stored_album(row)["rows"]}


@pytest.mark.parametrize("position, tag, titles", [
    (2, None, ["overture", "Marhc"]),  # A later disc without disc tags.
    (2, 1, ["overture", "Marhc"]),  # A later disc tagged disc 1.
    (2, 2, ["overture", "Marhc"]),
    (1, 2, ["prologue", "Nihgt"]),  # The first disc tagged disc 2.
])
def test_an_album_matched_to_one_disc_of_a_discogs_release_is_compared_with_that_disc(position, tag, titles):
    first, second = BOX_DISCS[position]
    # Its own title stays, though every song agrees with the box set's disc.
    assert _box_changes(_box_disc(position, tag, titles)) == {("title", 1, first, "auto"), ("title", 2, second, "auto")}


def test_a_box_sets_title_never_applies_to_one_of_its_discs_without_approval():
    changes = _box_changes(_box_disc(2, 2, BOX_DISCS[2], title="The Fixtrue Box (Deluxe Edition)"))
    assert {change[0] for change in changes} == {"album", "edition"} and {change[3] for change in changes} == {"review"}


def test_an_album_that_is_the_whole_discogs_release_or_has_no_stored_pairing_is_compared_as_before():
    whole = _box_disc(None, None, [*BOX_DISCS[1], *BOX_DISCS[2]], title="The Fixture Box", matched=False)
    for place, track in enumerate(whole["tracks"]):
        track.update(disc_number=place // 2 + 1, track_number=place % 2 + 1, title=track["title"].lower())
    expected = {("title", place, song, "auto") for songs in BOX_DISCS.values() for place, song in enumerate(songs, start=1)}
    assert _box_changes(whole) == expected
    paired = [{"disc_number": disc, "track_number": place, "release_disc": disc, "release_position": place}
              for disc in (1, 2) for place in (1, 2)]
    assert _box_changes({**whole, "discogs_match_quality": "order_exact", "discogs_track_pairing": paired}) == expected
    # A disc whose pairing was never stored pairs where the titles agree, by its own disc tag.
    unpaired = {**_box_disc(2, 2, ["overture", "March"], matched=False), "discogs_disc_position": 2}
    assert ("title", 1, "Overture", "auto") in _box_changes(unpaired)
