"""Track titles written another way still name the release's songs (matcher 12).

A long title track is the album's song unless it lasts as long as the album's other songs together (a
whole-album file). Roman numerals, digits and number words are one number. A one-letter slip in a short title
counts with its length in place. A suite's shared head and its movement numbers ("Harbour Empire II. The
Crossing", "Part 2: The Crossing") stand aside. A title wholly inside the other, or half of it with the rest a
near word, counts with its length within 3 s. A file of no length is no song. An album title of symbols alone
agrees by its symbols, and one word beside edition words ("Live Lantern") partly; the artist's own release under
such a title decides on its tracks, a bonus track's length drifting further. Hand-built tracklists; nothing calls
MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import _contained_with_its_length, album_signals, title_agreement
from music_app.services.musicbrainz_release_identity import _credited_release, fold_copies
from music_app.services.musicbrainz_enrichment import _fetch_tracks
from music_app.services.musicbrainz_evidence import album_level
from music_app.services.musicbrainz_track_order import same_track_title
from tests.py.test_musicbrainz_partial_and_extra_editions import _decided


def _album(titles, seconds, title="Lantern Coast"):
    return {"title": title, "year": 2014, "tracks": [
        {"title": name, "duration_seconds": length, "disc_number": 1, "track_number": number}
        for number, (name, length) in enumerate(zip(titles, seconds), start=1)]}


def _signals(local, titles, seconds):
    return album_signals(local, {"first_release_date": "2014", "tracks": [
        {"title": name, "length": length * 1000} for name, length in zip(titles, seconds)]})


def _certain(signals):
    return _decided(signals)["state"] == "release"


# A long title track ---------------------------------------------------------------------------------

def test_a_long_title_track_is_a_song_unless_it_lasts_as_long_as_the_other_songs_together():
    songs = ["Copper Field", "Ember Road", "Quiet Hollow", "Glass Pier"]
    album = _album(["Lantern Coast", *songs], [1688, 467, 457, 289, 192])
    assert len(fold_copies(album)["tracks"]) == 5, "28 minutes beside 23 minutes of songs is a song of its own"
    rip = _album(["Lantern Coast", *songs], [1410, 467, 457, 289, 192])
    assert len(fold_copies(rip)["tracks"]) == 4, "the songs' total length is a whole-album file"


# Numbers ---------------------------------------------------------------------------------------------

def test_roman_numerals_digits_and_number_words_are_one_number():
    # A copy without its first track pairs the rest in order only when "tak 1" is "Tak I".
    local = _album(["Aorvin- tak 1", "Aorvin- tak 2", "Aorvin- tak 3", "Aorvin- tak 4"], [467, 457, 289, 192])
    remote = ["Lantern Coast", "Aorvin - Tak I", "Aorvin - Tak II", "Aorvin - Tak III", "Aorvin - Tak IV"]
    signals = _signals(local, remote, [1688, 468, 458, 289, 193])
    assert "incomplete" in signals and _certain(signals)
    # An edition and a bonus file: "Channel 1 Suite" is "Channel One Suite".
    titles = ["Channel 1 Suite (Tom Remix)", "Harbour 2 Lights", "Copper Field", "Ember Road"]
    local = _album([*titles, "Exit Lantern (cover) [Bonus]"], [315, 240, 200, 260, 440])
    signals = _signals(local, ["Channel One Suite (Tom remix)", "Harbour Two Lights", "Copper Field", "Ember Road"],
                       [315, 240, 200, 260])
    assert {"superset", "bonus_extras"} <= signals and "renamed_track" not in signals


# Short titles a letter off -------------------------------------------------------------------------

def test_a_short_title_a_letter_off_counts_with_its_length_in_place():
    seconds = [1358, 552, 576, 2164]
    local = _album(["Grey", "Wash", "Glide", "Lantern Coast"], seconds)
    signals = _signals(local, ["Gray", "Wish", "Glide", "Lantern Coast"], seconds)
    assert "track_list" in signals and _certain(signals)


def test_a_short_title_a_letter_off_at_another_length_is_another_song():
    local = _album(["Grey", "Wash", "Glide", "Lantern Coast"], [1358, 552, 576, 2164])
    assert "track_list" not in _signals(local, ["Gray", "Wish", "Glide", "Lantern Coast"], [1200, 640, 576, 2164])


# A suite's shared head -----------------------------------------------------------------------------

def test_a_suites_shared_head_and_movement_numbers_stand_aside():
    # One MusicBrainz length is another track's, so the lengths do not all fit in place.
    titles = ["Screams Behind the Gate", "Stargazer", "Event Horizon", "Random Tide", "The Crossing", "A Quest in Time",
              "Resistance", "Adrift"]
    seconds = [288, 418, 348, 424, 396, 476, 447, 288]
    remote = ["Screams Behind the Gate", "Stargazer", "Event Horizon", "Harbour Empire I. Random Tide",
              "Harbour Empire II. The Crossing", "Harbour Empire III. A Quest in Time", "Harbour Empire IV. Resistance",
              "Adrift"]
    signals = _signals(_album(titles, seconds, title="Harbour Empire"), remote, [288, 418, 424, *seconds[3:]])
    assert "track_list" in signals and _certain(signals)


def test_numbered_parts_before_a_colon_stand_aside_and_a_file_of_no_length_is_no_song():
    remote = ["Misty Field", "A Sign", "Deeper Into the Mud", "Completely Alone", "Move", "The Top / How Long"]
    seconds = [460, 512, 296, 728, 284, 626]
    parts = [f"Part {number}: {name}" for number, name in enumerate(remote[:-1], start=1)]
    local = _album(["Prologue", *parts, "Part 6: The Top", "How Long (hidden track)"], [0, *seconds[:-1], 364, 162])
    signals = _signals(local, remote, seconds)
    assert {"track_list", "track_count"} <= signals and _certain(signals)


# A title inside the other --------------------------------------------------------------------------

def test_a_title_inside_the_other_counts_with_its_length():
    remote = ["Second Battle", "Blue Mark", "Copper Field", "My Sweet Lantern", "Ember Road"]
    seconds = [8, 65, 200, 217, 240]
    local = _album(["Second Battle - Intro", "Blue Mark - Unplugged", "Copper Field",
                    "[Bonus] Tribute To Ada - My Sweet Lantern (Ada North)", "Ember Road"], seconds)
    signals = _signals(local, remote, [8, 65, 200, 217, 300])
    assert "track_list" in signals and _certain(signals)


def test_a_title_naming_only_the_others_bracketed_part_is_another_track():
    """"Finale" names only the part in brackets of "Harbour Clan (Finale)": another edition's track."""
    assert not _contained_with_its_length({"title": "Harbour Clan (Finale)", "duration_seconds": 143},
                                          {"title": "Finale", "length": 140000})
    assert _contained_with_its_length({"title": "Harbour Clan (Finale)", "duration_seconds": 143},
                                      {"title": "Harbour Clan", "length": 140000})


def test_half_a_title_counts_beside_its_length_but_not_at_another_length():
    remote = ["Racing the Horizon", "Turning the Lantern", "Copper Field"]
    local = _album(["Chasing The Horizon", "Burning The Lantern", "Copper Field"], [715, 353, 200])
    assert "track_list" in _signals(local, remote, [715, 353, 260])
    assert _certain(_signals(local, remote, [715, 353, 260]))
    assert "track_list" not in _signals(local, remote, [640, 290, 260])


# Album titles --------------------------------------------------------------------------------------

def test_a_title_of_symbols_alone_agrees_by_its_symbols():
    assert title_agreement("+ -", "+ \u2212") == "exact"
    assert title_agreement("+ -", "- +") is None
    assert title_agreement("+ -", "Lantern") is None


class _OwnSearch:
    """The artist's own release under a longer title ("Live Lantern Coast"), its last song a bonus track
    recorded elsewhere at another length."""

    def call(self, method, *args, **kwargs):
        if method == "search_releases":
            return {"releases": [{"id": "r-live", "release_group_id": "g-live", "title": "Live Lantern Coast",
                                  "date": "2010", "track_count": 5,
                                  "credits": [{"name": "Vela North", "artist_name": "Vela North"}]}]}
        if method == "search_release_groups":
            return {"release_groups": []}
        assert method == "lookup_release_tracklist"
        return {"release": {"id": args[0], "media": [{"position": 1, "tracks": [
            {"position": n, "title": title, "length": seconds * 1000} for n, (title, seconds) in enumerate(
                zip(["Part XV", "Part VI", "Part V", "Copper Field", "Ember Road"], [177, 124, 309, 272, 355]),
                start=1)]}], "artist_credit": [{"name": "Vela North", "artist_mbid": "a-1"}]}}


def test_the_artists_own_release_under_a_longer_title_decides_with_a_bonus_track_at_another_length():
    album = _album(["Part XV", "Part VI", "Part V", "Copper Field (Bonus Track)", "Ember Road (Bonus Track)"],
                   [177, 124, 309, 272, 322])
    album["year"] = 2010
    decided, release = _credited_release(album, "Vela North", _OwnSearch())
    assert (decided["state"], release["id"]) == ("release", "r-live")
    assert "durations" in decided["signals"]


def test_a_one_word_title_is_partly_a_title_adding_only_an_edition_word():
    assert title_agreement("Lantern", "Live Lantern") == "partial"
    assert title_agreement("Lantern", "Lantern (Acoustic)") is not None
    assert title_agreement("Lantern", "Harbour Lantern") is None


# A looser fit gives way -------------------------------------------------------------------------------

class _TwoGroups:
    """A compilation group retitling half the songs ("Lantern Road Beyond", "After Dune") first in line; the
    album's own group with its titles."""
    remaining = 100
    titles = ["Copper Field", "Lantern Road", "Quiet Hollow", "Glass Pier", "Dune", "Ember Gate"]
    seconds = [351, 247, 237, 160, 342, 205]
    groups = {"compilation": ("rel-compilation", ["Copper Field", "Lantern Road Beyond", "Quiet Hollow",
                                                  "Glass Pier Waltz", "After Dune", "Ember Gate"]),
              "album": ("rel-album", titles)}

    def call(self, method, group_id, **kwargs):
        release, titles = self.groups[group_id]
        tracks = [{"position": number, "title": title, "length": length * 1000}
                  for number, (title, length) in enumerate(zip(titles, self.seconds), start=1)]
        if method == "release_group_editions":
            return {"classification": "complete", "releases": [{"id": release, "media": [
                {"position": 1, "format": "CD", "tracks": tracks}]}]}
        if kwargs.get("exclude"):
            return {"classification": "not_found", "tracks": []}
        return {"classification": "complete", "release_id": release, "other_releases": False,
                "tracks": [{"title": track["title"], "length": track["length"]} for track in tracks]}


def test_a_release_fitting_by_looser_titles_gives_way_to_one_with_every_title():
    album = _album(_TwoGroups.titles, _TwoGroups.seconds)
    evidence = {"title": "exact", "group": {"id": "compilation", "title": "Lantern Coast"},
                "remote": {"first_release_date": "2014"}, "signals": set(), "level": album_level("exact", set()),
                "release_id": None, "disc": None,
                "alternatives": [({"id": "album", "title": "Lantern Coast", "first_release_date": "2014"}, "exact")]}
    assert _fetch_tracks(evidence, album, _TwoGroups()) is True
    assert evidence["release_id"] == "rel-album"


# A title and its translation ---------------------------------------------------------------------------

def test_a_title_written_beside_its_translation_is_either_title():
    assert same_track_title("The Copper Express", "Медный Экспресс · The Copper Express")
    assert same_track_title("Медный Экспресс", "Медный Экспресс · The Copper Express")
    assert same_track_title("The Pain of Ash", "Ash Agrysy = The Pain Of Ash") is False, "the same script: one title"
    assert same_track_title("Lantern Bay", "Фонарная бухта = Lantern Bay")


def test_a_title_with_umlauts_is_also_the_one_that_spells_them_out_and_never_the_other_way_round():
    from music_app.services.musicbrainz_evidence import title_agreement

    assert title_agreement("Nebelhoerner ueber dem Faehrhafen", "Nebelhörner über dem Fährhafen") == "exact"
    assert title_agreement("Nebelhörner über dem Fährhafen", "Nebelhoerner ueber dem Faehrhafen") == "exact"
    assert title_agreement("Nebelhorner uber dem Fahrhafen", "Nebelhörner über dem Fährhafen") == "exact", "as before"
    # "ue" in a word without an umlaut stays what it is.
    assert title_agreement("Blue", "Blu") != "exact"
    assert title_agreement("True Hue", "Tru Hu") != "exact"
