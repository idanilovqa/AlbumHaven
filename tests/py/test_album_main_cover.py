"""The album's main cover: which front of its editions that is, that it goes before the cover of one edition, and that a cover
which only shows it in a frame becomes the second. Every picture is drawn here, and nothing is asked for or paid."""
from __future__ import annotations

import hashlib
from datetime import timedelta
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from music_app.services.album_main_cover import is_main, main_cover, shows_in_a_frame
from music_app.services.cover_judgment import CONFIRMED, RIGHT, WRONG, Picture, Verdict, choose, read_picture
from music_app.services.edition_covers import ADDED, NOTHING_TO_ADD
from tests.py.test_cover_judgment import (
    BY_ID, FRONT, FRONTS, NOW, Calls, Repository, Writer, album, art, said, step, waiting)
from tests.py.test_cover_paper_strip import strip
from tests.py.test_edition_covers import TWO_COVERS, Artbox, answer, edition, run  # noqa: F401
from tests.py.test_edition_covers import art as front

MAIN = "https://coverartarchive.org/release/10000001-0000-4000-8000-000000000001/front"


def framed(raw, *, share=0.45, left=0.28, top=0.2, edge=1400):
    """The artwork small on a black square with some print under it, as a box of two discs shows it."""
    image = Image.new("RGB", (edge, edge), "#080808")
    side = int(edge * share)
    image.paste(Image.open(BytesIO(raw)).convert("RGB").resize((side, side), Image.LANCZOS), (int(edge * left), int(edge * top)))
    ImageDraw.Draw(image).rectangle((edge // 4, edge * 9 // 10, edge * 3 // 4, edge * 93 // 100), fill="#d8d8d8")
    return _saved(image)


def bordered(raw, *, share=0.94, edge=1400):
    image = Image.new("RGB", (edge, edge), "#f5f5f5")
    side = int(edge * share)
    image.paste(Image.open(BytesIO(raw)).convert("RGB").resize((side, side), Image.LANCZOS), ((edge - side) // 2,) * 2)
    return _saved(image)


def _saved(image):
    target = BytesIO()
    image.save(target, "JPEG", quality=92)
    return target.getvalue()


def _signature(raw):
    return read_picture(raw)[0]


# --- A picture that shows another in a frame ---

@pytest.mark.parametrize("kind", ["amber", "blue", "green"])
@pytest.mark.parametrize("share, left, top", [(0.4, 0.3, 0.25), (0.55, 0.05, 0.4), (0.75, 0.12, 0.1)])
def test_an_artwork_in_a_frame_is_seen_and_not_the_other_way_round(kind, share, left, top):
    whole, small = art(kind), framed(art(kind), share=share, left=left, top=top)
    assert shows_in_a_frame(small, whole) and not shows_in_a_frame(whole, small)


@pytest.mark.parametrize("picture", [art("amber", 700), bordered(art("amber")), strip("amber"), art("blue"), art("green"), framed(art("blue")), b"no picture"],
                         ids=["the same", "a border", "a strip", "another", "a third", "another in a frame", "unreadable"])
def test_no_other_picture_shows_the_artwork_in_a_frame(picture):
    assert not shows_in_a_frame(picture, art("amber"))


# --- Which one it is ---

def _fronts(*pictures):
    return [{"signature": _signature(raw), "year": year, "raw": raw} for raw, year in pictures]


def _main(fronts, group=None):
    found = main_cover(fronts, lambda: None if group is None else fronts[group],
                       lambda picture, artwork: shows_in_a_frame(picture["raw"], artwork["raw"]))
    return None if found is None else fronts.index(found)


AMBER, BLUE, GREEN = art("amber"), art("blue"), art("green")


@pytest.mark.parametrize("pictures, group, main", [
    # What the original and most editions share, whatever front the archive gives the group.
    ([(AMBER, 1993), (BLUE, 1995), (AMBER, 2004)], 1, 0),
    ([(framed(AMBER), 2019), (AMBER, 2019), (AMBER, 2019)], 0, 1),
    # Most editions, but not the original: the group's front decides, and without one nothing is certain.
    ([(AMBER, 1993), (BLUE, 2001), (BLUE, 2004)], 0, 0),
    ([(AMBER, 1993), (BLUE, 2001), (BLUE, 2004)], None, None),
    # No most: the group's front, but not one that shows a front as old as itself in a frame.
    ([(AMBER, 1993), (BLUE, 2001)], 1, 1),
    ([(framed(AMBER), 2001), (AMBER, 2001)], 0, 1),
    # An album's own cover may have an earlier single's picture in a frame, not a later edition's.
    ([(framed(AMBER), 1993), (AMBER, 2011)], 0, 0),
    ([(AMBER, None)], None, 0),
    ([], None, None)])
def test_the_main_cover_is_the_one_the_original_and_most_editions_share_and_else_the_groups(pictures, group, main):
    assert _main(_fronts(*pictures), group) == main


def test_of_its_scans_one_without_a_paper_strip_is_taken():
    assert _main(_fronts((strip("amber"), 1993), (AMBER, 1994), (strip("amber"), 1995))) == 1


def test_the_main_cover_is_known_in_every_scan_and_not_in_a_frame():
    main = {"signature": _signature(AMBER), "framed": [_signature(framed(AMBER))]}
    assert is_main(main, _signature(art("amber", 600))) and is_main(main, _signature(strip("amber")))
    assert not is_main(main, _signature(framed(AMBER))) and not is_main(main, _signature(BLUE)) and not is_main(None, _signature(AMBER))


# --- The cover check takes it first ---

def _with_main(raw=AMBER, *, framed=(), **values):
    main = {"url": MAIN, "thumbnail_url": MAIN + "-500", "source": "cover_art_archive", "year": 1993, "edition": "1993, DE",
            "album_url": "https://musicbrainz.org/release/x", "signature": _signature(raw), "framed": list(framed)}
    return album(**{**BY_ID, "main_cover": main, "main_read": True, **values})


def _keeps_what_is_written(writer):
    put, write = [], writer.write_cover
    writer.write_cover = lambda album, files, cover, *, over: put.append(cover.raw) or write(album, files, cover, over=over)
    return put


@pytest.mark.parametrize("own", [framed(AMBER), BLUE], ids=["in a frame", "another picture"])
def test_a_missing_cover_is_the_albums_main_one_and_not_the_editions(own):
    repository, writer = Repository(_with_main(framed=[_signature(framed(AMBER))])), Writer()
    put = _keeps_what_is_written(writer)
    step(repository, writer, web={FRONT: own, MAIN: AMBER}, fronts=FRONTS)
    assert put == [AMBER] and repository.outcome.state == CONFIRMED and repository.outcome.reason == "Put in this album's own cover."


def test_the_editions_own_cover_is_taken_where_it_is_the_main_one_or_none_is_certain():
    for row in (_with_main(), album(**BY_ID)):
        repository, writer = Repository(row), Writer()
        put = _keeps_what_is_written(writer)
        ran = step(repository, writer, web={FRONT: art("amber", 1200), MAIN: AMBER}, fronts=FRONTS)
        assert put == [art("amber", 1200)] and MAIN not in ran.downloads


def test_a_missing_cover_waits_a_day_at_most_for_the_fronts_of_its_editions():
    repository, writer = Repository(album(**BY_ID, main_read=False)), Writer()
    step(repository, writer, web={FRONT: BLUE}, fronts=FRONTS)
    assert writer.written == [] and repository.events[0][0] == "back"
    repository.entry = waiting()
    step(repository, writer, web={FRONT: BLUE}, fronts=FRONTS, clock=lambda: NOW + timedelta(days=1))
    assert writer.written == ["cover_art_archive"]


@pytest.mark.parametrize("shown", ["amber", "blue"])
def test_an_existing_cover_that_is_the_main_one_or_its_editions_own_is_settled_free_of_charge(tmp_path, shown):
    path = tmp_path / "cover.jpg"
    path.write_bytes(art(shown, 700))
    repository, writer, calls = Repository(_with_main(app_wrote=False, settled=True), priority=3), Writer(path), Calls()
    step(repository, writer, calls, web={FRONT: BLUE, MAIN: AMBER}, fronts=FRONTS, times=2)
    assert calls.asked == writer.written == [] and repository.outcome.state == CONFIRMED


def test_the_main_cover_takes_the_place_of_a_wrong_one(tmp_path):
    path = tmp_path / "cover.jpg"
    path.write_bytes(art("green", 700))
    repository, writer = Repository(_with_main(app_wrote=False, settled=True), priority=3), Writer(path)
    put = _keeps_what_is_written(writer)
    wrong = said(WRONG, artist="different", album="different", artwork="different", words="Quiet Harbour")
    step(repository, writer, Calls(wrong), web={FRONT: BLUE, MAIN: AMBER}, fronts=FRONTS, times=2)
    assert put == [AMBER] and len(repository.replaced) == 1


def test_the_main_cover_is_chosen_before_a_larger_one_of_another_edition():
    small, large = Picture(_signature(AMBER), 700, 700, url="main"), Picture(_signature(BLUE), 3000, 3000, url="other")
    judged = [([large], Verdict(RIGHT, "r")), ([small], Verdict(RIGHT, "r"))]
    assert choose(judged).cover is large and choose(judged, lambda picture: picture is small).cover is small


# --- What an album shows ---

@pytest.fixture
def shows(run):  # noqa: F811
    """An album whose original and most editions have the "moon" cover, and that shows another picture."""
    def shows(raw, *kinds, **how):
        path = how.pop("path")
        path.write_bytes(raw)
        return run(*(kinds or ("moon", "moon", "star")), writer=Artbox(path, shared=how.pop("shared", False)),
                   cover_revision=hashlib.sha256(raw).hexdigest(), **how)
    return shows


@pytest.mark.parametrize("values", [{}, {"cover_origin": "user"}, {"app_wrote": True}, {"cover_source": "discogs"}])
def test_a_cover_that_shows_the_main_one_in_a_frame_becomes_the_second_and_undo_keeps_it(shows, tmp_path, values):
    done = shows(framed(front("moon")), path=tmp_path / "cover.jpg", **values)
    assert done.writer.written == [["1991, DE", done.writer.cover]] and done.repository.outcome.state == ADDED
    assert done.writer.behind is False and done.writer.anyones is not bool(values.get("app_wrote"))
    # The one that was there is the second, and Undo keeps it alone. Nothing calls it wrong.
    assert done.repository.kept_id == "1" and done.repository.instead == done.repository.doubted == []


def test_a_part_of_the_main_cover_becomes_the_second_too(shows, tmp_path):
    whole = Image.open(BytesIO(front("moon")))
    part = _saved(whole.crop((500, 0, 1400, 900)).resize((1000, 1000), Image.LANCZOS))
    done = shows(part, path=tmp_path / "cover.jpg")
    assert done.writer.written == [["1991, DE", done.writer.cover]]


@pytest.mark.parametrize("values", [{"chosen": True}, {"shared": True}])
def test_a_chosen_or_shared_cover_stays_and_the_main_one_is_only_marked_in_cover_look_up(shows, tmp_path, values):
    done = shows(framed(front("moon")), path=tmp_path / "cover.jpg", **values)
    assert done.writer.written == [] and done.repository.outcome.state == NOTHING_TO_ADD
    assert done.repository.instead == [(done.repository.main["url"], None)] and done.repository.told == []
    # A chosen one that is another edition's whole artwork is not even marked.
    assert shows(front("star"), path=tmp_path / "cover.jpg", **values).repository.instead == []


def test_a_framed_cover_waits_while_covers_are_not_checked(shows, tmp_path):
    done = shows(framed(front("moon")), path=tmp_path / "cover.jpg", checks_on=False)
    assert done.writer.written == [] and done.repository.events[0][0] == "back"


def test_another_editions_whole_artwork_stays_unless_the_app_put_it_in(shows, tmp_path):
    done = shows(front("star"), path=tmp_path / "cover.jpg")
    assert done.writer.written == [] and done.repository.instead == [] and done.repository.open == 1
    done = shows(front("star"), path=tmp_path / "cover.jpg", app_wrote=True)
    assert done.writer.written == [["1991, DE", done.writer.cover]] and done.writer.anyones is False
    # Put in for a wrong cover: the way back to that one stays.
    assert shows(front("star"), path=tmp_path / "cover.jpg", app_wrote=True, replaced=True).writer.written == []


@pytest.mark.parametrize("values, written", [({}, True), ({"release_certain": False}, False), ({"app_wrote": False}, True), ({"chosen": True, "app_wrote": False}, False)])
def test_the_certain_releases_own_cover_goes_behind_the_main_one_whoever_put_that_in_unless_it_was_chosen(shows, tmp_path, values, written):
    release = edition(3)["id"]
    done = shows(front("moon"), path=tmp_path / "cover.jpg", **{
        "app_wrote": True, "release_mbid": release, "release_certain": True, **values})
    assert done.writer.written == ([[done.writer.cover, "1993, DE"]] if written else [])


def test_a_doubted_cover_goes_behind_the_main_one_only_where_it_shows_it_in_a_frame(shows, tmp_path):
    doubted = dict(path=tmp_path / "cover.jpg", cover_state="not_sure", main_read=False, app_wrote=True)
    assert shows(front("star"), **doubted).writer.written == []
    done = shows(framed(front("moon")), **doubted)
    assert done.writer.written == [["1991, DE", done.writer.cover]]


def test_the_main_cover_is_looked_for_once_before_the_album_has_a_cover(run):  # noqa: F811
    done = run("moon", "moon", "star", cover_path=None, cover_state="waiting", main_read=False)
    assert done.repository.main["edition"] == "1991, DE" and done.writer.written == [] and done.repository.events[0][0] == "back"
    assert run("moon", "moon", "star", cover_path=None, cover_state="waiting", main_read=True).downloads == []


def test_an_original_editions_cover_does_not_go_before_the_main_one(run):  # noqa: F811
    """The group's front decides where no artwork has most editions; the shown one is it, though another is older."""
    done = run("moon", "sun", calls=Calls(answer(TWO_COVERS)), times=2, app_wrote=True, of_group=2)
    assert done.repository.main["edition"] == "1992, DE"
    assert done.writer.written == [[done.writer.cover, "1991, DE"]]
