"""An instrumental recording is another one: a page of it proves no album with singing, and the other way round. A live, demo,
acoustic or remixed version is told from the song by its length."""
import pytest

from music_app.services.album_page_match import longer_edition, match_page, match_titles, match_whole
from music_app.services.album_research_facts import album_facts
from music_app.services.album_youtube import _presents

SONGS = ("Harbor Lights", "Paper Lanterns", "The Long Field", "Slate Wind", "Low Ballad", "Dawn Over Slate")
SAID = (" (Instrumental)", " [Instrumentals]", " - инструментальная версия", " インストゥルメンタル")


def _album(title="Amber Cedar", songs=SONGS):
    return {"title": title, "artist": "Amberline",
            "tracks": [{"title": song, "duration_seconds": 180 + 20 * n, "track_number": n, "disc_number": 1} for n, song in enumerate(songs, 1)]}


def _listed(songs=SONGS, *, timed=True):
    return [{"disc": 1, "title": song, "length": (180 + 20 * n) * 1000 if timed else None} for n, song in enumerate(songs, 1)]


def _marked(songs=SONGS):
    return [f"{song} (Instrumental)" for song in songs]


@pytest.mark.parametrize("said", SAID)
def test_an_album_and_a_page_of_its_instrumental_edition_are_no_match(said):
    for own, given in (("Amber Cedar", f"Amber Cedar{said}"), (f"Amber Cedar{said}", "Amber Cedar")):
        assert match_page(_album(own), _listed(), given, "Amberline") is None
        assert match_whole(_album(own), _listed(), given, "Amberline") is None
        assert match_titles(_album(own), _listed(timed=False), given, "Amberline") is None
        assert longer_edition(_album(own, SONGS[:4]), _listed(), given, "Amberline") is None


def test_both_instrumental_or_neither_match():
    for own, given in (("Amber Cedar", "Amber Cedar"), ("Amber Cedar (Instrumental)", "Amber Cedar [Instrumentals]")):
        assert match_page(_album(own), _listed(), given, "Amberline").kind == "exact"
    assert match_titles(_album(), _listed(timed=False), "Amber Cedar", "Amberline")


def test_tracks_marked_instrumental_say_it_as_well_as_the_albums_title():
    assert match_page(_album("Amber Cedar (Instrumental)"), _listed(_marked()), "Amber Cedar", "Amberline").kind == "exact"
    assert match_page(_album("Amber Cedar", _marked()), _listed(), "Amber Cedar (Instrumental)", "Amberline").kind == "exact"
    assert match_page(_album("Amber Cedar", _marked()), _listed(), "Amber Cedar", "Amberline") is None


def test_one_track_marked_on_one_side_alone_is_the_file_of_its_length_unless_the_page_has_both():
    """The word may only have been left out of the other title."""
    page = _listed([*SONGS[:5], "Dawn Over Slate (Instrumental)"])
    assert match_page(_album(), page, "Amber Cedar", "Amberline").places == {index: index for index in range(6)}
    both = _listed([*SONGS[:4], "Dawn Over Slate (Instrumental)", "Dawn Over Slate"])
    for track in both[4:]:
        track["length"] = 300_000
    own = _album(songs=(*SONGS[:5], "Dawn Over Slate"))
    match = match_page(own, both, "Amber Cedar", "Amberline")
    assert match is None or 4 not in match.places
    assert match_page(_album(), _listed([*SONGS[:2], *_marked(SONGS[2:])]), "Amber Cedar", "Amberline") is None, "mostly other recordings"
    assert match_page(_album("Dawn", ("Dawn",)), _listed(("Dawn (Instrumental)",)), "Dawn", "Amberline") is None


@pytest.mark.parametrize("own, given", [("Amber Cedar, Vol. 2", "Amber Cedar"), ("Amber Cedar II", "Amber Cedar"), ("Amber Cedar, Part 2", "Amber Cedar, Part 3"),
                                        ("Янтарный кедр, часть вторая", "Янтарный кедр")])
def test_an_album_named_as_a_part_is_no_match_of_a_page_that_names_none_or_another(own, given):
    assert match_page(_album(own), _listed(), given, "Amberline") is None
    assert match_whole(_album(own), _listed(), given, "Amberline") is None
    assert match_titles(_album(own), _listed(timed=False), given, "Amberline") is None
    assert match_page(_album(own), _listed(), own, "Amberline").kind == "exact"
    assert match_page(_album(own), _listed(), None, "Amberline").kind == "exact", "a list without a title says nothing of a part"


def test_the_disc_of_a_set_is_the_part_its_number_says():
    page = [{**track, "disc": disc} for disc in (1, 2) for track in _listed([f"{song} {'Again' if disc == 1 else ''}".strip() for song in SONGS])]
    assert match_page(_album("Amber Cedar 2"), page, "Amber Cedar", "Amberline").kind == "missing"
    assert match_page(_album("Amber Cedar 3"), page, "Amber Cedar", "Amberline") is None


def test_a_remaster_is_the_same_recording_and_a_concert_is_not():
    page = _listed([f"{song} (2011 Remaster)" for song in SONGS], timed=False)
    assert match_titles(_album(), page, "Amber Cedar", "Amberline")
    assert match_titles(_album(), _listed([*SONGS[:5], "Dawn Over Slate (Concert)"], timed=False), "Amber Cedar", "Amberline") is None


@pytest.mark.parametrize("said", [" (Live)", " [Demos]", " - Acoustic", " (Remixes)", " (концерт)", " (Concert)", " (Mixes)"])
def test_an_album_of_another_version_is_never_the_plain_album(said):
    for own, given in (("Amber Cedar", f"Amber Cedar{said}"), (f"Amber Cedar{said}", "Amber Cedar")):
        assert match_page(_album(own), _listed(), given, "Amberline") is None
        assert match_titles(_album(own), _listed(timed=False), given, "Amberline") is None
        assert match_whole(_album(own), _listed(), given, "Amberline") is None
    every = _listed([f"{song}{said}" for song in SONGS])
    assert match_page(_album(), every, "Amber Cedar", "Amberline") is None
    assert match_page(_album(f"Amber Cedar{said}"), every, "Amber Cedar", "Amberline").kind == "exact"


def test_two_words_for_one_concert_are_told_apart_by_the_lengths():
    page = _listed([f"{song} (Live)" for song in SONGS])
    assert match_page(_album("Amber Cedar Unplugged"), page, "Amber Cedar Unplugged", "Amberline").kind == "exact"
    page[2]["length"] += 40_000
    assert match_page(_album("Amber Cedar Unplugged"), page, "Amber Cedar Unplugged", "Amberline") is None


def test_a_song_named_live_on_the_page_alone_is_the_file_of_its_length():
    page = _listed([*SONGS[:5], "Dawn Over Slate (Live)"])
    assert match_page(_album(), page, "Amber Cedar", "Amberline").places == {index: index for index in range(6)}
    page[5]["length"] = None
    match = match_page(_album(), page, "Amber Cedar", "Amberline")
    assert match is None or 5 not in match.places


def test_a_page_without_the_accents_says_so_in_a_note():
    album = _album("Café Noir", ("Été", "Зелёный", "Low Ballad"))
    page = {"proves_album": True, "names_album": True, "url": "https://shop.example/1", "site": "shop.example", "title": "Cafe Noir", "date": None,
            "label": None, "catalogue_number": None, "places": {}, "lineup": [], "credits": [], "paired": {0: 0, 1: 1, 2: 2},
            "tracks": [{"title": "Ete"}, {"title": "Зеленый"}, {"title": "Low Ballad"}]}

    fact, = album_facts([page], album)
    assert (fact["field"], fact["url"]) == ("note", page["url"])
    assert fact["value"] == "This page needs an update: it leaves out the accents of \u201cCafé Noir\u201d, \u201cÉté\u201d, \u201cЗелёный\u201d."
    assert album_facts([{**page, "proves_album": False}], album) == []
    assert album_facts([{**page, "title": "Café Noir", "tracks": album["tracks"]}], album) == []


def test_a_video_that_presents_the_instrumental_edition_is_not_the_album():
    def video(title):
        return {"snippet": {"title": title, "description": "Released 2004"}}
    assert _presents(_album(), video("Amberline - Amber Cedar (Full Album)"))
    assert not _presents(_album(), video("Amberline - Amber Cedar (Full Album) Instrumental"))
    assert _presents(_album("Amber Cedar Instrumental"), video("Amberline - Amber Cedar Instrumental (Full Album)"))
