"""An instrumental take, a part of a series and a title's own words: what never matches and what never goes."""
from __future__ import annotations

import re

import pytest

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_correction_kinds import compare_album
from music_app.services.musicbrainz_discogs_fallback import _certain_album, release_by_lengths
from music_app.services.musicbrainz_release_identity import (
    _complete, _is_another_part, _is_another_version, _is_another_version_s_disc, _release_or_disc)
from music_app.services.musicbrainz_track_order import pair_tracks, release_signals
from music_app.services.release_versions import (
    PART_IN_TITLE, _named_part, album_loses_part, is_instrumental, marked_files, names_another_part, song_loses_part,
    with_version_words, without_added_marker)

SONGS = ("Copper Lantern", "Quiet Harbour", "Seven Tides", "Paper Lighthouse")


def _files(titles=SONGS, seconds=(200, 210, 220, 230)):
    return [{"id": number, "disc_number": 1, "track_number": number, "title": title, "duration_seconds": length}
            for number, (title, length) in enumerate(zip(titles, seconds), 1)]


def _listed(titles=SONGS, seconds=(200, 210, 220, 230), **mark):
    return [{"position": number, "title": title, "length": length * 1000, **mark}
            for number, (title, length) in enumerate(zip(titles, seconds), 1)]


@pytest.mark.parametrize(("title", "instrumental"), [
    ("Seven Tides (Instrumental)", True), ("Seven Tides [instrumental version]", True), ("Seven Tides - Instrumental", True),
    ("Seven Tides (instrumental) (2020)", True), ("Семь волн (инструментал)", True), ("Семь волн (инстр.)", True),
    ("Seven Tides", False), ("Seven Tides (Live)", False),
    ("Seven Tides (Inst.)", True), ("Seven Tides: a. Shore (Instrumental), b. Bay", None)])
def test_a_title_is_instrumental_when_it_says_so_of_the_whole_song(title, instrumental):
    assert is_instrumental({"title": title}) is instrumental


@pytest.mark.parametrize(("album_title", "mark"), [("Lantern Gate: Instrumentals", {}), ("Lantern Gate", {"instrumental": True})])
def test_an_instrumental_and_a_vocal_release_share_no_tracklist(album_title, mark):
    signals = release_signals({"title": album_title, "tracks": _files()}, {"tracks": _listed(**mark)})
    assert "tracks_differ" in signals and not signals & {"track_list", "durations"}


def test_an_instrumental_release_is_the_instrumental_album():
    signals = release_signals({"title": "Lantern Gate: Instrumentals", "tracks": _files()},
                              {"tracks": _listed(instrumental=True)})
    assert {"track_list", "track_count", "durations"} <= signals


@pytest.mark.parametrize("marked_side", ["file", "release"])
def test_one_marked_song_keeps_its_pairing_unless_the_lengths_disagree_or_the_release_holds_both_takes(marked_side):
    titles = [*SONGS[:3], "Paper Lighthouse (Instrumental)"]
    files, listed = (_files(titles), _listed()) if marked_side == "file" else (_files(), _listed(titles))
    assert {"track_list", "track_count"} <= release_signals({"title": "Lantern Gate", "tracks": files}, {"tracks": listed})

    def paired(tracks):
        found = pair_tracks(files, {"media": [{"position": 1, "tracks": tracks}]})
        assert found["quality"] == "order_exact" or len(found["pairing"]) < 4
        return [(item["track_number"], item["release_position"]) for item in found["pairing"]]

    in_place = [(1, 1), (2, 2), (3, 3)]
    assert paired(listed) == [*in_place, (4, 4)]
    assert paired([*listed[:3], {**listed[3], "length": None}]) == [*in_place, (4, 4)]
    assert paired([*listed[:3], {**listed[3], "length": listed[3]["length"] + 60_000}]) == in_place
    # With both takes on the release, only the file's own will do.
    other = {**listed[3], "position": 5, "title": files[3]["title"]}
    assert paired([*listed, other]) == [*in_place, (4, 5)]
    assert paired([*listed, {**other, "length": listed[3]["length"] + 60_000}]) == in_place


def test_a_song_the_album_holds_twice_pairs_with_either_take():
    files = marked_files([*_files(), *({**track, "id": track["id"] + 4, "disc_number": 2} for track in _files())], "Lantern Gate")
    paired = pair_tracks(files, {"media": [{"position": 1, "tracks": _listed()},
                                           {"position": 2, "tracks": _listed(instrumental=True)}]})
    assert [(item["disc_number"], item["release_disc"]) for item in paired["pairing"]] == [(1, 1)] * 4 + [(2, 2)] * 4


def test_the_instrumental_disc_of_a_set_is_chosen_over_the_vocal_one():
    release = {"id": "set", "release_group_id": "group", "title": "Lantern Gate", "date": "2020"}
    full = {**release, "media": [{"position": 1, "title": "Songs", "tracks": _listed()},
                                 {"position": 2, "title": "Songs (instrumental)", "tracks": _listed(instrumental=True)}]}
    found = _release_or_disc({"title": "Lantern Gate Instrumental", "tracks": _files()}, release, full, "tracks")
    assert found["disc"] == 2


@pytest.mark.parametrize(("signals", "disc_title", "refused"), [
    (["track_count", "track_list"], "Far Shore", True), (["durations", "track_count", "track_list"], "Far Shore", False),
    (["track_count", "track_list"], "Far Shore 2021", False)])
def test_a_disc_of_another_year_s_version_needs_agreeing_lengths(signals, disc_title, refused):
    release = {"title": "Lantern Gate + Far Shore", "date": "2019", "media": [
        {"position": 1, "title": "Lantern Gate"}, {"position": 2, "title": disc_title}]}
    result = {"disc_position": 2, "signals": signals}
    assert _is_another_version_s_disc({"title": "Far Shore (2021 Version)"}, result, release, {}) is refused


def test_the_client_marks_an_instrumental_release_disc_or_recording():
    def track(title, note=""):
        return {"title": title, "length": 1000, "recording": {"id": "0" * 8 + "-0000-4000-8000-" + "0" * 12, "disambiguation": note}}
    payload = {"title": "Lantern Gate", "media": [
        {"position": 1, "format": "CD", "track-count": 2, "tracks": [track("Shore"), track("Bay", "instrumental version")]},
        {"position": 2, "format": "CD", "title": "Instrumentals", "track-count": 1, "tracks": [track("Shore")]}]}
    client = MusicBrainzClient(user_agent="Test", get_json=lambda *_args, **_kwargs: (payload, {}))
    media = client.lookup_release_tracklist("11111111-1111-4111-8111-111111111111")["release"]["media"]
    assert [[bool(item.get("instrumental")) for item in medium["tracks"]] for medium in media] == [[False, True], [True]]


@pytest.mark.parametrize(("title", "note", "discs", "marked"), [
    ("Lantern Gate", "limited edition with Instrumental Tides bonus disc", ["Studio", "Pier", "Instrumental Tides"],
     [False, False, True]),
    ("Lantern Gate", "limited edition with instrumental bonus disc", ["", ""], [False, False]),
    ("Lantern Gate", "vocal and instrumental versions", ["", ""], [False, False]),
    ("Lantern Gate", "instrumental", ["", "Instrumentals"], [False, True]),
    ("Lantern Gate + Instrumentals", "", ["", "Instrumentals"], [False, True]),
    # Of the whole release.
    ("Lantern Gate", "instrumental", ["", ""], [True, True]),
    ("Lantern Gate", "limited edition, instrumental", [""], [True]),
    ("Lantern Gate (Instrumentals)", "", ["One", "Two"], [True, True]),
    ("Lantern Gate: Bonus Instrumentals", "", [""], [True])])
def test_a_note_of_an_instrumental_disc_marks_that_disc_alone(title, note, discs, marked):
    payload = {"title": title, "disambiguation": note, "media": [
        {"position": place, "format": "CD", "title": name, "track-count": 1, "tracks": [{"title": "Shore", "length": 1000}]}
        for place, name in enumerate(discs, 1)]}
    client = MusicBrainzClient(user_agent="Test", get_json=lambda *_args, **_kwargs: (payload, {}))
    media = client.lookup_release_tracklist("11111111-1111-4111-8111-111111111111")["release"]["media"]
    assert [bool(medium["tracks"][0].get("instrumental")) for medium in media] == marked


@pytest.mark.parametrize(("title", "names", "disc", "refused"), [
    ("Harbour Vol. 2", ["Harbour"], None, True),
    ("Harbour Vol. 2", ["Harbour, Volume 3"], None, True),
    ("Harbour Vol. 2", ["Harbour, Part II"], None, False),
    ("Harbour (Tide Road III)", ["Harbour", "Harbour (Tide Road III)"], None, False),
    ("Harbour 2 (Glass)", ["Harbour"], None, True),
    ("Harbour II: Far Shore", ["Far Shore"], None, True),
    ("Harbour Volume 3: Far Shore", ["Harbour"], 3, False),
    ("Harbour Volume 3: Far Shore", ["Harbour"], 2, True),
    ("Гавань. Часть 1", ["Гавань. Часть первая"], None, False),
    ("Гавань 2", ["Гавань"], None, True),
    ("Harbour", ["Harbour, Vol. 1"], None, False),
    ("Harbour (CD 2)", ["Harbour"], None, False),
    ("CD 2 - Harbour", ["Harbour"], None, False),
    ("Harbour 86", ["Harbour"], None, False),
    ('Harbour 10"', ["Harbour"], None, False),
    ("Concerto No. 3", ["Concerto"], None, False),
    ("ABCDE-1", ["Harbour"], None, False),
    ("The Harbour of Odin", ["Harbour"], None, False),
    ("Долгая Тень", ["Гавань"], None, False),
])
def test_a_numbered_part_needs_its_number_on_the_release(title, names, disc, refused):
    assert names_another_part(title, names, disc=disc, release_title=names[0]) is refused


_AGREES = {"signals": ["durations", "track_count", "track_list"]}


# A release with any length asks for nothing more.
_NOTHING_ASKED = object()


def test_a_release_names_its_part_in_its_group_note_disc_or_series():
    album, plain = {"title": "Harbour Vol. 2"}, {"title": "Harbour"}
    assert _is_another_part(album, {"signals": []}, plain, {"title": "Harbour"}, _NOTHING_ASKED)
    for release, group in ((plain, {"title": "Harbour, Volume 2"}), ({**plain, "disambiguation": "volume II"}, {}),
                           ({**plain, "media": [{"position": 1, "title": "Harbour 2"}]}, {}),
                           ({**plain, "series": [{"name": "Tides", "number": "2"}]}, {})):
        assert not _is_another_part(album, {"signals": []}, release, group, _NOTHING_ASKED)


@pytest.mark.parametrize(("title", "release", "signals", "refused"), [
    ("Harbour 2 (Glass)", {"title": "Harbour"}, ["durations", "track_list"], False),
    ("Harbour Act I: Far Shore", {"title": "Far Shore"}, ["durations", "track_list"], False),
    # Songs or lengths that do not agree: three albums named after the artist, or another album of a volume's name.
    ("Harbour 2 (Glass)", {"title": "Harbour"}, ["track_list"], True),
    ("Harbour 2 (Glass)", {"title": "Harbour"}, ["durations"], True),
    ("Harbour Volume 7: Far Shore", {"title": "Far Shore"}, ["track_list", "lengths_unknown"], True),
    # Another part, wherever the release names it.
    ("Harbour III", {"title": "Harbour II"}, ["durations", "track_list"], True),
    ("Harbour III", {"title": "Harbour", "disambiguation": "volume 2"}, ["durations", "track_list"], True),
    ("Harbour III", {"title": "Harbour", "series": [{"name": "Harbour", "number": "2"}]}, ["durations", "track_list"], True),
    # A place in a series of another name is no part of this one.
    ("Harbour III", {"title": "Harbour", "series": [{"name": "Tide Archive", "number": "41"}]},
     ["durations", "track_list"], False)])
def test_a_release_naming_no_part_is_the_numbered_album_where_songs_and_lengths_agree(title, release, signals, refused):
    assert _is_another_part({"title": title}, {"signals": signals}, release, {"title": release["title"]},
                            _NOTHING_ASKED) is refused
    # The release group is asked as the release is.
    assert _is_another_part({"title": "Harbour III"}, _AGREES, {"title": "Harbour"}, {"title": "Harbour, Vol. 2"},
                            _NOTHING_ASKED)


def test_the_numbered_album_of_a_release_naming_no_part_keeps_its_title():
    for tag, title in (("Harbour 2 (Glass)", "Harbour"), ("Harbour Act I: Far Shore", "Far Shore"),
                       ("Harbour Volume 7: Far Shore +", "Far Shore Plus"), ("EPs III: Far Shore", "Far Shore")):
        assert _changes(tag, title, SONGS, SONGS) == {}
        assert _changes(tag, title, SONGS, SONGS, release_group_title=title) == {}


@pytest.mark.parametrize("title", [
    "Harbour Vol. 2", "Harbour II: Far Shore", "Harbour Ⅱ", "Harbour Part Two", "HARBOUR PART TWO", "Гавань. Часть 1",
    "Гавань. Первая часть", "ГАВАНЬ. ЧАСТЬ ВТОРАЯ", "Гавань. Том два", "Act I - Harbour", "Гавань. Часть десятая",
    "Harbour Vol.IV"])
def test_the_sweep_s_pattern_finds_every_title_that_names_a_part(title):
    assert _named_part(title) and re.search(PART_IN_TITLE, title)


def test_the_sweep_s_pattern_leaves_a_title_that_names_none():
    assert not any(re.search(PART_IN_TITLE, title) for title in ("Harbour", "Viva Lantern", "Stone Oneness", "Гавань"))


def test_a_discogs_release_of_the_same_lengths_is_no_other_part_or_take():
    release = {"id": 5, "title": "Harbour", "year": "1999", "artists": [{"name": "Ada North"}], "barcodes": [],
               "tracks": [{**track, "disc": 1, "position": str(track["position"]), "title": f"Song {track['position']}"}
                          for track in _listed()]}
    album = {"id": 1, "title": "Harbour", "local_name": "Ada North", "tracks": _files()}
    assert release_by_lengths(album, [("title", release)])["discogs_release_id"] == 5
    for title in ("Harbour Vol. 2", "Harbour (Instrumental)"):
        assert release_by_lengths({**album, "title": title}, [("title", release)]) is None


@pytest.mark.parametrize(("title", "listed", "seconds", "found"), [
    ("Harbour", SONGS, 0, True), ("Harbour", SONGS, 25, False), ("Harbour", tuple("abcd"), 0, False),
    ("Harbour Vol. 3", SONGS, 0, False), ("Harbour Vol. 2", SONGS, 25, True)])
def test_a_discogs_release_naming_no_part_is_the_numbered_album_where_songs_and_lengths_agree(title, listed, seconds, found):
    tracks = [{**track, "disc": 1, "length": track["length"] + seconds * 1000 * (-1) ** track["position"]}
              for track in _listed(listed)]
    release = {"id": 5, "title": title, "year": "1999", "artists": [{"name": "Ada North"}], "barcodes": [], "tracks": tracks}
    album = {"id": 1, "title": "Harbour Vol. 2", "local_name": "Ada North", "tracks": _files()}
    assert bool(_certain_album(album, "exact", release, "1999")) is found


@pytest.mark.parametrize(("tag", "source", "kept"), [
    ("Shore (Live)", "The Shore", "The Shore (Live)"),
    ("Shore (Live) [Deluxe Edition]", "Shore", "Shore (Live)"),
    ("Shore - Live at the Pier", "Shore", "Shore - Live at the Pier"),
    ("Shore (Demo)", "Shore (demo version)", "Shore (demo version)"),
    ("Shore (Unplugged)", "Shore (acoustic)", "Shore (acoustic)"),
    ("Берег (концертная запись)", "Берег", "Берег (концертная запись)"),
    ("Shore (Original Mix)", "Shore", "Shore"),
    ("Shore (2005 Remastered)", "Shore", "Shore"),
    ("Live at the Pier", "The Pier", None),
])
def test_a_title_never_loses_the_words_that_name_its_version(tag, source, kept):
    assert with_version_words(tag, source) == kept


def test_a_title_never_loses_its_part_number():
    assert album_loses_part("Harbour Vol. 2", "Harbour") and not album_loses_part("Harbour Vol. 2", "Harbour, Volume II")
    assert song_loses_part("Harbour, Pt. 2", "Harbour")
    assert not song_loses_part("Harbour 2", "Harbour") and not song_loses_part("Harbour, Pt. 2", "Harbour (3)")


def _compared(album_title, release_title, titles, listed, source="musicbrainz", **album):
    files = [{**track, "track_id": track["id"], "artist": "Ada North"} for track in _files(titles)]
    credit = [{"name": "Ada North"}]
    return compare_album({
        "title": album_title, "release_title": release_title, "artist_name": "Ada North", "release_credit": "Ada North",
        "release_credit_parts": credit, "tracks": files, "source": source, "certain_match": True,
        "media": [{"position": 1, "tracks": [{**track, "artist_credit": credit} for track in _listed(listed)]}],
        "pairing": {"match_quality": "order_exact"}, **album})


def _changes(*album, **details):
    return {(row["field"], row["track_number"]): row["proposed_value"] for row in _compared(*album, **details)["rows"]}


@pytest.mark.parametrize(("tag", "source", "rest"), [
    ("Shore", "Shore (live)", "Shore"), ("shore", "Shore (demo)", "Shore"), ("Shore", "Shore [Remix]", "Shore"),
    ("Shore", "Shore - Acoustic", "Shore"), ("Shore", "Shore (Rowan Vale remix)", "Shore"),
    ("Shore", "Shore (live acoustic)", "Shore"), ("Берег", "Берег (концертная версия)", "Берег"),
    ("Shore (live)", "Shore (live) (acoustic)", "Shore (live)"),
    # Another word added, none added, one lost, a word of the name itself, or an edition's or a guest's with it.
    ("Shore", "Shore (radio edit)", None), ("Shore", "Shore (2011 remaster)", None), ("Shore", "Shore", None),
    ("Shore (live)", "Shore", None), ("Shore (live)", "Shore (demo)", None), ("Shore", "Live at the Shore", None),
    ("Shore", "Shore (karaoke)", None), ("Shore", "Shore (en vivo)", None),
    ("Shore", "Shore (live, 2011 remaster)", None), ("Shore", "Shore (live edit)", None),
    ("Shore", "Shore (feat. Rowan Vale) (live)", "Shore (feat. Rowan Vale)"),
    ("Shore", "Shore (live feat. Rowan Vale)", None), ("Shore", "Shore (live) (radio edit)", None)])
def test_the_title_without_the_marker_a_source_adds(tag, source, rest):
    assert without_added_marker(tag, source) == rest


def test_the_comparison_keeps_version_words_and_parts_and_applies_the_rest():
    changes = _changes("Harbour Vol. 2", "Harbour", ["Copper Lantrn (Live)", "Quiet Harbour (Live)", *SONGS[2:]], SONGS)
    assert changes == {("title", 1): "Copper Lantern (Live)"}


@pytest.mark.parametrize("word", ["live", "demo", "acoustic", "remix", "instrumental"])
def test_a_title_gains_the_version_the_release_names_and_never_loses_its_own(word):
    marked = [*SONGS[:3], f"Paper Lighthouse ({word})"]
    assert _changes("Lantern Gate", "Lantern Gate", SONGS, marked) == {("title", 4): f"Paper Lighthouse ({word})"}
    assert _changes("Lantern Gate", "Lantern Gate", marked, SONGS) == {}


def test_a_live_song_pairs_with_the_plain_one_only_while_their_lengths_agree():
    files, listed = _files([*SONGS[:3], "Paper Lighthouse (Live)"]), _listed()

    def paired(tracks, **release):
        return [item["track_number"] for item in pair_tracks(files, {"media": [{"position": 1, "tracks": tracks}], **release})["pairing"]]

    longer = [*listed[:3], {**listed[3], "length": listed[3]["length"] + 20_000}]
    assert paired(listed) == [1, 2, 3, 4] and paired(longer) == [1, 2, 3]
    # On a live release every song is live, whether its title says so or not.
    assert paired(longer, title="Lantern Gate (live)") == [1, 2, 3, 4]


@pytest.mark.parametrize(("title", "songs", "release", "group", "signals", "refused"), [
    ("Lantern Gate (Live)", SONGS, {}, {}, ["track_list"], True),
    ("Lantern Gate", [f"{song} (Demo)" for song in SONGS], {}, {}, ["track_list"], True),
    ("Lantern Gate (Live)", SONGS, {}, {}, ["track_list", "durations"], False),
    ("Lantern Gate (Live)", SONGS, {}, {"secondary_types": ["Live"]}, ["track_list"], False),
    ("Lantern Gate (Acoustic)", SONGS, {"disambiguation": "acoustic"}, {}, ["track_list"], False),
    ("Lantern Gate", [*SONGS[:3], "Paper Lighthouse (Live)"], {}, {}, ["track_list"], False)])
def test_a_whole_album_of_other_versions_is_not_the_plain_album(title, songs, release, group, signals, refused):
    album = {"title": title, "tracks": _files(songs)}
    found = {"title": "Lantern Gate", "media": [{"position": 1, "tracks": _listed()}], **release}
    assert _is_another_version(album, {"signals": signals}, found, {"title": "Lantern Gate", **group}) is refused


@pytest.mark.parametrize(("title", "kinds", "state"), [
    ("Lantern Gate (Live)", [], "unresolved"), ("Lantern Gate (Live)", ["Live"], "release_group"),
    ("Lantern Gate", [], "release_group")])
def test_a_live_album_does_not_keep_the_plain_album_s_group(title, kinds, state):
    class Mirror:
        refused = ()

        def call(self, name, group_id):
            assert name == "lookup_release_group"
            return {"release_group": {"mbid": group_id, "title": "Lantern Gate", "secondary_types": kinds}}

    result = {"local_album_id": 1, "local_title": title, "state": "release_group", "release_group_mbid": "g",
              "release_mbid": None, "signals": ["track_count"], "title_agreement": "exact", "disc_position": None}
    results = [result]
    _complete([{"id": 1, "title": title, "tracks": _files(SONGS)}], results, Mirror(), {})
    assert results[0]["state"] == state


@pytest.mark.parametrize(("bonus", "refused"), [(["Paper Lighthouse (live)", "Copper Lantern (live)"], False), ([], True)])
def test_a_folder_of_an_edition_s_live_bonus_songs_is_that_edition(bonus, refused):
    files = _files(["Paper Lighthouse [Live in Town]", "Copper Lantern [Live in Town]"])
    release = {"title": "Lantern Gate", "media": [{"position": 1, "tracks": [
        {**track, "position": place} for place, track in enumerate(
            [*_listed(), *_listed(bonus)], start=1)]}]}
    pairing = pair_tracks(files, release)["pairing"]
    result = {"signals": ["track_list"], "edition": {"track_pairing": pairing}}
    assert [pair["release_position"] for pair in pairing if bonus] == ([5, 6] if bonus else [])
    assert _is_another_version({"title": "Lantern Gate (Deluxe)", "tracks": files}, result, release, {}) is refused


def test_the_guard_counts_the_source_s_own_titles_where_the_tag_keeps_its_words():
    # Two of four titles the source rewrites, each kept as tagged; the third differs in its case alone.
    ours = ["Chapter One - Copper Lantern", "Chapter Two - Hollow Weather", "Paper lighthouse", SONGS[3]]
    theirs = ["Copper Lantern", "Hollow Weather", "Paper Lighthouse", SONGS[3]]
    result = _compared("Lantern Gate", "Lantern Gate", ours, theirs)
    assert [(row["field"], row["track_number"], row["mode"]) for row in result["rows"]] == [("title", 3, "review")]
    assert result["review_whole"] is True
    assert _compared("Lantern Gate", "Lantern Gate", [ours[0], *SONGS[1:2], ours[2], SONGS[3]],
                     [theirs[0], *SONGS[1:2], theirs[2], SONGS[3]])["review_whole"] is False


def test_no_tag_loses_an_accent():
    bare = {"release_credit": "Ada North", "release_credit_parts": [{"name": "Ada North"}]}
    assert _changes("Lantern Gâte", "Lantern Gate", ["Copper Läntern", *SONGS[1:]], SONGS) == {}
    assert _changes("Lantern Gate", "Lantern Gâte", ["Copper Läntrn", *SONGS[1:]], ["Copper Lantern", *SONGS[1:]]) == {
        ("album", 0): "Lantern Gâte", ("title", 1): "Copper Lantern"}
    assert _changes("Harbour", "Harbour", SONGS, SONGS, artist_name="Áda North", **bare) == {}


def test_the_comparison_takes_only_the_capitals_the_language_writes():
    tags = ["The Copper of the Lantern", "the quiet harbour", "Тихая Гавань", "Семь волн"]
    listed = ["The Copper Of The Lantern", "The Quiet Harbour", "Тихая гавань", "Семь Волн"]
    for source in ("musicbrainz", "discogs"):
        assert _changes("Harbour of the Tides", "Harbour Of The Tides", tags, listed, source) == {
            ("title", 2): "The Quiet Harbour", ("title", 3): "Тихая гавань"}


def test_discogs_never_recases_a_name():
    lower = {"release_credit": "ADA NORTH", "release_credit_parts": [{"name": "ADA NORTH"}]}
    assert _changes("Harbour", "Harbour", SONGS, SONGS, "discogs", **lower) == {}
    assert _changes("Harbour", "Harbour", SONGS, SONGS, **lower) == {("album_artist", 0): "ADA NORTH"}
