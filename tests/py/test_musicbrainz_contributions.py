"""The prepared MusicBrainz forms themselves: which values they hold, what each rests on, and what never leaves.
Nothing here opens or posts to MusicBrainz."""
from __future__ import annotations

import json
import re
import urllib.error
from pathlib import Path

import pytest

from music_app.services import musicbrainz_seeding as seeding
from music_app.services.musicbrainz_contributions import build_draft, one_copy
from music_app.services.musicbrainz_contributions_postgres import KINDS
from scripts import check_musicbrainz_forms as source_check

FIXTURE = Path(__file__).parents[1] / "fixtures/musicbrainz_contributions/release_draft.json"
GROUP, RELEASE, ARTIST = (f"{digit * 8}-1111-4111-8111-111111111111" for digit in "abc")
FIRST, SECOND, WORK = (f"{digit * 8}-2222-4222-8222-222222222222" for digit in "def")
PAGE = {"url": "https://shop.example/quiet-tide", "site": "shop.example", "proves_album": True}


def _track(disc, number, title, seconds=200, artist="Lantern Choir"):
    return {"disc": disc, "number": number, "title": title, "length": seconds * 1000, "artist": artist}


def _discogs(**changes):
    return {"id": 4501, "title": "Quiet Tide", "release_year": "1994", "released": "1994-03", "country": "UK",
            "labels": [{"id": 9, "name": "Harbour Records", "catno": "HR 12"}], "barcodes": ["5012345678900"],
            "formats": [{"name": "Vinyl", "qty": 2, "descriptions": ["LP", "Album", '12"'], "text": None}],
            "artists": [{"id": 3, "name": "Lantern Choir", "anv": None, "join": ""}],
            "tracks": [{"position": position, "disc": 1, "title": title, "length": length, "artists": []}
                       for position, title, length in (("A1", "Ebb", 200000), ("B1", "Neap", 201000), ("C1", "Slack", 199000))],
            **changes}


def _album(**changes):
    context = {
        "album": {"title": "Quiet Tide", "type": "studio", "type_source": "discogs",
                  "tracks": [_track(1, 1, "Ebb"), _track(1, 2, "Neap"), _track(1, 3, "Slack")]},
        "artist": {"id": 5, "name": "Lantern Choir", "mbid": ARTIST, "canonical_name": "Lantern Choir"},
        "group": None, "release": None, "discogs": _discogs(), "discogs_link": None, "disc_position": None,
        "pairing": [], "discogs_artist": None, "facts": [], "pages": [PAGE]}
    return {**context, **changes}


def _fields(draft):
    return {field["key"]: field for field in draft["fields"]}


def _fact(field, value, number=1, **more):
    return {"id": number, "field": field, "value": value, "role": None, "disc_number": None, "track_number": None,
            "url": f"https://page{number}.example/x", "site": f"page{number}.example", **more}


def _sent(draft):
    return [name for field in draft["fields"] for name, _value in field["inputs"]]


def test_a_missing_release_is_prepared_from_its_discogs_edition():
    draft = build_draft("add_release", _album())
    # The browser's own test fills the form in from this same draft.
    text = json.dumps(draft, ensure_ascii=False, indent=1) + "\n"
    assert FIXTURE.read_text(encoding="utf-8") == text
    assert (draft["mode"], draft["form"]) == ("form", {"method": "post", "url": "https://musicbrainz.org/release/add", "note": "edit_note"})
    fields = _fields(draft)
    assert fields["title"]["inputs"] == [["name", "Quiet Tide"]]
    assert fields["artist"]["inputs"][:2] == [["artist_credit.names.0.mbid", ARTIST],
                                              ["artist_credit.names.0.name", "Lantern Choir"]]
    assert fields["type"]["inputs"] == [["type", "Album"]]
    assert fields["date"]["inputs"] == [["events.0.date.year", "1994"], ["events.0.date.month", "3"]]
    assert fields["country"]["inputs"] == [["events.0.country", "GB"]]
    assert fields["label-1"]["inputs"] == [["labels.{}.name", "Harbour Records"], ["labels.{}.catalog_number", "HR 12"]]
    assert fields["barcode"]["inputs"] == [["barcode", "5012345678900"]]
    # Sides A and B are the first record, C the second.
    assert fields["disc-1-titles"]["value"] == ["A1. Ebb", "B1. Neap"]
    assert fields["disc-2-titles"]["inputs"] == [["mediums.{}.track.0.name", "Slack"], ["mediums.{}.track.0.number", "C1"]]
    assert fields["disc-2-format"]["inputs"] == [["mediums.{}.format", '12" Vinyl']]
    assert fields["disc-1-lengths"]["inputs"] == [["mediums.{}.track.0.length", "200000"], ["mediums.{}.track.1.length", "201000"]]
    assert fields["discogs-link"]["inputs"] == [["urls.{}.url", "https://www.discogs.com/release/4501"]]
    # One web page alone is shown and off; the rest rests on Discogs.
    assert [key for key, field in fields.items() if not field["on"]] == [f"page-{PAGE['url']}"]
    assert fields[f"page-{PAGE['url']}"]["weak"] == "Only one web page says this."


@pytest.mark.parametrize("name", ["Not On Label", "Not On Label (Lantern Choir Self-released)", "not on label (3)"])
def test_discogs_s_words_for_no_label_are_never_a_label_s_name(name):
    def labels(catno, *more, **changes):
        discogs = _discogs(labels=[{"id": 1, "name": name, "catno": catno}, *more])
        draft = build_draft("add_release", _album(discogs=discogs, **changes))
        assert name not in json.dumps(draft)
        return [(field["label"], field["value"], field["inputs"]) for key, field in _fields(draft).items() if key.startswith("label-")]

    assert labels("none") == []
    # A number printed on the release is a fact of its own, and a real label beside it stays.
    assert labels("LC 1") == [("Catalogue number", "LC 1", [["labels.{}.catalog_number", "LC 1"]])]
    assert labels("none", {"id": 9, "name": "Harbour Records", "catno": "HR 12"}) == [
        ("Label", "Harbour Records – HR 12", [["labels.{}.name", "Harbour Records"], ["labels.{}.catalog_number", "HR 12"]])]
    # Pages are asked where Discogs names none, and one that copies the words says nothing either.
    assert labels("none", facts=[_fact("label", name), _fact("label", "Tidewater", 2)]) == [
        ("Label", "Tidewater", [["labels.{}.name", "Tidewater"]])]
    facts = [_fact("label", name), _fact("date", "1994", 2)]
    copied = build_draft("release_facts", _album(release=_release(), facts=facts))
    assert [field["label"] for field in copied["fields"]] == ["Date"]


def test_a_label_under_two_of_its_names_is_one_label():
    def labels(discogs=(), facts=()):
        draft = build_draft("add_release", _album(discogs=_discogs(labels=list(discogs)), facts=list(facts)))
        return [(field["value"], [source["name"] for source in field["sources"]])
                for key, field in _fields(draft).items() if key.startswith("label-")]

    pier = {"id": 9, "name": "Pier Records", "catno": "PR 1"}
    pages = [_fact("label", "Pier"), _fact("label", "Pier Records Ltd.", 2), _fact("label", "Pier Nine", 3)]
    # A page that writes it otherwise confirms Discogs's label; another label does not.
    assert labels([pier], pages) == [("Pier Records – PR 1", ["Discogs", "page1.example", "page2.example"])]
    # Pages alone: one label with both of them as its sources.
    assert labels(facts=pages) == [("Pier", ["page1.example", "page2.example"]), ("Pier Nine", ["page3.example"])]
    # Given twice by Discogs: once, and a second catalogue number is kept.
    assert [value for value, _sources in labels([{"id": 9, "name": "Pier", "catno": "none"}, pier, {**pier, "name": "Pier"}])] == [
        "Pier Records – PR 1"]
    assert [value for value, _sources in labels([pier, {**pier, "name": "Pier", "catno": "PR 2"}])] == [
        "Pier Records – PR 1", "Pier – PR 2"]
    # And among the facts a release on MusicBrainz lacks.
    lacking = build_draft("release_facts", _album(release=_release(), facts=pages))
    assert [(field["value"], len(field["sources"])) for field in lacking["fields"]] == [("Pier", 2), ("Pier Nine", 1)]


def test_a_title_is_changed_only_to_the_files_own_and_only_where_discogs_states_it_too():
    def titles(files, stated):
        tracks = [_track(1, number, title) for number, title in enumerate(files, 1)]
        discogs = stated and _discogs(tracks=[{"position": str(number), "disc": 1, "title": title, "length": 200000, "artists": []}
                                              for number, title in enumerate(stated, 1)])
        draft = build_draft("tracklist", _known(discogs=discogs, album={**_album()["album"], "tracks": tracks}))
        return {field["current"]: field["value"] for field in draft["fields"]}, draft["notes"][-1]
    # MusicBrainz has "Ebb", "Neep", "Slack".
    assert titles(["Ebb", "Neap", "Slack"], ["Ebb", "Neap", "Slack"])[0] == {"Neep": "Neap"}
    for files, stated in ((["Ebb", "Neap", "Slack"], None), (["Ebb", "Neap", "Slack"], ["Ebb", "Neep", "Slack"]),
                          (["Ebb", "Nape", "Slack"], ["Ebb", "Neap", "Slack"]), (["Ebb", None, "Slack"], ["Ebb", "Neap", "Slack"]),
                          (["Neap", "Ebb", "Slack"], ["Ebb", "Neap", "Slack"])):
        fields, note = titles(files, stated)
        assert fields == {} and "outside the files" in note


def test_tags_alone_are_shown_as_such_and_off():
    fields = _fields(build_draft("add_release", _album(discogs=None, pages=[], group=None)))
    assert {key for key, field in fields.items() if field["on"]} == {"disc-1-lengths"}
    assert fields["title"]["weak"] == "Only the files' tags say this." and fields["title"]["required"]
    assert fields["disc-1-lengths"]["sources"][0]["kind"] == "measured"
    # Two sources that agree are enough.
    facts = [_fact("date", "1994-03-07"), _fact("date", "1994-03-07", 2)]
    assert _fields(build_draft("add_release", _album(discogs=None, facts=facts)))["date"]["on"]


def _corrected(**changes):
    tracks = [{**_track(1, 1, "Ebb"), "tag_number": 2}, {**_track(1, 2, "Neap Tide"), "tag_number": 1, "title_corrected": True}]
    return {**_album()["album"], "title": "Quiet Tides", "corrected": True, "tracks": tracks, **changes}


def test_a_corrected_title_stands_in_for_the_tag_and_is_off_like_it():
    artist = {"id": 5, "name": "Lantern Choir & Paper Harbour", "corrected": True, "tag_name": "Lantern Choir",
              "mbid": ARTIST, "canonical_name": "Lantern Choir"}
    fields = _fields(build_draft("add_release", _album(discogs=None, pages=[], album=_corrected(), artist=artist)))
    assert fields["title"]["inputs"] == [["name", "Quiet Tides"]]
    assert fields["disc-1-titles"]["value"] == ["1. Ebb", "2. Neap Tide"]
    for key in ("title", "artist", "disc-1-titles"):
        assert (fields[key]["on"], fields[key]["weak"]) == (False, "Only the corrected tags say this.")
    # The credit names two artists, so the first one's MBID is not put on both.
    assert not any(name.endswith(".mbid") for name, _value in fields["artist"]["inputs"])


def test_a_corrected_title_confirms_no_other_source():
    album = _corrected(title="Quiet Tide", tracks=[{**track, "title_corrected": True} for track in _album()["album"]["tracks"]])
    fields = _fields(build_draft("add_release", _album(album=album)))
    assert [source["kind"] for source in fields["title"]["sources"]] == ["discogs"]
    titles = [field for key, field in fields.items() if key.endswith("-titles")]
    assert titles and all([source["kind"] for source in field["sources"]] == ["discogs"] for field in titles)


def test_a_release_s_track_is_paired_by_the_file_s_own_number_and_compared_by_its_corrected_title():
    release = _release(media=[{"position": 1, "tracks": [{"position": 1, "title": "Neep Tide", "length": 200000}]}])
    pairing = [{"release_disc": 1, "release_position": 1, "disc_number": 1, "track_number": 1}]
    own = {"release": release, "album": _corrected(), "pairing": pairing}
    # The files alone, corrected or not, change no title on MusicBrainz.
    bare = build_draft("tracklist", _album(discogs=None, **own))
    assert bare["fields"] == [] and "outside the files" in bare["notes"][-1]
    stated = _discogs(tracks=[{"position": "1", "disc": 1, "title": "Neap Tide", "length": 200000, "artists": []}])
    fields = _fields(build_draft("tracklist", _album(discogs=stated, **own)))
    assert (fields["track-1-1-title"]["value"], fields["track-1-1-title"]["on"]) == ("Neap Tide", True)
    assert fields["track-1-1-title"]["sources"][0]["kind"] == "discogs"


def _one_file(**changes):
    return _album(album={**_album()["album"], "tracks": [_track(1, 1, "Quiet Tide", seconds=2400)]}, **changes)


def _titles(draft):
    return [title for key, field in _fields(draft).items() if key.endswith("-titles") for title in field["value"]]


def test_an_album_in_one_file_is_described_by_its_songs():
    # Discogs lists the songs, also where it holds them as parts of one work.
    suite = {"number": 1, "title": "Quiet Tide", "length": 600000}
    tracks = [{**track, "position": "", "suite": suite} for track in _discogs()["tracks"]]
    formats = [{"name": "CD", "qty": 1, "descriptions": ["Album"], "text": None}]
    for discogs in (_discogs(), _discogs(tracks=tracks, formats=formats)):
        titles = _titles(build_draft("add_release", _one_file(discogs=discogs)))
        assert [title.split(". ")[1] for title in titles] == ["Ebb", "Neap", "Slack"]
    # Without Discogs, a page that lists the album does, off like anything one page says.
    page = {**PAGE, "tracks": [{"disc": 1, "title": title, "length": 200000} for title in ("Ebb", "Neap")]}
    draft = build_draft("add_release", _one_file(discogs=None, pages=[page]))
    fields = _fields(draft)
    assert _titles(draft) == ["1. Ebb", "2. Neap"] and fields["disc-1-lengths"]["value"] == ["3:20", "3:20"]
    assert (fields["disc-1-titles"]["on"], fields["disc-1-titles"]["weak"]) == (False, "Only one web page says this.")
    # The songs a CUE sheet names are the files' tracks.
    assert _titles(build_draft("add_release", _album(discogs=None))) == ["1. Ebb", "2. Neap", "3. Slack"]


def _file(number, title, seconds, **changes):
    return {"disc": None, "tag_number": number, "number": number, "title": title, "length": seconds * 1000, **changes}


def test_an_album_held_twice_is_described_by_one_copy():
    first = [_file(1, "Ebb", 200), _file(2, "Neap", 210), _file(3, "Slack", 240)]
    second = [_file(1, "ebb", 202), _file(2, "Neap", 209), _file(3, "Slack", 240)]
    assert one_copy([*first, *second]) == first
    # The whole album again in one file beside its songs is no song.
    assert one_copy([*first, _file(None, "Quiet Tide", 1300), _file(4, "Spring", 650)]) == [*first, _file(4, "Spring", 650)]
    # A long song of its own stays, and files that disagree at a place are not folded.
    long_song = _file(4, "Spring", 1300)
    assert one_copy([*first, long_song]) == [*first, long_song]
    # Also when it happens to be as long as the songs beside it: it has a number and a place of its own.
    side = [*first, long_song, _file(5, "Tidewrack", 650)]
    assert one_copy(side) == side
    other = [*first, _file(1, "Ebb (live)", 200)]
    assert one_copy(other) == other and one_copy([*first, _file(1, "Ebb", 260)]) == [*first, _file(1, "Ebb", 260)]
    untagged = [_file(None, "Ebb", 200), _file(None, "Ebb", 200)]
    assert one_copy(untagged) == untagged


def test_one_long_piece_is_still_a_track():
    release = _release(media=[{"position": 1, "tracks": [{"position": 1, "title": "Quiet Tide", "length": None}]}])
    fields = _fields(build_draft("track_lengths", _one_file(discogs=None, release=release)))
    assert (fields["track-1-1-length"]["value"], fields["track-1-1-length"]["on"]) == ("40:00", True)


def test_a_long_file_nothing_lists_the_songs_of_is_off_and_says_so():
    fields = _fields(build_draft("add_release", _one_file(discogs=None, pages=[])))
    for key in ("disc-1-titles", "disc-1-lengths"):
        assert not fields[key]["on"] and "one long file" in fields[key]["weak"]


@pytest.mark.parametrize(("files", "signals"), [
    ([_track(1, 1, "Quiet Tide", seconds=2400)], []),
    ([_track(1, 1, "Quiet Tide", seconds=601)], ["durations", "whole_release_in_one_file"]),
    ([_track(1, 1, "Side A", seconds=400), _track(1, 2, "Side B", seconds=390)], ["release_in_several_files"])])
def test_a_file_of_several_songs_is_never_taken_for_one_song_of_the_release(files, signals):
    media = [{"position": 1, "tracks": [{"position": place, "title": title, "length": None}
                                        for place, title in enumerate(("Ebb", "Neap", "Slack", "Spring"), 1)]}]
    context = _album(discogs=None, release=_release(media=media), signals=signals, album={**_album()["album"], "tracks": files})
    for kind in ("tracklist", "track_lengths"):
        assert build_draft(kind, context)["fields"] == []
    assert any("hold several songs" in note for note in build_draft("track_lengths", context)["notes"])
    # Once a CUE sheet names the songs, they are compared as any tracks, whatever the matcher said before.
    songs = [_track(1, place, title) for place, title in enumerate(("Ebb", "Neap", "Slack", "Spring"), 1)]
    named = {**context, "album": {**context["album"], "tracks": songs}}
    assert len(build_draft("track_lengths", named)["fields"]) == 4


def test_a_title_the_scanner_took_from_a_file_name_is_never_sent():
    tracks = [_track(1, 1, "Ebb"), _track(1, 2, None)]
    album = {**_album()["album"], "tracks": tracks}
    field = _fields(build_draft("add_release", _album(discogs=None, album=album)))["disc-1-titles"]
    assert field["problem"] == "Track 2 has no title."
    assert (field["on"], field["inputs"]) == (False, [])


def test_another_edition_joins_its_release_group_and_names_no_type():
    group = {"mbid": GROUP, "title": "Quiet Tide", "primary_type": "Album"}
    fields = _fields(build_draft("add_edition", _album(group=group)))
    assert fields["release_group"]["inputs"] == [["release_group", GROUP]]
    assert "type" not in fields


def test_an_artist_musicbrainz_lacks_is_named_for_the_same_edit():
    artist = {"id": 5, "name": "Lantern Choir", "mbid": None, "canonical_name": None}
    draft = build_draft("add_release", _album(artist=artist))
    assert _fields(draft)["artist"]["inputs"] == [["artist_credit.names.0.name", "Lantern Choir"],
                                                  ["artist_credit.names.0.artist.name", "Lantern Choir"]]
    assert any("find or add the artist in this same edit" in note for note in draft["notes"])


def test_various_artists_and_split_credits_keep_their_parts():
    artists = [{"id": 3, "name": "Lantern Choir", "anv": None, "join": "&"},
               {"id": 4, "name": "Paper Harbour", "anv": "P. Harbour", "join": ""}]
    credit = _fields(build_draft("add_release", _album(discogs=_discogs(artists=artists))))["artist"]
    assert credit["value"] == "Lantern Choir & P. Harbour"
    assert ["artist_credit.names.0.join_phrase", " & "] in credit["inputs"]
    assert not any(name == "artist_credit.names.1.mbid" for name, _value in credit["inputs"])
    various = [{"id": 194, "name": "Various", "anv": None, "join": ""}]
    tracks = [{**track, "artists": [{"id": 8, "name": f"Singer {number}", "anv": None, "join": ""}]}
              for number, track in enumerate(_discogs()["tracks"])]
    fields = _fields(build_draft("add_release", _album(discogs=_discogs(artists=various, tracks=tracks))))
    assert fields["artist"]["inputs"][0] == ["artist_credit.names.0.mbid", "89ad4ac3-39f7-470e-963a-56509c546377"]
    assert ["mediums.{}.track.0.artist_credit.names.0.name", "Singer 2"] in fields["disc-2-artists"]["inputs"]


def test_a_new_artist_s_form_holds_what_discogs_and_pages_say():
    discogs = {"discogs_artist_id": 77, "name": "Lantern Choir", "real_name": None, "name_variations": [],
               "certain": True, "members": [{"name": "Ada North"}], "groups": [], "country": "GB"}
    # A page with a real name and no members is taken for a person's, which is a guess: off.
    alone = {"album": None, "discogs": None, "known_artist": None, "artist": {"id": 5, "name": "Lantern Choir", "mbid": None},
             "discogs_artist": {**discogs, "members": [], "real_name": "A. North & B. South"}, "facts": []}
    guessed = _fields(build_draft("add_artist", alone))["type"]
    assert (guessed["value"], guessed["on"]) == ("Person", False)
    context = {"album": None, "discogs": None, "known_artist": None, "discogs_artist": discogs,
               "artist": {"id": 5, "name": "Lantern Choir", "mbid": None}, "facts": [_fact("begin", "1990")]}
    draft = build_draft("add_artist", context)
    fields = _fields(draft)
    assert draft["form"] == {"method": "get", "url": "https://musicbrainz.org/artist/create"}
    assert _sent(draft) == ["edit-artist.name", "edit-artist.type_id", "edit-artist.area.name",
                            "edit-artist.period.begin_date.year"]
    assert dict(fields["type"]["inputs"])["edit-artist.type_id"] == "2"
    assert not fields["begin"]["on"]
    # Discogs has no country field: the area is read out of its profile text, and is off until a page agrees.
    assert (fields["country"]["on"], fields["country"]["weak"]) == (False, "Only the text of the Discogs profile says this.")
    agreed = _fields(build_draft("add_artist", {**context, "facts": [_fact("country", "United Kingdom")]}))["country"]
    assert agreed["on"] and len(agreed["sources"]) == 2
    # The link's type has a number the documentation does not give: it is copied by hand.
    assert (fields["discogs-link"]["value"], fields["discogs-link"]["inputs"]) == ("https://www.discogs.com/artist/77", [])


def _release(**changes):
    credit = [{"name": "Lantern Choir", "artist_mbid": ARTIST, "join_phrase": ""}]
    return {"mbid": RELEASE, "title": "Quiet Tide", "release_date": None, "country": None, "barcode": None,
            "artist_credit": credit, "media": [{"position": 1, "tracks": [
                {"position": 1, "title": "Ebb", "length": 200000}, {"position": 2, "title": "Neep", "length": None},
                {"position": 3, "title": "Slack", "length": 240000}]}], **changes}


def _known(**changes):
    group = {"mbid": GROUP, "title": "Quiet Tide", "primary_type": None}
    one_disc = [{**track, "position": str(number)} for number, track in enumerate(_discogs()["tracks"], 1)]
    # ``detail_values`` is the database's answer (0657), tested where it runs.
    lacks = {"barcode": "5012345678900", "date": "1994-03", "country": "GB"}
    return _album(**{"group": group, "release": _release(), "detail_values": lacks, "discogs": _discogs(tracks=one_disc, formats=[
        {"name": "CD", "qty": 1, "descriptions": []}]), **changes})


@pytest.mark.parametrize("kind, page, shown", [
    ("tracklist", f"release/{RELEASE}/edit", {"track-1-2-title": ("Neep", "Neap")}),
    ("track_lengths", f"release/{RELEASE}/edit", {"track-1-2-length": ("", "3:20"), "track-1-3-length": ("4:00", "3:20")}),
    ("release_details", f"release/{RELEASE}/edit", {
        "barcode": ("", "5012345678900"), "date": ("", "1994-03"), "country": ("", "United Kingdom")}),
])
def test_an_existing_entry_opens_its_page_with_values_to_copy(kind, page, shown):
    draft = build_draft(kind, _known(discogs_link="url_relation"))
    assert (draft["mode"], draft["page"]) == ("copy", f"https://musicbrainz.org/{page}")
    assert {key: (field["current"], field["value"]) for key, field in _fields(draft).items()} == shown
    assert _sent(draft) == [] and all(field["on"] for field in draft["fields"])


def test_a_release_that_lacks_nothing_discogs_states_has_nothing_to_copy_and_says_so():
    known = _known(discogs_link="url_relation", detail_values={})
    draft = build_draft("release_details", known)
    assert draft["fields"] == [] and draft["notes"][-1].endswith("so there is nothing to copy.")


def test_a_type_discogs_gave_is_not_offered_once_its_discogs_release_is_gone():
    draft = build_draft("release_type", {**_known(), "discogs": None})
    assert draft["fields"] == [] and draft["notes"][-1] == "Nothing here says what type it is."


def _type_sent(chosen, source, primary, *secondary):
    """What the type's own page on MusicBrainz is given, by the last part of each name."""
    known = _known()
    known["album"].update(type=chosen, type_source=source)
    known["group"].update(primary_type=primary, secondary_types=list(secondary))
    draft = build_draft("release_type", known)
    assert draft["form"] == {"method": "get", "url": f"https://musicbrainz.org/release-group/{GROUP}/edit",
                             "note": "edit-release-group.edit_note"}
    return [(name.removeprefix("edit-release-group."), value) for field in draft["fields"] for name, value in field["inputs"]]


def test_the_page_of_an_album_is_opened_with_the_chosen_type_and_without_the_secondary_types_it_replaces():
    assert _type_sent("single", "user", "Album") == [("primary_type_id", "2"), ("secondary_type_ids", "")]
    assert _type_sent("live", "user", "EP") == [("primary_type_id", "1"), ("secondary_type_ids", "6")]
    assert _type_sent("studio", "user", "Album", "Live") == [("primary_type_id", "1"), ("secondary_type_ids", "")]
    # MusicBrainz has none: Discogs's word is sent as Discogs's. One the app derived is never sent against MusicBrainz's.
    assert _type_sent("studio", "discogs", None) == [("primary_type_id", "1"), ("secondary_type_ids", "")]
    assert [source["kind"] for source in _typed("studio", "discogs", None)["type"]["sources"]] == ["discogs"]
    assert _type_sent("single", "discogs", "Album") == [] and _type_sent("boxset", "user", "Album") == []
    for types in seeding.RELEASE_TYPES.values():
        assert all(value or name.endswith("secondary_type_ids") for name, value in seeding.type_inputs(types)), types


def _typed(chosen, source, primary, *secondary):
    known = _known()
    known["album"].update(type=chosen, type_source=source)
    known["group"].update(primary_type=primary, secondary_types=list(secondary))
    return _fields(build_draft("release_type", known))


def test_a_type_chosen_here_is_proposed_against_the_one_musicbrainz_has_and_a_derived_one_never_is():
    field = _typed("single", "user", "Album")["type"]
    assert (field["current"], field["value"], field["on"]) == ("Album", "Single", True)
    assert field["sources"] == [{"kind": "owner", "name": "Set in this library"}]
    mine = _known()
    mine["album"].update(type="single", type_source="user", type_mine=True)
    mine["group"]["primary_type"] = "Album"
    assert _fields(build_draft("release_type", mine))["type"]["sources"] == [{"kind": "owner", "name": "Set by you"}]
    assert _typed("live", "user", "Album", "Compilation")["type"]["current"] == "Album + Compilation"
    assert _typed("studio", "user", "Album", "Live")["type"]["value"] == "Album"
    # What MusicBrainz already says is not proposed to it, whatever else it says beside.
    assert _typed("single", "user", "single") == {} and _typed("live", "user", "Album", "Compilation", "Live") == {}
    # Only a choice made here goes against MusicBrainz's own type.
    assert _typed("single", "discogs", "Album") == {} and _typed("single", "musicbrainz", "Album") == {}
    # MusicBrainz has no type for a box set or a split.
    assert _typed("boxset", "user", "Album") == {} and _typed("split", "user", "Album") == {}
    assert _typed("boxset", "user", None) == {} and _typed("unknown", None, None) == {}


def test_every_type_of_the_app_but_three_has_its_musicbrainz_types_and_a_new_release_is_given_the_chosen_one():
    migration = Path(__file__).resolve().parents[2] / "migrations/postgres/0600_create_local_album_types.sql"
    values = re.search(r"\$types\$(.*?)\$types\$", migration.read_text(encoding="utf-8"), re.S).group(1)
    listed = set(re.findall(r"'([a-z_]+)'", values))
    assert listed - set(seeding.RELEASE_TYPES) == {"boxset", "split"} and set(seeding.RELEASE_TYPES) <= listed
    assert {types[0] for types in seeding.RELEASE_TYPES.values()} == {"Album", "EP", "Single", "Broadcast", "Other"}
    for chosen, sent in (("single", ["Single"]), ("live", ["Album", "Live"]), ("boxset", None), ("split", None), ("unknown", None)):
        album = _album()
        album["album"].update(type=chosen, type_source="user" if chosen != "unknown" else None)
        field = _fields(build_draft("add_release", album)).get("type")
        assert (field and [value for name, value in field["inputs"] if name == "type"]) == sent, chosen
        assert field is None or (field["sources"], field["on"]) == ([{"kind": "owner", "name": "Set in this library"}], True)


def test_a_discogs_edition_nothing_ties_to_the_release_is_off():
    fields = _fields(build_draft("release_details", _known(discogs_link="tracks")))
    assert set(fields) == {"barcode", "date", "country", "discogs-link"}
    assert not any(field["on"] for field in fields.values())
    same = _known(discogs_link="tracks")
    same["release"]["barcode"] = "5 012345 678900"
    assert _fields(build_draft("release_details", same))["discogs-link"]["on"]


def test_a_release_date_comes_from_a_page_and_never_from_the_tags():
    context = _album(discogs=None)
    context["album"]["year"] = 1994
    assert "date" not in _fields(build_draft("add_release", context))
    dated = _fields(build_draft("add_release", {**context, "facts": [_fact("date", "1993-05")]}))["date"]
    assert (dated["value"], dated["on"], [source["url"] for source in dated["sources"]]) == (
        "1993-05", False, ["https://page1.example/x"])


def test_a_heading_among_a_release_s_tracks_never_becomes_a_second_release():
    draft = build_draft("tracklist", _album(discogs=_known()["discogs"]))
    assert (draft["mode"], draft["page"]) == ("copy", f"https://musicbrainz.org/artist/{ARTIST}")
    assert _fields(draft)["disc-1-titles"]["value"] == ["1. Ebb", "2. Neap", "3. Slack"] and _sent(draft) == []
    # Without a source outside the files the tracks are not named at all.
    bare = build_draft("tracklist", _album(discogs=None))
    assert bare["fields"] == [] and "outside the files" in bare["notes"][-1]
    assert build_draft("tracklist", _album(discogs=None, artist=None))["page"] == "https://musicbrainz.org/"


def test_a_title_that_differs_only_in_capitals_is_off():
    context = _known()
    context["release"]["media"][0]["tracks"][1]["title"] = "NEAP"
    assert _fields(build_draft("tracklist", context))["track-1-2-title"]["on"] is False


def test_a_tag_that_is_a_path_is_shown_as_a_problem_and_never_sent():
    context = _album(discogs=None)
    context["album"]["tracks"][0]["title"] = "D:\\Music\\ebb"
    field = _fields(build_draft("add_release", context))["disc-1-titles"]
    assert field["problem"] and not field["on"] and field["inputs"] == []


def test_a_file_that_holds_two_tracks_is_compared_with_neither():
    pairing = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 2},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 3}]
    context = {**_known(pairing=pairing), "discogs": None}
    draft = build_draft("track_lengths", context)
    assert draft["fields"] == [] and "not among the files here" in draft["notes"][-1]


def test_a_length_musicbrainz_has_is_changed_only_where_discogs_agrees_with_the_files():
    context = _known()
    assert _fields(build_draft("track_lengths", context))["track-1-3-length"]["current"] == "4:00"
    fields = _fields(build_draft("track_lengths", {**context, "discogs": None}))
    assert set(fields) == {"track-1-2-length"} and fields["track-1-2-length"]["current"] == ""


def test_a_credit_naming_one_artist_twice_is_shown_once():
    twice = [{"name": "Lantern Choir", "artist_mbid": ARTIST, "join_phrase": " & "},
             {"name": "Lantern Choir", "artist_mbid": ARTIST, "join_phrase": ""}]
    context = _known()
    context["release"]["artist_credit"] = twice
    field = _fields(build_draft("credits", context))["release-credit"]
    assert (field["current"], field["value"]) == ("Lantern Choir & Lantern Choir", "Lantern Choir")


def _artist(**changes):
    known = {"id": 5, "name": "Lantern Quire", "mbid": ARTIST, "canonical_name": "Lantern Choir",
             "preferred_native_name": None, "aliases": ["The Choir"], "discogs_artist_id": None}
    discogs = {"discogs_artist_id": 77, "name": "Lantern Quire", "real_name": None, "certain": False, "country": None,
               "name_variations": ["The Choir", "L. Quire"], "members": [{"name": "Ada North (2)"}], "groups": []}
    return {"album": None, "discogs": None, "artist": known, "known_artist": known, "discogs_artist": discogs,
            "facts": [_fact("member", "Ada North", role="vocals"), _fact("member", "Ben South", 2)], **changes}


def test_an_artist_s_aliases_link_and_members():
    aliases = build_draft("aliases", _artist())
    assert aliases["page"] == f"https://musicbrainz.org/artist/{ARTIST}/add-alias"
    assert [(field["value"], field["on"]) for field in aliases["fields"]] == [("Lantern Quire", True), ("L. Quire", False)]
    link, = build_draft("artist_link", _artist())["fields"]
    assert (link["value"], link["on"]) == ("https://www.discogs.com/artist/77", False)
    # Discogs lists one of the two, so only the other rests on its page alone.
    members = build_draft("memberships", _artist())["fields"]
    assert [(field["value"], field["on"]) for field in members] == [("Ada North – vocals", True), ("Ben South", False)]
    # A member only Discogs lists is offered once, off, and never beside the same name from a page.
    more = build_draft("memberships", _artist(discogs_members=["Ada North", "Cy West", "Cy West"]))["fields"]
    assert [(field["value"], field["on"], bool(field["weak"])) for field in more[2:]] == [("Cy West", False, True)]
    assert more[2]["sources"] == [{"kind": "discogs", "name": "Discogs", "url": "https://www.discogs.com/artist/77"}]


def test_a_recording_s_work_and_a_possible_duplicate():
    recording = {"mbid": FIRST, "title": "Ebb", "length_ms": 200000, "work_mbid": WORK, "work_title": "Ebb",
                 "basis": ["same_artist", "same_title"], "evidence_count": 1, "evidence_recording_mbid": SECOND}
    twin = {"mbid": SECOND, "title": "Ebb", "length_ms": 200400}
    draft = build_draft("recording_work", {"recording": recording, "inferred_work": recording})
    assert draft["page"] == f"https://musicbrainz.org/recording/{FIRST}/edit"
    assert not draft["fields"][0]["on"] and draft["fields"][1]["value"] == f"https://musicbrainz.org/work/{WORK}"
    sure = {**recording, "basis": [*recording["basis"], "length_agrees"]}
    assert build_draft("recording_work", {"recording": sure, "inferred_work": sure})["fields"][0]["on"]
    pair = build_draft("duplicate_recordings", {"recording": recording, "twin": twin})
    assert [field["on"] for field in pair["fields"]] == [False, False]


def test_a_discogs_gap_is_a_link_and_nothing_is_prepared():
    assert build_draft("discogs_facts", _album()) == {
        "mode": "link", "page": "https://www.discogs.com/release/4501", "fields": [], "notes": []}


def test_an_album_discogs_lacks_opens_discogs_and_a_missing_edition_its_closest_one():
    nothing = {"mode": "link", "page": "https://www.discogs.com/", "fields": [], "notes": []}
    assert build_draft("discogs_missing", _album(discogs=None)) == nothing
    edition = build_draft("discogs_missing", _album(discogs=None, discogs_closest="4502"))
    assert (edition["page"], edition["fields"], len(edition["notes"])) == ("https://www.discogs.com/release/4502", [], 1)
    # Only a release number becomes an address.
    assert build_draft("discogs_missing", _album(discogs=None, discogs_closest="4502/../x")) == nothing


def test_every_kind_has_a_draft_that_leaves_only_for_musicbrainz_or_discogs():
    recording = {"mbid": FIRST, "title": "Ebb", "length_ms": 1, "work_mbid": None, "basis": None}
    for kind in KINDS:
        about_artist = kind in {"add_artist", "artist_link", "aliases", "memberships", "artist_facts"}
        context = {"recording": recording, "twin": None, "inferred_work": None} if "record" in kind \
            else _artist() if about_artist else SERIES_CONTEXT if kind == "series_albums" else _known()
        draft = build_draft(kind, context)
        assert (draft.get("page") or draft["form"]["url"]).startswith(("https://musicbrainz.org/", "https://www.discogs.com/"))
        assert {len(field["key"]) > 0 for field in draft["fields"]} <= {True}
        assert len(_fields(draft)) == len(draft["fields"])


def test_only_documented_fields_and_public_values_are_sent():
    form = seeding.RELEASE_FORM
    assert seeding.checked_inputs(form, [("name", "x"), ("barcode", None), ("type", "")]) == [["name", "x"]]
    for name in ("redirect_uri", "edit_note", "make_votable", "packaging", "events.1.country", "urls.0.link_type", "Name"):
        with pytest.raises(ValueError):
            seeding.checked_inputs(form, [(name, "x")])
    for value in ("D:\\Music\\x.flac", "\\\\server\\share", "file:///x", "/home/someone/Music/x.flac", "~/Music/x.flac", "a\nb"):
        with pytest.raises(seeding.UnsendableValue):
            seeding.checked_inputs(form, [("name", value)])
    with pytest.raises(ValueError):
        seeding.checked_inputs(seeding.ARTIST_FORM, [("rels.0.target", "x")])


@pytest.mark.parametrize("formats, discs, expected", [
    ([{"name": "CD", "qty": 2, "descriptions": ["Album"]}], 2, ["CD", "CD"]),
    ([{"name": "Vinyl", "qty": 1, "descriptions": ['7"', "Single"]}], 1, ['7" Vinyl']),
    ([{"name": "Box Set", "qty": 1}, {"name": "CD", "qty": 1}, {"name": "DVD", "qty": 1}], 2, ["CD", "DVD"]),
    ([{"name": "CD", "qty": 1}, {"name": "DVD", "qty": 1}], 1, [None]),
    ([{"name": "Lathe Cut", "qty": 1}], 1, [None]), ([], 1, [None]),
])
def test_media_formats_are_named_only_where_discogs_settles_them(formats, discs, expected):
    assert seeding.medium_formats(formats, discs) == expected


def test_a_barcode_needs_its_check_digit():
    assert [seeding.is_barcode(code) for code in ("5012345678900", "012345678905", "5012345678901", "123", None)] == [
        True, True, False, False, False]


# A series' own list has these and MusicBrainz's series lacks them. The page and its names are of no real series.
SERIES, NUMBERED, UNNUMBERED = (f"{digit * 8}-{digit * 4}-4{digit * 3}-8{digit * 3}-{digit * 12}" for digit in "567")
LIST = {"name": "book.example", "url": "https://book.example/list"}
SERIES_CONTEXT = {"series_mbid": SERIES, "missing_albums": [
    {"release_group_mbid": NUMBERED, "title": "Quiet Tide", "artist": "Lantern Choir", "list_number": "18",
     "sources": [LIST, {"name": "shop.example", "url": "https://shop.example/list"}]},
    {"release_group_mbid": UNNUMBERED, "title": "Slack Water", "artist": "", "list_number": None, "sources": [LIST]}]}


def test_the_albums_a_series_lacks_are_added_on_its_own_page_with_their_numbers():
    draft = build_draft("series_albums", SERIES_CONTEXT)
    assert draft["form"] == {"method": "get", "url": f"https://musicbrainz.org/series/{SERIES}/edit",
                             "note": "edit-series.edit_note", "most": 20}
    numbered, unnumbered = draft["fields"]
    assert (numbered["label"], numbered["value"], numbered["on"], numbered["weak"]) == (
        "Quiet Tide", "Lantern Choir \N{BULLET} Number 18", True, None)
    assert numbered["inputs"] == [
        ["rels.{}.type", "01018437-91d8-36b9-bf89-3f885d53b5bd"], ["rels.{}.target", NUMBERED],
        ["rels.{}.attributes.0.type", "a59c5830-5ec7-38fe-9a21-c7ea54f6650a"], ["rels.{}.attributes.0.text_value", "18"]]
    assert (unnumbered["value"], unnumbered["on"], unnumbered["weak"]) == ("Slack Water", False, "Only one web page says this.")
    assert [name for name, _value in unnumbered["inputs"]] == ["rels.{}.type", "rels.{}.target"]
    # The page's own tests open this very draft.
    fixture = Path(__file__).parents[1] / "fixtures/musicbrainz_contributions/series_draft.json"
    assert json.loads(fixture.read_text(encoding="utf-8")) == draft


def test_a_series_page_is_given_no_more_albums_than_it_takes():
    album = SERIES_CONTEXT["missing_albums"][0]
    many = [{**album, "release_group_mbid": f"55555555-5555-4555-8555-{place:012}"} for place in range(25)]
    draft = build_draft("series_albums", {"series_mbid": SERIES, "missing_albums": many})
    assert [field["on"] for field in draft["fields"]] == [True] * 20 + [False] * 5
    assert "20 albums at a time" in draft["notes"][-1]


# A row of library.missing_artist_relationships (0635): Discogs lists the member, MusicBrainz relates the two in no way.
BAND, MEMBER = (f"{digit * 8}-{digit * 4}-4{digit * 3}-8{digit * 3}-{digit * 12}" for digit in "89")
PAIR = {"library_id": 1, "band_discogs_id": 90, "member_discogs_id": 82, "band_mbid": BAND, "member_mbid": MEMBER,
        "band_name": "Tidewater", "member_name": "Ada Birk", "band_kind": "Group", "active": False}


def test_a_member_a_band_lacks_is_added_on_the_band_s_own_page_with_discogs_as_its_source():
    draft = build_draft("artist_relationship", PAIR)
    assert draft["form"] == {"method": "get", "url": f"https://musicbrainz.org/artist/{BAND}/edit", "note": "edit-artist.edit_note"}
    [field] = draft["fields"]
    assert (field["label"], field["value"], field["on"], field["required"]) == ("Former member", "Ada Birk", True, True)
    assert [source["url"] for source in field["sources"]] == ["https://www.discogs.com/artist/90", "https://www.discogs.com/artist/82"]
    # From the member to the band, so backward on the band's page.
    member = [["rels.0.type", "5be4c609-9afa-4ea0-910b-12ffb71e3821"], ["rels.0.target", MEMBER], ["rels.0.backward", "1"]]
    assert field["inputs"] == [*member, ["rels.0.ended", "1"]]
    # Discogs says active, or says nothing: no end is claimed.
    for active in (True, None):
        [still] = build_draft("artist_relationship", {**PAIR, "active": active})["fields"]
        assert (still["label"], still["inputs"]) == ("Member", member)
    fixture = Path(__file__).parents[1] / "fixtures/musicbrainz_contributions/relationship_draft.json"
    assert json.loads(fixture.read_text(encoding="utf-8")) == draft


def test_every_name_sent_to_a_page_with_relationships_is_one_musicbrainz_s_own_parser_takes():
    """Held against the very patterns of MusicBrainz's source, which the check script looks for in its present one."""
    parser = seeding.FORM_SOURCE["files"]["lib/MusicBrainz/Server/Controller/Role/EditRelationships.pm"]["has"]
    relationship, attribute = (re.compile(next(text for text in parser if text.startswith(start)).strip("/"))
                               for start in ("/^rels", "/^attributes"))
    for name, _value in [*seeding.series_inputs(NUMBERED, "18"), *seeding.membership_inputs(MEMBER, former=True)]:
        _place, field = relationship.fullmatch(name.replace(seeding.PLACE, "0")).groups()
        if found := attribute.fullmatch(field):
            assert found[2] == "text_value" or f"$attr_field_name eq '{found[2]}'" in parser, name
        else:
            assert f"$field_name eq '{field}'" in parser or field in ("ended", "backward") and "/^(ended|backward)$/" in parser, name
    for form, name in ((seeding.series_form(SERIES), "edit-series.name"), (seeding.membership_form(BAND), "edit-artist.name"),
                       (seeding.release_group_form(GROUP), "edit-release-group.name")):
        with pytest.raises(ValueError):
            seeding.checked_inputs(form, [(name, "x")])


def test_the_source_check_names_what_musicbrainz_changed_and_asks_nothing_of_musicbrainz_org():
    files = seeding.FORM_SOURCE["files"]
    whole = {path: "\n".join(file["has"]).encode() for path, file in files.items()}
    assert source_check.check(whole.get) == ([], list(files)), "changed since, with every name still there"
    constants = "root/static/scripts/common/constants.js"
    renamed = {**whole, constants: whole[constants].replace(seeding.SERIES_LINK_TYPE.encode(), b"another")}
    broken, changed = source_check.check(renamed.get)
    assert len(broken) == 1 and constants in broken[0] and seeding.SERIES_LINK_TYPE in broken[0] and constants not in changed
    assert source_check.check({**whole, constants: None}.get)[0] == [f"{constants} is gone."]
    asked = []

    def read(url, timeout):
        asked.append(url)
        raise urllib.error.URLError("offline")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(source_check.urllib.request, "urlopen", read)
        assert source_check.main() == 2, "no answer is no finding"
    assert asked and all(url.startswith("https://raw.githubusercontent.com/metabrainz/musicbrainz-server/") for url in asked)
