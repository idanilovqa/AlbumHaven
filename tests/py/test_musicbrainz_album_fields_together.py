"""An album's own fields (its title, year and album artist) are corrected together: all of them apply, with Undo,
when the album is certainly its release (a perfect match), and all of them wait otherwise. A small fix, the same name
written otherwise, applies on every match: the album's own and a paired song's."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_correction_kinds import ALBUM_OWN_FIELDS, compare_album
from music_app.services.musicbrainz_evidence import fold, name_keys, with_latin_letters
from tests.py.test_musicbrainz_correction_kinds import ORDER_EXACT, _album, _perfect, _proposal

_YEAR = _proposal("year", "1994", "1977", "original_year")


def _modes(album):
    return {(row["field"], row["track_number"]): row["mode"] for row in compare_album(album)["rows"]}


def _lantern(**extra):
    """An album whose title, edition, year and album artist all differ from its release, and one song by case alone."""
    return _album(["sail out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, title="Lantern Evenings",
                  release_title="Harbour Lantern (Deluxe Edition)", artist_name="Robin Example",
                  release_credit="Robin Example & Sam Fixture", proposals=[_YEAR], **extra)


def test_the_albums_own_fields_are_its_title_edition_year_and_album_artist():
    assert ALBUM_OWN_FIELDS == {"album", "edition", "year", "album_artist"}


def test_a_certain_match_applies_every_album_field_together():
    modes = _modes(_perfect(_lantern()))
    assert {field: modes[(field, 0)] for field in ("album", "year", "album_artist")} == dict.fromkeys(
        ("album", "year", "album_artist"), "auto")


def _uncertain_lengths(album):
    album = _perfect(album)
    album["tracks"][1]["duration_seconds"] = 900
    return album


def _extra_song(album):
    album = _perfect(album)
    album["tracks"].append({"disc_number": 1, "track_number": 3, "title": "Hidden Song", "artist": "Band",
                            "duration_seconds": 200})
    return album


@pytest.mark.parametrize("uncertain", [
    _uncertain_lengths,
    _extra_song,
    lambda album: _perfect({**album, "pairing": {"match_quality": "ambiguous"}}),
    lambda album: _perfect({**album, "pairing": {}}),
], ids=["a length disagrees", "a song the release lacks", "ambiguous pairing", "no pairing"])
def test_an_uncertain_match_applies_no_album_field(uncertain):
    modes = _modes(uncertain(_lantern()))
    own = {field: mode for (field, _track), mode in modes.items() if field in ALBUM_OWN_FIELDS}
    assert own and set(own.values()) == {"review"}, own
    assert "year" in own, "the original year waits with the album's other fields"


def test_the_artist_a_person_chose_with_the_release_never_waits():
    doubtful = _perfect({**_lantern(), "pairing": {"match_quality": "ambiguous"}, "certain_match": False})
    modes = _modes({**doubtful, "artist_chosen": True})
    assert modes[("album_artist", 0)] == "auto"
    assert modes[("album", 0)] == modes[("year", 0)] == "review", "the other fields keep their own rule"
    kept = {("album_artist", 0, 0, "Robin Example", "Robin Example & Sam Fixture"): "removed_correction"}
    assert _modes({**doubtful, "artist_chosen": True, "exceptions": kept})[("album_artist", 0)] == "review"


_DOUBTFUL = {
    "uncertain": lambda album: {**_uncertain_lengths(album), "certain_match": False},
    "discogs": lambda album: {**_uncertain_lengths(album), "source": "discogs"},
    "ambiguous pairing": lambda album: {**album, "pairing": {"match_quality": "ambiguous", "pairing": {}},
                                        "certain_match": False},
    "review whole": lambda album: {**album, "certain_match": False, "tracks": [
        *album["tracks"][:1], {**album["tracks"][1], "title": "The Window"}]},
}


@pytest.mark.parametrize("doubt", _DOUBTFUL)
@pytest.mark.parametrize("field,tag,released,kind", [
    ("album", "harbour lantern", "Harbour Lantern", "case"),
    ("album", "Harbour  Lantern", "Harbour Lantern", "spacing"),
    ("album", "harbour  lantern", "Harbour Lantern", "case_spacing"),
    ("album", "Harbour Lantern", "Harbour: Lantern", "punctuation"),
    ("album", "Harbour Lanterne", "Harbour Lanterné", "accents"),
    ("album", "Harbor Lanterns", "Harbour Lanterns", "small_edit"),
    ("album_artist", "robin example", "Robin Example", "case"),
    ("album_artist", "Paper Lamps", "The Paper Lamps", "leading_the"),
])
def test_a_small_fix_of_the_albums_own_applies_on_every_match_and_never_where_the_user_kept_the_tag(
        doubt, field, tag, released, kind):
    names = ({"title": tag, "release_title": released} if field == "album"
             else {"artist_name": tag, "release_credit": released})
    album = _DOUBTFUL[doubt](_album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, **names))
    result = compare_album(album)
    if (doubt, field, kind) == ("discogs", "album_artist", "case"):
        assert result["rows"] == [], "Discogs' capitals of a name are never proposed"
        return
    assert [(row["kind"], row["mode"]) for row in result["rows"] if row["field"] == field] == [(kind, "auto")]
    assert result["review_whole"] is (doubt == "review whole"), "only what still waits makes an album wait whole"
    kept = {(field, 0, 0, tag, released): "removed_correction"}
    assert _modes({**album, "exceptions": kept})[(field, 0)] == "review"


@pytest.mark.parametrize("doubt", ["uncertain", "discogs", "review whole"])
def test_a_paired_songs_small_fix_applies_on_every_match(doubt):
    album = _DOUBTFUL[doubt](_album(["sail out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT))
    assert _modes(album)[("title", 1)] == "auto"


@pytest.mark.parametrize("tag,mode", [("01. Sail Out", "auto"), ("07. Sail Out", "review")])
def test_a_songs_own_track_number_before_its_title_is_a_small_fix_and_another_number_is_not(tag, mode):
    # On an album sent to review whole, where no other rule applies a song's title.
    album = _DOUBTFUL["review whole"](_album([tag, "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT))
    assert _modes(album)[("title", 1)] == mode


def test_a_title_that_takes_another_script_is_no_small_fix():
    album = _DOUBTFUL["review whole"](_album(["01. Kawa", "Low Tide"], ["\u5ddd [KAWA]", "Low Tide"], pairing=ORDER_EXACT))
    assert _modes(album)[("title", 1)] == "review"


@pytest.mark.parametrize("tag,released", [
    ("No Day", "No Way"), ("Harbour Lantern, Part 1", "Harbour Lantern, Part 2"), ("Harbour Lantern", "Low Tide Hymns"),
])
def test_a_name_that_may_be_another_ones_still_waits_on_an_uncertain_match(tag, released):
    names = {"title": tag, "release_title": released}
    album = _album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, **names)
    # A title of another part is not proposed at all.
    expected = {} if "Part" in tag else {("album", 0): "review"}
    assert _modes({**_uncertain_lengths(album), "certain_match": False}) == expected


def test_a_title_that_names_an_edition_still_waits_with_its_edition():
    names = {"title": "harbour lantern (Deluxe Edition)", "release_title": "Harbour Lantern"}
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, certain_match=False, **names)
    assert _modes(album) == {("album", 0): "review", ("edition", 0): "review"}


@pytest.mark.parametrize("tag,released,proposed", [
    ("Low-Lantern", "Low\u05beLantern", None),               # a Hebrew hyphen in a Latin title
    ("low-lantern", "Low\u05beLantern", "Low-Lantern"),       # the rest of the change stays
    ("Low\u05beLantern", "Low\u05beLantern", None),           # the tag's own
    ("Lantern: Ash", "Lantern\ua789 Ash", None),             # a letter-like colon
    ("\u05d0-\u05d1", "\u05d0\u05be\u05d1", "\u05d0\u05be\u05d1"),  # a Hebrew title's own mark
])
def test_a_mark_of_another_script_that_only_looks_like_the_tags_is_not_proposed(tag, released, proposed):
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, title=tag, release_title=released)
    assert [row["proposed_value"] for row in compare_album(album)["rows"]] == ([proposed] if proposed else [])


# Cyrillic: \u0421 is drawn like C, \u043e like o, \u043a like k, \u041c like M, \u0411 like B, \u0423 like Y.
@pytest.mark.parametrize("tag,released,proposed", [
    ("Candle Hill", "\u0421andle Hill", None),
    ("candle hill", "\u0421andle Hill", "Candle Hill"),                          # the rest of the change stays
    ("Koloko", "K\u043el\u043e\u043a\u043e", None),                           # most of the word is not Latin
    ("The Best Lamp", "The \u0411est Lamp", None),
    ("M41", "\u041c41", None),                                                  # no Latin letter in the word
    ("\u0421andle Hill", "\u0421andle Hill", None),                             # the tag's own
    ("Rok", "\u0420\u043e\u043a", "\u0420\u043e\u043a"),                       # wholly in its own script
    ("Nash rok", "\u041d\u0430\u0448 \u0440\u043e\u043a", "\u041d\u0430\u0448 \u0440\u043e\u043a"),
])
def test_a_letter_of_another_script_that_only_looks_like_the_tags_is_not_proposed(tag, released, proposed):
    names = {"title": tag, "release_title": released, "artist_name": tag, "release_credit": released}
    album = _perfect(_album([tag], [released], pairing=ORDER_EXACT, **names))
    album["media"][0]["tracks"][0]["artist_credit"] = [{"name": released}]
    album["tracks"][0]["artist"] = tag
    rows = compare_album(album)["rows"]
    assert {(row["field"], row["proposed_value"]) for row in rows} == {
        (field, proposed) for field in ("album", "album_artist", "title", "artist") if proposed}


def test_the_matchers_own_proposal_of_a_title_takes_the_tags_letters_too():
    moved = [_proposal("title", "Candle Hill", "\u0421andle\u05beHill", disc=1, track=1),
             _proposal("title", "Low-Lamp", "Low\u05beLamp", disc=1, track=2)]
    album = _album(["Candle Hill", "Low-Lamp"], ["Candle Hill", "Low-Lamp"], pairing=ORDER_EXACT, proposals=moved)
    assert [row["proposed_value"] for row in compare_album(album)["rows"]] == ["Candle-Hill"]


@pytest.mark.parametrize("text,latin", [
    ("\u0421andle", "Candle"), ("H\u0430rb\u043eur", "Harbour"),
    ("\u041c\u0410\u0421\u041a\u0410net", "\u041c\u0410\u0421\u041a\u0410net"),   # a Cyrillic word before a Latin one
    ("\u0412o\u0441\u0442\u043e\u043a", "\u0412o\u0441\u0442\u043e\u043a"),       # one Latin slip in a Cyrillic word
    ("P\u0438k", "P\u0438k"), ("\u0420i\u043a", "\u0420i\u043a"),
    ("\u03a9mega", "\u03a9mega"), ("\u03b5psilon", "\u03b5psilon"),
])
def test_a_word_is_latin_by_itself_only_where_most_of_its_letters_are(text, latin):
    assert with_latin_letters(text) == latin


def test_the_matcher_reads_such_a_word_as_the_latin_one():
    assert fold("\u0421andle Hill") == "candle hill"
    assert name_keys("\u0421andle Hill") >= name_keys("Candle Hill")
    assert fold("\u0421\u0430\u0434") == "sad"


@pytest.mark.parametrize("tag,released,mode", [
    ("Omega Lamp", "\u03a9mega Lamp", "review"),
    ("Low epsilon", "Low \u03b5psilon", "review"),
    ("The Pi", "The \u03c0", "review"),
    ("1/Om", "1/\u0950", "review"),
    ("Lamp e Harbour", "Lamp \u0423 Harbour", "review"),
    # A title in its original script is no styling, whatever its words' lengths.
    ("Ya i ty", "\u042f \u0438 \u0442\u044b", "auto"),
    ("Git", "\u0917\u0940\u0924", "auto"),
    ("Ai Lamp", "\u611b Lamp", "auto"),
    ("Lampai Harbour", "Lamp\u02bbai Harbour", "auto"),
])
def test_a_symbol_for_a_plain_word_waits_even_on_a_certain_match(tag, released, mode):
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, title=tag, release_title=released))
    assert [(row["proposed_value"], row["mode"]) for row in compare_album(album)["rows"]] == [(released, mode)]


def test_an_edition_waits_with_the_styled_title_it_leaves():
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, title="Omega Lamp (Deluxe Edition)",
                            release_title="\u03a9mega Lamp"))
    assert _modes(album) == {("album", 0): "review", ("edition", 0): "review"}


def test_a_songs_small_fix_still_applies_on_an_uncertain_match():
    modes = _modes(_uncertain_lengths(_lantern()))
    assert modes[("title", 1)] == "auto"


def test_a_field_the_user_kept_stays_theirs_on_a_certain_match():
    kept = {("year", 0, 0, "1994", "1977"): "kept"}
    modes = _modes(_perfect(_lantern(exceptions=kept)))
    assert modes[("year", 0)] == "review"
    assert modes[("album", 0)] == "auto" and modes[("album_artist", 0)] == "auto"


def test_an_album_whose_only_difference_is_its_year_applies_it_on_a_certain_match():
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, proposals=[_YEAR]))
    assert _modes(album) == {("year", 0): "auto"}


def test_the_matchers_stored_certainty_decides_the_album_fields_not_every_tracks_agreement():
    # One length disagrees, so the tracks do not all agree; the matcher still holds the release certain.
    certain = _modes({**_uncertain_lengths(_lantern()), "certain_match": True})
    assert {certain[(field, 0)] for field in ("album", "year", "album_artist")} == {"auto"}
    # Every track agrees, and the matcher holds back on the release (it stored a certainty tier).
    held_back = _modes({**_perfect(_lantern()), "certain_match": False})
    assert {held_back[(field, 0)] for field in ("album", "year", "album_artist")} == {"review"}


def _unrelated(**extra):
    """A certain match whose title and artist share nothing with the album's; no length is known."""
    return _album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, title="Lantern Evenings",
                  release_title="Winter Orchard", artist_name="Robin Example", release_credit="Amberline",
                  certain_match=True, proposals=[_YEAR], **extra)


def test_an_unrelated_title_applies_only_where_the_songs_prove_the_release_whole_and_the_artist_once_approved():
    names = ("album", 0), ("album_artist", 0)
    whole = _modes(_perfect(_unrelated()))
    assert [whole[name] for name in names] == ["auto", "review"], "another artist's name waits however certain"
    missing = _perfect(_unrelated())
    missing["media"][0]["tracks"].append({"position": 3, "title": "Hidden Song", "length": 200_000})
    for held in (_unrelated(), _uncertain_lengths(_unrelated()), missing):
        modes = _modes(held)
        assert {modes[name] for name in (*names, ("year", 0))} == {"review"}, "certain, yet all wait together"
    # The release group is known: its year is the album's whatever it is called. A person's choice is no doubt.
    assert _modes({**_unrelated(), "group_known": True})[("year", 0)] == "auto"
    chosen = _modes({**_unrelated(), "artist_chosen": True})
    assert {chosen[name] for name in names} == {"auto"}


def test_one_disc_is_measured_by_its_own_songs_and_a_placeholder_is_no_name():
    disc = _unrelated(disc_position=2)
    disc["media"][0]["position"] = 2
    disc["media"].insert(0, {"position": 1, "title": "", "tracks": [{"position": 1, "title": "Other"}]})
    disc["pairing"] = {"match_quality": "order_exact", "pairing": {(1, 1): (2, 1), (1, 2): (2, 2)}}
    assert _modes(_perfect(disc))[("year", 0)] == "auto"
    nameless = _modes({**_unrelated(), "title": "Unknown Album", "artist_name": "Unknown Artist"})
    assert nameless[("album", 0)] == nameless[("album_artist", 0)] == "auto"
