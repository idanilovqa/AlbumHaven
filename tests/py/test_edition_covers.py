"""Second covers of an album from its other editions: what is compared free of charge, what a model decides, and what
goes into the artbox. No database, no network and no paid call: every picture is drawn here."""
from __future__ import annotations

import hashlib
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from music_app.services.album_research_calls import NoAnswer
from music_app.services.album_research_providers import ResearchStopped
from music_app.services.cover_judgment import (
    EDITION_QUESTION, FIRST_MODEL, NOT_SURE, ONE_COVER, OTHER_RELEASE, RIGHT, SECOND_MODEL, TWO_COVERS, AlbumNames, kept_pair, read_picture, same_picture)
from music_app.services.cover_judgment_processor import MATCHING_AGAIN
from music_app.services.cover_release_fit import is_another_work
from music_app.services.edition_covers import ADDED, NOTHING_TO_ADD, EditionCoverProcessor, discogs_versions
from music_app.services.musicbrainz_client import MusicBrainzClient
from tests.py.test_cover_judgment import NOW, Calls, Repository, Writer, album, art as drawn, waiting

GROUP = "20000000-0000-4000-8000-000000000001"
SONGS = [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number, "image": False}
         for number, (title, seconds) in enumerate((("Lantern Road", 201), ("Paper Harbor", 187), ("Quiet Orchard", 244),
                                                    ("Glass River", 156), ("Winter Kite", 302)), 1)]


def art(kind, edge=1400):
    if kind.endswith(" lit"):  # A brighter scan of it: another picture by its signature, and still far nearer to it than to any other.
        target = BytesIO()
        Image.open(BytesIO(art(kind.removesuffix(" lit"), edge))).point(lambda value: min(255, value + 45)).save(target, "PNG")
        return target.getvalue()
    if kind.startswith("plain"):
        target = BytesIO()
        Image.new("RGB", (edge, edge), (28 * int(kind[5:]), 255 - 28 * int(kind[5:]), 128)).save(target, "PNG")
        return target.getvalue()
    if kind != "stripes":
        return drawn({"sun": "amber", "moon": "blue", "star": "green"}[kind], edge)
    image = Image.new("RGB", (edge, edge), "#eeeeee")
    for top in range(0, edge, edge // 4):
        ImageDraw.Draw(image).rectangle((0, top, edge, top + edge // 8), fill="#aa1133")
    target = BytesIO()
    image.save(target, "JPEG", quality=95)
    return target.getvalue()


def tracks(*songs):
    return [{"title": song["title"], "length": song["duration_seconds"] * 1000} for song in songs]


def edition(number, **values):
    return {"id": f"1000000{number}-0000-4000-8000-000000000001", "year": 1990 + number, "country": "DE", "has_front": True,
            "tracks": tracks(*SONGS), **values}


class Editions(Repository):
    def __init__(self, row, *, ready=False, **values):
        super().__init__(row, by_id_done=ready, **values)
        self.kept, self.open, self.added, self.discogs_busy, self.doubted = {}, None, [], False, []

    def discogs_is_matching(self, album):
        return self.discogs_busy

    def edition_pictures(self, album):
        return [dict(row) for row in self.kept.values()]

    def save_edition_picture(self, album, picture):
        self.kept[picture["url"]] = {"added_at": None, **picture}

    def save_open(self, entry, count):
        self.open = count

    def doubt_cover(self, album, reason, *, now):
        self.doubted.append(reason)

    def save_main(self, entry, album, main):
        self.main = self.row["main_cover"] = main

    def mark_added(self, album, urls, *, connection, kept):
        self.noted_on, self.kept_id = connection, kept
        self.added += urls
        for url in urls:
            self.kept[url]["added_at"] = NOW

    def save_pair_verdict(self, album, first, second, verdict, *, second_opinion_due=False, question_version, **how):
        self.pairs = [pair for pair in self.pairs if (pair["first_signature"], pair["second_signature"]) != (first, second)]
        self.pairs.append({"first_signature": first, "second_signature": second, "verdict": verdict.verdict, "original": None,
                           "cleaner": verdict.cleaner, "paper_strip": verdict.paper_strip, "reason": verdict.reason, "second_opinion_due": second_opinion_due,
                           "question_version": question_version})


SAVING = object()  # The connection of the transaction that saves an artbox.


class Artbox(Writer):
    def read(self, cover):
        return cover.read_bytes() if cover.is_file() else None

    def write_covers(self, album, files, covers, *, over, behind=False, anyones=False, noted=None):
        self.behind, self.anyones = behind, anyones
        self.written.append([cover if isinstance(cover, Path) else cover.edition for cover in covers])
        if noted and not self.refuses:
            noted(SAVING, [{"selection_id": str(place), "path": str(cover) if isinstance(cover, Path) else f"new-{place}"}
                           for place, cover in enumerate(covers)])
        return not self.refuses


def answer(verdict, cleaner="neither", strip="neither"):
    return {"verdict": verdict, "cleaner": cleaner, "paper_strip": strip, "reason": "The artwork tells."}


@pytest.fixture
def run(tmp_path):
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(art("sun"))
    revision = hashlib.sha256(cover.read_bytes()).hexdigest()

    def run(*kinds, calls=None, times=1, editions=None, versions=None, repository=None, writer=None, stop=False, down=False, others=None, other_files=None, of_group=None, **row):
        """``kinds``: the front picture of each edition, the album's own ("sun") among them where it is one. ``of_group``:
        which edition's front the archive gives the release group."""
        editions = editions if editions is not None else [edition(number) for number, _kind in enumerate(kinds, 1)]
        web = {}
        for listed, kind in zip(editions, kinds):
            url = f"https://coverartarchive.org/release/{listed['id']}/front"
            web[url], web[url + "-500"] = art(kind), art(kind, 500)
        for version in (versions or {}).values():
            for image in version["images"]:
                web[image["url"]] = image["raw"]
        web.update(other_files or {})
        writer = writer or Artbox(cover)
        repository = repository or Editions(album(**{
            "cover_path": str(cover), "app_wrote": False, "release_group_mbid": GROUP, "tracks": SONGS, "has_artbox": False,
            "discogs_master_id": 7 if versions else None, "cover_state": "confirmed", "cover_revision": revision, "additional_cover_paths": [], **row}))
        repository.others.update(others or {})
        downloads = []

        def read_fronts(entity, _mbid):
            if entity != "release-group":
                pytest.fail("The archive was asked for a listing.")
            url = of_group and f"https://coverartarchive.org/release/{editions[of_group - 1]['id']}/5.jpg"
            return [{"url": url, "thumbnail_url": url}] if url else []
        processor = EditionCoverProcessor(
            repository=repository, writer=writer, calls=calls, read_fronts=read_fronts, now=lambda: NOW, should_stop=lambda: stop,
            download=lambda url: downloads.append(url) or web.get(url), read_editions=lambda group: None if down else editions, read_groups=lambda *_names: [],
            read_versions=(lambda master: list((versions or {}).values())))
        for _ in range(times):
            processor.process_next(worker_id="w")
        return SimpleNamespace(repository=repository, writer=writer, downloads=downloads, web=web)
    return run


# --- What the archives answer ---

def test_a_group_is_read_with_what_tells_its_editions_apart():
    asked = []
    client = MusicBrainzClient(base_url="https://mb.example/ws/2", user_agent="t", get_json=lambda url, _agent: (asked.append(url) or {
        "release-count": 2, "releases": [
            {"id": GROUP, "date": "1993-05", "country": "JP", "cover-art-archive": {"front": True}, "media": [
                {"format": "CD", "track-count": 1, "tracks": [{"title": "Lantern Road", "length": 201000}]},
                {"format": "DVD-Video", "track-count": 1, "tracks": [{"title": "Film", "length": 1}]}]},
            {"id": GROUP.replace("2", "3"), "date": "", "media": []}]}, {}))
    assert client.release_group_fronts(GROUP)["releases"] == [
        {"id": GROUP, "country": "JP", "year": 1993, "has_front": True, "tracks": [{"title": "Lantern Road", "length": 201000}]},
        {"id": GROUP.replace("2", "3"), "country": None, "year": None, "has_front": False, "tracks": []}]
    assert len(asked) == 1


def test_one_version_of_a_master_is_read_for_each_year_and_country():
    read = []
    versions = [{"id": 1, "year": "2001", "country": "US"}, {"id": 2, "year": "1993", "country": "UK"}, {"id": 3, "year": "1993", "country": "UK"},
                *({"id": number, "year": str(2000 + number), "country": "DE"} for number in range(10, 30))]
    discogs = SimpleNamespace(master_versions=lambda master: {"classification": "complete", "versions": versions},
                              release=lambda number: read.append(number) or {"classification": "complete", "release": {"id": number}})
    assert [release["id"] for release in discogs_versions(discogs, 7)] == read and read[:2] == [2, 1] and len(read) == 8
    discogs.release = lambda number: {"classification": "rate_limited"}
    assert discogs_versions(discogs, 7) is None


# --- Free of charge ---

@pytest.mark.parametrize("songs, another", (
    (tracks(*SONGS), False),
    (tracks(*SONGS, {"title": "Bonus Lantern", "duration_seconds": 90}, {"title": "Live Harbor", "duration_seconds": 95}), False),
    (tracks(*reversed(SONGS)), False),
    ([{**track, "title": f"Titel {number}"} for number, track in enumerate(tracks(*SONGS))], False),  # In another language.
    ([{"title": f"Chapter {number}", "length": 600_000 + number} for number in range(5)], True),
    (tracks(SONGS[0]), True),  # The single of one song.
    ([], True)))
def test_an_edition_with_bonus_tracks_or_another_order_is_the_album_and_another_work_is_not(songs, another):
    assert is_another_work({"title": "Amber Cedar", "tracks": SONGS}, songs) is another


def test_editions_with_one_picture_end_free_of_charge(run):
    calls = Calls()
    done = run("sun", "sun", calls=calls)
    assert done.repository.outcome.state == NOTHING_TO_ADD and calls.asked == [] and done.writer.written == []
    # Only the small copies were read.
    assert done.downloads and all(url.endswith("-500") for url in done.downloads)


def test_another_picture_waits_for_an_approval_and_is_read_only_once(run):
    done = run("sun", "moon")
    assert (done.repository.open, done.repository.events) == (1, [("back", timedelta(0), False, True)])
    assert len(done.downloads) == 2
    fresh = Editions(done.repository.row)
    fresh.kept = done.repository.kept
    again = run("sun", "moon", repository=fresh)
    # Nor is the archive asked what it has for each of these releases, only once which front it gives their group.
    assert again.downloads == [] and list(again.repository.archive) == [("release-group", GROUP)] and again.repository.open == 1


def test_no_more_editions_are_read_than_an_album_is_asked_about(run):
    kinds = [f"plain{number}" for number in range(9)]
    # The oldest are read, one request each, until six other covers are found; the shown one comes in between.
    done = run(*kinds[:3], "sun", *kinds[3:])
    assert len(done.downloads) == 7 and done.repository.open == 6
    # Where no edition has the shown cover all are read: whether one has it is told by it.
    done = run(*kinds)
    assert len(done.downloads) == 9 and done.repository.open == 6


def test_the_picture_of_another_work_or_of_an_edition_without_a_front_is_not_read(run):
    other = [{"title": f"Chapter {number}", "length": 600_000} for number in range(5)]
    done = run("sun", "moon", "moon", editions=[edition(1), edition(2, tracks=other), edition(3, has_front=False)])
    assert done.repository.outcome.state == NOTHING_TO_ADD and len(done.downloads) == 1


def test_versions_are_read_only_once_matching_needs_discogs_no_more(run):
    versions = {5: {"id": 5, "year": "2001", "country": "Japan", "labels": [], "tracks": tracks(*SONGS), "images": []}}
    waiting = Editions(run("sun", versions=versions).repository.row)
    waiting.discogs_busy = True
    done = run("sun", versions=versions, repository=waiting)
    # Put back for a day, uncounted, before anything is read.
    assert (waiting.events, done.downloads) == ([("back", MATCHING_AGAIN, False, False)], [])
    waiting.row["discogs_master_id"] = None
    assert run("sun", repository=waiting).repository.outcome.state == NOTHING_TO_ADD


def test_a_discogs_versions_picture_is_kept_with_its_year_and_never_asked_about(run):
    versions = {5: {"id": 5, "year": "2001", "country": "Japan", "labels": [{"name": "Invented Records"}], "tracks": tracks(*SONGS),
                    "images": [{"type": "primary", "url": "https://i.discogs.com/5.jpg", "thumb_url": None, "raw": art("moon")}]}}
    calls = Calls()
    done = run("sun", versions=versions, calls=calls)
    (row,) = [row for row in done.repository.kept.values() if row["source"] == "discogs"]
    assert (row["year"], row["edition"], row["album_url"]) == (2001, "2001, Japan", "https://www.discogs.com/release/5")
    # Another picture that only Discogs has: no question is open, and none is asked.
    assert done.repository.open is None and calls.asked == [] and done.repository.outcome.state == NOTHING_TO_ADD
    # The same picture from the archive is asked about as before.
    both = run("sun", "moon", versions=versions)
    assert both.repository.open == 1


def test_an_album_whose_editions_or_whose_own_cover_only_discogs_has_is_left_alone(run):
    versions = {5: {"id": 5, "year": "2001", "country": "Japan", "labels": [], "tracks": tracks(*SONGS),
                    "images": [{"type": "primary", "url": "https://i.discogs.com/5.jpg", "thumb_url": None, "raw": art("moon")}]}}
    only = run("sun", versions=versions, release_group_mbid=None)
    assert only.repository.outcome.state == NOTHING_TO_ADD and "Discogs" in only.repository.outcome.reason and only.downloads == []
    taken = run("sun", "moon", calls=Calls(), cover_source="discogs")
    # The archive's small fronts tell the album's main cover, free of charge; nothing else is read.
    assert taken.repository.outcome.state == NOTHING_TO_ADD and "Discogs" in taken.repository.outcome.reason
    assert all(url.endswith("-500") for url in taken.downloads)


@pytest.mark.parametrize("row", ({"has_artbox": True}, {"chosen": True, "has_artbox": True}, {"chosen": True, "release_group_mbid": None},
                                 {"release_group_mbid": None}))
def test_an_artbox_or_an_album_without_a_match_is_left_alone(run, row):
    done = run("sun", "moon", calls=Calls(), **row)
    assert done.repository.outcome.state == NOTHING_TO_ADD and done.downloads == [] and done.writer.written == []


@pytest.mark.parametrize("row", ({"undecided": True}, {"cover_state": "waiting"}, {"cover_state": "not_sure"}))
def test_nothing_begins_before_matching_and_the_albums_own_cover_are_done(run, row):
    done = run("sun", "moon", **row)
    assert done.repository.events == [("back", timedelta(days=1), False, False)] and done.downloads == []


def test_an_outage_gives_no_album_up_and_a_locked_cover_is_read_another_day(run, tmp_path):
    done = run("sun", "moon", down=True)
    for _ in range(4):
        run("sun", "moon", down=True, repository=done.repository)
    assert done.repository.events and all(event == ("back", timedelta(hours=6), False, False) for event in done.repository.events)
    done = run("sun", "moon", writer=Artbox(tmp_path / "gone.jpg"))
    assert done.repository.events == [("back", timedelta(days=1), False, False)]


def test_the_picture_of_the_second_artbox_is_not_put_in_the_first(run, tmp_path):
    second = tmp_path / "back.jpg"
    second.write_bytes(art("moon", 700))
    assert run("sun", "moon", additional_cover_paths=[str(second)]).repository.outcome.state == NOTHING_TO_ADD
    assert run("sun", "moon", "star", additional_cover_paths=[str(second)]).repository.open == 1
    third = tmp_path / "third.jpg"
    third.write_bytes(art("star"))
    assert run("sun", "moon", "star", additional_cover_paths=[str(second), str(third)]).repository.outcome.state == NOTHING_TO_ADD


# --- What the model decides ---

def judged(run, *kinds, script=(), **how):
    """The free step, then the paid one."""
    calls = Calls(*script)
    return run(*kinds, calls=calls, times=2, **how), calls


def test_different_artwork_goes_behind_a_cover_of_unknown_origin(run):
    # The other edition is older, and still the cover that was there stays first.
    done, calls = judged(run, "moon", "sun", script=[answer(TWO_COVERS)])
    assert done.repository.outcome.state == ADDED
    assert done.writer.written == [[done.writer.cover, "1991, DE"]] and done.writer.behind is True
    assert [request.models["claude"] for request in calls.asked] == [FIRST_MODEL]
    assert len(done.repository.added) == 1


def test_for_a_cover_the_app_picked_the_original_edition_comes_first(run):
    done, _calls = judged(run, "moon", "sun", script=[answer(TWO_COVERS)], app_wrote=True)
    assert done.writer.written == [["1991, DE", done.writer.cover]] and done.writer.behind is False


def test_a_cover_said_to_be_the_users_stays_first_even_where_the_app_wrote_its_file(run):
    """A larger scan of the same picture is written by the app, and the cover stays the user's."""
    done, _calls = judged(run, "moon", "sun", script=[answer(TWO_COVERS)], app_wrote=True, cover_origin="user")
    assert done.writer.written == [[done.writer.cover, "1991, DE"]] and done.writer.behind is True


def test_a_file_put_in_place_of_the_apps_stays_first(run):
    done, _calls = judged(run, "moon", "sun", script=[answer(TWO_COVERS)], app_wrote=True, cover_revision="another")
    assert done.writer.written == [[done.writer.cover, "1991, DE"]] and done.writer.behind is True


def test_an_artwork_is_as_old_as_its_oldest_scan(run):
    # The shown file is the scan of 1993; the scan of 1991 is the same cover, so the one of 1992 is the younger.
    done, _calls = judged(run, "stripes", "moon", "sun", script=[answer(ONE_COVER), answer(TWO_COVERS)], app_wrote=True)
    assert done.writer.written == [[done.writer.cover, "1992, DE"]]
    # The clean scan of 1993 goes in for the one of 1991, and its artwork is still older than the shown one of 1992.
    done, _calls = judged(run, "moon", "sun", "star", script=[answer(TWO_COVERS), answer(TWO_COVERS), answer(ONE_COVER, "second")],
                          app_wrote=True)
    assert done.writer.written == [["1993, DE", done.writer.cover]]


def test_a_small_discogs_picture_is_not_asked_about_and_a_merged_group_keeps_its_pictures(run):
    versions = {5: {"id": 5, "year": "2001", "country": "Japan", "labels": [], "tracks": tracks(*SONGS),
                    "images": [{"type": "primary", "url": "https://images.example/5.jpg", "thumb_url": None, "raw": art("moon", 300)}]}}
    assert run("sun", versions=versions).repository.outcome.state == NOTHING_TO_ADD
    done = run("sun", "moon")
    merged = Editions({**done.repository.row, "release_group_mbid": GROUP.replace("2", "4")})
    merged.kept = done.repository.kept
    again = run("sun", "moon", repository=merged)
    assert again.downloads == [] and merged.open == 1


def test_an_answer_that_is_none_is_paid_for_three_times_at_most(run):
    nothing = NoAnswer("claude", FIRST_MODEL, refused=True)
    done, calls = judged(run, "sun", "moon", script=[nothing] * 3)
    for _ in range(4):
        run("sun", "moon", calls=calls, repository=done.repository)
    assert done.repository.outcome.state == NOTHING_TO_ADD and len(calls.asked) == 3
    assert [(pair["verdict"], pair["second_opinion_due"]) for pair in done.repository.pairs] == [(NOT_SURE, False)]


def test_an_unknown_year_leaves_the_shown_cover_first(run):
    done, _calls = judged(run, "moon", "sun", script=[answer(TWO_COVERS)], app_wrote=True,
                          editions=[edition(1), edition(2, year=None)])
    assert done.writer.written == [[done.writer.cover, "1991, DE"]]


def test_the_same_artwork_adds_nothing_and_a_doubt_goes_to_the_stronger_model(run):
    done, calls = judged(run, "sun", "moon", script=[answer(ONE_COVER)])
    assert done.repository.outcome.state == NOTHING_TO_ADD and done.writer.written == []
    done, calls = judged(run, "sun", "moon", script=[answer(NOT_SURE), answer(NOT_SURE)])
    assert done.repository.outcome.state == NOTHING_TO_ADD and done.writer.written == []
    assert [request.models["claude"] for request in calls.asked] == [FIRST_MODEL, SECOND_MODEL]


def test_the_cover_of_a_new_recording_adds_nothing_and_needs_no_second_opinion(run):
    done, calls = judged(run, "sun", "moon", script=[answer(OTHER_RELEASE)])
    assert done.repository.outcome.state == NOTHING_TO_ADD and done.writer.written == []
    assert [(pair["verdict"], pair["second_opinion_due"]) for pair in done.repository.pairs] == [(OTHER_RELEASE, False)]
    (request,) = calls.asked
    # The question offers this answer, and has the reason written before the verdict that follows from it.
    assert OTHER_RELEASE in request.schema["properties"]["verdict"]["enum"] and f'"{OTHER_RELEASE}"' in request.instructions
    assert next(iter(request.schema["properties"])) == "reason"


def known_as(repository, verdict, marked=False, strip=None):
    """What the check of the album's own cover said of it before."""
    signature = read_picture(art("sun"))[0]
    repository.said.append({"signature": signature, "names": AlbumNames.of(repository.row), "verdict": verdict,
                            "reason": "Seen before.", "marked": marked, "nothing_against": False, "second_opinion_due": False, "paper_strip": strip})


def test_a_clean_copy_is_suggested_for_a_cover_with_a_paper_strip(run):
    free = run("moon")
    known_as(free.repository, RIGHT, strip=True)
    done = run("moon", calls=Calls(answer(ONE_COVER, "second", "first")), repository=free.repository)
    assert len(done.repository.suggested) == 1 and done.writer.written == []


@pytest.mark.parametrize("strip, added", [("second", False), ("both", False), ("first", True), ("neither", True)])
def test_a_picture_with_a_paper_strip_is_never_put_beside_the_cover(run, strip, added):
    done, _calls = judged(run, "sun", "moon", script=[answer(TWO_COVERS, strip=strip)])
    assert (done.repository.outcome.state, bool(done.writer.written)) == (ADDED if added else NOTHING_TO_ADD, added)
    if not added:  # Its kept answer says the same without a question.
        done.repository.entry = waiting(by_id_done=True)
        assert run("sun", "moon", calls=Calls(), repository=done.repository).writer.written == []


@pytest.mark.parametrize(("marked", "cleaner", "suggested"), [(True, "second", True), (False, "second", False), (True, "first", False), (True, "neither", False)])
@pytest.mark.parametrize("app_wrote", [False, True])
def test_a_clean_copy_is_suggested_for_a_cover_with_edition_words_and_nothing_is_changed(run, marked, cleaner, suggested, app_wrote):
    # Another scan of the shown artwork: a cover the app put in gives way to another picture that is the main one.
    free = run("sun lit", app_wrote=app_wrote)
    known_as(free.repository, RIGHT, marked)
    calls = Calls(answer(ONE_COVER, cleaner))
    done = run("sun lit", calls=calls, repository=free.repository)
    (url,) = [url for url in done.web if not url.endswith("-500")]
    assert done.repository.suggested == [url] * suggested and done.writer.written == []
    assert done.repository.outcome.state == NOTHING_TO_ADD and done.repository.doubted == []
    # Listed like a found cover, with the full picture's size and the edition's page.
    assert [(cover["url"], cover["width"], cover["source"], cover["album_url"]) for cover in done.repository.listed] == [
        (url, 1400, "cover_art_archive", f"https://musicbrainz.org/release/{edition(1)['id']}")] * suggested


def test_a_clean_copy_is_suggested_beside_an_added_cover_and_a_small_or_gone_one_is_not(run):
    free = run("sun lit", "star")
    known_as(free.repository, RIGHT, True)
    done = run("sun lit", "star", calls=Calls(answer(ONE_COVER, "second"), answer(TWO_COVERS)), repository=free.repository)
    assert done.repository.outcome.state == ADDED and len(done.repository.suggested) == 1
    free = run("moon")
    known_as(free.repository, RIGHT, True)
    free.repository.entry["attempt_count"] = 3
    for row in free.repository.kept.values():
        row["url"] = "https://images.example/gone.jpg"
    done = run("moon", calls=Calls(answer(ONE_COVER, "second")), repository=free.repository)
    assert done.repository.suggested == done.repository.listed == [] and done.repository.outcome.state == NOTHING_TO_ADD


def test_a_cover_no_edition_has_is_doubted_when_it_is_said_to_be_another_releases(run):
    done, _calls = judged(run, "moon", "star", script=[answer(OTHER_RELEASE)] * 2, cover_state="not_checked")
    assert done.repository.doubted == ["This cover may be that of another release. The artwork tells."]
    assert len(done.repository.suggested) == 1 and done.writer.written == []


@pytest.mark.parametrize("vouched", ["an_edition_has_it", "a_scan_of_it", "beside_another", "checked", "confirmed"])
def test_the_answer_is_about_the_other_picture_when_something_vouches_for_the_shown_one(run, vouched):
    kinds, script = {"an_edition_has_it": (("sun", "moon"), []), "a_scan_of_it": (("star", "moon"), [answer(ONE_COVER)]),
                     "beside_another": (("star", "moon"), [answer(TWO_COVERS)])}.get(vouched, (("moon",), []))
    free = run(*kinds, cover_state="confirmed" if vouched == "confirmed" else "not_checked")
    if vouched == "checked":
        known_as(free.repository, RIGHT)
    done = run(*kinds, calls=Calls(*script, answer(OTHER_RELEASE)), repository=free.repository)
    assert done.repository.doubted == done.repository.suggested == []


@pytest.mark.parametrize(("verdict", "version", "asked"), [
    (TWO_COVERS, 2, 1), (TWO_COVERS, 3, 0), (TWO_COVERS, EDITION_QUESTION, 0), (TWO_COVERS, None, 0),
    (ONE_COVER, 2, 0), (OTHER_RELEASE, 2, 0), (NOT_SURE, 2, 0),
])
@pytest.mark.parametrize("turned", [False, True])
def test_only_another_cover_by_the_first_two_wordings_is_asked_again(run, verdict, version, asked, turned):
    done, _calls = judged(run, "sun", "moon", script=[answer(verdict)] * (2 if verdict == NOT_SURE else 1))
    (pair,) = done.repository.pairs
    assert pair["question_version"] == EDITION_QUESTION
    pair["question_version"] = version
    if turned:
        pair.update(first_signature=pair["second_signature"], second_signature=pair["first_signature"])
    later = Editions(done.repository.row, ready=True)
    later.kept = {url: {**row, "added_at": None} for url, row in done.repository.kept.items()}
    later.pairs = [pair]
    calls = Calls(answer(ONE_COVER))
    again = run("sun", "moon", calls=calls, repository=later)
    assert len(calls.asked) == asked
    assert again.repository.outcome.state == (ADDED if verdict == TWO_COVERS and not asked else NOTHING_TO_ADD)
    # Once asked with the present wording, that answer counts, whichever picture was the first.
    run("sun", "moon", calls=calls, repository=later)
    assert len(calls.asked) == asked


# The shown cover beside two scans of another one, which were answered differently: the scans are the same cover.
_DIFFER = {"the other cover first": [TWO_COVERS, ONE_COVER], "the scan first": [ONE_COVER, TWO_COVERS]}


@pytest.mark.parametrize("said", _DIFFER.values(), ids=_DIFFER)
@pytest.mark.parametrize("settled", [TWO_COVERS, ONE_COVER, NOT_SURE])
def test_answers_that_contradict_each_other_are_settled_once_whichever_scan_was_asked_about_first(run, said, settled):
    done, calls = judged(run, "sun", "moon", "moon lit", script=[*map(answer, said), answer(ONE_COVER), answer(settled)])
    assert [request.models["claude"] for request in calls.asked] == [FIRST_MODEL] * 3 + [SECOND_MODEL]
    assert done.repository.outcome.state == (ADDED if settled == TWO_COVERS else NOTHING_TO_ADD)
    assert done.repository.suggested == []
    # Every scan has the settled answer now, so another look comes to the same without a question.
    later = Editions(done.repository.row, ready=True)
    later.kept, later.pairs = {url: {**row, "added_at": None} for url, row in done.repository.kept.items()}, done.repository.pairs
    assert run("sun", "moon", "moon lit", calls=Calls(), repository=later).repository.outcome.state == done.repository.outcome.state


def test_a_settled_cover_is_as_old_as_the_oldest_scan_of_it(run):
    script = [answer(ONE_COVER), answer(TWO_COVERS), answer(ONE_COVER), answer(TWO_COVERS)]
    # The scan of 1991 was first taken for the shown cover, which is of 1992: the other cover is the older one.
    # As many editions show the one as the other, so neither is the album's main cover.
    done, _calls = judged(run, "moon lit", "sun", "moon", "sun", script=script, app_wrote=True)
    assert done.writer.written == [["1993, DE", done.writer.cover]]


def test_a_scan_nearer_to_the_shown_cover_is_not_compared_with_the_other_one(run):
    _done, calls = judged(run, "sun lit", "moon", script=[answer(ONE_COVER), answer(TWO_COVERS)])
    assert len(calls.asked) == 2


def test_the_newer_of_two_answers_about_a_pair_counts():
    first, second = (read_picture(art(kind))[0] for kind in ("sun", "moon"))
    rows = [{"first_signature": first, "second_signature": second, "verdict": verdict, "original": None, "cleaner": None, "paper_strip": None, "reason": "r",
             "second_opinion_due": False, "question_version": None} for verdict in (TWO_COVERS, ONE_COVER)]
    assert kept_pair(rows, first, second)["verdict"] == ONE_COVER


def test_the_question_says_where_the_second_picture_is_listed_and_what_makes_another_cover(run):
    _done, calls = judged(run, "sun", "moon", script=[answer(ONE_COVER)])
    told = calls.asked[0].instructions
    assert "The second picture is listed as the front of an edition of this same album" in told
    another, same = told[told.index('"two_covers":'):told.index('"one_cover":')], told[told.index('"one_cover":'):told.index('"other_release":')]
    assert all(words in another for words in ("other colours", "other lettering", "another layout", "one part of the artwork"))
    assert all(words in same for words in ("saturation", "faded", "case or box", "sticker")) and "lettering" not in same


def test_a_doubt_that_was_paid_for_is_not_asked_about_twice(run):
    done, calls = judged(run, "sun", "moon", script=[answer(NOT_SURE), ResearchStopped()])
    assert [pair["second_opinion_due"] for pair in done.repository.pairs] == [True]
    later = Editions(done.repository.row, ready=True)
    later.kept, later.pairs = done.repository.kept, done.repository.pairs
    calls = Calls(answer(TWO_COVERS))
    again = run("sun", "moon", calls=calls, repository=later)
    assert [request.models["claude"] for request in calls.asked] == [SECOND_MODEL] and again.repository.outcome.state == ADDED


def test_of_two_new_pictures_that_are_one_cover_the_clean_one_goes_in(run):
    script = [answer(TWO_COVERS), answer(TWO_COVERS), answer(ONE_COVER, "second")]
    done, _calls = judged(run, "sun", "moon", "star", script=script)
    assert done.writer.written == [[done.writer.cover, "1993, DE"]]


def test_what_was_added_is_noted_in_the_save_itself_so_that_undo_is_never_lost(run):
    """Noted after the save, a stop between the two left an album with added covers and no way back."""
    done, _calls = judged(run, "sun", "moon", script=[answer(TWO_COVERS)])
    assert done.repository.noted_on is SAVING and done.repository.kept_id == "0"
    first, _calls = judged(run, "moon", "sun", script=[answer(TWO_COVERS)], app_wrote=True)
    assert first.writer.written == [["1991, DE", first.writer.cover]] and first.repository.kept_id == "1"
    refused, _calls = judged(run, "sun", "moon", script=[answer(TWO_COVERS)], writer=Artbox(done.writer.cover, refuses=True))
    assert refused.repository.added == []


def test_an_album_gets_three_covers_at_most(run):
    done, calls = judged(run, "sun", "moon", "star", "stripes", script=[answer(TWO_COVERS)] * 3)
    assert [len(covers) for covers in done.writer.written] == [3] and len(calls.asked) == 3


def test_a_cover_added_before_is_never_added_again(run):
    done, _calls = judged(run, "sun", "moon", script=[answer(TWO_COVERS)])
    # Removed since, and the album is looked at anew: its picture, also from another edition, stays out.
    later = Editions(done.repository.row)
    later.kept = done.repository.kept
    again, calls = judged(run, "sun", "moon", "moon", repository=later)
    assert again.repository.outcome.state == NOTHING_TO_ADD and calls.asked == [] and again.writer.written == []


def test_another_scan_of_a_cover_added_before_stays_out_too(run):
    done, _calls = judged(run, "sun", "moon", "star", script=[answer(TWO_COVERS), answer(TWO_COVERS), answer(ONE_COVER, "first")])
    later = Editions(done.repository.row)
    later.kept, later.pairs = done.repository.kept, done.repository.pairs
    assert run("sun", "moon", "star", repository=later).repository.outcome.state == NOTHING_TO_ADD


def test_without_an_approval_nothing_is_asked(run):
    done, calls = judged(run, "sun", "moon", repository=None)
    calls.asked.clear()
    refused = Editions(done.repository.row, ready=True)
    refused.kept = done.repository.kept
    refused.may_ask = lambda _entry: False
    assert run("sun", "moon", calls=calls, repository=refused).writer.written == [] and calls.asked == []


def test_a_full_picture_that_is_not_the_one_compared_stays_out(run, tmp_path):
    done, _calls = judged(run, "sun", "moon")
    full = next(url for url in done.web if url.endswith("2-0000-4000-8000-000000000001/front"))
    assert same_picture(read_picture(done.web[full])[0], read_picture(done.web[full + "-500"])[0])
    later = Editions(done.repository.row, ready=True)
    later.kept = {url: dict(row, url=url.replace("10000002", "10000001"), thumbnail_url=full + "-500")
                  if "10000002" in url else row for url, row in done.repository.kept.items()}
    again = run("sun", "moon", calls=Calls(answer(TWO_COVERS)), repository=later)
    assert again.repository.outcome.state == NOTHING_TO_ADD and again.writer.written == []
    assert again.repository.outcome.reason == "An edition has another cover, but its picture can no longer be had."


def test_another_cover_that_is_too_small_is_told_as_what_it_is(run):
    free = run("sun", "moon")
    full = next(url for url in free.web if url.endswith("2-0000-4000-8000-000000000001/front"))
    listed = free.repository.kept[full]
    # The edition's full picture is a little below the least size, which its small copy does not show.
    listed["url"] = listed["thumbnail_url"]
    small = art("moon", 480)
    done = run("sun", "moon", calls=Calls(answer(TWO_COVERS)), repository=free.repository, other_files={listed["url"]: small})
    assert done.writer.written == [] and done.repository.outcome.state == NOTHING_TO_ADD
    assert done.repository.outcome.reason == "An edition has another cover, but the picture found of it is too small to add."


def test_the_expected_cost_of_the_editions_question_is_what_real_answers_cost():
    from music_app.services.cover_judgment_cost import edition_cost

    # 498 pictures asked about, 29 of them once more by the stronger model, cost 0.35 USD in all.
    assert 0.35 <= edition_cost(498) <= 0.39
