"""On a partial match (an album holding part of a release, or a release part of an album) a track whose own pair proves
the song is corrected like one of a certain match; of the other tracks and the album's own fields a name of something
else is left as it was."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_correction_kinds import compare_album
from music_app.services.musicbrainz_corrections_postgres import compare_stored_album
from tests.py.test_musicbrainz_correction_kinds import ORDER_EXACT, _album, _perfect

SONGS = ["Pier Lights", "Low Water", "Ferry Bell", "Harbour Wall"]


def _partial(tags=SONGS, *, guest=None, partial="partial", **extra):
    """Four files of a release of six songs, each file as long as its song; the third song credits ``guest``."""
    album = _perfect(_album(tags, [*SONGS, "Night Crossing", "Grey Heron"], pairing=ORDER_EXACT, certain_match=False,
                            partial_match=partial, **extra))
    if guest:
        album["media"][0]["tracks"][2]["artist_credit"] = [{"name": "Band", "joinphrase": " & "}, {"name": guest}]
    return album


def _rows(album):
    return {(row["field"], row["track_number"]): (row["mode"], bool(row.get("pair_proven")))
            for row in compare_album(album)["rows"]}


def test_a_retitled_track_as_long_as_its_song_is_proven_and_an_album_field_still_waits():
    album = _partial(["Pier Lights", "Untitled Sketch Two", *SONGS[2:]], title="Lantern Evenings",
                     release_title="Grey Heron Songs")
    assert _rows(album) == {("title", 2): ("review", True), ("album", 0): ("review", False)}


def test_a_track_of_another_length_is_not_proven():
    album = _partial(["Pier Lights", "Untitled Sketch Two", *SONGS[2:]])
    album["tracks"][1]["duration_seconds"] = 260
    assert _rows(album) == {("title", 2): ("review", False)}
    del album["tracks"][1]["duration_seconds"]
    assert _rows(album) == {("title", 2): ("review", False)}, "nor one whose length is not known"


def test_the_tracks_the_release_lacks_are_untouched_beside_the_corrected_ones():
    album = _partial(["pier lights", *SONGS[1:]], guest="Sam Fixture")
    album["tracks"].append({"disc_number": 1, "track_number": 5, "title": "hidden  sketch", "artist": "band",
                            "duration_seconds": 321})
    album["pairing"] = {"match_quality": "order_exact", "pairing": {(1, n): (1, n) for n in range(1, 5)}}
    assert _rows(album) == {("title", 1): ("auto", True), ("artist", 3): ("auto", True)}


def test_the_tracks_artists_wait_while_one_pair_disagrees_and_the_proven_one_is_shown():
    album = _partial(guest="Sam Fixture")
    album["tracks"][0]["duration_seconds"] = 260
    assert _rows(album) == {("artist", 3): ("review", True)}


def test_the_closest_edition_proves_a_song_by_its_length_and_its_title_together():
    retitled = ["Pier Lights", "Untitled Sketch Two", *SONGS[2:]]
    assert _rows(_partial(retitled, partial="closest")) == {("title", 2): ("review", False)}
    assert _rows(_partial(guest="Sam Fixture", partial="closest")) == {("artist", 3): ("auto", True)}


@pytest.mark.parametrize("held", [{"partial_match": None}, {"pairing": {"match_quality": "ambiguous"}}],
                         ids=["another artist's release", "ambiguous pairing"])
def test_no_other_match_held_back_proves_a_song(held):
    retitled = _partial(["Pier Lights", "Untitled Sketch Two", *SONGS[2:]])
    assert not any(proven for _mode, proven in _rows({**retitled, **held}).values())


def test_an_album_whose_titles_mostly_change_proves_none():
    album = _partial(["Sketch One", "Sketch Two", "Sketch Three", "Harbour Wall"])
    assert not any(proven for _mode, proven in _rows(album).values())


@pytest.mark.parametrize("tier,closest,proven", [("cautious", False, True), ("cautious", True, False),
                                                 ("owner_check", False, False), (None, False, False)])
def test_the_stored_certainty_says_which_match_is_partial(tier, closest, proven):
    tags = ["Pier Lights", "Untitled Sketch Two", *SONGS[2:]]
    album = _partial(tags)
    row = {"state": "release", "certainty_tier": tier, "closest_edition": closest, "title": "Album",
           "release_title": "Album", "artist_name": "Band", "artist_credit": [{"name": "Band"}], "media": album["media"],
           "tracks": album["tracks"], "match_quality": "order_exact", "release_mbid": "r",
           "track_pairing": [{"disc_number": 1, "track_number": n, "release_disc": 1, "release_position": n}
                             for n in range(1, 5)]}
    [title] = [found for found in compare_stored_album(row)["rows"] if found["field"] == "title"]
    assert bool(title.get("pair_proven")) is proven


def test_0940_adds_the_column_and_marks_only_partial_matches_for_rules_version_17():
    from pathlib import Path

    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0940_show_song_corrections_a_pair_proves.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert "add column if not exists pair_proven boolean not null default false" in code
    assert not any(word in code for word in ("delete ", "truncate", "create ", "drop "))
    assert code.count("insert into") == 2 and code.count("update ") == 1 and "certainty_tier = 'cautious'" in code
    assert "'rules-17'" in code and "not exists" in code and COMPARE_RULES_VERSION >= 17
