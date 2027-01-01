"""Paper strips on covers: how one is seen without asking, and that the same artwork without it goes before it. Every
picture is drawn here, and nothing is asked for or paid."""
from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image, ImageDraw, ImageEnhance

from music_app.services.cover_judgment import (
    CHOSEN, CONFIRMED, NOT_SURE, RIGHT, WRONG, Picture, Verdict, check_verdict, choose, read_picture)
from music_app.services.cover_paper_strip import has_a_strip_over, may_have_a_strip
from tests.py.test_cover_judgment import (
    BY_ID, FOUND, FOUND_NOW, FRONT, FRONTS, GROUP, NOW, REISSUE, Calls, Repository, Writer, album, art, candidate, said, step, waiting)

GROUP_FRONT = f"https://coverartarchive.org/release-group/{GROUP}/2.jpg"
STRIP = said(additions=["paper_strip"])
WITHOUT = "It is the album's cover without the paper strip."


def strip(kind="amber", edge=1400, *, side="left", width=0.22, paper="#f4f0e4"):
    """The invented cover under a paper strip with small print."""
    turns = {"left": 0, "bottom": 270, "right": 180, "top": 90}[side]
    image = Image.open(BytesIO(art(kind, 1200))).rotate(-turns)
    draw, wide = ImageDraw.Draw(image), int(1200 * width)
    draw.rectangle((0, 0, wide, 1200), fill=paper)
    for top in range(60, 1140, 90):
        draw.rectangle((wide // 3, top, wide // 2, top + 50), fill="#202020")
    return _saved(image.rotate(turns).resize((edge, edge), Image.LANCZOS))


def _saved(image):
    target = BytesIO()
    image.save(target, "JPEG", quality=92)
    return target.getvalue()


def _scan(raw, *, light=1.0, cut=0):
    """Another scan of a picture: lighter or darker, and cut a little differently."""
    image = ImageEnhance.Brightness(Image.open(BytesIO(raw))).enhance(light)
    edge = image.width
    return _saved(image.crop((cut, cut, edge, edge)).resize((edge, edge), Image.LANCZOS))


def _signature(raw):
    return read_picture(raw)[0]


# --- Seen without asking ---

@pytest.mark.parametrize("side", ["left", "right", "top", "bottom"])
@pytest.mark.parametrize("kind", ["amber", "blue", "green"])
def test_a_strip_is_seen_beside_the_same_artwork_without_it(kind, side):
    # Paper of the artwork's own white has no edge where it lies beside that.
    covered, whole = strip(kind, 700, side=side, paper="#e9d36c"), art(kind)
    assert may_have_a_strip(_signature(covered), _signature(whole)) and has_a_strip_over(covered, whole)
    # The other way round, it is the clean picture that is asked about.
    assert not has_a_strip_over(whole, covered)


@pytest.mark.parametrize("edge", [600, 700, 1400])
@pytest.mark.parametrize("kind", ["amber", "blue", "green"])
def test_a_strip_over_artwork_as_light_as_its_paper_is_seen_on_that_picture_only(kind, edge):
    covered, whole = strip(kind, edge), art(kind)
    assert may_have_a_strip(_signature(covered), _signature(whole)) and has_a_strip_over(covered, whole)
    assert not may_have_a_strip(_signature(whole), _signature(covered)) and not has_a_strip_over(whole, covered)


@pytest.mark.parametrize("light, cut", [(0.8, 0), (1.15, 0), (1.0, 30), (0.85, 25)])
def test_a_strip_is_seen_beside_another_scan(light, cut):
    covered, whole = strip("blue"), _scan(art("blue"), light=light, cut=cut)
    assert may_have_a_strip(_signature(covered), _signature(whole)) and has_a_strip_over(covered, whole)


@pytest.mark.parametrize("spine", [0.05, 0.1, 0.15])
def test_a_strip_is_seen_on_a_scan_that_shows_the_spine_too(spine):
    scan = Image.new("RGB", (700, 700), "#d83a92")
    left = int(700 * spine)
    scan.paste(Image.open(BytesIO(strip("green", 700))).resize((700 - left, 700)), (left, 0))
    covered = _saved(scan)
    assert may_have_a_strip(_signature(covered), _signature(art("green"))) and has_a_strip_over(covered, art("green"))


def _sticker():
    image = Image.open(BytesIO(art("amber")))
    ImageDraw.Draw(image).ellipse((60, 60, 420, 420), fill="#d01818")
    return _saved(image)


def _shaded():
    """Darker towards the left edge, as in a photograph: no straight line ends it."""
    image = Image.open(BytesIO(art("amber")))
    shade = Image.linear_gradient("L").rotate(90).resize(image.size)
    return _saved(Image.composite(image, Image.new("RGB", image.size, "#000000"), shade.point(lambda value: min(255, (255 - value) * 3))))


@pytest.mark.parametrize("other", [art("amber"), _scan(art("amber"), light=0.7), art("blue"), art("green"), strip("blue"), _sticker(), _shaded(), b"no picture"],
                         ids=["the same", "a darker scan", "another", "a third", "another with a strip", "a sticker", "a shade", "unreadable"])
def test_no_strip_is_seen_where_there_is_none(other):
    assert not has_a_strip_over(other, art("amber"))


def test_signatures_that_are_none_tell_nothing():
    assert not may_have_a_strip(None, _signature(art("amber"))) and not may_have_a_strip(_signature(art("amber")), "v1:1:1:x")


# --- What the check says ---

@pytest.mark.parametrize("additions, marked, seen", [
    ([], False, False), (["paper_strip"], False, True), (["sticker"], True, False), (["paper_strip", "edition_words"], True, True)])
def test_a_strip_is_told_apart_from_what_makes_a_cover_marked_and_never_makes_it_wrong(additions, marked, seen):
    verdict = check_verdict(said(additions=additions), references=0)
    assert (verdict.verdict, verdict.marked, verdict.paper_strip) == (RIGHT, marked, seen)


def _judged(*entries):
    return [([Picture(name, edge, edge, path=name if name == "now" else None, url=None if name == "now" else name)],
             Verdict(RIGHT, "r", marked, paper_strip=seen)) for name, edge, marked, seen in entries]


@pytest.mark.parametrize("entries, cover, second", [
    ([("a", 3000, False, True), ("b", 900, False, False)], "b", None),
    ([("a", 3000, False, True), ("b", 900, True, False)], "b", None),
    # Another right cover may be other artwork: the shown one stays, and no strip stands beside another cover.
    ([("now", 900, False, True), ("a", 3000, False, False)], "now", None),
    ([("now", 900, False, False), ("a", 3000, False, True)], "now", None),
    ([("now", 900, False, False), ("a", 3000, False, False)], "now", "a")])
def test_a_cover_without_a_strip_is_chosen_first_and_one_with_it_is_never_a_second_cover(entries, cover, second):
    choice = choose(_judged(*entries))
    assert (choice.cover.signature, choice.second and choice.second.signature) == (cover, second)


# --- A cover the album shows ---

def _showing(tmp_path, raw, **values):
    path = tmp_path / "cover.jpg"
    path.write_bytes(raw)
    return Repository(album(app_wrote=False, **{"cover_origin": "user", "settled": True, **values}), priority=3), Writer(path)


@pytest.mark.parametrize("own", ["another edition", "saved", "searched"])
def test_a_strip_gives_way_to_the_same_artwork_without_it_from_wherever_it_is_found(tmp_path, own):
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)] if own == "saved" else [])
    if own == "another edition":
        repository.editions = [{"url": FOUND, "thumbnail_url": FOUND, "source": "cover_art_archive", "found_by": GROUP, "year": 1993,
                                "edition": "1993, DE", "album_url": "https://musicbrainz.org/release/x", "signature": _signature(art("amber")),
                                "problem": None, "added_at": None}]
    calls = Calls(STRIP)
    ran = step(repository, writer, calls, web={FOUND: art("amber")}, finds=(FOUND_NOW,) if own == "searched" else (), times=2)
    assert writer.written == ["cover_art_archive" if own == "another edition" else "deezer"] and len(calls.asked) == 1
    assert len(repository.replaced) == 1 and len(ran.searches) == (own == "searched")
    assert (repository.outcome.state, repository.outcome.reason, repository.outcome.marked) == (CONFIRMED, WITHOUT, False)
    assert repository.instead == repository.suggested == ran.notices == []


@pytest.mark.parametrize("found, edge", [
    ("blue", 1400),  # Another right cover, not this artwork.
    ("amber", 1100)])  # 78 % of the shown one.
def test_a_strip_stays_without_a_word_when_nothing_clean_of_its_artwork_and_size_is_found(tmp_path, found, edge):
    repository, writer = _showing(tmp_path, strip(edge=1400), candidates=[candidate(FOUND)])
    ran = step(repository, writer, Calls(STRIP), web={FOUND: art(found, edge)}, times=2)
    assert writer.written == repository.instead == repository.suggested == ran.notices == []
    assert (repository.outcome.state, repository.outcome.nothing_against, repository.outcome.marked) == (CONFIRMED, False, False)


def test_a_clean_cover_a_little_smaller_takes_the_place_of_one_with_a_strip(tmp_path):
    repository, writer = _showing(tmp_path, strip(edge=1400), candidates=[candidate(FOUND)])
    step(repository, writer, Calls(STRIP), web={FOUND: art("amber", 1130)}, times=2)
    assert writer.written == ["deezer"]


@pytest.mark.parametrize("answer", [said(), said(additions=["banner"]), said(NOT_SURE, artist="unreadable", additions=["paper_strip"])])
def test_a_band_that_is_not_said_to_be_paper_on_a_right_cover_is_left(tmp_path, answer):
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)])
    step(repository, writer, Calls(answer), web={FOUND: art("amber")}, times=2)
    assert writer.written == repository.instead == []


@pytest.mark.parametrize("values, shared, state", [
    ({"chosen": True}, False, CHOSEN), ({"has_artbox": True}, False, CONFIRMED), ({}, True, CONFIRMED)])
def test_a_chosen_shared_or_added_cover_is_never_replaced_and_the_clean_one_only_marked_in_cover_look_up(tmp_path, values, shared, state):
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)], **values)
    writer.shared = shared
    before = writer.cover.read_bytes()
    ran = step(repository, writer, Calls(STRIP), web={FOUND: art("amber")}, times=2)
    assert writer.written == ran.notices == [] and writer.cover.read_bytes() == before
    assert repository.instead == [(FOUND, None)] and repository.outcome.state == state


def test_a_proven_front_under_a_strip_is_asked_about_where_its_artwork_is_at_hand_without_it_and_that_goes_in():
    """The certain release takes no other cover found by name, but this one is its own artwork, whole."""
    repository, writer, calls = Repository(album(**BY_ID, candidates=[candidate(FOUND)]), by_id_done=True), Writer(), Calls(STRIP)
    step(repository, writer, calls, web={FRONT: strip(), FOUND: art("amber")}, fronts=FRONTS)
    assert len(calls.asked) == 1 and writer.written == ["deezer"]
    assert (repository.outcome.state, repository.outcome.reason) == (CONFIRMED, WITHOUT)


@pytest.mark.parametrize("other, edge, checks_on", [("amber", 1100, True), ("green", 1400, True), ("amber", 1400, False)])
def test_a_proven_front_under_a_strip_goes_in_without_a_question_where_nothing_could_take_its_place(other, edge, checks_on):
    """The other is clearly smaller or other artwork, or covers are not checked."""
    found = candidate(FOUND, width=edge, height=edge)
    repository, writer, calls = Repository(album(**BY_ID, candidates=[found], checks_on=checks_on), by_id_done=True), Writer(), Calls()
    step(repository, writer, calls, web={FRONT: strip(), FOUND: art(other, edge)}, fronts=FRONTS)
    assert calls.asked == [] and writer.written == ["cover_art_archive"] and repository.outcome.state == CONFIRMED


def test_the_releases_own_picture_is_asked_about_only_where_another_shows_that_something_lies_over_it(tmp_path):
    for other, asked in (("amber", 1), ("green", 0)):
        repository, writer = _showing(tmp_path, strip(edge=700), **BY_ID)
        repository.seen[FOUND] = {"url": FOUND, "source": "deezer", "by_id": None, "album_url": None, "width": 1400, "height": 1400,
                                  "signature": _signature(art(other)), "problem": None}
        repository.row["candidates"] = [candidate(FOUND)]
        calls = Calls(*[STRIP] * asked)
        step(repository, writer, calls, web={FRONT: strip(), FOUND: art(other)}, fronts=FRONTS, times=2)
        assert len(calls.asked) == asked and writer.written == ["deezer"] * asked and repository.outcome.state == CONFIRMED


@pytest.mark.parametrize("answer", [said(WRONG, artist="different"), said(NOT_SURE, artist="unreadable")])
def test_a_look_for_a_strip_never_speaks_against_the_releases_own_picture(tmp_path, answer):
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)], **BY_ID)
    repository.editions = [{"signature": _signature(art("amber")), "problem": "too_small", "url": REISSUE}]
    step(repository, writer, Calls(answer), web={FRONT: strip(), FOUND: art("amber")}, fronts=FRONTS, times=2)
    assert repository.outcome.state == CONFIRMED and writer.written == repository.instead == []


def _said_before(repository, writer, *, seen):
    from music_app.services.cover_judgment import AlbumNames
    repository.save_verdict(repository.row, _signature(writer.cover.read_bytes()), Verdict(RIGHT, "It said so.", paper_strip=seen),
                            names=AlbumNames.of(repository.row), provider="claude", model="m", now=NOW)


@pytest.mark.parametrize("seen, other, asked, replaced", [
    (None, "amber", 1, True), (None, "green", 0, False), (True, "amber", 0, True), (False, "amber", 0, False)])
def test_a_kept_answer_is_asked_again_only_when_it_is_silent_on_a_band_another_picture_shows(tmp_path, seen, other, asked, replaced):
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)])
    _said_before(repository, writer, seen=seen)
    repository.seen[FOUND] = {"url": FOUND, "source": "deezer", "by_id": None, "album_url": None, "width": 1400, "height": 1400,
                              "signature": _signature(art(other)), "problem": None}
    calls = Calls(*[STRIP] * asked)
    step(repository, writer, calls, web={FOUND: art(other)}, times=2)
    assert len(calls.asked) == asked and bool(writer.written) is replaced
    # Looked at once more, it costs nothing.
    repository.entry = waiting(priority=3)
    step(repository, writer, Calls(), web={FOUND: art(other)}, times=2)


def test_only_the_strip_is_taken_from_an_answer_given_again(tmp_path):
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)])
    _said_before(repository, writer, seen=None)
    repository.editions = [{"signature": _signature(art("amber")), "problem": "too_small", "url": REISSUE}]
    step(repository, writer, Calls(said(WRONG, album="different", artwork="different")), web={}, times=2)
    assert repository.outcome.state == CONFIRMED and repository.outcome.reason == "It said so." and writer.written == []
    assert [(row["verdict"], row["paper_strip"]) for row in repository.said] == [(RIGHT, False)]


def test_nothing_is_replaced_or_asked_while_covers_are_not_checked(tmp_path):
    for seen in (True, None):
        repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(FOUND)], checks_on=False)
        _said_before(repository, writer, seen=seen)
        repository.editions = [{"signature": _signature(art("amber")), "problem": "too_small", "url": REISSUE}]
        calls = Calls()
        step(repository, writer, calls, web={FOUND: art("amber")})
        assert writer.written == repository.instead == calls.asked == []


def test_a_discogs_picture_with_a_strip_is_given_to_no_ai(tmp_path):
    repository, writer = _showing(tmp_path, strip(edge=700), cover_source="discogs", candidates=[candidate(FOUND)])
    calls = Calls()
    step(repository, writer, calls, web={FOUND: art("amber")}, times=2)
    assert calls.asked == [] and writer.written == []


def test_a_saved_discogs_picture_takes_no_strips_place(tmp_path):
    shop = "https://i.discogs.com/clean.jpg"
    repository, writer = _showing(tmp_path, strip(edge=700), candidates=[candidate(shop, source="discogs")])
    step(repository, writer, Calls(STRIP), web={shop: art("amber")}, times=2)
    assert writer.written == repository.instead == []


# --- A cover the app puts in ---

@pytest.mark.parametrize("country", ["JP", "DE"])
def test_a_japanese_releases_own_front_with_a_strip_gives_way_to_the_groups_without_a_question(country):
    repository, writer = Repository(album(**BY_ID, release_country=country)), Writer()
    fronts = {**FRONTS, "release-group": [{"url": GROUP_FRONT, "thumbnail_url": GROUP_FRONT}]}
    put = []
    write = writer.write_cover
    writer.write_cover = lambda album, files, cover, *, over: put.append(cover.raw) or write(album, files, cover, over=over)
    step(repository, writer, web={FRONT: strip(), GROUP_FRONT: art("amber", 1200)}, fronts=fronts)
    assert put == [art("amber", 1200) if country == "JP" else strip()] and repository.events == [CONFIRMED]
    assert repository.strips == ([FRONT] if country == "JP" else [])


def test_the_apps_own_cover_with_a_strip_is_replaced_and_kept(tmp_path):
    path = tmp_path / "cover.jpg"
    path.write_bytes(strip(edge=700))
    repository, writer = Repository(album(candidates=[candidate(FOUND)]), by_id_done=True), Writer(path)
    step(repository, writer, Calls(STRIP, said()), web={FOUND: art("amber")})
    assert writer.written == ["deezer"] and len(repository.replaced) == 1 and repository.outcome.state == CONFIRMED


def test_the_clean_one_is_put_in_place_of_a_wrong_cover_when_the_proven_one_has_a_strip(tmp_path):
    wrong = said(WRONG, album="different", artwork="different", words="Quiet Harbour")
    repository, writer = _showing(tmp_path, art("blue", 700), candidates=[candidate(REISSUE, source="cover_art_archive")])
    calls = Calls(wrong, STRIP)
    step(repository, writer, calls, web={REISSUE: strip(), FOUND: art("amber")}, finds=(FOUND_NOW,), times=2)
    assert writer.written == ["deezer"] and len(calls.asked) == 2 and repository.strips
