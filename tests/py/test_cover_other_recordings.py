"""A re-recording has the original's artist, title and songs, and a cover of its own. Neither is ever given the other's:
not by the search, not by the check of a cover that is there, and not as a second cover. No database, no network."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from music_app.services import cover_refresh_execution as execution
from music_app.services.cover_judgment import (
    CHOSEN, CONFIRMED, NOT_FOUND, NOT_SURE, WRONG, AlbumNames, check_request, read_picture)
from music_app.services.cover_other_recordings import ANOTHER_RECORDING, NOT_ITS_OWN, RELEASE_COVER_FIRST, dated_like_another, like_title, read_others, why_not_put_in
from music_app.services.cover_provider_candidates import CoverCandidate
from music_app.services.cover_refresh_jobs import _recent_miss
from music_app.services.edition_covers import NOTHING_TO_ADD
from tests.py import test_edition_covers as editions
from tests.py.test_cover_judgment import (
    BY_ID, FOUND, FRONT, FRONTS, GROUP, NOW, SOUNDTRACK, Calls, Repository, Writer, _by_name, album, art, candidate, said, step)
from tests.py.test_edition_covers import run  # noqa: F401

ARTIST = "00000000-0000-4000-8000-0000000000a1"
ORIGINAL = "00000000-0000-4000-8000-0000000000b2"
ORIGINAL_FRONT = "https://coverartarchive.org/release-group/original.jpg"
# The library has the album recorded anew in 2013; the original is from 1975.
NEW_RECORDING = {**BY_ID, "release_year": 2013, "group_year": 2013, "release_artist_mbids": [ARTIST]}


def group(mbid=ORIGINAL, title="Amber Cedar", released="1975-03-01", artist=ARTIST, name="Amberline"):
    return {"id": mbid, "title": title, "first_release_date": released,
            "credits": [{"name": name, "artist_mbid": artist, "artist_name": name, "join_phrase": ""}]}


GROUPS = [group(GROUP, released="2013"), group()]


def look(repository, writer, calls=None, *, groups=GROUPS, own=True, web=None, times=1, works=None, tracks=None, finds=(), of_group=()):
    fronts = {"release": FRONTS["release"] if own else [], "release-group": list(of_group)}

    asked = []
    ran = step(repository, writer, calls, web={FRONT: art("amber"), ORIGINAL_FRONT: art("blue"), **(web or {})}, fronts=fronts,
               times=0, groups=lambda title, artist: asked.append((title, artist)) or groups, works=works, tracks=tracks, finds=finds)
    read = ran.processor._read_fronts
    ran.processor._read_fronts = lambda entity, mbid: (
        [{"url": ORIGINAL_FRONT, "thumbnail_url": ORIGINAL_FRONT}] if mbid == ORIGINAL else read(entity, mbid))
    for _ in range(times):
        ran.processor.process_next(worker_id="w")
    ran.groups_asked = asked
    return ran


# --- Which albums carry the name ---

@pytest.mark.parametrize("one, other, alike", [
    ("Amber Cedar", "Amber Cedar", True), ("Amber Cedar", "AMBER CEDAR (Live)", True),
    ("Amber Cedar", "Amber Cedar 2013 Re-Recorded Version", True), ("Amber Cedar", "Amber Cedar: The 40th Anniversary Recording", True),
    ("Amber Cedar", "Amber Cedar at the Harbour", True), ("Amber Cedar", "Paper Harbor", False),
    # One word begins too many titles, and a title of nothing but such words is compared by them.
    ("Amber", "Amber Cedar", False), ("Live", "Live", True), ("Live", "Anniversary", False), ("1984", "1984 (Remake)", True), ("", "", False)])
def test_a_like_title(one, other, alike):
    assert like_title(one, other) is alike is like_title(other, one)


def test_only_other_albums_of_the_same_artist_are_kept_with_their_front_covers():
    groups = [*GROUPS, group("00000000-0000-4000-8000-0000000000b3", title="Paper Harbor"),
              group("00000000-0000-4000-8000-0000000000b4", artist="00000000-0000-4000-8000-0000000000a2")]
    found = album(**NEW_RECORDING)
    kept = read_others(found, lambda title, artist: groups, {ORIGINAL: art("blue")}.get)
    assert kept == [{"id": ORIGINAL, "title": "Amber Cedar", "year": 1975, "signature": read_picture(art("blue"))[0]}]
    # Without the artist's id the name decides, and an archive that cannot be read is not "no other recording".
    assert len(read_others({**found, "release_artist_mbids": []}, lambda *_names: groups, lambda _id: None)) == 2
    assert read_others(found, lambda *_names: None, lambda _id: None) is None


@pytest.mark.parametrize("year, own, another", [
    (1975, 2013, True), (2013, 2013, False), (2014, 2013, False), (2020, 2013, False), (None, 2013, False), (1975, None, False),
    # The original's own reissue of another year is its; one of the re-recording's year is not.
    (1990, 1975, False)])
def test_the_year_of_a_found_cover_tells_the_other_recording(year, own, another):
    assert dated_like_another(year, own, [{"year": 1975, "signature": None}]) is another
    assert dated_like_another(2013, 1975, [{"year": 2013, "signature": None}]) is True


# --- 1. The search ---

def test_an_album_certainly_matched_takes_no_cover_found_by_name_but_its_releases_own_picture():
    repository = Repository(album(**NEW_RECORDING, candidates=[candidate(FOUND)]), by_id_done=True)
    writer, calls = Writer(), Calls(said())
    look(repository, writer, calls, web={FOUND: art("green")})
    assert writer.written == ["cover_art_archive"] and calls.asked == []
    assert repository.outcome.state == CONFIRMED


@pytest.mark.parametrize("found", [
    candidate(FOUND), candidate(FOUND, year=1975), _by_name(FOUND, "00000000-0000-4000-8000-0000000000e9")])
def test_the_originals_cover_found_by_name_is_not_offered_to_the_re_recording(found):
    """By its picture, by its year, or by the release group its page belongs to: any one of them is enough."""
    picture = art("blue") if found == candidate(FOUND) else art("green")
    row = album(**NEW_RECORDING, tracks=SOUNDTRACK, candidates=[found])
    repository, writer, calls = Repository(row, by_id_done=True), Writer(), Calls()
    songs = {("musicbrainz", "00000000-0000-4000-8000-0000000000e9"): [{"title": track["title"], "length": None} for track in SOUNDTRACK]}
    look(repository, writer, calls, own=False, web={FOUND: picture}, tracks=songs, works={"00000000-0000-4000-8000-0000000000e9": ORIGINAL})
    assert writer.written == [] and calls.asked == [] and repository.events == [NOT_FOUND]


def test_the_other_recordings_are_read_once_and_kept_and_while_unread_nothing_found_by_name_is_used():
    def repository(attempts):
        return Repository(album(**NEW_RECORDING, candidates=[candidate(FOUND)]), by_id_done=True, attempts=attempts)
    unread, calls = repository(1), Calls()
    look(unread, Writer(), calls, own=False, groups=None, web={FOUND: art("blue")})
    assert unread.events[0][0] == "back" and unread.events[0][2] and calls.asked == [] and unread.others == {}
    last, writer = repository(3), Writer()
    look(last, writer, Calls(), own=False, groups=None, web={FOUND: art("blue")})
    assert writer.written == [] and last.events == [NOT_FOUND]
    known = repository(1)
    known.others[GROUP] = [{"id": ORIGINAL, "title": "Amber Cedar", "year": 1975, "signature": read_picture(art("blue"))[0]}]
    assert look(known, Writer(), Calls(), own=False, web={FOUND: art("blue")}).groups_asked == []


def test_an_album_without_a_match_is_searched_for_as_before():
    repository, writer = Repository(album(candidates=[candidate(FOUND)]), by_id_done=True), Writer()
    ran = look(repository, writer, Calls(said()), web={FOUND: art("blue")})
    assert ran.groups_asked == [] and writer.written == ["deezer"]


def test_a_re_recording_without_a_cover_gets_the_front_of_its_own_release_group_and_never_the_originals():
    """Its own release has none in the archive, and what was found by its name is the original's."""
    repository, writer = Repository(album(**NEW_RECORDING, candidates=[candidate(FOUND)]), by_id_done=True), Writer()
    put, write = [], writer.write_cover
    writer.write_cover = lambda album, files, cover, *, over: put.append(cover.raw) or write(album, files, cover, over=over)
    calls = Calls()
    look(repository, writer, calls, own=False, of_group=FRONTS["release"], web={FOUND: art("blue")})
    assert put == [art("amber")] and repository.outcome.state == CONFIRMED and calls.asked == []


FACTS = {"year": 2013, "by_id_open": False, "own": [], "others": [{"year": 1975, "signature": read_picture(art("blue"))[0]}]}


AMBER = {"own": [read_picture(art("amber"))[0]]}


@pytest.mark.parametrize("found, year, shown, facts, why_not", [
    # The album shows its own cover in a small file: a larger other picture is no reason to replace it.
    ("blue", 1975, "amber", {}, ANOTHER_RECORDING), ("green", None, "amber", {}, NOT_ITS_OWN), ("amber", None, "amber", {}, None),
    # It shows the original's in a small file: no larger one of it either.
    ("blue", None, "blue", {}, ANOTHER_RECORDING),
    # It has none: the original's is refused by its picture and by its year, anything else goes on.
    ("blue", None, None, {}, ANOTHER_RECORDING), ("green", 1975, None, {}, ANOTHER_RECORDING), ("green", 2013, None, {}, None), ("green", None, None, {}, None),
    # Whether there are others was not read yet: only a cover of the album's own year.
    ("green", None, None, {"others": None}, NOT_ITS_OWN), ("green", 2013, None, {"others": None}, None), ("green", 2020, None, {"others": None}, NOT_ITS_OWN),
    # Its release's own cover is known: only that.
    ("green", 2013, None, AMBER, NOT_ITS_OWN), ("amber", 2013, None, AMBER, None), ("amber", None, "blue", AMBER, None),
    # It is still to come by its id.
    ("green", 2013, None, {"by_id_open": True}, RELEASE_COVER_FIRST)])
def test_the_search_by_artist_and_title_respects_the_match(found, year, shown, facts, why_not):
    assert why_not_put_in(art(found), year, {**FACTS, **facts}, shown=art(shown, 200) if shown else None) == why_not


def _search(monkeypatch, tmp_path, facts, shown, cover="blue", year=1975, origin="automatic"):
    """What the background search returns for writing, what it lists, and what it remembers."""
    if shown:
        (tmp_path / "cover.jpg").write_bytes(art(shown, 300))
    reads, listed, remembered = [], [], {}
    monkeypatch.setattr(execution, "matched_cover_facts", lambda _config, paths: reads.append(paths) or facts)
    provider = execution.cover_refresh_provider
    found = CoverCandidate(source="deezer", url=FOUND, score=0.9, width=1400, height=1400, raw_bytes=art(cover),
                           matched_artist="Amberline", matched_album="Amber Cedar", matched_year=year)
    monkeypatch.setattr(provider, "_search_deezer", lambda *_query: found)
    for name in ("_search_apple", "_search_youtube_music", "_search_spotify", "_search_bandcamp"):
        monkeypatch.setattr(provider, name, lambda *_query, **_options: None)
    why_not = execution._why_not_for_the_matched_release(
        {}, {"folder": tmp_path, "track_paths": ["1.flac"], "cover_selection_origin": origin}, {".jpg"})
    chosen, trace = provider.search_primary_remote_cover(
        "Amberline", "Amber Cedar", None, 2013, "Tests/1.0", allow_apple_web_fallback=False, has_local_cover=bool(shown),
        candidate_callback=listed.append, why_not=why_not)
    provider.ensure_best_cover_for_folder(
        folder=tmp_path / "empty", artist="Amberline", album="Amber Cedar", edition=None, year=2013, image_extensions={".jpg"},
        user_agent="Tests/1.0", cache=SimpleNamespace(get=lambda _key: None, set=remembered.__setitem__),
        search_remote_cover_func=lambda **_query: (None, trace))
    assert len(reads) == 1
    # Two albums can share their names: what was refused for this one is remembered for it alone, and half a day.
    for entry in remembered.values():
        assert _recent_miss(entry, {"folder": tmp_path / "empty"}, entry["updated_at"])
        assert _recent_miss(entry, {"folder": tmp_path / "another"}, entry["updated_at"]) is (chosen is not None)
    return chosen is not None, bool(listed), bool(remembered)


@pytest.mark.parametrize("facts, shown, written, listed", [
    (FACTS, "amber", False, False), (FACTS, None, False, False), (None, "amber", True, True)])
def test_the_background_search_leaves_out_what_the_match_speaks_against(monkeypatch, tmp_path, facts, shown, written, listed):
    """The way a re-recording once got the original's cover: its small file gave way to a large one of the same name."""
    assert _search(monkeypatch, tmp_path, facts, shown)[:2] == (written, listed)


def test_a_cover_that_is_only_not_the_albums_own_is_still_listed_and_a_wait_is_not_remembered_as_no_cover(monkeypatch, tmp_path):
    assert _search(monkeypatch, tmp_path, FACTS, "amber", cover="green", year=2013) == (False, True, True)
    (tmp_path / "cover.jpg").unlink()
    assert _search(monkeypatch, tmp_path, {**FACTS, "by_id_open": True}, None, cover="green", year=2013) == (False, True, False)


def test_two_matched_albums_of_one_name_keep_their_own_refusals_and_an_unmatched_one_is_searched_for(tmp_path):
    stored, asked = {}, []

    def search(name, status):
        execution.cover_refresh_provider.ensure_best_cover_for_folder(
            folder=tmp_path / name, artist="Amberline", album="Amber Cedar", edition=None, year=2013, image_extensions={".jpg"},
            user_agent="Tests/1.0", cache=SimpleNamespace(get=stored.get, set=stored.__setitem__),
            search_remote_cover_func=lambda **_query: asked.append(name) or (None, [{"status": status}]))

    for name in ("one", "two", "one", "two"):
        search(name, NOT_ITS_OWN)
    assert asked == ["one", "two"]
    (entry,) = stored.values()
    entry["refused_in"][str(tmp_path / "one")] -= 13 * 3600  # Its match may be another by now.
    for name in ("one", "two", "unmatched", "unmatched"):
        search(name, "no_candidate")
    assert asked == ["one", "two", "one"]


def test_a_cover_the_user_chose_is_still_offered_a_better_one(monkeypatch, tmp_path):
    assert _search(monkeypatch, tmp_path, FACTS, "amber", cover="green", year=2013, origin="user")[:2] == (True, True)
    assert _search(monkeypatch, tmp_path, FACTS, "amber", origin="user")[:2] == (False, False)


def test_a_release_without_a_cover_has_the_other_recordings_read_for_the_search_by_name():
    repository = Repository(album(**NEW_RECORDING))
    look(repository, Writer(), None, own=False)
    assert [other["id"] for other in repository.others[GROUP]] == [ORIGINAL]


def test_a_front_that_could_not_be_downloaded_is_tried_again_after_a_week():
    repository = Repository(album(**NEW_RECORDING), attempts=3)
    look(repository, Writer(), None, own=False, web={ORIGINAL_FRONT: None})
    assert repository.others[GROUP][0]["signature"] is None and repository.others_at[GROUP] == NOW - timedelta(days=173)
    waits = Repository(album(**NEW_RECORDING))
    look(waits, Writer(), None, own=False, web={ORIGINAL_FRONT: None})
    assert waits.others == {} and waits.events[0][2]  # Before its last try nothing is kept.


# --- 2. The check of a cover that is there ---

@pytest.mark.parametrize("app_wrote", [True, False])
@pytest.mark.parametrize("certain", [True, False])
@pytest.mark.parametrize("checks_on", [True, False])
def test_without_claude_the_originals_cover_on_the_re_recording_is_told_with_both_pages_and_stays(tmp_path, app_wrote, certain, checks_on):
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(art("blue"))
    # A cover that came with the album is looked at only in the round an administrator starts.
    repository = Repository(album(**{**NEW_RECORDING, "release_certain": certain}, app_wrote=app_wrote, checks_on=checks_on),
                            priority=1 if app_wrote else 3)
    # No key, or the switch is off.
    writer, calls = Writer(cover), None if checks_on else Calls()
    look(repository, writer, calls)
    told = repository.outcome
    assert told.state == NOT_SURE and writer.written == [] and repository.suggested == [FRONT] and not (calls and calls.asked)
    assert told.reason == ("This is the cover of “Amber Cedar” (1975), another recording. This album is matched to “Amber Cedar” (2013),"
                           " which has a cover of its own.")
    page = "https://musicbrainz.org/release-group/"
    assert told.other_recording == {"title": "Amber Cedar", "year": 1975, "url": page + ORIGINAL, "own_url": page + GROUP}


ITS_THE_ORIGINALS = said(WRONG, release="another")


def _shows_the_originals(tmp_path, *, priority=3, **values):
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(art("blue"))
    return Repository(album(**{**NEW_RECORDING, "app_wrote": False, "cover_origin": "user", **values}), priority=priority), Writer(cover)


@pytest.mark.parametrize("app_wrote, priority", [(False, 3), (False, 0), (True, 1), (True, 2), (True, 0)])
@pytest.mark.parametrize("certain", [True, False])
def test_the_originals_cover_gives_way_to_the_albums_own_once_claude_calls_it_wrong(tmp_path, certain, app_wrote, priority):
    repository, writer = _shows_the_originals(tmp_path, app_wrote=app_wrote, priority=priority, release_certain=certain)
    # A certain release's own cover needs no question; an uncertain one's is judged like any other.
    calls = Calls(ITS_THE_ORIGINALS, *([] if certain else [said()]))
    look(repository, writer, calls, times=2)
    assert writer.written == ["cover_art_archive"] and calls.script == [] and len(repository.replaced) == 1
    assert repository.outcome.state == CONFIRMED and repository.outcome.other_recording is None and repository.suggested == []


def test_the_question_names_the_recording_whose_cover_it_is_and_no_other_question_changes(tmp_path):
    repository, writer = _shows_the_originals(tmp_path, release_certain=False)
    calls = Calls(ITS_THE_ORIGINALS, said())
    look(repository, writer, calls, times=2)
    about_the_shown, about_its_own = calls.asked
    assert '"cover_of_another_release": {"title": "Amber Cedar", "first_released": 1975}' in about_the_shown.question
    assert "cover_of_another_release" in about_the_shown.instructions and len(about_the_shown.images) == 2
    assert "cover_of_another_release" not in about_its_own.question + about_its_own.instructions


@pytest.mark.parametrize("answer", [said(NOT_SURE, release="maybe_another"), said("right"), said(NOT_SURE)])
@pytest.mark.parametrize("priority", [0, 3])
def test_anything_but_wrong_leaves_the_originals_cover_told_and_unchanged(tmp_path, answer, priority):
    repository, writer = _shows_the_originals(tmp_path, priority=priority)
    calls = Calls(answer)
    ran = look(repository, writer, calls, times=2)
    assert writer.written == repository.instead == ran.searches == ran.notices == [] and calls.script == []
    assert repository.outcome.state == NOT_SURE and repository.outcome.other_recording["year"] == 1975
    assert repository.suggested == [FRONT] and not repository.outcome.nothing_against


@pytest.mark.parametrize("source, chosen", [("discogs", False), ("discogs", True)])
def test_the_originals_cover_from_discogs_is_not_sent_and_stays(tmp_path, source, chosen):
    repository, writer = _shows_the_originals(tmp_path, cover_source=source, chosen=chosen)
    calls = Calls()
    ran = look(repository, writer, calls, times=2)
    assert calls.asked == writer.written == repository.instead == ran.notices == []
    assert repository.suggested == ([] if chosen else [FRONT])


def test_a_file_of_unrecorded_source_that_is_the_albums_discogs_picture_is_not_sent(tmp_path):
    discogs = "https://i.discogs.com/image.jpg"
    repository, writer = _shows_the_originals(tmp_path, app_wrote=True, discogs_url=discogs, discogs_release_id=11, priority=2)
    calls = Calls()
    look(repository, writer, calls, web={discogs: art("blue")}, times=2)
    assert calls.asked == writer.written == [] and repository.outcome.other_recording


def test_a_chosen_cover_of_the_original_stays_and_the_albums_own_is_suggested_and_told_once(tmp_path):
    repository, writer = _shows_the_originals(tmp_path, chosen=True)
    ran = look(repository, writer, Calls(ITS_THE_ORIGINALS), times=2)
    assert writer.written == repository.suggested == [] and repository.outcome.state == CHOSEN
    assert [url for url, _because in repository.instead] == [url for url, *_said in ran.notices] == [FRONT]
    for answer in (said(), said(NOT_SURE)):
        repository, writer = _shows_the_originals(tmp_path, chosen=True)
        ran = look(repository, writer, Calls(answer), times=2)
        assert writer.written == repository.suggested == repository.instead == ran.notices == [] and repository.outcome.state == CHOSEN


def test_a_stored_answer_about_the_originals_cover_is_used_and_not_asked_for_again(tmp_path):
    repository, writer = _shows_the_originals(tmp_path)
    look(repository, writer, Calls(said(NOT_SURE)), times=2)
    for verdict, written in ((NOT_SURE, []), (WRONG, ["cover_art_archive"])):
        again, writer = _shows_the_originals(tmp_path)
        again.said = [{**row, "verdict": verdict} for row in repository.said]
        calls = Calls()
        look(again, writer, calls, times=2)
        assert calls.asked == [] and writer.written == written


def test_the_other_recordings_covers_are_never_put_in_or_asked_about(tmp_path):
    # The album's own cover is not proven, and both what is saved and what a new search finds are other recordings'.
    live = {"id": ORIGINAL.replace("b2", "b3"), "title": "Amber Cedar (Live)", "year": 1981, "signature": read_picture(art("green"))[0]}
    original = {"id": ORIGINAL, "title": "Amber Cedar", "year": 1975, "signature": read_picture(art("blue"))[0]}
    repository, writer = _shows_the_originals(tmp_path, release_certain=False, candidates=[candidate(FOUND)])
    repository.others[GROUP] = [original, live]
    again = "https://images.example/again.jpg"
    calls = Calls(ITS_THE_ORIGINALS, said(NOT_SURE), said(NOT_SURE))
    ran = look(repository, writer, calls, web={FOUND: art("green"), again: art("green")}, times=2,
               finds=(CoverCandidate("deezer", again, width=1400, height=1400),))
    assert writer.written == repository.instead == [] and len(ran.searches) == 1
    assert calls.script == []  # The shown cover once, its own release's twice, and nothing else.
    assert repository.outcome.other_recording["year"] == 1975 and repository.outcome.nothing_against


def _drawn(*, light: float = 1.0, strip: bool = False) -> bytes:
    """One design; ``light``: another scan of it, ``strip``: the same with a paper band at its left edge."""
    picture = Image.new("RGB", (800, 800), tuple(int(part * light) for part in (40, 70, 150)))
    draw = ImageDraw.Draw(picture)
    draw.ellipse((200, 120, 640, 560), fill=tuple(int(part * light) for part in (230, 200, 90)))
    draw.rectangle((0, 620, 800, 800), fill=tuple(int(part * light) for part in (90, 30, 30)))
    if strip:
        draw.rectangle((0, 0, 110, 800), fill=(240, 240, 240))
    data = BytesIO()
    picture.save(data, "PNG")
    return data.getvalue()


@pytest.mark.parametrize("own", [_drawn(light=0.7), _drawn(strip=True)], ids=["another_scan", "with_a_strip"])
def test_a_cover_with_the_design_of_its_releases_own_is_not_called_another_recordings(tmp_path, own):
    # The other release group shows the very same file, its own release another scan: only a look can tell whose it is.
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(_drawn())
    repository, calls = Repository(album(**NEW_RECORDING, app_wrote=False), priority=3), Calls(said("right", artwork="same"))
    look(repository, Writer(cover), calls, web={FRONT: own, ORIGINAL_FRONT: _drawn()}, times=2)
    assert repository.outcome.state == CONFIRMED and repository.outcome.other_recording is None and len(calls.asked) == 1


@pytest.mark.parametrize("shown, groups", [("green", GROUPS), ("blue", GROUPS[:1])])
def test_another_cover_that_no_other_recording_has_is_not_called_one(tmp_path, shown, groups):
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(art(shown))
    repository = Repository(album(**NEW_RECORDING, app_wrote=False), priority=3)
    look(repository, Writer(cover), None, groups=groups)
    assert getattr(repository, "outcome", None) is None or repository.outcome.other_recording is None


# --- 3. Covers of other editions ---

OTHERS = {editions.GROUP: [{"id": ORIGINAL, "title": "Amber Cedar", "year": 1975, "signature": read_picture(editions.art("moon"))[0]}]}


@pytest.mark.parametrize("others, year", [(OTHERS, "2015"), ({}, "1975")])
def test_a_cover_of_the_other_recording_is_never_put_beside_the_albums_own(run, others, year):  # noqa: F811
    """A Discogs master is matched by names and songs, so its versions can be the other recording's: told by the picture,
    or by a year before this album was first released."""
    version = {"id": 9, "year": year, "country": "DE", "labels": [], "tracks": editions.tracks(*editions.SONGS),
               "images": [{"type": "primary", "url": "https://images.example/v9.jpg", "thumb_url": None, "raw": editions.art("moon")}]}
    ran = run("sun", versions={9: version}, calls=Calls(), others=others, group_year=2013, times=2)
    assert ran.writer.written == [] and ran.repository.outcome.state == NOTHING_TO_ADD


def test_an_album_that_shows_another_recordings_cover_gets_nothing_beside_it(run):  # noqa: F811
    others = {editions.GROUP: [{**OTHERS[editions.GROUP][0], "signature": read_picture(editions.art("sun"))[0]}]}
    ran = run("moon", calls=Calls(), others=others, group_year=2013, times=2)
    assert ran.writer.written == [] and ran.repository.outcome.state == NOTHING_TO_ADD


# --- 4. What the model is told ---

def test_the_model_is_told_the_editions_year_and_the_other_albums_of_the_name():
    others = ({"id": ORIGINAL, "title": "Amber Cedar", "year": 1975, "signature": None},)
    named = AlbumNames.of(album(**{**NEW_RECORDING, "release_year": 2015}, tracks=SOUNDTRACK))
    assert named.signature == AlbumNames.of(album(**{**NEW_RECORDING, "release_year": 2016})).signature  # No answer is asked for again.
    raw = art("blue", 300)
    question = check_request(replace(named, others_named_so=others), ("image/jpeg", raw), []).question
    assert '"this_edition_released": 2015' in question and '"first_tracks"' in question
    assert '"other_releases_of_this_name": [{"title": "Amber Cedar", "first_released": 1975}]' in question
