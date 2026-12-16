"""Artist identity on album evidence: name keys only retrieve candidates."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services.musicbrainz_evidence import (
    album_level,
    album_rank,
    album_signals,
    assign_albums,
    candidate_name_keys,
    decide,
    group_title_keys,
    name_keys,
    name_relation,
    ranked_title_matches,
    title_agreement,
    title_keys,
)
from music_app.services.musicbrainz_matching import native_name

CASES = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "musicbrainz" / "artist-search-cases.json")
    .read_text(encoding="utf-8")
)
TRACKS = [{"title": "Opening", "duration_seconds": 200}, {"title": "Closing", "duration_seconds": 300}]
REMOTE_TRACKS = [{"title": "Opening", "length": 200000}, {"title": "Closing", "length": 300000}]


def _evidence(local_name, local_titles, candidate):
    """A candidate scored like the resolver does, with matching years and tracks."""
    albums = []
    for title in local_titles:
        agreement = next((title_agreement(title, remote, (local_name,))
                          for remote in candidate.get("release_titles") or []
                          if title_agreement(title, remote, (local_name,))), None)
        local = {"title": title, "year": 2000, "tracks": TRACKS}
        signals = album_signals(local, {"first_release_date": "2000", "tracks": REMOTE_TRACKS}) if agreement else set()
        albums.append({"title": agreement, "signals": signals, "level": album_level(agreement, signals)})
    return {**candidate, "albums": albums,
            "name_agrees": bool(candidate_name_keys(candidate) & name_keys(local_name)), "credit_agrees": False}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["case"])
def test_approved_artist_matching_matrix(case):
    local = case["local_evidence"]
    titles = [credit["title"] for credit in local.get("release_credits") or []]

    result = decide([_evidence(local["name"], titles, candidate) for candidate in case["candidates"]])

    assert result["classification"] == case["expected_classification"]
    assert (result.get("selected") or {}).get("mbid") == case.get("expected_mbid")


FULL = {"year", "track_count", "track_list", "durations"}


def _candidate(mbid, levels, *, name=True, credit=False, score=100, signals=(), canonical=None, sibling=False):
    return {"mbid": mbid, "score": score, "name_agrees": name, "credit_agrees": credit, "sibling": sibling,
            "canonical_name": canonical or mbid,
            "albums": [{"level": level, "signals": set(signals)} for level in levels]}


def test_a_strong_single_album_wins_when_the_runner_up_has_no_agreeing_album():
    # Dragonfly and Walrus: one local album; other same-name bands share at most its title.
    result = decide([_candidate("spanish", ["strong"]), _candidate("swiss", ["title"]), _candidate("us", [None])])

    assert result["classification"] == "matched"
    assert result["selected"]["mbid"] == "spanish"


def test_a_runner_up_with_agreeing_albums_loses_only_to_twice_the_score_and_two_more_albums():
    # Alice Cooper: the singer agrees on 20 albums, the 1964-74 band on 7.
    singer = _candidate("singer", ["strong"] * 3 + ["agree"] * 17)
    band = _candidate("band", ["strong"] * 2 + ["agree"] * 5)

    result = decide([band, singer])

    assert result["classification"] == "matched"
    assert result["selected"]["mbid"] == "singer"


@pytest.mark.parametrize(("winner", "runner"), [
    (["strong", "agree", None], [None, None, "agree"]),                  # twice the score, one more album
    (["strong", "strong", None, None], [None, None, "strong", "strong"]),  # same-name bands, albums split
])
def test_an_undecided_margin_stays_multiple_matches(winner, runner):
    result = decide([_candidate("first", winner), _candidate("second", runner)])

    assert result["classification"] == "ambiguous"
    assert {candidate["mbid"] for candidate in result["candidates"]} == {"first", "second"}


def test_the_winner_needs_a_strong_album():
    result = decide([_candidate("only", ["agree", "agree"])])

    assert result["classification"] == "unconfirmed"


@pytest.mark.parametrize("levels", [[], ["title"], [None, None]], ids=["no-albums", "title-only", "other-albums"])
def test_no_candidate_is_accepted_without_album_agreement(levels):
    result = decide([_candidate("named", levels)])

    assert result["classification"] == "unconfirmed"
    assert "selected" not in result


def test_name_only_candidates_stay_multiple_matches():
    result = decide([_candidate("one", []), _candidate("two", [])])

    assert result["classification"] == "ambiguous"


def test_a_release_credited_under_the_local_name_needs_its_credit_and_tracks():
    # 3 Crows: no artist has the name; the release is credited "3 Crows" on Chris Buck.
    credited = _candidate("chris-buck", ["strong"], name=False, credit=True)
    assert decide([credited])["classification"] == "matched"

    elsewhere = _candidate("erik-mongrain", ["strong"], name=False, credit=False)
    result = decide([elsewhere], "Fleetwood")
    assert result["classification"] == "unconfirmed", "one album under an unrelated name is offered, not accepted"
    assert [candidate["mbid"] for candidate in result["candidates"]] == ["erik-mongrain"]


def test_an_album_two_candidates_agree_on_goes_to_the_stronger_evidence():
    # Etherna, Ibis, Odyssey: one band holds both albums, a namesake shares one title only.
    full = _candidate("full", ["strong", "strong"], signals=FULL)
    subset = _candidate("subset", [None, "agree"], signals={"year"})

    result = decide([subset, full], "Etherna")

    assert result["classification"] == "matched"
    assert result["selected"]["mbid"] == "full"


def test_equal_evidence_on_the_same_album_proves_neither_and_tracks_break_the_tie():
    tied = decide([_candidate("first", ["strong"], signals={"year", "track_count"}),
                   _candidate("second", ["strong"], signals={"year", "track_count"})], "Oasis")
    assert tied["classification"] == "ambiguous"

    broken = decide([_candidate("first", ["strong"], signals=FULL),
                     _candidate("second", ["strong"], signals={"year", "track_count"})], "Oasis")
    assert broken["classification"] == "matched"
    assert broken["selected"]["mbid"] == "first"


def test_albums_decide_another_name_on_two_strong_albums_or_one_confirmed_album_of_a_related_name():
    # PFM: two strong albums under "Premiata Forneria Marconi".
    two = decide([_candidate("pfm", ["strong", "strong"], name=False, canonical="Premiata Forneria Marconi")], "PFM")
    assert two["classification"] == "matched"

    # Eric Mongrain's one album, tracks confirmed, under "Erik Mongrain".
    spelling = decide([_candidate("erik", ["strong"], name=False, signals=FULL, canonical="Erik Mongrain")],
                      "Eric Mongrain")
    assert spelling["classification"] == "matched"

    unconfirmed_tracks = decide([_candidate("erik", ["strong"], name=False, signals={"year", "track_count"},
                                            canonical="Erik Mongrain")], "Eric Mongrain")
    assert unconfirmed_tracks["classification"] == "unconfirmed"


def test_alan_parsons_project_goes_to_the_artist_its_album_belongs_to():
    """Owner: albums decide which of The Alan Parsons Project and Alan Parsons a tag is."""
    solo = _candidate("alan-parsons", ["strong"], name=False, signals=FULL, canonical="Alan Parsons")
    project = _candidate("the-alan-parsons-project", [None], canonical="The Alan Parsons Project")

    result = decide([project, solo], "Alan Parsons Project")

    assert result["classification"] == "matched"
    assert result["selected"]["mbid"] == "alan-parsons"


def test_a_collaboration_is_never_given_to_one_of_its_artists():
    member = _candidate("menken", ["strong", "strong"], name=False, signals=FULL, canonical="Alan Menken")

    result = decide([member], "Alan Menken & Howard Ashman")

    assert result["classification"] == "unconfirmed"


def test_an_album_credited_to_several_artists_never_goes_to_one_of_them_under_another_name():
    # "John Petrucci & Jordan Rudess": MusicBrainz credits Petrucci and Rudess jointly.
    member = _candidate("petrucci", ["strong", "strong"], name=False, signals=FULL, canonical="John Petrucci")
    member["joint_credit"] = True
    assert decide([member], "Petrucci Rudess Duets")["classification"] == "unconfirmed"

    # Alan Menken and Howard Ashman agree equally on "The Little Mermaid": the album
    # counts for neither, yet both stay offered for confirmation, never "not found".
    menken, ashman = (_candidate(mbid, ["strong"], name=False, signals=FULL) for mbid in ("menken", "ashman"))
    menken["joint_credit"] = ashman["joint_credit"] = True
    joint = decide([menken, ashman], "Alan Menken & Howard Ashman")
    assert joint["classification"] == "unconfirmed"
    assert {candidate["mbid"] for candidate in joint["candidates"]} == {"menken", "ashman"}

    # AC/DC is one MusicBrainz artist: its separator never makes it a collaboration.
    band = _candidate("acdc", ["strong"], canonical="AC/DC")
    assert decide([band], "AC/DC")["classification"] == "matched"


def test_a_matched_sibling_needs_only_its_album_evidence():
    # "Devin Townsend Project" beside the matched "The Devin Townsend Project".
    sibling = _candidate("dtp", ["strong", "strong", "strong"], name=False, sibling=True, canonical="Devin Townsend")

    assert decide([sibling], "Devin Townsend Project")["classification"] == "matched"


def test_a_single_matched_sibling_is_accepted_when_no_album_points_elsewhere():
    # "Chick_Corea" beside the matched "Chick Corea", its albums not on MusicBrainz.
    sibling = _candidate("corea", [None], sibling=True, canonical="Chick Corea")
    assert decide([sibling], "Chick_Corea")["classification"] == "matched"

    elsewhere = _candidate("other", ["strong"], name=False, canonical="Somebody Else")
    result = decide([sibling, elsewhere], "Chick_Corea")
    assert (result.get("selected") or {}).get("mbid") != "corea", "an album pointing elsewhere outweighs the sibling"


def test_special_purpose_artists_are_never_a_match():
    various = _candidate("89ad4ac3-39f7-470e-963a-56509c546377", ["strong", "strong"], signals=FULL)

    assert decide([various], "Various")["classification"] == "not_found"


@pytest.mark.parametrize(("local", "candidate", "expected"), [
    ("Alan Parsons Project", "Alan Parsons", "contains"),
    ("Калугин Сергей", "Сергей Калугин", "spelling"),
    ("Aldo Taliapietra", "Aldo Tagliapietra", "spelling"),
    ("Alan Menken & Howard Ashman", "Alan Menken", "collaboration"),
    ("Наталья Маркова и группа Двуречье", "Наталья Маркова и Двуречье", "spelling"),
    ("Hiromi", "上原ひろみ", "different"),
    ("The Devin Townsend Project", "Devin Townsend Project", "same"),
])
def test_name_relation(local, candidate, expected):
    assert name_relation(local, {"canonical_name": candidate}) == expected


@pytest.mark.parametrize(("local", "remote", "expected"), [
    ("O3 A Trillogy - Part 1", "O₃: A Trilogy, Part 1", "fuzzy"),
    ("O3 a Trilogy Part 2", "O₃: A Trilogy, Part 2", "exact"),
    ("[REDACTED]", "[REDACTED]", "exact"),
    ("Génesis", "Genesis", "exact"),
    ("Agamemnon Part I & II", "Part I & II", "exact"),
    ("Mothermania", "Mothermania: The Best of The Mothers", "exact"),
    ("Abbey Road (Remastered 2009)", "Abbey Road", "exact"),
    ("Morso", "Μόρσο", "exact"),
    ("Tusk", "Tusks", None),
    ("Kingdom of the Night", "Kingdom of the Knight", "fuzzy"),
])
def test_album_titles_agree_across_spelling_scripts_and_band_name_prefixes(local, remote, expected):
    assert title_agreement(local, remote, ("Agamemnon",)) == expected


def test_a_near_title_needs_a_second_signal_and_a_bare_title_is_never_strong():
    assert album_level("fuzzy", set()) is None
    assert album_level("fuzzy", {"year"}) == "agree"
    assert album_level("exact", set()) == "title"
    assert album_level("exact", {"year"}) == "agree"
    assert album_level("exact", {"year", "durations"}) == "strong"
    assert "redacted" in title_keys("[REDACTED]")


def test_album_signals_compare_year_track_count_titles_and_durations():
    local = {"year": 2019, "tracks": [{"title": "It's A Murder", "duration_seconds": 200},
                                      {"title": "Raven's Way", "duration_seconds": 322}]}
    remote = {"first_release_date": "2019-03-01",
              "tracks": [{"title": "It's a Murder", "length": 201500}, {"title": "Raven's Way", "length": 324000}]}

    assert album_signals(local, remote) == {"year", "track_count", "track_list", "durations"}
    assert album_signals(local, {"first_release_date": "2015", "tracks": []}) == set()


SUITE = [{"title": "Close to the Edge: I. The Solid Time of Change / II. Total Mass Retain / III. I Get Up, I Get Down"
                    " / IV. Seasons of Man"},
         {"title": "And You and I: I. Cord of Life / II. Eclipse / III. The Preacher, the Teacher / IV. Apocalypse"},
         {"title": "Siberian Khatru"}]


@pytest.mark.parametrize(("titles", "agrees"), [
    # MusicBrainz names a suite's movements after its title; the tags name the suite.
    (["Close To The Edge", "And You And I", "Siberian Khatru"], True),
    # Only the whole title before the movements agrees, never a part of it.
    (["Close", "And You", "Siberian Khatru"], False),
])
def test_a_suite_title_agrees_with_the_movements_musicbrainz_lists_after_it(titles, agrees):
    local = {"tracks": [{"title": title} for title in titles]}

    assert ("track_list" in album_signals(local, {"tracks": SUITE})) is agrees


@pytest.mark.parametrize(("local", "remote"), [
    ("The Blue Öyster Cult", "Blue Öyster Cult"),
    ("A Helmet Of Gnats", "Helmet of Gnats"),
    ("The Dial.", "Dial"),
    ("Punky Bruster", "Punky Brüster"),
    ("Zabranjeno Pusenje", "Zabranjeno pušenje"),
    ("Cønstantine", "Constantine"),
    ("ЯRuGa", "YARuGA"),
    ("A & Z", "A-Z"),
    ("10cc / 10cc", "10cc"),
    ("Dimitris Mystakidis", "Mystakidis, Dimitris"),
    ("Mothers of Invention", "Mothers of Invention, The"),
])
def test_name_keys_fold_articles_accents_scripts_separators_and_sort_names(local, remote):
    assert name_keys(local) & name_keys(remote)


@pytest.mark.parametrize(("local", "remote"), [
    ("Anderson/Wakeman", "Rick Wakeman"),
    ("Blind Guardian", "Blind Guardians"),
    ("Eric Mongrain", "Erik Mongrain"),
    ("Birgir", "Birgir Steinn Stefansson"),
])
def test_name_keys_never_join_different_names(local, remote):
    assert not name_keys(local) & name_keys(remote)


def test_native_script_name_requires_matching_locale_evidence():
    candidate = {
        "canonical_name": "Kipelov",
        "aliases": [{"name": "Кипелов", "locale": "ru", "primary": True},
                    {"name": "Кіпєлов", "locale": "uk", "primary": True}],
    }
    local = {"name": "Kipelov", "locale": "ru", "release_credits": [{"title": "Реки времён", "credited_artist": "Кипелов"}]}

    assert native_name(local, candidate) == "Кипелов"
    assert native_name({**local, "locale": None}, candidate) is None
    assert native_name(local, {"canonical_name": "Kipelov", "aliases": []}) is None


def test_only_trailing_edition_words_are_dropped_from_a_title():
    assert "once" in title_keys("Once Deluxe Edition")
    assert "abbey road" in title_keys("Abbey Road (Remastered 2009)")
    assert "forces" not in title_keys("Special Forces"), "a title that starts with an edition word keeps it"
    assert title_agreement("Special Forces", "Forces") is None


# Owner decision 2026-11-08: an album that certainly matches one MusicBrainz artist (title,
# track titles and track count agree) takes that artist, whatever the artist's other albums
# show; there is no majority or margin rule.
CERTAIN = {"year", "track_count", "track_list"}


def test_albums_that_certainly_match_two_artists_split_the_local_artist_per_album():
    # Amarok: four albums are the Polish band's, three the Spanish band's.
    poland = _candidate("poland", ["strong"] * 4 + [None] * 3, signals=CERTAIN)
    spain = _candidate("spain", [None] * 4 + ["strong"] * 3, signals=CERTAIN)

    result = decide([poland, spain], "Amarok")

    assert result["classification"] == "per_album"
    assert {index: owner["mbid"] for index, owner in result["certain"].items()} == {
        0: "poland", 1: "poland", 2: "poland", 3: "poland", 4: "spain", 5: "spain", 6: "spain"}


def test_certain_albums_of_one_artist_match_it_under_any_name_without_a_margin():
    # Jay-Z's "The Grey Album" is Danger Mouse's; one album is enough.
    danger_mouse = _candidate("danger-mouse", ["strong"], name=False, signals=CERTAIN, canonical="Danger Mouse")

    result = decide([danger_mouse], "Jay-Z")

    assert result["classification"] == "matched"
    assert result["selected"]["mbid"] == "danger-mouse"


def test_an_album_two_artists_certainly_match_and_weak_evidence_decide_nothing():
    first, second = (_candidate(mbid, ["strong"], signals=CERTAIN) for mbid in ("first", "second"))
    assert decide([first, second], "Oasis")["certain"] == {}

    # Track count and lengths without the track titles are not certain (Diatom, Hiroyuki Nanba).
    loose = _candidate("loose", ["strong"], name=False, signals={"track_count", "durations"}, canonical="Mike Nigro")
    assert decide([loose], "Diatom")["classification"] == "unconfirmed"


def test_a_collaboration_is_never_split_or_given_to_one_member_by_certain_albums():
    menken = _candidate("menken", ["strong"], name=False, signals=CERTAIN, canonical="Alan Menken")

    assert decide([menken], "Alan Menken & Glenn Slater")["classification"] == "unconfirmed"


# Owner review 4 (2026-11-09): titles under other forms, with the tracklist bar.
@pytest.mark.parametrize(("local", "remote", "expected"), [
    ("The Seim A New", "The Seim Anew", "exact"),                    # spacing only
    ("Jinsei Game (人生ゲイム)", "人生ゲイム", "exact"),                # the bracketed original
    ("22 strings", "22 Strings/Cordes", "exact"),                     # one side of a bilingual title
    ("Up to 30", "Up to Thirty", "exact"),                            # a number in words
    ("RTJ3", "Run the Jewels 3", "exact"),                            # the band's initials
    ("Toy Manitee", "Toy Matinee", "typo"),                           # two letters swapped
    ("Exodus: Slaves for Life", "Slaves for Life", "partial"),   # a subtitle is only part of a title
    ("Up to 30 + 3 + Infinity", "30+3+Infinity", "partial"),
    ("Tusk", "Tusks", None),
    ("Abbey Road", "Abbey Lane", None),
])
def test_owner_review_4_title_forms(local, remote, expected):
    names = ("Run the Jewels", "Amaseffer")
    assert title_agreement(local, remote, names) == expected


def test_a_typo_or_partial_title_counts_only_with_a_matching_tracklist():
    for title in ("typo", "partial"):
        assert album_level(title, {"year", "track_count"}) is None
        assert album_level(title, {"track_list", "track_count"}) == "strong"


@pytest.mark.parametrize(("local", "title", "comment"), [
    ("Live", "Unrelated", "live"),
    ("Recorded in New York", "Unrelated", "recorded in New York"),
    ("Recorded New York", "Recorded Old York", "Recorded New York"),
])
def test_a_release_group_comment_is_not_exact_title_evidence_without_tracks(local, title, comment):
    group = {"title": title, "disambiguation": comment}

    matches = ranked_title_matches(local, [(group, group_title_keys(group))])

    assert matches == [(group, "partial")]
    assert album_level(matches[0][1], {"year", "track_count"}) is None


def test_mojibake_tags_compare_with_their_repaired_text():
    assert name_keys("Korai Цrцm") & name_keys("Korai Öröm")
    assert name_keys("BjÃ¶rk") & name_keys("Björk")
    assert not name_keys("Кино") & name_keys("Kino Öröm")


def test_equal_track_counts_compare_lengths_track_by_track():
    # Diatom: a 7:40 first track against a 3:00 one is not a length match, whatever the total.
    local = {"tracks": [{"title": "A", "duration_seconds": 180}, {"title": "B", "duration_seconds": 460}]}
    remote = {"tracks": [{"title": "X", "length": 460000}, {"title": "Y", "length": 180000}]}
    assert "durations" not in album_signals(local, remote)


def test_a_release_whose_tracks_differ_is_no_evidence_whatever_its_title():
    # Dramatic View and an unrelated "1973": the year and the count agree, the fetched
    # titles and lengths do not. Matching is led by the tracks (owner, 2026-11-10).
    local = {"year": 2015, "tracks": [{"title": "A", "duration_seconds": 100}, {"title": "B", "duration_seconds": 200}]}
    remote = {"first_release_date": "2015", "tracks": [{"title": "C", "length": 300000}, {"title": "D", "length": 50000}]}
    signals = album_signals(local, remote)
    assert signals == {"year", "track_count", "tracks_differ"}
    assert album_level("exact", signals) is None


def test_missing_musicbrainz_lengths_are_unknown_not_a_mismatch():
    local = {"tracks": [{"title": "A", "duration_seconds": 100}, {"title": "B", "duration_seconds": 200}]}
    remote = {"tracks": [{"title": "A", "length": 0}, {"title": "B", "length": 0}]}
    assert album_signals(local, remote) == {"track_count", "track_list", "lengths_unknown"}


def test_a_shorter_musicbrainz_tracklist_inside_the_local_one_agrees():
    # Karma: MusicBrainz lists the cassette's 4 tracks; the local edition adds 3.
    local = {"tracks": [{"title": t, "duration_seconds": s} for t, s in
                        (("Intruder D'or", 237), ("Tigers In The Rain", 468), ("Small Fish", 291),
                         ("Nine Cats", 873), ("Five", 500), ("Six", 600), ("Seven", 700))]}
    remote = {"tracks": [{"title": t, "length": s * 1000} for t, s in
                         (("Intruder d’or", 237), ("Tigers in the Rain", 468), ("Small Fish", 291), ("Nine Cats", 873))]}
    assert {"track_list", "durations"} <= album_signals(local, remote)


def test_a_one_word_bracket_or_slash_part_is_never_a_title_of_its_own():
    assert title_agreement("Foo (Live)", "Live") is None
    assert title_agreement("Abbey Road (Remastered 2009)", "Remastered") is None
    assert title_agreement("Mysterious Realms / Heidebilder", "Heidebilder") is None
    assert title_agreement("22 strings", "22 Strings/Cordes") == "exact"


def test_titles_sharing_only_generic_words_never_agree_partially():
    """Jay-Z: "The Grey Album" (a mash-up of The Black Album's songs) is not that album."""
    assert title_agreement("The Grey Album", "The Black Album (Pete Rock Remix)") is None
    assert title_agreement("Keys to the Paradise", "Keys to the Palace") == "partial"


# J3: romanized artist names shown in parentheses beside original-script names.
def _artist(canonical, sort_name=None, aliases=()):
    return {"canonical_name": canonical, "sort_name": sort_name or canonical, "aliases": list(aliases)}


def test_a_primary_latin_alias_romanizes_a_japanese_name_english_first():
    from music_app.services.musicbrainz_matching import romanized_name
    artist = _artist("早見航", "Hayami, Joe", [
        {"name": "Hayami Jō", "locale": "ja-latn", "primary": True},
        {"name": "Jon Hayami", "locale": "en", "primary": True},
        {"name": "ひさいし じょう", "locale": "ja", "primary": False},
    ])
    assert romanized_name("早見 航", artist) == "Jon Hayami"


def test_a_latin_canonical_name_romanizes_when_no_alias_does():
    from music_app.services.musicbrainz_matching import romanized_name
    assert romanized_name("잠비나이", _artist("Jambinai", aliases=[{"name": "잠비나이", "locale": "ko", "primary": True}])) == "Jambinai"


def test_a_latin_sort_name_romanizes_last_and_reads_first_name_first():
    from music_app.services.musicbrainz_matching import romanized_name
    assert romanized_name("星門", _artist("星門", "Seimon")) == "Seimon"
    assert romanized_name("平沢進", _artist("平沢進", "Hirasawa, Susumu")) == "Susumu Hirasawa"


def test_search_hints_never_romanize():
    from music_app.services.musicbrainz_matching import romanized_name
    hint = {"name": "Seimonn", "locale": None, "primary": False, "kind": "Search hint"}
    assert romanized_name("星門", _artist("星門", "星門", [hint])) is None


def test_latin_and_cyrillic_names_get_no_romanized_name():
    from music_app.services.musicbrainz_matching import romanized_name
    assert romanized_name("Avlen", _artist("Avlen")) is None
    # Cyrillic names get the hover form only (J1, redesigned), never the parentheses.
    assert romanized_name("Кипелов", _artist("Кипелов", "Kipelov")) is None
    # Nothing Latin to show.
    assert romanized_name("星門", _artist("星門", "星門")) is None
    assert romanized_name("星門", None) is None
    # The name already carries its Latin form.
    assert romanized_name("ナイトメア Nightmare", _artist("ナイトメア", aliases=[{"name": "Nightmare", "locale": "en", "primary": True}])) is None


_MILLENIUM_TITLES = ("Together As One", "Believe In Love", "Marianne", "Come Back", "Almost Made It To Heaven",
                     "Hold On", "Gabriella", "Gonna Let You Go", "Invincible")


def _year_rule_album(year, titles, lengths=None):
    lengths = lengths or [0] * len(titles)
    return {"year": year, "tracks": [{"title": title, "duration_seconds": length} for title, length in zip(titles, lengths)]}


def _year_rule_release(date, titles, lengths=None):
    lengths = lengths or [0] * len(titles)
    return {"first_release_date": date, "tracks": [{"title": title, "length": length * 1000} for title, length in zip(titles, lengths)]}


def _year_rule_evidence(local, remote):
    signals = album_signals(local, remote)
    return {"signals": signals, "level": album_level("exact", signals)}


def test_a_wrong_tag_year_never_vetoes_a_full_tracklist_match():
    """A wrong tag year with every track matching is still a match."""
    full = _year_rule_evidence(_year_rule_album(1998, _MILLENIUM_TITLES), _year_rule_release("1995", [title.lower() for title in _MILLENIUM_TITLES]))
    assert "year" not in full["signals"] and {"track_list", "track_count"} <= full["signals"]
    assert full["level"] == "strong"
    # A release that agrees on the year, the count and the lengths but not the titles never
    # outranks the full tracklist.
    lengths = list(range(200, 209))
    other = _year_rule_evidence(_year_rule_album(1998, _MILLENIUM_TITLES, lengths),
                      _year_rule_release("1998", [f"Other {index}" for index in range(9)], lengths))
    assert {"year", "track_count", "durations"} <= other["signals"] and "track_list" not in other["signals"]
    assert album_rank(full) > album_rank(other)
    assign_albums([{"albums": [other]}, {"albums": [full]}])
    assert full["assigned"] and not other["assigned"]


def test_a_different_year_with_a_partial_tracklist_stays_unmatched():
    partial = _year_rule_evidence(_year_rule_album(1998, _MILLENIUM_TITLES),
                        _year_rule_release("1995", [*_MILLENIUM_TITLES[:3], *(f"Other {index}" for index in range(9))]))
    assert partial["signals"] == {"tracks_differ"}
    assert partial["level"] is None


def test_the_year_only_breaks_a_tie_between_editions_with_the_same_tracklist():
    local = _year_rule_album(1998, _MILLENIUM_TITLES)
    dated = _year_rule_evidence(local, _year_rule_release("1998", _MILLENIUM_TITLES))
    other_edition = _year_rule_evidence(local, _year_rule_release("1995", _MILLENIUM_TITLES))
    assert album_rank(dated) > album_rank(other_edition)
    assign_albums([{"albums": [other_edition]}, {"albums": [dated]}])
    assert dated["assigned"] and not other_edition["assigned"]
    # Neither year agrees: the tracks decide nothing between them, as before.
    first, second = (_year_rule_evidence(local, _year_rule_release(date, _MILLENIUM_TITLES)) for date in ("1995", "2004"))
    assign_albums([{"albums": [first]}, {"albums": [second]}])
    assert not first["assigned"] and not second["assigned"]


def test_a_trailing_format_word_is_no_title_difference():
    from music_app.services.musicbrainz_evidence import title_agreement

    for remote in ("Lantern Gate EP", "Lantern Gate LP", "Lantern Gate Single", "Lantern Gate [EP]"):
        assert title_agreement("Lantern Gate", remote) == "exact", remote
    assert title_agreement("Lantern Gate EP", "Lantern Gate") == "exact"
    # Only a trailing word: a title that is or holds such a word keeps it.
    assert title_agreement("Single", "Lantern") is None
    assert title_agreement("EP Sessions", "Sessions") != "exact"


def test_russian_number_words_read_as_digits_in_a_cyrillic_title():
    from music_app.services.musicbrainz_evidence import title_agreement

    assert title_agreement("20 зим спустя", "Двадцать зим спустя") == "exact"
    assert title_agreement("Тридцать три зимы", "33 зимы") == "exact"
    # A Latin title keeps its words: "Sto" or "Tri" is no number there.
    assert title_agreement("Sto Lanterns", "100 Lanterns") is None



@pytest.mark.parametrize(("local", "remote", "expected"), [
    ("The Art of Vela Vol. I", "The Art of Vela II", None),
    ("The Art of Vela Vol. I", "The Art of Vela, Vol. 2", None),
    ("The Art of Vela Vol. I", "The Art of Vela, Volume 1", "exact"),
    ("The Art of Vela Vol. I", "The Art of Vela", "partial"),
    ("Kingdom of the Vela II", "Kingdom of the Vela", "partial"),
    ("Kingdom of the Vela II", "Kingdom of the Vela II", "exact"),
    ("Live 1975", "Live 1975", "exact"),
    ("The Vela Song Vol. iiii", "The Vela Song", "partial"),
    ("Vela: Seasons 2 & 3", "Vela: Season 7: Music From the Series", None),
    # A franchise's episode number before a subtitle is the franchise's, not the album's own.
    ("Sky Vela Episode V: The Harbor Strikes Back", "Sky Vela: The Harbor Strikes Back", "exact"),
    ("Sky Vela Part II: The Harbor Strikes Back", "Sky Vela - The Harbor Strikes Back", "exact"),
    ("Sky Vela Episode V: The Harbor Strikes Back", "Sky Vela Episode VI: The Harbor Strikes Back", None),
    ("Sky Vela Episode V: The Harbor Strikes Back", "Sky Vela", "partial"),
    ("Sky Vela Part II", "Sky Vela", "partial"),
])
def test_a_volume_number_never_agrees_with_another_volume(local, remote, expected):
    assert title_agreement(local, remote) == expected


@pytest.mark.parametrize(("local", "remote", "expected"), [
    # Two subtitles of one franchise are two albums: the shared name alone is never exact.
    ("Sky Vela: Return of the Harbor", "Sky Vela: The Harbor Strikes Back", "partial"),
    ("Sky Vela - Return of the Harbor", "Sky Vela: The Harbor Strikes Back", "partial"),
    # A subtitle on one side only still reads as the same album.
    ("Sky Vela: The Harbor Strikes Back", "Sky Vela", "exact"),
    ("Sky Vela: The Harbor Strikes Back", "Sky Vela: The Harbor Strikes Back (Remastered)", "exact"),
    # One title is the other with a further subtitle: the same subtitle, not another one.
    ("Sky Vela: Seasons 2 & 3", "Sky Vela: Seasons 2 / 3: From the Original Series", "exact"),
])
def test_a_shared_name_before_different_subtitles_is_never_an_exact_title(local, remote, expected):
    assert title_agreement(local, remote) == expected


@pytest.mark.parametrize(("local", "remote", "expected"), [
    # The same parts in another order are the same title; a part's own number still has to agree.
    ("Vela: Part Two - The Harbor", "The Harbor – Vela: Part Two", "exact"),
    ("Vela - The Harbor", "The Harbor: Vela", "exact"),
    ("Vela: Part Two - The Harbor", "The Harbor – Vela: Part Three", None),
    ("Vela: Part Two - The Harbor", "The Harbor – Vela", "partial"),
])
def test_the_same_title_parts_in_another_order_are_the_same_title(local, remote, expected):
    assert title_agreement(local, remote) == expected


@pytest.mark.parametrize("local", [
    "Vela Live (Deluxe Edition) (Live At Northport, 01/02/1999) - Disc 2",
    "Vela Live [Deluxe Edition] (Disc 2)",
    "Vela Live (CD 2 of 2)",
])
def test_a_disc_marker_after_the_title_is_no_title_difference(local):
    assert title_agreement(local, "Vela Live") == "exact"


def test_a_track_title_led_by_its_place_on_a_continuous_recording_is_that_track():
    # "3:50:18 - 4:02:15 / Vision 1. Harbour" names the span a track takes on one long recording.
    from music_app.services.musicbrainz_evidence import album_signals

    titles = ["Vision 1. Harbour", "Vision 2. Lantern", "Vision 3. Cedar"]
    spans = ["3:50:18 - 4:02:15", "4:02:16 - 4:10:30", "4:10:31 - 4:17:36"]
    local = {"tracks": [{"title": f"{span} / {title}", "duration_seconds": 300 + index}
                        for index, (span, title) in enumerate(zip(spans, titles))]}
    remote = {"tracks": [{"title": title, "length": (300 + index) * 1000} for index, title in enumerate(titles)]}
    assert "track_list" in album_signals(local, remote)


def test_a_soundtrack_whose_files_name_its_medleys_by_one_song_or_their_cues_run_together_lists_its_tracks():
    from music_app.services.musicbrainz_evidence import album_signals

    remote = ["Main Title / Harbour Lights", "Lantern Song", "A Visitor / Caught in a Net / Old Tom / Feed the Geese",
              "Where Is the Key / Glass Slipper Waltz", "The Midnight Bell / Thank You Kindly", "Lantern Song (reprise)"]
    local = ["Harbour Lights", "Lantern Song", "A Visitor Cought In A Net Oldtom Feed The Geese",
             "Glass Slipper Waltz", "Thank You Kindly", "Lantern Song (reprise)"]
    signals = album_signals({"tracks": [{"title": title, "duration_seconds": 100 + 40 * index}
                                        for index, title in enumerate(local)]},
                            {"tracks": [{"title": title, "length": 60000} for title in remote]})
    assert "track_list" in signals and "tracks_differ" not in signals


def test_a_ballet_numbered_by_act_and_number_lists_its_tracks_when_every_length_is_in_place():
    # The files drop the work and write "ACT 2: 10." where MusicBrainz writes "Act II, no. 10."; a
    # few words carry a typo. Every length is in place.
    from music_app.services.musicbrainz_evidence import album_signals

    local = ["Introduction - Moderato assai", "ACT 1: 1. Scene - Allegro guisto", "2. Valse - Tempo di valse",
             "3. Pas de trois - a. Intrada", "3b. Andante sostenuto", "ACT 2: 4. Scene - Moderato",
             "5. Danses des Lanternes - a. Tempo di valse", "5b. Moderato assai", "6. Scene - Allecro agitato",
             "7. Scene finale - Andante"]
    remote = ["The Lantern Lake, op. 9: Introduction. Moderato assai - Allegro",
              "The Lantern Lake, op. 9: Act I, no. 1. Scene. Allegro giusto",
              "The Lantern Lake, op. 9: Act I, no. 2. Valse. Tempo di valse",
              "The Lantern Lake, op. 9: Act I, no. 3. Pas de trois. 1. Intrada. Allegro",
              "The Lantern Lake, op. 9: Act I, no. 3. Pas de trois. 2. Andante sostenuto",
              "The Lantern Lake, op. 9: Act II, no. 4. Scene. Moderato",
              "The Lantern Lake, op. 9: Act II, no. 5. Danses des lanternes. 1. Tempo di valse",
              "The Lantern Lake, op. 9: Act II, no. 5. Danses des lanternes. 2. Moderato assai",
              "The Lantern Lake, op. 9: Act II, no. 6. Scene. Allegro agitato - Molto meno mosso",
              "The Lantern Lake, op. 9: Act II, no. 7. Scene finale. Andante - Allegro agitato"]
    seconds = [197, 163, 442, 158, 194, 196, 143, 116, 255, 271]
    signals = album_signals({"tracks": [{"title": title, "duration_seconds": length + 0.4}
                                        for title, length in zip(local, seconds)]},
                            {"tracks": [{"title": title, "length": length * 1000} for title, length in zip(remote, seconds)]})
    assert "track_list" in signals
    # The same names one length out of place list nothing.
    shifted = album_signals({"tracks": [{"title": title, "duration_seconds": length + 40}
                                        for title, length in zip(local, seconds)]},
                            {"tracks": [{"title": title, "length": length * 1000} for title, length in zip(remote, seconds)]})
    assert "track_list" not in shifted


def test_an_album_kept_as_one_whole_disc_image_decides_on_its_title_and_year_alone():
    # One ".iso" file holds the whole disc: its songs have no files of their own, so a tracklist
    # neither agrees nor differs. The title and the year decide, at the release group.
    from music_app.services.musicbrainz_evidence import album_level, album_signals

    image = {"year": 2017, "tracks": [{"title": "Lantern Choir - Glass Harbour (2017) (Label LC 1702)",
                                       "duration_seconds": None, "image": True}]}
    remote = {"first_release_date": "2017-03-21",
              "tracks": [{"title": f"Song {number}", "length": 240000} for number in range(1, 9)]}
    signals = album_signals(image, remote)
    assert "tracks_differ" not in signals and "year" in signals
    assert album_level("exact", signals) == "agree"
    # A near title still needs a second signal; a single file that is a song still differs.
    assert album_level("partial", signals) is None
    song = {"year": 2017, "tracks": [{"title": "Glass Harbour", "duration_seconds": 1800.0}]}
    assert "tracks_differ" in album_signals(song, remote)


def test_a_matching_total_length_is_no_evidence_when_the_songs_are_named_differently():
    # Ten local songs against a twelve-song compilation sharing one of them: the totals agree by
    # chance. Different names say it is another album; only names that cannot be compared leave
    # the total to speak.
    from music_app.services.musicbrainz_evidence import album_signals

    local = [{"title": f"Harbour Song {number}", "duration_seconds": 287.6} for number in range(1, 10)]
    local.append({"title": "Cedar Shore (bonus track)", "duration_seconds": 287.6})
    remote = [{"title": "Cedar Shore", "length": 239700}] + [
        {"title": f"Market Tune {number}", "length": 239700} for number in range(1, 12)]
    signals = album_signals({"tracks": local}, {"tracks": remote})
    assert "durations" not in signals and "tracks_differ" in signals
    placeholders = [{"title": f"Track {number:02d}", "duration_seconds": 287.6} for number in range(1, 11)]
    assert "durations" in album_signals({"tracks": placeholders}, {"tracks": remote})
