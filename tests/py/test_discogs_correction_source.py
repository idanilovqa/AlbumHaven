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
    assert "musicbrainz.state = 'release'" in _DISCOGS_RELEASE and "state = 'release_group'" not in _DISCOGS_RELEASE


def _album_title_mode(current, proposed, songs, *, same_lengths=True):
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    row = _stored_discogs_row(songs, songs, [201 + index if same_lengths else 400 for index in range(len(songs))])
    rows = compare_stored_album({**row, "title": current, "discogs_title": proposed})["rows"]
    return [(found["kind"], found["mode"]) for found in rows if found["field"] == "album"]


def test_the_album_title_of_its_certain_discogs_release_applies_by_itself_however_different():
    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    for current, proposed in (("Fixture Harbour", "Fixture Harbour, Vol. 2"), ("Fixture Harbour", "Quiet Estuary"),
                              ("Fixture Harbour Live", "Live at Fixture Harbour"),
                              ("Fixture Harbour", "Quiet Estuary (Live)"), ("Alive Demolition", "Quiet Estuary")):
        for count in (2, 4):
            for same_lengths in (True, False):
                assert _album_title_mode(current, proposed, songs[:count], same_lengths=same_lengths) == [
                    ("album_title", "auto")], (current, proposed, count, same_lengths)


@pytest.mark.parametrize("word", ["Instrumental", "Live", "Remixes", "Demos", "Acoustic", "Unplugged", "Karaoke",
                                  "In Concert", "Концерт"])
def test_an_album_title_keeps_its_version_word_when_discogs_leaves_it_out(word):
    for current in (f"Fixture Harbour ({word.lower()})", f"Fixture Harbour [{word}]", f"Fixture Harbour - {word}"):
        assert _album_title_change(current, "Fixture Harbour") == [], current
        # Another title takes the word along, and applies.
        assert _album_title_change(current, "Quiet Estuary") == [
            (current.replace("Fixture Harbour", "Quiet Estuary"), "auto")]
    assert _album_title_change(f"Fixture Harbour {word}", "Fixture Harbour") == []
    assert _album_title_change("Harbour Live", "Harbour Love") == [], "a word of the name itself: the title stays"


@pytest.mark.parametrize("word", ["Live", "Instrumental", "Demo", "Demos", "Acoustic", "Unplugged", "In Concert"])
def test_an_album_title_gets_the_version_word_only_discogs_names(word):
    for printed in (f"Fixture Harbour ({word})", f"Fixture Harbour - {word}"):
        assert _album_title_change("Fixture Harbour", printed) == [(printed, "auto")], printed
    # And a song keeps the word Discogs leaves out.
    assert _title_change(f"Sail Out ({word})", "Sail Out") == []


def test_no_year_is_proposed_from_a_discogs_release():
    """Its own year is the edition's, a reissue's as often as not."""
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    row = {**_stored_discogs_row(songs, songs, [201, 202, 203, 204]), "year": 1998, "discogs_year": "2015"}
    assert [change for change in compare_stored_album(row)["rows"] if change["field"] == "year"] == []
    assert not any("year" in field or "released" in field for field in discogs_remote(
        {"title": "Fixture Harbour", "release_year": "2015", "released": "2015-03-01", "tracks": []}))


def test_a_discogs_album_title_waits_while_the_whole_album_waits_or_undo_brought_the_old_one_back():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    # Half of the songs under other titles, paired by their lengths alone: the match is not that certain.
    row = {**_stored_discogs_row(songs, ["Sail Out", "Low Tide", "Paper Lanterns", "First Snow"],
                                 [201, 202, 203, 204]), "title": "Fixture Harbour", "discogs_title": "Quiet Estuary"}
    found = compare_stored_album(row)
    assert found["review_whole"]
    assert [change["mode"] for change in found["rows"] if change["field"] == "album"] == ["review"]
    # Undo keeps the old title: the same change is not applied by itself again.
    row = {**_stored_discogs_row(songs, songs, [201, 202, 203, 204]), "title": "Fixture Harbour",
           "discogs_title": "Quiet Estuary"}
    undone = {("album", 0, 0, "Fixture Harbour", "Quiet Estuary"): "kept"}
    assert [change["mode"] for change in compare_stored_album(row, undone)["rows"]] == ["review"]


def test_a_musicbrainz_album_title_still_waits_for_approval():
    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    album = {**_compared(songs, songs, "musicbrainz"), "title": "Fixture Harbour",
             "release_title": "Fixture Harbour: The Lost Tapes"}
    assert [(row["field"], row["mode"]) for row in compare_album(album)["rows"]] == [("album", "review")]


def test_0536_only_marks_the_discogs_albums_whose_title_waits():
    from pathlib import Path

    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0536_mark_discogs_album_titles_for_rules_version_12.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert sql.startswith("-- depends on: 0404_compare_discogs_only_albums.sql")
    # Data only: one insert of marks; no row is updated or deleted, no schema changes.
    assert code.count(";") == 1 and not any(word in code for word in (
        "update ", "delete ", "truncate", "alter ", "create ", "drop "))
    assert code.count("insert into library.musicbrainz_correction_refresh_marks (album_id)") == 1
    assert "compared.source = 'discogs'" in code and "correction.field = 'album'" in code
    # 12 is Delivery 2's (0489): an album already compared under it has another signature, so its mark compares it.
    assert COMPARE_RULES_VERSION >= 13


@pytest.mark.parametrize("part", ["Part 2", "Pt. II", "Pt.2", "Vol. 3", "Volume III", "Part Two", "II", "Часть 2",
                                  "ч. 2", "Часть вторая", "Том 3"])
def test_a_discogs_album_title_that_drops_or_changes_a_part_number_is_not_proposed(part):
    own, other = ("Fixture Harbour", "Quiet Estuary") if part.isascii() else ("Тихий причал", "Песни")
    for current in (f"{own} {part}", f"{own}, {part}", f"{own} ({part})"):
        for proposed in (own, other, f"{other}, Vol. 9"):
            assert _album_title_change(current, proposed) == [], (current, proposed)


def test_a_discogs_album_title_that_keeps_the_part_number_in_any_form_applies():
    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    for current, proposed in (("Fixture Harbour, Part 2", "Quiet Estuary Pt. II"),
                              ("Fixture Harbour II", "Quiet Estuary 2"),
                              ("Fixture Harbour Volume III", "Quiet Estuary, Vol. 3"),
                              ("Гавань, часть вторая", "Причал, часть 2"),
                              # A year and a disc marker are no part of the title.
                              ("Fixture Harbour 1998", "Quiet Estuary"), ("Fixture Harbour CD 2", "Quiet Estuary")):
        assert _album_title_mode(current, proposed, songs) == [("album_title", "auto")], (current, proposed)


def _title_change(current, proposed):
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    local = [current, "Low Tide", "Harbour Lights", "Night Ferry"]
    row = _stored_discogs_row(local, [proposed, *local[1:]], [201, 202, 203, 204])
    return [(found["kind"], found["mode"], found["proposed_value"]) for found in compare_stored_album(row)["rows"]
            if found["field"] == "title"]


def test_a_song_never_loses_its_part_number_to_discogs():
    assert _title_change("Harbour Song II", "Harbour Song") == [], "the files say more"
    assert _title_change("Harbor Song, Pt. 2", "Harbour Song") == []
    assert [mode for _kind, mode, _value in _title_change("Harbor Song II", "Harbour Song")] == ["review"]
    assert [mode for _kind, mode, _value in _title_change("Harbor Song 2", "Harbour Song 2")] == ["auto"]


def test_discogs_capitals_follow_the_language_of_the_title():
    def song_title_change(*titles):
        return [(value, mode) for _kind, mode, value in _title_change(*titles)]

    for change in (_album_title_change, song_title_change):
        # Discogs writes Every Word with a capital; a Russian title has one at its start and in names.
        assert change("Тихий причал, где я жду", "Тихий Причал, Где Я Жду") == []
        assert change("тихий причал", "Тихий Причал") == [("Тихий причал", "auto")]
        assert change("Тихий причал где я жду", "Тихий Причал, Где Я Жду") == [("Тихий причал, где я жду", "auto")]
        # An English title keeps its small words small; its other words take their capital.
        assert change("Songs of the Sea", "Songs Of The Sea") == []
        assert change("songs of the sea", "Songs Of The Sea") == [("Songs of the Sea", "auto")]
    assert _album_title_change("Песни о море", "О море и причале") == [("О море и причале", "auto")]


def _album_title_change(current, proposed):
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    row = {**_stored_discogs_row(songs, songs, [201, 202, 203, 204]), "title": current, "discogs_title": proposed}
    return [(found["proposed_value"], found["mode"]) for found in compare_stored_album(row)["rows"]
            if found["field"] == "album"]


@pytest.mark.parametrize("current, printed, expected", [
    ("Fixture Harbour", "FIXTURE HARBOUR", []), ("fixture harbour", "FIXTURE HARBOUR", []),
    ("Fixture Harbour (Live)", "FIXTURE HARBOUR", []),
    ("Colour Harbour", "COLOR HARBOUR", [("COLOR HARBOUR", "review")]),
    ("Fixture Harbour", "QUIET ESTUARY", [("QUIET ESTUARY", "review")]),
    ("Track 01", "QUIET ESTUARY", [("QUIET ESTUARY", "auto")])])
def test_a_song_title_discogs_prints_in_capitals_is_no_change_and_another_spelling_waits(current, printed, expected):
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry", "Paper Boats"]
    row = _stored_discogs_row([current, *songs], [printed, *songs], [201 + index for index in range(6)])
    assert [(found["proposed_value"], found["mode"]) for found in compare_stored_album(row)["rows"]] == expected


@pytest.mark.parametrize("source", ["discogs", "web"])
def test_no_source_but_musicbrainz_says_anything_by_capitals_alone(source):
    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    capitals = _compared(songs, [song.upper() for song in songs], source)
    capitals.update(release_title="FIXTURE HARBOUR", release_credit="FIXTURE BAND")
    assert compare_album(capitals)["rows"] == []

    [row] = compare_album(_compared(["Colour Tide", *songs], ["COLOR TIDE", *songs], source))["rows"]
    assert (row["proposed_value"], row["mode"]) == ("COLOR TIDE", "review") and "printed" not in row


def test_an_album_title_discogs_prints_in_capitals_is_no_change_and_another_spelling_waits_with_its_edition():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    assert _album_title_change("Fixture Harbour", "FIXTURE HARBOUR") == []
    assert _album_title_change("Fixture Harbour", "QUIET ESTUARY") == [("QUIET ESTUARY", "review")]
    songs = ["Sail Out", "Low Tide", "Harbour Lights", "Night Ferry"]
    row = {**_stored_discogs_row(songs, songs, [201, 202, 203, 204]), "title": "Colour Harbour (Deluxe Edition)",
           "discogs_title": "COLOR HARBOUR"}
    rows = compare_stored_album(row)["rows"]
    assert [(found["field"], found["proposed_value"], found["mode"]) for found in rows] == [
        ("album", "COLOR HARBOUR", "review"), ("edition", "Deluxe Edition", "review")]


@pytest.mark.parametrize("edition", ["(Remastered)", "[2004 Remaster]", "(Deluxe Edition)", "(Super Deluxe)",
                                     "- Remastered", "(Limited Edition)", "(25th Anniversary Edition)",
                                     "(Deluxe Edition) [Remastered]"])
def test_edition_words_leave_an_album_title_and_are_never_brought_by_discogs(edition):
    named = f"Fixture Harbour {edition}"
    assert _album_title_change(named, "Fixture Harbour") == [("Fixture Harbour", "auto")]
    assert _album_title_change(named, named) == [("Fixture Harbour", "auto")]
    assert _album_title_change("Fixture Harbour", named) == []


def _edition_change(title, proposed, *, edition=None, seconds=(201, 202), **stored):
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Sail Out", "Low Tide"]
    row = {**_stored_discogs_row(songs, songs, seconds), "title": title, "discogs_title": proposed, "edition": edition,
           **stored}
    return {found["field"]: (found["current_value"], found["proposed_value"], found["mode"])
            for found in compare_stored_album(row)["rows"]}


def test_the_edition_words_that_leave_a_title_become_the_albums_edition():
    title = ("Fixture Harbour (Deluxe Edition)", "Fixture Harbour", "auto")
    for theirs in ("Fixture Harbour", "Fixture Harbour (Deluxe Edition)"):
        assert _edition_change(title[0], theirs) == {"album": title, "edition": ("", "Deluxe Edition", "auto")}
    both = "Fixture Harbour (Deluxe Edition) [2004 Remaster]"
    assert _edition_change(both, "Fixture Harbour")["edition"] == ("", "Deluxe Edition, 2004 Remaster", "auto")
    # An edition the tags already hold stays, and gains only what it lacks.
    assert "edition" not in _edition_change(title[0], "Fixture Harbour", edition="deluxe edition")
    assert _edition_change(title[0], "Fixture Harbour", edition="Japan")["edition"] == (
        "Japan", "Japan, Deluxe Edition", "auto")


def test_an_edition_waits_with_the_title_it_leaves():
    named = "Fixture Harbour (Deluxe Edition)"
    removed = {("album", 0, 0, named, "Fixture Harbour"): "removed_correction"}
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Sail Out", "Low Tide"]
    row = {**_stored_discogs_row(songs, songs, [201, 202]), "title": named}
    assert {found["field"]: found["mode"] for found in compare_stored_album(row, removed)["rows"]} == {
        "album": "review", "edition": "review"}
    # A title the user keeps keeps its words, so nothing moves.
    kept = {key: "confirmed_edit" for key in removed}
    assert compare_stored_album(row, kept)["rows"] == []


def test_a_discogs_title_with_a_symbol_for_a_plain_word_waits_with_the_edition_it_leaves():
    found = _edition_change("Omega Lamp (Deluxe Edition)", "\u03a9mega Lamp")
    assert {field: mode for field, (_current, _proposed, mode) in found.items()} == {"album": "review", "edition": "review"}


def test_an_edition_only_discogs_names_is_the_albums_on_a_certain_match_alone():
    named = "Fixture Harbour (Deluxe Edition)"
    assert _edition_change("Fixture Harbour", named) == {"edition": ("", "Deluxe Edition", "auto")}
    assert _edition_change("Fixture Harbour", named, seconds=(201, None)) == {
        "edition": ("", "Deluxe Edition", "review")}
    assert _edition_change("Fixture Harbour", named, edition="2004 Remaster") == {}


def test_an_album_a_cue_sheet_plays_shows_its_edition_and_writes_neither_the_title_nor_it():
    """A sheet has no place for an edition, so its title keeps the words: both rows are shown and never written
    (the shared edition rows, as for every source)."""
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    names = ["Sail Out", "Low Tide"]
    songs = [{"disc_number": 1, "track_number": n, "title": title, "artist": "Fixture Band",
              "duration_seconds": 200 + n, "cue": True} for n, title in enumerate(names, start=1)]

    def shown(title, proposed):
        row = {**_stored_discogs_row(names, names, (201, 202)), "title": title, "discogs_title": proposed,
               "edition": None, "tracks": songs}
        return {(found["field"], found["proposed_value"], bool(found.get("shown_only")))
                for found in compare_stored_album(row)["rows"]}

    assert shown("Fixture Harbor (Deluxe Edition)", "Fixture Harbour") == {
        ("album", "Fixture Harbour", True), ("edition", "Deluxe Edition", True)}
    # A title that names no edition is corrected and written like any other.
    assert shown("Fixture Harbor", "Fixture Harbour") == {("album", "Fixture Harbour", False)}


def test_an_edition_the_album_has_in_part_is_not_written_twice():
    title = "Fixture Harbour (Deluxe Edition)"
    # "Deluxe" says it already: the title alone changes.
    for held in ("Deluxe", "Edition deluxe, 2004"):
        assert _edition_change(title, "Fixture Harbour", edition=held) == {"album": (title, "Fixture Harbour", "auto")}, held
    assert _edition_change(title, "Fixture Harbour", edition="2004 Remaster")["edition"][1] \
        == "2004 Remaster, Deluxe Edition"


def test_an_edition_is_written_to_every_files_edition_tag():
    from music_app.services.musicbrainz_corrections_write import album_updates

    row = {"field": "edition", "disc_number": 0, "track_number": 0, "current_value": "",
           "proposed_value": "Deluxe Edition", "kind": "edition_suffix"}
    tracks = [{"track_id": n, "disc_number": 1, "track_number": n, "path": f"/music/{n}.flac"} for n in (1, 2)]
    assert album_updates({"rows": [row], "tracks": tracks}) == (
        {"/music/1.flac": {"edition": "Deluxe Edition"}, "/music/2.flac": {"edition": "Deluxe Edition"}}, 1)


def test_only_an_albums_edition_words_leave_its_title():
    assert _album_title_change("Fixture Harbour (Live) [Deluxe]", "Fixture Harbour (Live)") == [
        ("Fixture Harbour (Live)", "auto")]
    # The version named in the same brackets stays, and all of them where the two cannot be told apart. A title made of
    # such a word is a title.
    assert _album_title_change("Fixture Harbour (Live Deluxe Edition)", "Fixture Harbour") == [
        ("Fixture Harbour (Live)", "auto")]
    assert _album_title_change("Fixture Harbour (Deluxe Live Edition)", "Fixture Harbour") == []
    assert _album_title_change("Limited", "Limited") == []


def test_a_discogs_change_never_removes_an_accent():
    def song_title_change(*titles):
        return [(value, mode) for _kind, mode, value in _title_change(*titles)]

    for change in (_album_title_change, song_title_change):
        assert change("Café Sólo", "Cafe Solo") == []
        assert change("Ещё темнее", "Еще темнее") == []
        # The rest of the change still applies; an accent Discogs adds does too.
        assert change("Café noir ,Tide", "Cafe Noir, Tide") == [("Café noir, Tide", "auto")]
        assert change("Cafe Sólo", "Café Solo") == [("Café Sólo", "auto")]
        # A letter of its own is no accent.
        assert change("Мой причал", "Мои причал") == [("Мои причал", "auto")]


def test_a_discogs_artist_never_loses_an_accent():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    row = _stored_discogs_row(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], [201, 202])
    row = {**row, "artist_name": "Véla Coast", "tracks": [{**track, "artist": "Véla Coast"} for track in row["tracks"]],
           "discogs_artists": [{"id": 11, "name": "Vela Coast", "anv": None, "join": ""}]}
    assert compare_stored_album(row)["rows"] == []


def test_a_version_only_discogs_names_on_a_song_applies_where_musicbrainz_has_no_release():
    for named in ("Live", "Harbour Remix", "Demo", "Acoustic Version", "Instrumental"):
        assert _title_change("Sail Out", f"Sail Out ({named})") == [
            ("edition_suffix", "auto", f"Sail Out ({named})")], named
    for named in ("Karaoke", "En Vivo", "2004 Remaster"):  # Never added by themselves.
        assert "auto" not in [mode for _kind, mode, _value in _title_change("Sail Out", f"Sail Out ({named})")], named


def _both_sources(musicbrainz, discogs, *, lengths=True, discogs_length=201, listed=(), **stored):
    """The song "Sail Out" of an album with a certain MusicBrainz release and a Discogs one: its proposed changes.
    MusicBrainz knows a date, a country, a format and, unless ``lengths`` is off, each length."""
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Low Tide", "Harbour Lights", "Night Ferry"]
    credit = [{"name": "Fixture Band", "artist_name": "Fixture Band", "join_phrase": ""}]
    remote = [{"position": n, "title": title, "length": (200 + n) * 1000 if lengths else None, "artist_credit": credit}
              for n, title in enumerate([musicbrainz, *songs], start=1)]
    theirs = [(discogs, discogs_length), *zip(songs, (202, 203, 204)), *listed]
    row = {"state": "release", "certainty_tier": None, "title": "Fixture Harbour", "release_title": "Fixture Harbour",
           "artist_name": "Fixture Band", "artist_credit": credit, "match_quality": "order_exact", "track_pairing": [],
           "media": [{"position": 1, "format": "CD", "tracks": remote}], "proposals": [],
           "release_date": "1999-05-01", "release_country": "GB",
           "tracks": [{"track_id": n, "disc_number": 1, "track_number": n, "title": title, "artist": "Fixture Band",
                       "duration_seconds": 200 + n} for n, title in enumerate(["Sail Out", *songs], start=1)],
           "richer_discogs_tracks": [{"position": str(n), "disc": 1, "title": title,
                                      "length": seconds and seconds * 1000}
                                     for n, (title, seconds) in enumerate(theirs, start=1)],
           "richer_discogs_pairing": [{"disc_number": 1, "track_number": n, "release_disc": 1, "release_position": n}
                                      for n in range(1, 5)],
           "richer_discogs_released": "1999", "richer_discogs_country": "UK",
           "richer_discogs_formats": [{"name": "CD"}], **stored}
    return [(found["proposed_value"], found["mode"]) for found in compare_stored_album(row)["rows"]
            if found["field"] == "title"]


def test_musicbrainz_decides_a_version_word_unless_discogs_holds_more():
    live = ("Sail Out", "sail out (Live)")
    # Both know as much, or MusicBrainz more: its title stands, and nothing waits.
    assert _both_sources(*live) == []
    assert _both_sources(*live, richer_discogs_country=None) == []
    assert _both_sources(*reversed(live)) == [("sail out (Live)", "auto")]
    # Discogs alone knows the lengths, or the date: its version word is added to MusicBrainz' title.
    assert _both_sources(*live, lengths=False) == [("Sail Out (Live)", "auto")]
    assert _both_sources(*live, release_date=None) == [("Sail Out (Live)", "auto")]
    # And a version MusicBrainz alone names is then not added.
    assert _both_sources("Sail Out (Live)", "Sail Out", release_date=None) == []
    # A fact neither holds for every song counts for neither.
    assert _both_sources(*live, lengths=False, discogs_length=None) == []


def test_a_richer_discogs_version_word_still_needs_its_own_length_and_no_plain_take_beside_it():
    live = ("Sail Out", "Sail Out (Live)")
    assert _both_sources(*live, release_date=None, discogs_length=320) == []
    assert _both_sources(*live, release_date=None, listed=[("Sail Out", 201)]) == [("Sail Out (Live)", "review")]
    assert _both_sources("Sail Out", "Sail Out (Karaoke)", release_date=None) == []
    # An uncertain MusicBrainz match applies no version word.
    assert "auto" not in [mode for _value, mode in _both_sources(*live, release_date=None, certainty_tier="B")]


def test_the_original_year_of_an_album_only_discogs_has_is_its_masters():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    songs = ["Sail Out", "Low Tide"]

    def years(**row):
        compared = compare_stored_album({**_stored_discogs_row(songs, songs, [201, 202]), "tag_year": 2015,
                                         "discogs_original_year": 1998, **row})["rows"]
        return [(found["current_value"], found["proposed_value"], found["mode"]) for found in compared
                if found["field"] == "year"]

    assert years() == [("2015", "1998", "auto")]
    assert years(tag_year=None) == [("", "1998", "auto")]
    # Never a later year, nor one for songs collected from earlier albums.
    assert years(tag_year=1998) == years(tag_year=1990) == years(discogs_original_year=None) == []
    assert years(discogs_formats=[{"name": "CD", "descriptions": ["Compilation"]}]) == []
    # MusicBrainz' release group has the word, and none from it is an answer too.
    group = {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "2015", "proposed_value": "1997",
             "kind": "original_year", "extra": False}
    assert years(state="release_group", proposals=[group]) == [("2015", "1997", "auto")]
    assert years(state="release_group") == []
    # An album MusicBrainz could not place is one it knows nothing of.
    assert years(state="unresolved") == [("2015", "1998", "auto")]


def test_an_album_title_spelled_differently_applies_as_a_wholly_different_one_does():
    songs = ["Sail Out", "Low Tide"]
    assert _album_title_mode("fixture harbour", "Fixture Harbour", songs, same_lengths=False) == [("case", "auto")]


def test_0543_allows_an_edition_row_and_marks_what_the_comparison_reads():
    from pathlib import Path

    from music_app.services.musicbrainz_corrections_postgres import _COMPARE_SQL, _SIGNATURES_SQL

    sql = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0543_propose_the_edition_of_corrected_albums.sql").read_text(encoding="utf-8")
    assert sql.startswith("-- depends on: 0542_") and "library.musicbrainz_tag_write_fields" in sql
    assert not any(word in sql.lower() for word in ("delete from", "truncate", "insert into", "add column",
                                               "create table"))
    # Each fact that can change a comparison is in its signature and marks the album.
    for fact in ("released", "country", "formats"):
        assert f"richer.{fact}" in _COMPARE_SQL and f"richer.{fact}" in _SIGNATURES_SQL and f"new.{fact}" in sql
    assert "albums.metadata ->> 'edition'" in _COMPARE_SQL and "albums.metadata ->> 'edition'" in _SIGNATURES_SQL
    assert "new.metadata ->> 'edition'" in sql


def test_0542_marks_the_albums_a_discogs_release_can_change_as_one_run():
    from pathlib import Path

    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0542_compare_discogs_albums_by_the_shared_title_rules.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert not any(word in code for word in ("delete ", "truncate", "alter ", "create ", "drop "))
    assert code.count("insert into") == 2 and code.count("update ") == 1
    assert "insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)" in code
    # The run keeps the name of the rules it was written for; the albums it marks are compared by today's rules.
    assert "compared.source = 'discogs'" in code and "'rules-14'" in code and COMPARE_RULES_VERSION >= 14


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
