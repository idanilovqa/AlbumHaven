"""Second covers on real isolated PostgreSQL with real files: the queue, the approval, the artbox they go into, and that
a cover the owner chose is never touched. No provider is asked: pictures and answers are the test's own."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from music_app.services.cache import persist_ordered_cover_selection_for_config
from music_app.services.cover_check_approval import EDITION_COVERS, ApprovedCoverLedger
from music_app.services.album_research_calls import TryLater
from music_app.services.album_research_providers import ResearchStopped
from music_app.services.album_research_keys import ResearchKey
from music_app.services.cover_judgment import NOT_SURE, ONE_COVER, OTHER_RELEASE, TWO_COVERS, AlbumNames
from music_app.services.cover_judgment_apply import CoverWriter
from music_app.services.cover_judgment_postgres import export_cover_answers, import_cover_answers, with_cover_check
from music_app.services.cover_workflow import prepare_remote_cover_bytes_for_authoritative_write
from music_app.services.edition_covers import EditionCoverProcessor
from music_app.services.edition_covers_postgres import (
    EditionCoverPostgresRepository, approve_edition_covers, edition_cover_settings, stop_edition_covers)
from music_app.services.local_cover_provenance import load_local_cover_sources
from tests.py.test_album_main_cover import framed
from tests.py.test_cover_judgment import FRONT, RELEASE, Calls, art
from tests.py.test_edition_covers import art as striped
from tests.py.test_cover_judgment_postgres import library, watcher_repair_inventory  # noqa: F401
from tests.py.test_ordered_cover_save_postgres import _open

URL = f"https://coverartarchive.org/release/{RELEASE}/front"
ANSWER = {"verdict": TWO_COVERS, "cleaner": "neither", "paper_strip": "neither", "reason": "The artwork differs."}


@pytest.fixture
def editions(library):  # noqa: F811
    library.edition_state = lambda: library.run(
        "select state, pictures_done, open_pictures, origin_before, lease_owner from library.album_edition_checks where album_id = %s", library.id)[0]

    def look(calls=None, *, kind="blue", year=2011, times=1, others=None):
        """``others``: the front picture and year of each edition, in place of the one of ``kind`` and ``year``."""
        songs = [{"title": track["title"], "length": None} for track in library.repository.album(library.id)["tracks"]]
        listed, web = [], {}
        for number, (front, issued) in enumerate(others or [(kind, year)]):
            release = RELEASE if others is None else f"1000000{number}-0000-4000-8000-000000000001"
            listed.append({"id": release, "year": issued, "country": "JP", "has_front": True, "tracks": songs})
            url = f"https://coverartarchive.org/release/{release}/front"
            web[url], web[url + "-500"] = picture(front), picture(front, 500)
        processor = EditionCoverProcessor(
            repository=EditionCoverPostgresRepository(library.config), writer=CoverWriter(library.config, library.state), calls=calls,
            read_fronts=lambda _entity, _mbid: [],
            download=web.get, now=lambda: datetime.now(timezone.utc) + timedelta(seconds=5),
            read_editions=lambda group: listed,
            read_versions=None)
        return [processor.process_next(worker_id="w")["processed"] for _ in range(times)]
    library.look = look
    return library


def picture(kind, edge=1400):
    """One of the three invented covers, or a fourth artwork."""
    return striped("stripes", edge) if kind == "stripes" else art(kind, edge)


def approve(library):  # noqa: F811
    offer = edition_cover_settings(library.config)["offer"]
    approve_edition_covers(library.config, albums=offer["albums"], cost_limit_usd=Decimal(offer["cost_limit_usd"]))


@pytest.mark.parametrize("origin", (None, "user"))
def test_another_editions_cover_goes_behind_the_one_that_was_there_only_after_an_approval(editions, origin):
    cover = editions.cover("amber", 700, **({"cover_selection_origin": origin} if origin else {}))
    # The match queues the album; an album's own cover comes first.
    editions.matched()
    editions.run("update library.album_cover_states set state = 'confirmed' where album_id = %s", editions.id)
    before = cover.read_bytes()
    calls = Calls(ANSWER)
    # Read free of charge, then it waits: nothing is asked while the switch is off.
    assert editions.look(calls, times=2) == [True, False] and calls.asked == []
    counted = edition_cover_settings(editions.config)
    assert (counted["enabled"], counted["albums"], counted["pictures"], counted["offer"]) == (False, 1, 1, {"albums": 1, "cost_limit_usd": 1})

    approve(editions)
    assert editions.look(calls) == [True] and len(calls.asked) == 1

    row = editions.row()
    paths = [item["path"] for item in row["metadata"]["selected_covers"]]
    assert paths == [str(cover), str(editions.root / "cover-2.jpg")] and row["cover_path"] == str(cover) and cover.read_bytes() == before
    # Added by the app, which claims no choice of the user's and leaves what the album says of its cover's origin:
    # a cover said to be the user's stays so, is not taken for one chosen in the app, and Undo is offered.
    assert row["metadata"].get("cover_selection_origin") == origin and row["metadata"].get("cover_selection_provenance") is None
    assert row["metadata"]["selected_covers_by"] == "app"
    assert editions.run("select state from library.album_cover_states where album_id = %s", editions.id) == [{"state": "confirmed"}]
    assert with_cover_check(editions.config, editions.id, None)[1]["added_covers"] == 1
    assert editions.edition_state() == {"state": "added", "pictures_done": False, "open_pictures": 0, "origin_before": None, "lease_owner": None}
    source = load_local_cover_sources(editions.config, library_id=editions.library_id, paths=paths)[paths[1]]
    assert (source["source"], source["edition"], source["album_url"]) == (
        "cover_art_archive", "2011, JP", f"https://musicbrainz.org/release/{RELEASE}")


def test_a_cover_that_shows_the_main_one_in_a_frame_goes_behind_it_and_undo_brings_it_back_for_good(editions):
    """The files came with the cover of one edition. Nobody chose it in the app, whatever is said of its origin."""
    cover = editions.cover("amber", 700, cover_selection_origin="user")
    cover.write_bytes(framed(art("amber")))
    editions.matched()
    editions.run("update library.album_cover_states set state = 'confirmed' where album_id = %s", editions.id)
    before, others = editions.files(), [("amber", 1993), ("amber", 2001)]
    calls = Calls()
    # Not while covers are not to be checked.
    editions.run("update app.cover_check_settings set enabled = false")
    editions.look(calls, others=others)
    assert editions.files() == before and editions.edition_state()["state"] == "waiting"
    editions.run("update app.cover_check_settings set enabled = true")
    editions.run("update library.album_edition_checks set next_attempt_at = now() where album_id = %s", editions.id)
    editions.look(calls, others=others)

    main, own = editions.row()["metadata"]["selected_covers"]
    assert own["path"] == str(cover) and editions.row()["cover_path"] == main["path"] != str(cover) and calls.asked == []
    assert {name: value for name, value in editions.files().items() if name in before} == before
    shown = with_cover_check(editions.config, editions.id, None)[1]
    assert (shown["added_covers"], shown["kept_selection_id"], shown["looks_wrong"]) == (1, own["selection_id"], None)

    persist_ordered_cover_selection_for_config(
        editions.config, track_paths={str(editions.root / "track.flac")}, album_root=editions.root, expected_album_id=editions.id,
        expected_revision=editions.row()["metadata"]["selected_covers_revision"], mutation_id=str(uuid4()),
        references=[{"selection_id": own["selection_id"]}])
    row = editions.row()
    assert [item["path"] for item in row["metadata"]["selected_covers"]] == [str(cover)] == [row["cover_path"]]
    editions.run("select library.wait_for_edition_covers(%s, array[%s])", editions.library_id, editions.key)
    editions.look(calls, others=others)
    assert editions.row()["metadata"] == row["metadata"] and editions.edition_state()["state"] == "nothing_to_add"


def test_a_cover_the_app_put_in_goes_behind_the_main_one_without_a_question(editions):
    cover = editions.cover("amber", 700, cover_selection_origin="automatic")
    editions.matched()
    editions.run("update library.album_cover_states set state = 'confirmed' where album_id = %s", editions.id)
    before, calls = cover.read_bytes(), Calls()
    editions.look(calls, times=2)
    row = editions.row()
    paths = [Path(item["path"]) for item in row["metadata"]["selected_covers"]]
    assert calls.asked == [] and len(paths) == 2 and row["cover_path"] == str(paths[0])
    # A downloaded picture is written as a JPEG of the app's own.
    assert paths[0].read_bytes() == prepare_remote_cover_bytes_for_authoritative_write(picture("blue")) and paths[1].read_bytes() == before
    assert row["metadata"]["selected_covers_by"] == "app" and editions.edition_state()["state"] == "added"


def test_an_album_without_a_cover_waits_for_its_editions_and_gets_its_cover_as_soon_as_they_are_read(editions):
    def waits():
        return editions.run("select state, next_attempt_at > now() + interval '1 hour' as later from library.album_cover_states"
                            " where album_id = %s", editions.id)
    editions.matched()
    web = dict.fromkeys((FRONT, URL), art("amber"))

    editions.check(web=web, fronts_read=False)
    assert editions.row()["cover_path"] is None and waits() == [{"state": "waiting", "later": True}]
    assert not editions.check(web=web, fronts_read=False)[0]["processed"]

    editions.look(kind="amber")

    assert waits() == [{"state": "waiting", "later": False}]
    assert editions.check(web=web, fronts_read=False)[0]["processed"]
    assert editions.row()["cover_path"] == str(editions.root / "cover.jpg")


def test_the_main_cover_is_kept_for_the_release_group_it_was_found_in_and_listed_first(editions):
    editions.cover("green", 700)
    editions.matched()
    assert (editions.repository.album(editions.id)["main_cover"], editions.repository.album(editions.id)["main_read"]) == (None, False)
    # Its own cover is still to be looked at, which needs the main one.
    editions.look(others=[("amber", 1993), ("amber", 2001), ("blue", 2011)])
    album = editions.repository.album(editions.id)
    assert album["main_cover"]["edition"] == "1993, JP" and album["main_read"] is True and editions.edition_state()["state"] == "waiting"

    found = [{"id": url, "url": url, "source": "cover_art_archive"} for url in ("https://images.example/other.jpg", album["main_cover"]["url"])]
    listed = with_cover_check(editions.config, editions.id, {"candidates": found})[0]["candidates"]
    assert [cover["url"] for cover in listed] == [found[1]["url"], found[0]["url"]]

    editions.run("select library.wait_for_edition_covers(%s, array[%s])", editions.library_id, editions.key)
    album = editions.repository.album(editions.id)
    assert (album["main_cover"], album["main_read"]) == (None, False)


def test_undo_is_offered_for_added_covers_until_the_user_saves_a_selection(editions):
    cover = editions.cover("amber", 700)
    editions.matched()
    assert with_cover_check(editions.config, editions.id, None)[1]["added_covers"] is None
    editions.look()
    approve(editions)
    editions.look(Calls(ANSWER))
    own = next(item for item in editions.row()["metadata"]["selected_covers"] if item["path"] == str(cover))
    shown = with_cover_check(editions.config, editions.id, None)[1]
    assert (shown["added_covers"], shown["kept_selection_id"]) == (1, own["selection_id"])
    # The folder may move: which cover it is does not hang on its path.
    editions.run("""update library.local_albums set metadata = jsonb_set(metadata, '{selected_covers,0,path}', '"/moved/cover.jpg"') where id = %s""", editions.id)
    assert with_cover_check(editions.config, editions.id, None)[1]["kept_selection_id"] == own["selection_id"]
    editions.run("update library.local_albums set metadata = jsonb_set(metadata, '{selected_covers,0,path}', to_jsonb(%s::text)) where id = %s", str(cover), editions.id)
    # A match to another release looks at the album anew, and the offer stands.
    editions.run("select library.wait_for_edition_covers(%s, array[%s])", editions.library_id, editions.key)
    assert with_cover_check(editions.config, editions.id, None)[1]["added_covers"] == 1

    persist_ordered_cover_selection_for_config(
        editions.config, track_paths={str(editions.root / "track.flac")},
        album_root=editions.root, expected_album_id=editions.id,
        expected_revision=editions.row()["metadata"]["selected_covers_revision"], mutation_id=str(uuid4()),
        references=[{"selection_id": own["selection_id"]}])
    row = editions.row()
    assert [item["path"] for item in row["metadata"]["selected_covers"]] == [str(cover)] == [row["cover_path"]]
    assert with_cover_check(editions.config, editions.id, None)[1]["added_covers"] is None
    editions.look(Calls(ANSWER), times=2)
    assert len(editions.row()["metadata"]["selected_covers"]) == 1 and (editions.root / "cover-2.jpg").exists()


def test_the_user_saving_the_apps_artbox_as_it_is_makes_it_their_own(editions):
    editions.cover("amber", 700)
    editions.matched()
    editions.look()
    approve(editions)
    editions.look(Calls(ANSWER))
    filled = editions.row()["metadata"]
    assert filled["selected_covers_by"] == "app" and len(filled["selected_covers"]) == 2

    persist_ordered_cover_selection_for_config(
        editions.config, track_paths={str(editions.root / "track.flac")},
        album_root=editions.root, expected_album_id=editions.id,
        expected_revision=filled["selected_covers_revision"], mutation_id=str(uuid4()),
        references=[{"selection_id": item["selection_id"]} for item in filled["selected_covers"]])

    saved = editions.row()["metadata"]
    assert "selected_covers_by" not in saved and saved["cover_selection_origin"] == "user"
    assert [item["selection_id"] for item in saved["selected_covers"]] == [item["selection_id"] for item in filled["selected_covers"]]
    # It is a choice now: no Undo of the app's adding is offered over it, and no worker touches it.
    assert with_cover_check(editions.config, editions.id, None)[1]["added_covers"] is None
    assert editions.run("select library.cover_is_chosen(metadata) as chosen from library.local_albums where id = %s", editions.id) == [{"chosen": True}]
    assert editions.run("select state from library.album_cover_states where album_id = %s", editions.id) == [{"state": "chosen"}]


def test_an_artbox_gets_three_covers_at_most_as_files_of_the_folder_and_undo_leaves_the_albums_own_alone(editions):
    """Three other editions, each with artwork of its own. Two pictures are written beside the album's cover and the
    third stays out. Undo, saved as Cover Look Up saves it, leaves the one cover; the files stay, and none is added again."""
    from music_app.services.cover_judgment import read_picture
    from music_app.services.picture_signature import same_picture

    cover = editions.cover("amber", 700)
    editions.matched()
    editions.run("update library.album_cover_states set state = 'confirmed' where album_id = %s", editions.id)
    before = cover.read_bytes()
    others = [("blue", 2011), ("green", 2012), ("stripes", 2013)]
    editions.look(others=others)
    approve(editions)
    editions.look(Calls(ANSWER, ANSWER, ANSWER), others=others)

    row = editions.row()
    first, *added = [item["path"] for item in row["metadata"]["selected_covers"]]
    assert (first, added) == (str(cover), [str(editions.root / "cover-2.jpg"), str(editions.root / "cover-3.jpg")])
    assert row["cover_path"] == str(cover) and cover.read_bytes() == before
    assert sorted(name for name in editions.files() if name != "track.flac") == ["cover-2.jpg", "cover-3.jpg", "cover.jpg"]

    def edition_of(path):
        with open(path, "rb") as file:
            signature = read_picture(file.read())[0]
        return [kind for kind, _year in others if same_picture(signature, read_picture(picture(kind))[0])]
    written = [edition_of(path) for path in added]
    assert all(len(kinds) == 1 for kinds in written) and written[0] != written[1]
    assert editions.edition_state()["state"] == "added"

    own = row["metadata"]["selected_covers"][0]
    shown = with_cover_check(editions.config, editions.id, None)[1]
    assert (shown["added_covers"], shown["kept_selection_id"]) == (2, own["selection_id"])
    files = editions.files()
    persist_ordered_cover_selection_for_config(
        editions.config, track_paths={str(editions.root / "track.flac")}, album_root=editions.root, expected_album_id=editions.id,
        expected_revision=row["metadata"]["selected_covers_revision"], mutation_id=str(uuid4()),
        references=[{"selection_id": own["selection_id"]}])

    row = editions.row()
    assert [item["path"] for item in row["metadata"]["selected_covers"]] == [str(cover)] == [row["cover_path"]]
    assert editions.files() == files and with_cover_check(editions.config, editions.id, None)[1]["added_covers"] is None
    calls = Calls(ANSWER, ANSWER, ANSWER)
    editions.look(calls, others=others, times=2)
    assert len(editions.row()["metadata"]["selected_covers"]) == 1 and calls.asked == [] and editions.files() == files


def test_an_album_whose_second_artbox_holds_several_covers_is_still_looked_at(editions):
    """Read as one value, two covers there made the album's own statement fail: it was never checked again."""
    editions.cover("amber", 700)
    editions.matched()
    for position, kind in enumerate(("stripes", "green"), 1):
        other = editions.root / f"back-{position}.jpg"
        other.write_bytes(picture(kind, 700))
        editions.run("insert into library.local_album_additional_artworks (album_id, slot, position, source_kind, cover_path)"
                     " values (%s, 1, %s, 'local', %s)", editions.id, position, str(other))
    editions.look(kind="stripes")
    assert editions.edition_state()["state"] == "nothing_to_add"
    assert with_cover_check(editions.config, editions.id, None)[1] is not None


def test_added_covers_and_the_note_of_them_are_saved_together_or_not_at_all(editions, monkeypatch):
    """Noted after the save, a stop between the two left an album with added covers and no Undo."""
    cover = editions.cover("amber", 700)
    editions.matched()
    editions.look()
    approve(editions)

    def stopped(*_album, **_how):
        raise RuntimeError("The program stops here.")
    with monkeypatch.context() as stop:
        stop.setattr(EditionCoverPostgresRepository, "mark_added", staticmethod(stopped))
        try:
            editions.look(Calls(ANSWER))
        except RuntimeError:
            pass
    row = editions.row()
    assert "selected_covers" not in row["metadata"] and row["cover_path"] == str(cover) and not (editions.root / "cover-2.jpg").exists()
    assert with_cover_check(editions.config, editions.id, None)[1]["added_covers"] is None

    editions.run("update library.album_edition_checks set state = 'waiting', next_attempt_at = now(), lease_owner = null,"
                 " lease_expires_at = null where album_id = %s", editions.id)
    editions.look(Calls(ANSWER))
    own, added = editions.row()["metadata"]["selected_covers"]
    shown = with_cover_check(editions.config, editions.id, None)[1]
    assert (own["path"], added["path"]) == (str(cover), str(editions.root / "cover-2.jpg"))
    assert (shown["added_covers"], shown["kept_selection_id"]) == (1, own["selection_id"])


def test_for_a_cover_the_app_picked_an_older_edition_comes_first(editions):
    cover = editions.cover("amber", 700, cover_selection_origin="automatic")
    editions.matched()
    editions.run("update library.album_cover_states set state = 'confirmed' where album_id = %s", editions.id)
    editions.run("""insert into library.album_edition_pictures (library_id, album_key, url, thumbnail_url, source, found_by, year, album_url, signature)
        select %s, %s, 'https://images.example/own.jpg', 'https://images.example/own.jpg', 'cover_art_archive', release_group_mbid::text, 2001,
               'https://musicbrainz.org/release/x', %s from library.local_album_musicbrainz_releases where album_key = %s""",
                 editions.library_id, editions.key, _signature("amber"), editions.key)
    editions.look(year=1993)
    approve(editions)
    editions.look(Calls(ANSWER), year=1993)
    first, second = editions.row()["metadata"]["selected_covers"]
    assert second["path"] == str(cover) and first["path"] != str(cover) and editions.row()["cover_path"] == first["path"]


def _signature(kind):
    from music_app.services.cover_judgment import read_picture

    return read_picture(art(kind))[0]


@pytest.mark.parametrize("moment", ("before", "while it is asked"))
def test_a_cover_the_user_chose_is_never_touched(editions, moment):
    editions.cover("amber", 700)
    editions.matched()

    def choose():
        editions.cover("amber", 700, cover_selection_origin="user", cover_selection_provenance="explicit")
    if moment == "before":
        choose()
        assert editions.look() == [True]
    else:
        editions.look()
        approve(editions)
        calls = Calls(ANSWER)
        ask = calls.ask_providers
        calls.ask_providers = lambda request: (choose(), ask(request))[1]
        editions.look(calls)
    row = editions.row()
    assert "selected_covers" not in row["metadata"] and set(editions.files()) == {"cover.jpg", "track.flac"} & set(editions.files())
    assert row["metadata"]["cover_selection_provenance"] == "explicit"


def test_one_taken_out_is_not_added_again_when_the_album_is_matched_anew(editions):
    editions.cover("amber", 700)
    editions.matched()
    editions.look()
    approve(editions)
    editions.look(Calls(ANSWER))
    editions.run("update library.local_albums set metadata = metadata - 'selected_covers' where id = %s", editions.id)
    editions.run("select library.wait_for_edition_covers(%s, array[%s])", editions.library_id, editions.key)
    assert editions.edition_state()["state"] == "waiting"
    assert editions.look(times=2) == [True, False] and editions.edition_state()["state"] == "nothing_to_add"


def test_a_change_of_the_match_while_an_album_is_looked_at_brings_it_back(editions):
    editions.cover("amber", 700)
    editions.matched()
    repository = EditionCoverPostgresRepository(editions.config)
    now = datetime.now(timezone.utc) + timedelta(seconds=5)
    entry = repository.claim(worker_id="w", now=now, judging=False)
    assert repository.claim(worker_id="other", now=now, judging=False) is None
    editions.run("select library.wait_for_edition_covers(%s, array[%s])", editions.library_id, editions.key)
    repository.put_back(entry, at=now, now=now, by_id_done=True)
    assert editions.edition_state()["pictures_done"] is False and editions.edition_state()["lease_owner"] is None


@pytest.mark.parametrize("verdict", [TWO_COVERS, OTHER_RELEASE])
def test_answers_about_two_pictures_that_were_brought_in_are_not_asked_for_again(editions, verdict):
    cover = editions.cover("amber", 700)
    editions.matched()
    editions.look()
    approve(editions)
    names = AlbumNames.of(editions.repository.album(editions.id))
    other = editions.run("select signature from library.album_edition_pictures where url = %s", URL)[0]["signature"]
    line = {"kind": "pair", "album_key": editions.key, "first_signature": _signature("amber"), "second_signature": other,
            "names_signature": names.signature, "same_album": names.same_album,
            "verdict": verdict, "original": None, "cleaner": None, "paper_strip": None, "reason": "The artwork differs.", "second_opinion_due": False, "question_version": 3,
            "provider": "claude", "model": "m", "judged_at": "2026-01-02T03:04:05+00:00"}
    brought_in = [line, {**line, "album_key": "no such album"}]
    assert [import_cover_answers(editions.config, editions.library_id, brought_in) for _ in range(2)] == [1, 0]
    # A first doubt gives way to the final answer, and a final one stays.
    editions.run("update library.album_cover_pair_verdicts set second_opinion_due = true")
    assert [import_cover_answers(editions.config, editions.library_id, [line]) for _ in range(2)] == [1, 0]
    # Of two final answers the one to the newer wording wins, whichever comes first; a file from before versions replaces none.
    older = {**line, "question_version": 1, "verdict": ONE_COVER}
    unmarked = {name: value for name, value in older.items() if name != "question_version"}
    assert [import_cover_answers(editions.config, editions.library_id, [one]) for one in (older, unmarked)] == [0, 0]
    editions.run("update library.album_cover_pair_verdicts set question_version = 1")
    doubt = {**line, "second_opinion_due": True}
    assert [import_cover_answers(editions.config, editions.library_id, [one]) for one in (doubt, line, older)] == [0, 1, 0]
    editions.run("update library.album_cover_pair_verdicts set second_opinion_due = true")
    assert [import_cover_answers(editions.config, editions.library_id, [one]) for one in (older, line)] == [0, 1]
    editions.run("update library.album_cover_pair_verdicts set names_signature = md5('x'), same_album = md5('x')")
    foreign = {**line, **dict.fromkeys(("names_signature", "same_album"), hashlib.md5(b"y").hexdigest())}
    assert [import_cover_answers(editions.config, editions.library_id, [one]) for one in (foreign, line, foreign)] == [0, 1, 0]
    (exported,), _last = export_cover_answers(editions.config, editions.library_id, "pair")
    assert {**exported, "judged_at": None} == {**line, "judged_at": None}
    calls = Calls()
    editions.look(calls)
    # Another cover goes behind the shown one; the cover of another release adds none.
    covers = [item["path"] for item in editions.row()["metadata"].get("selected_covers", [])]
    assert calls.asked == [] and (covers[0] == str(cover) and len(covers) == 2 if verdict == TWO_COVERS else covers == [])


def _suggested(editions):
    rows = editions.run("select candidates, automatic_improvement_candidate_id as suggested from"  # None until a cover is suggested.
                        " library.local_album_cover_candidate_snapshots where album_id = %s", editions.id)
    return next((cover["url"] for row in rows for cover in row["candidates"] if cover["id"] == row["suggested"]), None)


@pytest.mark.parametrize(("state", "doubted"), [("not_checked", True), ("confirmed", False)])
def test_a_cover_that_may_be_another_releases_is_doubted_without_a_label_unless_it_was_confirmed(editions, state, doubted):
    from tests.py.test_musicbrainz_release_identity_postgres import _album_labels
    cover = editions.cover("amber", 700)
    editions.matched()
    editions.look()
    approve(editions)
    editions.run("update library.album_cover_states set state = %s where album_id = %s", state, editions.id)
    editions.run("delete from library.problematic_index_dirty_albums where album_id = %s", editions.id)
    before = cover.read_bytes()
    editions.look(Calls({**ANSWER, "verdict": OTHER_RELEASE}, {**ANSWER, "verdict": OTHER_RELEASE}))
    with _open(editions.setup_url, "edition-label", dictionaries=True) as connection:
        try:
            told = _album_labels(connection, editions.library_id, editions.id)
        except KeyError:
            told = {"labels": []}
    assert "Cover may be wrong" not in told["labels"] and editions.state_of()["state"] == ("not_sure" if doubted else state)
    marked = editions.run("select 1 from library.problematic_index_dirty_albums where album_id = %s", editions.id)
    # Only a cover found wrong lists a label, so a doubt marks nothing.
    assert not marked and not told.get("cover_doubt")
    assert _suggested(editions) == (URL if doubted else None)
    assert cover.read_bytes() == before and "selected_covers" not in editions.row()["metadata"]


def test_a_clean_copy_of_a_marked_cover_is_listed_and_suggested_and_the_file_stays(editions):
    cover = editions.cover("amber", 700)
    editions.matched()
    editions.look()
    approve(editions)
    editions.run("update library.album_cover_states set state = 'confirmed' where album_id = %s", editions.id)
    album = editions.repository.album(editions.id)
    editions.run("insert into library.album_cover_verdicts (library_id, album_key, signature, names_signature, verdict, reason, marked,"
                 " provider, model, judged_at) values (%s, %s, %s, %s, 'right', 'It names both.', true, 'claude', 'm', now())",
                 editions.library_id, editions.key, _signature("amber"), AlbumNames.of(album).signature)
    before = cover.read_bytes()
    editions.look(Calls({**ANSWER, "verdict": ONE_COVER, "cleaner": "second"}))
    assert _suggested(editions) == URL and editions.edition_state()["state"] == "nothing_to_add"
    assert cover.read_bytes() == before and editions.state_of()["state"] == "confirmed"


def test_matching_uses_discogs_while_one_of_its_jobs_is_queued_or_runs(editions):
    repository = EditionCoverPostgresRepository(editions.config)
    album = {"library_id": editions.library_id}
    editions.run("""insert into ops.metadata_enrichment_jobs (library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at)
        values (%s, %s, 'album', 'discogs_album_editions', 'test', 'queued', now())""", editions.library_id, editions.id)
    assert repository.discogs_is_matching(album) is True
    editions.run("update ops.metadata_enrichment_jobs set state = 'retry_wait' where local_album_id = %s", editions.id)
    assert repository.discogs_is_matching(album) is False


def test_a_doubt_is_kept_with_what_is_still_to_be_asked(editions):
    editions.cover("amber", 700)
    editions.matched()
    editions.look()
    approve(editions)
    editions.look(Calls({**ANSWER, "verdict": NOT_SURE}, ResearchStopped()))
    pairs = "select verdict, second_opinion_due from library.album_cover_pair_verdicts"
    assert editions.run(pairs) == [{"verdict": "not_sure", "second_opinion_due": True}]
    editions.look(Calls(ANSWER))
    assert editions.run(pairs) == [{"verdict": "two_covers", "second_opinion_due": False}] and editions.edition_state()["state"] == "added"


def test_each_kind_of_paid_work_has_its_own_approval_and_limit(editions):
    ledger = ApprovedCoverLedger(editions.config, scope=EDITION_COVERS)
    key, now = ResearchKey("claude", 1, "k"), datetime.now(timezone.utc)

    def hold(amount):
        return ledger.hold(key, task="edition_pair", model="claude-haiku-5-5", amount=Decimal(amount), now=now)
    # The approval of cover checks (the fixture's) lets nothing of this through.
    with pytest.raises(ResearchStopped):
        hold("0.01")
    approve_edition_covers(editions.config, albums=1, cost_limit_usd=Decimal(1))
    held = hold("0.6")
    with pytest.raises(TryLater):
        hold("0.6")  # The running one may cost less than it holds.
    assert edition_cover_settings(editions.config)["enabled"]
    ledger.settle(held, cost=Decimal("0.6"), now=now)
    with pytest.raises(ResearchStopped):
        hold("0.6")
    settings = edition_cover_settings(editions.config)
    assert (settings["enabled"], settings["approval"]["used_up"], settings["approval"]["spent_usd"]) == (False, "cost", 0.6)
    assert editions.run("select enabled from app.cover_check_settings") == [{"enabled": True}]
    approve_edition_covers(editions.config, albums=1, cost_limit_usd=Decimal(1))
    stop_edition_covers(editions.config)
    assert edition_cover_settings(editions.config)["enabled"] is False


def test_the_queue_is_read_through_its_index(editions):
    with _open(editions.setup_url, "edition-plan", dictionaries=True) as connection:
        connection.execute("set enable_seqscan = off")
        plan = "\n".join(str(row) for row in connection.execute(
            "explain select pictures_done, count(*), sum(open_pictures) from library.album_edition_checks where state = 'waiting' group by 1"))
    assert "album_edition_checks_due_idx" in plan
