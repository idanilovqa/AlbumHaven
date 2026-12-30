"""The cover check on real isolated PostgreSQL with real files: the state's triggers, both writers, and above all that
a cover the library owner chose is never changed. No provider is asked: the answers are the test's own."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from music_app.services.album_cover_candidate_snapshots_postgres import AlbumCoverCandidateSnapshotRepository
from music_app.services.album_research_calls import NoAnswer, ResearchCalls
from music_app.services.album_research_keys import TokenUse, cost_usd
from music_app.services.album_research_providers import ANSWERED, PAUSED, ResearchStopped
from music_app.services.ai_runs import AiRuns, NotApproved
from music_app.services.cache import persist_ordered_cover_selection_for_config
from music_app.services.cover_check_approval import COVER_CHECKS, EDITION_COVERS, ApprovedCoverLedger
from music_app.services.cover_judgment import (
    CONFIRMED, FIRST_MODEL, NOT_FOUND, NOT_SURE, RIGHT, WRONG, AlbumNames, Outcome, PairVerdict, Verdict, check_request,
    check_verdict, covers_are_judged, covers_are_looked_at, read_picture)
from music_app.services.cover_judgment_apply import CoverWriter
from music_app.services.cover_findings_postgres import FINDINGS, export_cover_findings, import_cover_findings
from music_app.services.cover_judgment_postgres import (
    CoverJudgmentPostgresRepository, approve_cover_checks, ask_for_cover_check, cover_check_settings, cover_is_left_to_check,
    export_cover_answers, import_cover_answers, matched_cover_facts, open_cover_searches_page, queue_existing_cover_checks, stop_cover_checks,
    with_cover_check)
from music_app.services.cover_judgment_cost import ExistingCovers
from music_app.services.cover_judgment_processor import CoverJudgmentProcessor
from music_app.services.cover_known_album import KnownAlbum, known_album
from music_app.services.cover_web_pages import search_signature
from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services.musicbrainz_correction_display import corrected_names
from tests.py.album_research_fakes import FakeNotices, reply
from tests.py.test_cover_judgment import (
    ANOTHERS, BAD, FOUND, FRONT, GROUP, KEY, NOTHING_USABLE, OWN_FROM_FOLDER, OWN_FROM_RELEASE, REISSUE, RELEASE, SHOWS_IT, SILENT, TAPE, TAPE_FRONT, TWO_DATED, Calls, art,
    candidate, said)
from tests.py.test_cover_paper_strip import STRIP, WITHOUT, strip
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_ordered_cover_save_postgres import _album_id, _open
from tests.py.test_paid_cover_questions import REQUESTS

TITLE = "Amber Cedar"


@pytest.fixture
def library(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    entry = fixture.entry(f"Owner/{TITLE}/track.flac", album=TITLE)
    fixture.seed(entry)
    album_id = _album_id(fixture.setup_url, TITLE)
    root = Path(entry["path"]).parent
    config = {**fixture.config, **KEY, "_library_root_paths_snapshot": (Path(fixture.roots[0]["path"]),),
              "IMAGE_EXTENSIONS": {".jpg", ".png"}}

    def run(sql, *params):
        with _open(fixture.setup_url, "cover-check-observer", dictionaries=True) as connection:
            cursor = connection.execute(sql, params)
            return cursor.fetchall() if cursor.description else []

    AiRuns(config).switch(True)
    approve_cover_checks(config, albums=50, cost_limit_usd=50)
    key = run("select album_key from library.local_albums where id = %s", album_id)[0]["album_key"]
    library_id = run("select library_id from library.local_albums where id = %s", album_id)[0]["library_id"]
    state = {"file_cache": {entry["path"]: dict(entry)}, "scan_generation": 0}

    def cover(kind=None, edge=700, name="cover.jpg", **metadata):
        """``automatic``: with the proof the app's own writer leaves; anything else came with the album."""
        path = root / name if kind else None
        if path:
            path.write_bytes(art(kind, edge))
            revision = hashlib.sha256(path.read_bytes()).hexdigest()
            metadata = {"local_cover_width": edge, "local_cover_height": edge, "cover_revision": revision, **metadata}
            if metadata.get("cover_selection_origin") == "automatic":
                metadata["cover_automatic_write"] = {"album_id": album_id, "revision": revision, "id": "0"}
        run("update library.local_albums set cover_path = %s, metadata = metadata || %s::jsonb where id = %s",
            str(path) if path else None, json.dumps(metadata), album_id)
        return path

    def found(*covers):
        run("""insert into library.local_album_cover_candidate_snapshots (album_id, search_generation, search_kind, status, revision,
               candidates) values (%s, gen_random_uuid(), 'automatic', 'running', 1, '[]') on conflict (album_id) do nothing""", album_id)
        run("update library.local_album_cover_candidate_snapshots set candidates = %s::jsonb, status = 'completed', finished_at = now()"
            " where album_id = %s", json.dumps(list(covers)), album_id)

    def matched(tier=None):
        run("insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
            " values (%s, %s, '1993', now()) on conflict do nothing", GROUP, TITLE)
        run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, refreshed_at)"
            " values (%s, %s, %s, '1993', now()) on conflict do nothing", RELEASE, GROUP, TITLE)
        run("""insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_mbid, release_group_mbid,
               decision_source, matcher_version, observed_at, certainty_tier, uncertain_evidence)
               values (%s, %s, 'release', %s, %s, 'automatic', 1, now(), %s, case when %s::text is not null then array['lengths'] end)
               on conflict (library_id, album_key) do update
               set state = excluded.state, diagnostic = null, release_mbid = excluded.release_mbid, release_group_mbid = excluded.release_group_mbid,
                   certainty_tier = excluded.certainty_tier, uncertain_evidence = excluded.uncertain_evidence""",
            library_id, key, RELEASE, GROUP, tier, tier)

    def undecided():
        run("delete from library.local_album_musicbrainz_releases where library_id = %s and album_key = %s", library_id, key)

    # Matching decided this album, and found nothing: covers are looked for only after it has.
    run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic, matcher_version, observed_at)"
        " values (%s, %s, 'unresolved', 'no_title_match', 1, now())", library_id, key)

    repository = CoverJudgmentPostgresRepository(config)

    def check(calls=None, *, web=None, times=1, read_page=lambda *_a: None, fronts_read=True, **parts):
        if fronts_read:  # As the look at the album's editions leaves it, which finds no main cover here.
            run("update library.album_edition_checks checks set main_looked_for = decision.release_group_mbid::text"
                " from library.local_album_musicbrainz_releases decision where decision.library_id = %s and decision.album_key = %s"
                " and checks.album_id = %s and checks.state = 'waiting' and checks.main_looked_for is null", library_id, key, album_id)
        # Entries queued by this transaction's clock are due a moment later.
        processor = CoverJudgmentProcessor(
            repository=repository, writer=CoverWriter(config, state), calls=calls, **parts,
            read_fronts=lambda entity, mbid: [{"url": FRONT, "thumbnail_url": FRONT}] if entity == "release" else [],
            read_groups=lambda *_names: [], download=(web or {}).get, read_page=read_page, now=lambda: datetime.now(timezone.utc) + timedelta(seconds=5))
        return [processor.process_next(worker_id="w") for _ in range(times)]

    def files():
        return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in root.iterdir()}

    def row():
        return run("select cover_path, metadata from library.local_albums where id = %s", album_id)[0]

    return SimpleNamespace(run=run, cover=cover, found=found, matched=matched, undecided=undecided, check=check, files=files, row=row, root=root, key=key,
                           id=album_id, library_id=library_id, config=config, state=state, repository=repository, setup_url=fixture.setup_url, track=entry["path"],
                           state_of=lambda: run("select state, priority, by_id_done, reason, nothing_against, lease_owner from library.album_cover_states"
                                                " where album_id = %s", album_id)[0])


def test_an_album_without_a_cover_gets_its_releases_own_as_an_automatic_one(library):
    library.matched()
    assert (library.state_of()["state"], library.state_of()["priority"], library.state_of()["by_id_done"]) == ("waiting", 1, False)

    assert library.check(web={FRONT: art("amber")})[0]["processed"]

    row = library.row()
    assert row["cover_path"] == str(library.root / "cover.jpg") and "cover.jpg" in library.files()
    assert row["metadata"]["cover_selection_origin"] == "automatic" and row["metadata"].get("cover_selection_provenance") != "explicit"
    assert library.state["file_cache"][library.track]["cover_path"] == row["cover_path"]
    assert library.state["file_cache"][library.track]["cover_selection_origin"] == "automatic"
    listed = library.run("select candidates from library.local_album_cover_candidate_snapshots where album_id = %s", library.id)
    assert [cover["source"] for cover in listed[0]["candidates"]] == ["cover_art_archive"]
    # A certain release's own cover needs no judgment.
    assert library.state_of()["state"] == CONFIRMED and library.state_of()["lease_owner"] is None


def test_a_certain_releases_front_settles_the_album_without_a_question_and_can_be_undone_as_no_cover(library):
    library.matched()
    calls = Calls()
    library.check(calls, web={FRONT: art("amber")}, times=2)

    state = library.state_of()
    assert library.row()["cover_path"] == str(library.root / "cover.jpg") and calls.asked == []
    assert (state["state"], state["lease_owner"]) == (CONFIRMED, None)
    assert with_cover_check(library.config, library.id, None)[1]["put_in"] is True

    # Undo saves the choice of no cover, over an album without a recorded one.
    persist_ordered_cover_selection_for_config(
        library.config, track_paths={library.track}, album_root=library.root, expected_album_id=library.id, expected_revision=0,
        mutation_id=str(uuid4()), references=[])

    assert library.row()["cover_path"] is None and library.state_of()["state"] == "chosen"
    assert not library.check(calls, web={FRONT: art("amber")})[0]["processed"] and library.row()["cover_path"] is None


def test_a_services_larger_copy_of_the_releases_front_is_the_file_written_and_undo_leaves_the_folder_as_it_is(library):
    """An album without a cover in a folder of its own. Its release's front says which picture; the file written is the
    larger copy of that picture a music service has. Undo leaves the album without a cover, and nothing is put in again."""
    from PIL import Image

    from music_app.services.cover_provider_candidates import CoverCandidate
    from music_app.services.local_cover_provenance import load_local_cover_sources
    from music_app.services.picture_signature import same_picture

    large = "https://images.example/large.jpg"
    library.matched()
    calls, searched = Calls(), []

    def find_copy(_album, signature):
        searched.append(signature)
        return CoverCandidate("deezer", large, width=3000, height=3000)
    web = {FRONT: art("amber"), large: art("amber", 3000)}
    library.check(calls, web=web, times=2, find_copy=find_copy)

    cover = library.root / "cover.jpg"
    with Image.open(cover) as written:
        assert written.size == (3000, 3000)
    assert same_picture(read_picture(cover.read_bytes())[0], read_picture(art("amber"))[0])
    row = library.row()
    assert row["cover_path"] == str(cover) and row["metadata"]["cover_selection_origin"] == "automatic"
    assert load_local_cover_sources(library.config, library_id=library.library_id, paths=[str(cover)])[str(cover)]["source"] == "deezer"
    assert (library.state_of()["state"], calls.asked, len(searched)) == (CONFIRMED, [], 1)
    shown = with_cover_check(library.config, library.id, None)[1]
    assert shown["put_in"] is True and shown["reason"] == "Put in this album's own cover."

    files = library.files()
    persist_ordered_cover_selection_for_config(
        library.config, track_paths={library.track}, album_root=library.root, expected_album_id=library.id, expected_revision=0,
        mutation_id=str(uuid4()), references=[])

    assert library.row()["cover_path"] is None and library.state_of()["state"] == "chosen" and library.files() == files
    assert not library.check(calls, web=web, find_copy=find_copy)[0]["processed"]
    assert library.row()["cover_path"] is None and library.files() == files and len(searched) == 1


def test_the_album_is_read_with_its_tracks_corrected_titles_first(library):
    library.run("update library.local_tracks set corrected_title = 'Amber Dawn', duration_seconds = 201 where album_id = %s", library.id)
    tracks = library.repository.album(library.id)["tracks"]
    assert [(track["title"], track["duration_seconds"], track["image"]) for track in tracks] == [("Amber Dawn", 201, False)]
    assert AlbumNames.of(library.repository.album(library.id)).first_tracks == ("Amber Dawn",)


def test_the_search_by_name_knows_the_matched_release_its_artist_and_the_songs(library):
    library.run("update library.local_tracks set corrected_title = 'Amber Dawn', duration_seconds = 201 where album_id = %s", library.id)
    unmatched = known_album(library.config, [library.track])
    assert (unmatched.release_mbid, unmatched.artist_mbids, unmatched.pages) == (None, (), ())
    assert [(song["title"], song["duration_seconds"]) for song in unmatched.songs] == [("Amber Dawn", 201)]

    library.matched()
    artist = "7e84f845-ac16-41fe-9ff8-df12eb32af55"
    library.run("update integration.musicbrainz_releases set artist_credit = %s::jsonb where mbid = %s",
                json.dumps([{"name": "Owner", "artist_mbid": artist}]), RELEASE)
    known = known_album(library.config, [library.track])

    assert (known.release_mbid, known.release_group_mbid, known.artist_mbids) == (RELEASE, GROUP, (artist,))
    assert known_album(library.config, []) is None and known_album(library.config, ["/elsewhere/none.flac"]) is None
    assert not known.songs_tell and isinstance(known, KnownAlbum)


def test_an_album_waits_for_matching_to_decide_it_and_its_first_decision_brings_it_at_once(library):
    library.undecided()
    calls = Calls()
    assert library.check(calls, web={FRONT: art("amber")}, times=2)[1]["processed"] is False
    assert calls.asked == [] and library.state_of()["state"] == "waiting" and library.row()["cover_path"] is None

    library.matched()
    library.check(web={FRONT: art("amber")})
    assert library.row()["cover_path"] == str(library.root / "cover.jpg")


def test_existing_covers_wait_for_a_look_only_when_an_administrator_starts_it_and_a_wrong_one_gives_way(library):
    library.cover("blue", 600)
    library.matched()
    old = library.files()["cover.jpg"]
    assert library.state_of()["state"] == "not_checked" and cover_check_settings(library.config)["existing"].albums == 0

    assert queue_existing_cover_checks(library.config) == 1 and queue_existing_cover_checks(library.config) == 0
    state = library.state_of()
    assert (state["state"], state["priority"]) == ("waiting", 3) and cover_check_settings(library.config)["existing"].albums == 1
    # A change around the album leaves it waiting for that look.
    library.found(candidate(FOUND))
    assert library.state_of()["priority"] == 3
    calls = Calls(BAD)
    library.check(calls, web={FRONT: art("amber"), FOUND: art("amber")}, times=3)

    state = library.state_of()
    # Its release's own cover needs no question; the old file is kept, and Undo is given its reference.
    assert state["state"] == CONFIRMED and state["reason"].startswith("It is the cover") and len(calls.asked) == 1
    kept = library.root / "cover-existing-1.jpg"
    assert library.files()["cover-existing-1.jpg"] == old != library.files()["cover.jpg"]
    assert library.row()["metadata"]["cover_selection_origin"] == "automatic"
    check = with_cover_check(library.config, library.id, None)[1]
    assert (check["put_in"], check["candidate_cover_path"], check["looks_wrong"]) == (True, str(kept), None)
    # It is the app's now, so nothing is left for another run of the check.
    assert queue_existing_cover_checks(library.config) == 0


@pytest.mark.parametrize("matched", [True, False])
def test_the_estimate_counts_what_is_known_of_existing_covers_and_forgets_it_with_the_cover(library, matched):
    def counted():
        return cover_check_settings(library.config)["existing"]
    library.cover("blue", 600)
    if matched:
        library.matched()
    queue_existing_cover_checks(library.config)
    assert counted() == ExistingCovers(albums=1, unread=1, unjudged=1, unjudged_unproven=1)
    web = {FRONT: art("amber")}
    library.check(Calls(), web=web)
    assert counted() == ExistingCovers(albums=1, unjudged=1, unjudged_unproven=not matched)
    # Its answer is there, and its replacement is still to come.
    library.run("update library.album_cover_states set shown_cover_said = 'wrong' where album_id = %s", library.id)
    assert counted() == ExistingCovers(albums=1, wrong=1, wrong_unproven=not matched, answered=1, answered_wrong=1)
    # Another cover, which nothing was said about.
    library.cover("green", 600)
    assert counted().albums == 0 and queue_existing_cover_checks(library.config) == 1
    assert counted().unread == counted().unjudged == 1
    library.check(Calls(), web=web)
    assert counted() == ExistingCovers(albums=1, unjudged=1, unjudged_unproven=not matched)


def test_a_replaced_cover_still_counts_as_one_found_wrong(library):
    library.cover("blue", 600)
    library.matched()
    queue_existing_cover_checks(library.config)
    library.check(Calls(BAD), web={FRONT: art("amber")}, times=2)
    assert library.state_of()["state"] == CONFIRMED
    assert cover_check_settings(library.config)["existing"] == ExistingCovers(answered=1, answered_wrong=1)


def _chosen(library, *kinds):
    """The user's own choice of a cover file, as Cover Look Up saves it."""
    paths = [str(library.root / name) for name in kinds]
    persist_ordered_cover_selection_for_config(
        library.config, track_paths={library.track}, album_root=library.root, expected_album_id=library.id,
        expected_revision=int(library.row()["metadata"].get("selected_covers_revision") or 0), mutation_id=str(uuid4()),
        references=[{"kind": "local", "path": path} for path in paths])


def test_an_undone_replacement_is_the_users_choice_and_never_replaced_or_told_again(library):
    library.cover("blue", 600)
    library.matched()
    queue_existing_cover_checks(library.config)
    notices = []
    tell = lambda _album, cover, **_said: notices.append(cover["id"])  # noqa: E731
    library.check(Calls(BAD), web={FRONT: art("amber")}, times=2, tell=tell)
    _chosen(library, "cover-existing-1.jpg")
    before = library.row(), library.files()
    assert library.state_of()["state"] == "chosen"
    assert with_cover_check(library.config, library.id, None)[1]["candidate_cover_path"] is None

    assert queue_existing_cover_checks(library.config) == 1
    library.check(Calls(), web={FRONT: art("amber")}, times=2, tell=tell)
    assert (library.row(), library.files()) == before and notices == [] and library.state_of()["state"] == "chosen"


def test_a_cover_the_paid_look_calls_wrong_gives_way_by_itself_and_is_recorded_with_undo(library):
    from music_app.services.cover_changes import last_cover_change

    library.cover("blue", 600)
    library.matched()
    queue_existing_cover_checks(library.config)
    old = library.files()["cover.jpg"]
    library.check(Calls(BAD), web={FRONT: art("amber")}, times=2)

    assert library.files()["cover-existing-1.jpg"] == old != library.files()["cover.jpg"] and library.state_of()["state"] == CONFIRMED
    change = last_cover_change(library.config, library.id)
    assert (change["kind"], change["reason"], change["can_undo"], change["ended_as"]) == (
        "wrong_by_answer", "Replaced a cover that looked wrong. It says so.", True, None)
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] and (told["can_undo"], told["undo_until"]) == (True, change["undo_until"])
    # What the model saw is kept with the answer: that is what lets it change a cover.
    assert library.run("select seen is not null as seen, reread_at from library.album_cover_verdicts where verdict = 'wrong'") == [
        {"seen": True, "reread_at": None}]
    _chosen(library, "cover-existing-1.jpg")
    assert last_cover_change(library.config, library.id)["ended_as"] == "undone"


def test_with_automatic_cover_fixes_off_a_cover_the_paid_look_calls_wrong_stays_and_the_proven_one_is_suggested(library):
    library.cover("blue", 600)
    library.matched()
    _cover_fixes(library, "off")
    queue_existing_cover_checks(library.config)
    before = library.row(), library.files()

    library.check(Calls(BAD), web={FRONT: art("amber")}, times=2)

    told = with_cover_check(library.config, library.id, None)[1]
    assert (library.row(), library.files()) == before and not told["put_in"] and told["looks_wrong"] == "It says so."
    assert library.run("select count(*) as changes from library.album_cover_changes where album_id = %s", library.id) == [{"changes": 0}]


@pytest.mark.parametrize("name", ["folder.jpg", "cover.jpg"])
@pytest.mark.parametrize("origin", ["user", "automatic", None])
def test_a_wrong_cover_of_any_unproven_origin_is_replaced_and_its_file_kept(library, name, origin):
    library.cover("blue", 600, name=name, **({"cover_selection_origin": origin} if origin else {}))
    library.run("update library.album_cover_states set state = 'not_checked'")
    old = library.files()[name]
    library.matched()
    queue_existing_cover_checks(library.config)
    library.check(Calls(BAD), web={FRONT: art("amber")}, times=2)
    assert library.row()["cover_path"] == str(library.root / "cover.jpg") and old in library.files().values()
    kept = with_cover_check(library.config, library.id, None)[1]["candidate_cover_path"]
    assert hashlib.sha256(Path(kept).read_bytes()).hexdigest() == old


def test_a_wrong_cover_without_a_second_sign_keeps_its_file_and_another_is_suggested_also_by_the_stored_answer(library):
    library.cover("blue", 600)
    before = library.row()["cover_path"], library.files()
    library.matched()
    for calls in (Calls(said("wrong", release="another"), NOTHING_USABLE), Calls()):
        library.run("update library.album_cover_states set state = 'not_checked'")
        queue_existing_cover_checks(library.config)
        library.check(calls, web={FRONT: art("amber")}, times=2)
        assert (library.row()["cover_path"], library.files()) == before and library.state_of()["state"] == NOT_SURE
        assert with_cover_check(library.config, library.id, None)[1]["suggested_id"] == f"release:{RELEASE}"


def test_a_cover_both_looks_call_wrong_gives_way_by_itself_and_is_recorded_unless_the_user_chose_it(library):
    library.cover("blue", 600)
    before = library.files()
    library.matched()
    queue_existing_cover_checks(library.config)
    library.check(Calls(*[said("wrong", release="another")] * 2), web={FRONT: art("amber")}, times=2)
    assert library.state_of()["state"] == CONFIRMED and library.files()["cover-existing-1.jpg"] == before["cover.jpg"]
    assert library.run("select kind from library.album_cover_changes where album_id = %s", library.id) == [{"kind": "wrong_by_answer"}]
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] and told["can_undo"] is True


def test_nothing_is_replaced_or_told_by_a_stored_verdict_while_cover_checks_are_off(library):
    library.cover("blue", 600)
    before = library.row(), library.files()
    queue_existing_cover_checks(library.config)
    library.check(Calls(BAD), times=2)
    assert library.state_of()["state"] == NOT_SURE
    # Matched since, its release has a cover, and the verdict is known; the switch is off.
    library.matched()
    library.run("update library.album_cover_states set state = 'waiting', priority = 3, by_id_done = false, next_attempt_at = now()")
    stop_cover_checks(library.config)
    notices = []
    library.check(Calls(), web={FRONT: art("amber")}, times=3, tell=lambda *_what, **_more: notices.append(1))
    assert (library.row(), library.files()) == before and notices == [] and library.state_of()["state"] == "waiting"


def test_a_wrong_cover_is_left_when_another_one_was_put_in_its_place_while_it_was_judged(library):
    library.cover("blue", 600)
    library.matched()
    queue_existing_cover_checks(library.config)
    calls = Calls(BAD)
    ask = calls.ask_providers

    def ask_while_it_changes(request):
        (library.root / "cover.jpg").write_bytes(art("green", 650))
        return ask(request)
    calls.ask_providers = ask_while_it_changes
    library.check(calls, web={FRONT: art("amber")}, times=2)
    assert (library.root / "cover.jpg").read_bytes() == art("green", 650) and len(library.files()) == 2


def test_a_wrong_linked_cover_is_replaced_and_its_picture_kept_as_a_file(library):
    linked = "https://images.example/linked.jpg"
    library.cover(remote_cover_url=linked, remote_cover_source="deezer", cover_selection_origin="user")
    library.matched()
    assert queue_existing_cover_checks(library.config) == 1
    library.check(Calls(BAD), web={linked: art("blue"), FRONT: art("amber")}, times=2)
    row = library.row()
    assert row["cover_path"] == str(library.root / "cover.jpg") and not row["metadata"].get("remote_cover_url")
    kept = Path(with_cover_check(library.config, library.id, None)[1]["candidate_cover_path"])
    from music_app.services.picture_signature import same_picture

    assert kept.parent == library.root and same_picture(read_picture(kept.read_bytes())[0], read_picture(art("blue"))[0])
    assert library.run("select source from library.local_cover_provenance where path = %s", str(kept)) == [{"source": "deezer"}]


def test_a_wrong_linked_cover_is_left_when_the_album_shows_another_link_by_the_time_it_is_replaced(library):
    linked, other = "https://images.example/linked.jpg", "https://images.example/other.jpg"
    library.cover(remote_cover_url=linked, remote_cover_source="deezer", cover_selection_origin="user")
    library.matched()
    assert queue_existing_cover_checks(library.config) == 1
    calls = Calls(BAD)
    ask = calls.ask_providers

    def ask_while_it_changes(request):
        library.cover(remote_cover_url=other)
        return ask(request)
    calls.ask_providers = ask_while_it_changes
    library.check(calls, web={linked: art("blue"), FRONT: art("amber")}, times=2)
    assert library.row()["cover_path"] is None and library.row()["metadata"]["remote_cover_url"] == other
    assert calls.asked and library.files().keys() == {"track.flac"}


def test_a_chosen_cover_found_wrong_stays_and_its_suggestion_comes_with_one_entry_that_opens_it(library):
    from music_app.services.cover_lookup_notifications import (
        delete_cover_lookup_notifications, load_cover_lookup_notification_summary_page, load_cover_lookup_notifications)
    from music_app.services.cover_suggestion_notice import WRONG_COVER, tell_of_suggestion

    tell = partial(tell_of_suggestion, library.config)
    library.cover("green", 600)
    _chosen(library, "cover.jpg")
    library.matched()
    before = library.row(), library.files()
    assert queue_existing_cover_checks(library.config) == 1
    # A change around the album does not take its look away.
    library.run("update library.local_albums set corrected_release_year = 1994 where id = %s", library.id)
    assert library.state_of()["state"] == "waiting"
    library.check(Calls(BAD), web={FRONT: art("amber")}, times=2, tell=tell)

    assert (library.row()["cover_path"], library.row()["metadata"], library.files()) == (before[0]["cover_path"], before[0]["metadata"], before[1])
    assert library.state_of()["state"] == "chosen"
    own = f"release:{RELEASE}"
    check = with_cover_check(library.config, library.id, None)[1]
    assert (check["suggested_id"], check["looks_wrong"], check["put_in"]) == (own, "It says so.", False)
    entry, = load_cover_lookup_notifications(library.config)
    generation = library.run("select search_generation from library.local_album_cover_candidate_snapshots")[0]["search_generation"]
    assert (entry["result_kind"], entry["best_candidate_id"], entry["search_generation"]) == (WRONG_COVER, own, str(generation))
    assert not entry.get("candidate_updated_at")  # Cover Look Up opens on the album's whole list, not on this one cover.
    assert entry["track_paths"] == [library.track] and entry["album_payload"]["album_id"] == library.id
    listed, = load_cover_lookup_notification_summary_page(library.config, limit=10, cursor=None, active_only=False)["items"]
    assert (listed["result_kind"], listed["best_candidate"]["id"]) == (WRONG_COVER, own)
    assert listed["current_cover_preview_url"]  # The entry shows the cover that looks wrong.

    # Dismissed, it stays dismissed: another run has nothing to look at, and a look on request does not tell again.
    delete_cover_lookup_notifications(library.config, {entry["id"]})
    assert queue_existing_cover_checks(library.config) == 0
    assert ask_for_cover_check(library.config, library.id)
    library.check(Calls(said()), web={FRONT: art("amber")}, times=2, tell=tell)
    assert load_cover_lookup_notifications(library.config) == []

    # Another choice ends the suggestion.
    library.cover("blue", 700)
    check = with_cover_check(library.config, library.id, None)[1]
    assert (check["suggested_id"], check["looks_wrong"]) == (None, None)


def test_an_existing_cover_with_a_paper_strip_gives_way_to_the_same_artwork_and_undo_keeps_it_from_then_on(library):
    path = library.cover("amber", 600)
    path.write_bytes(strip(edge=600))
    library.cover_revision = library.files()["cover.jpg"]
    library.run("update library.local_albums set metadata = metadata || %s::jsonb where id = %s",
                json.dumps({"cover_revision": library.cover_revision}), library.id)
    library.found(candidate(FOUND))
    queue_existing_cover_checks(library.config)
    library.check(Calls(STRIP), web={FOUND: art("amber")}, times=2)
    assert library.files()["cover-existing-1.jpg"] == library.cover_revision != library.files()["cover.jpg"]
    state, check = library.state_of(), with_cover_check(library.config, library.id, None)[1]
    assert (state["state"], state["reason"], state["nothing_against"]) == (CONFIRMED, WITHOUT, False)
    assert (check["put_in"], check["candidate_cover_path"], check["looks_wrong"]) == (True, str(library.root / "cover-existing-1.jpg"), None)

    _chosen(library, "cover-existing-1.jpg")
    before = library.row(), library.files()
    queue_existing_cover_checks(library.config)
    library.check(Calls(), web={FOUND: art("amber")}, times=2)
    assert (library.row(), library.files()) == before and library.state_of()["state"] == "chosen"


def test_a_chosen_cover_with_a_paper_strip_stays_and_only_cover_look_up_marks_the_clean_one(library):
    from music_app.services.cover_lookup_notifications import load_cover_lookup_notifications

    library.cover("amber", 600).write_bytes(strip(edge=600))
    _chosen(library, "cover.jpg")
    library.found(candidate(FOUND))
    before = library.row(), library.files()
    queue_existing_cover_checks(library.config)
    library.run("delete from library.problematic_index_dirty_albums where album_id = %s", library.id)
    notices = []
    library.check(Calls(STRIP), web={FOUND: art("amber")}, times=2, tell=lambda *_what, **_more: notices.append(1))
    assert (library.row(), library.files()) == before and library.state_of()["state"] == "chosen"
    check = with_cover_check(library.config, library.id, None)[1]
    assert (check["suggested_id"], check["looks_wrong"], check["put_in"]) == (candidate(FOUND)["id"], None, False)
    assert notices == load_cover_lookup_notifications(library.config) == []
    assert library.run("select suggested_over from library.album_cover_states")[0]["suggested_over"] is None
    # Another choice ends it.
    library.cover("blue", 700)
    assert with_cover_check(library.config, library.id, None)[1]["suggested_id"] is None


def test_cover_look_up_lists_a_cover_with_a_paper_strip_after_the_same_artwork_without_it(library):
    urls = [f"https://images.example/{name}.jpg" for name in ("strip", "other", "clean", "last")]
    pictures = [strip(), art("blue"), art("amber"), art("green")]
    album = library.repository.album(library.id)
    for url, raw in zip(urls, pictures):
        signature, width, height = read_picture(raw)
        library.repository.save_picture(album, {"url": url, "source": "deezer", "by_id": None, "entity_id": None, "album_url": None,
                                                "width": width, "height": height, "signature": signature, "problem": None})

    def listed():
        shown = with_cover_check(library.config, library.id, {"candidates": [candidate(url) for url in urls]})[0]
        return [urls.index(cover["url"]) for cover in shown["candidates"]]
    assert listed() == [0, 1, 2, 3]
    library.repository.saw_a_strip(album, urls[:1])
    assert listed() == [1, 2, 0, 3]
    # Alone, or without its clean version, it keeps its place.
    library.repository.saw_a_strip(album, urls[2:3])
    assert listed() == [0, 1, 2, 3]


def test_what_was_said_about_a_paper_strip_is_carried_to_another_copy_and_unknown_in_an_older_file(library):
    library.cover("blue", 600, cover_selection_origin="automatic")
    library.check(Calls(STRIP), times=2)
    (row,), _last = export_cover_answers(library.config, library.library_id, "picture")
    assert row["paper_strip"] is True and row["marked"] is False
    for line, kept in ((row, True), ({name: value for name, value in row.items() if name != "paper_strip"}, None)):
        library.run("delete from library.album_cover_verdicts")
        assert import_cover_answers(library.config, library.library_id, [json.loads(json.dumps(line))]) == 1
        assert library.run("select paper_strip from library.album_cover_verdicts") == [{"paper_strip": kept}]


def test_a_suggestion_is_listed_when_the_found_covers_are_full_and_waits_while_a_search_writes_them(library):
    library.cover("green", 600)
    library.found(*[candidate(f"https://images.example/{number}.jpg") for number in range(24)])
    repository, album = library.repository, library.repository.album(library.id)
    say = dict(because="It says so.", key="a" * 32)
    library.run("update library.local_album_cover_candidate_snapshots set status = 'running', finished_at = null")
    assert repository.suggest_instead(album, candidate(FOUND), **say) is None
    library.run("update library.local_album_cover_candidate_snapshots set status = 'completed', finished_at = now()")
    assert repository.suggest_instead({**album, "cover_key": "b" * 32}, candidate(FOUND), **say) is None
    first = repository.suggest_instead(album, candidate(FOUND), **say)
    listed = library.run("select candidates from library.local_album_cover_candidate_snapshots")[0]["candidates"]
    assert first["told"] is False and len(listed) == 24 and listed[-1]["url"] == FOUND
    # The last eight are remembered, each once.
    for key in ("a", *"bcdef012", "2"):
        repository.suggestion_told(album, key * 32)
    told = library.run("select suggestions_told from library.album_cover_states")[0]["suggestions_told"]
    assert told == [key * 32 for key in "bcdef012"]
    assert repository.suggest_instead(album, candidate(FOUND), because="It says so.", key="2" * 32)["told"] is True
    # Problematic Files names the suggested cover: another one marks the album also where the reason stays the same.
    library.run("delete from library.problematic_index_dirty_albums where album_id = %s returning 1", library.id)
    assert repository.suggest_instead(album, candidate("https://images.example/3.jpg"), because="It says so.", key="2" * 32)
    assert library.run("select 1 as marked from library.problematic_index_dirty_albums where album_id = %s", library.id) == [{"marked": 1}]


def test_the_search_for_another_cover_is_noted_under_the_names_it_was_made_with(library):
    album = library.repository.album(library.id)
    library.repository.searched_for_another(album, AlbumNames.of(album))
    assert library.repository.album(library.id)["searched_for_another"] == AlbumNames.of(album).signature


def test_an_existing_cover_that_is_its_releases_own_is_settled_free_and_a_chosen_one_is_looked_at_once(library):
    library.cover("amber", 600)
    library.matched()
    before = library.row(), library.files()
    assert queue_existing_cover_checks(library.config) == 1
    stop_cover_checks(library.config)
    library.check(Calls(), web={FRONT: art("amber")})
    assert library.state_of()["state"] == CONFIRMED and (library.row(), library.files()) == before

    library.cover("green", 600, cover_selection_origin="user", cover_selection_provenance="explicit")
    approve_cover_checks(library.config, albums=50, cost_limit_usd=50)
    assert library.state_of()["state"] == "chosen" and queue_existing_cover_checks(library.config) == 1
    library.check(Calls(said()), web={FRONT: art("amber")}, times=2)
    assert library.state_of()["state"] == "chosen" and queue_existing_cover_checks(library.config) == 0


def test_verdicts_are_carried_to_another_copy_of_the_library_by_album_key_and_picture(library):
    library.cover("blue", 600, cover_selection_origin="automatic")
    library.found(candidate(FOUND))
    library.check(Calls(BAD, said()), web={FOUND: art("amber")}, times=2)
    exported, last = export_cover_answers(library.config, library.library_id, "picture")
    assert [(row["verdict"], row["clearly_wrong"]) for row in exported] == [("wrong", True), ("right", False)] and {row["album_key"] for row in exported} == {library.key}
    assert export_cover_answers(library.config, library.library_id, "picture", after=last) == ([], last)
    exported = json.loads(json.dumps(exported))  # As a file carries them.

    # Stored already, nothing is taken twice; removed, they come back, and the same pictures cost nothing again.
    assert import_cover_answers(library.config, library.library_id, exported) == 0
    library.run("delete from library.album_cover_verdicts")
    unknown = {**exported[0], "album_key": "no such album"}
    before = library.row(), library.state_of()
    assert import_cover_answers(library.config, library.library_id, [*exported, unknown]) == 2
    assert (library.row(), library.state_of()) == before
    names = AlbumNames.of(library.repository.album(library.id))
    assert [row["verdict"] for row in library.repository.verdicts({"library_id": library.library_id, "album_key": library.key}, names)] \
        == ["wrong", "right"]


def test_an_album_asked_about_anew_elsewhere_is_settled_by_that_answer_and_nobody_is_asked_again(library):
    library.cover("blue", 600)
    queue_existing_cover_checks(library.config)
    library.check(Calls(ANOTHERS, ANOTHERS), times=2)
    (old,), _last = export_cover_answers(library.config, library.library_id, "picture")
    assert old["verdict"] == "wrong" and library.state_of()["state"] == NOT_SURE
    # The stored one is from before the rule about a cover's own words; the new one was given under it.
    library.run("update library.album_cover_verdicts set seen = null, second_look = null")
    anew = json.loads(json.dumps({**old, "verdict": "right", "reason": "It names both.", "second_look": None, "clearly_wrong": False,
                                  "judged_at": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()}))
    assert old["seen"] and queue_existing_cover_checks(library.config) == 0
    assert [import_cover_answers(library.config, library.library_id, [one]) for one in (anew, anew)] == [1, 0]
    assert library.run("select verdict, seen from library.album_cover_verdicts") == [{"verdict": "right", "seen": old["seen"]}]
    # The album is due for a look, which finds the answer.
    assert queue_existing_cover_checks(library.config) == 1
    library.check(calls := Calls(), times=2)
    assert calls.asked == [] and library.state_of()["state"] == CONFIRMED


def test_the_second_look_of_another_copy_goes_before_the_first_answer_here_and_is_acted_on_once_allowed(library):
    from music_app.services.cover_stored_doubts import reread_stored_doubts

    library.cover("blue", 600)
    library.matched()
    _cover_fixes(library, "off")  # The answers are only kept: this library lets the app change no cover by itself.
    queue_existing_cover_checks(library.config)
    web = {FRONT: art("amber")}
    library.check(Calls(ANOTHERS, ANOTHERS), web=web, times=2)
    (second,), _last = export_cover_answers(library.config, library.library_id, "picture")
    second = json.loads(json.dumps(second))
    assert (second["verdict"], second["clearly_wrong"], second["second_look"]) == ("wrong", False, "agrees")
    del second["seen"]  # As a file from before it was kept.
    first = {name: value for name, value in second.items() if name != "second_look"}  # As stored before there was a second look.
    before = library.files()
    library.run("delete from library.album_cover_verdicts")
    assert [import_cover_answers(library.config, library.library_id, [one]) for one in (first, second, second, first)] == [1, 1, 0, 0]
    # Nothing is asked for again. The cover stays while the library lets the app fix no cover, and
    # then until the answers, which came without what the model saw, were read again by the pass over stored doubts.
    for step in ("the library's setting is off", "not read again", "read again"):
        if step == "not read again":
            _cover_fixes(library, "automatic")
        elif step == "read again":
            assert reread_stored_doubts(library.config, apply=True)["left"] == 1
        assert queue_existing_cover_checks(library.config) == 1
        library.check(calls := Calls(), web=web, times=2)
        assert calls.asked == [] and (library.files() == before) is (step != "read again")
        assert library.state_of()["state"] == (CONFIRMED if step == "read again" else NOT_SURE)
    assert library.run("select kind from library.album_cover_changes where album_id = %s", library.id) == [{"kind": "wrong_by_answer"}]


@pytest.mark.parametrize("corrected_since", [False, True])
@pytest.mark.parametrize("answer, state", [(said(), CONFIRMED), (said(NOT_SURE, **SILENT), NOT_SURE), (ANOTHERS, NOT_SURE)])
def test_a_second_answer_from_a_file_settles_a_cover_called_wrong_and_neither_question_is_asked_again(
        library, tmp_path, monkeypatch, answer, state, corrected_since):
    from scripts import cover_answers

    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", library.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    library.cover("blue", 600)
    queue_existing_cover_checks(library.config)
    library.check(Calls(ANOTHERS, answer), times=2)
    (second,), _last = export_cover_answers(library.config, library.library_id, "picture")
    look = "agrees" if answer is ANOTHERS else "differs"
    assert second["second_look"] == look
    # Both files are from before an answer named its album; the first answer here is from before there was a second look.
    second = {name: value for name, value in second.items() if name not in ("same_album", "seen")}
    first = {**{name: value for name, value in second.items() if name not in ("second_look", "paper_strip")}, "verdict": "wrong", "reason": "It names another."}
    library.run("update library.album_cover_verdicts set verdict = 'wrong', reason = 'It names another.', second_look = null, seen = null, paper_strip = null")
    library.run("update library.album_cover_states set state = 'not_sure' where album_id = %s", library.id)
    if corrected_since:
        library.run("update library.local_albums set corrected_title = upper(title) || ' (Deluxe Edition)' where id = %s", library.id)
    before, told = (library.row(), library.files()), []
    for name, row, taken in (("first", first, 0), ("second", second, 1), ("second", second, 0), ("first", first, 0)):
        file = tmp_path / f"{name}.jsonl"
        file.write_text(json.dumps(row) + "\n", encoding="utf-8")
        cover_answers.main(["import", str(file), "--library", str(library.library_id)], say=told.append)
        assert told[-1].startswith(f"Read 1 of 1 answers and findings: {taken} taken over")
    assert (library.row(), library.files()) == before
    assert library.run("select verdict, second_look, second_opinion_due from library.album_cover_verdicts") == [
        {"verdict": second["verdict"], "second_look": look, "second_opinion_due": False}]
    cover_answers.main(["look"], say=told.append)
    assert library.state_of()["state"] == "waiting"  # So the look below is a real one.
    library.check(calls := Calls(), times=2)
    assert calls.asked == [] and library.state_of()["state"] == state and library.files() == before[1]


def test_an_answer_about_other_names_gives_way_only_to_one_about_the_albums_names_here(library):
    library.cover("blue", 600, cover_selection_origin="automatic")
    library.found(candidate(FOUND))
    library.check(Calls(BAD, said()), web={FOUND: art("amber")}, times=2)
    (line, _found), _last = export_cover_answers(library.config, library.library_id, "picture")
    library.run("update library.album_cover_verdicts set names_signature = md5('x'), same_album = md5('x')")
    other = {**line, **dict.fromkeys(("names_signature", "same_album"), hashlib.md5(b"y").hexdigest())}
    assert [import_cover_answers(library.config, library.library_id, [one]) for one in (other, line, other)] == [0, 1, 0]


def _searched_earlier(library, reason="Two shops were read.", **found):
    """The answer of a web search an earlier version paid for."""
    names = AlbumNames.of(library.repository.album(library.id))
    return {"kind": "web_search", "album_key": library.key, "web_search": {
        "signature": search_signature(names.artist, names.title, names.release), "searched_at": "2026-12-20T10:00:00+00:00",
        "covers": [], "related": [], "page": None, "reason": reason, **found}}


def test_the_answer_of_an_earlier_web_search_is_brought_in_and_used_without_a_question(library):
    library.run("update library.album_cover_states set waiting_since = now() - interval '8 days' where album_id = %s", library.id)
    answer = _searched_earlier(library)
    lines = [answer, {**answer, "album_key": "no such album"}]
    assert [import_cover_answers(library.config, library.library_id, lines) for _ in range(2)] == [1, 0]
    exported, _last = export_cover_answers(library.config, library.library_id, "web_search")
    assert json.loads(json.dumps(exported)) == [answer]
    assert library.state_of()["state"] == "waiting"  # Until its own look, which asks nobody.
    # One about other names than the album's here gives way to it, and it to none.
    library.run("update library.album_cover_states set web_search = web_search || '{\"signature\": \"x\"}' where album_id = %s", library.id)
    other = {**answer, "web_search": {**answer["web_search"], "signature": "y"}}
    assert [import_cover_answers(library.config, library.library_id, [line]) for line in (other, answer, other)] == [0, 1, 0]
    calls = Calls()
    library.check(calls, times=2)
    assert calls.asked == [] and library.state_of()["state"] == NOT_FOUND


def test_what_was_read_free_of_charge_is_carried_to_another_copy_and_not_read_again(library):
    library.cover("blue", 600)
    library.matched()
    others = [{"id": "00000000-0000-4000-8000-0000000000b2", "title": TITLE, "year": 1975, "signature": None}]
    library.repository.save_other_recordings(GROUP, others, now=datetime.now(timezone.utc))
    queue_existing_cover_checks(library.config)
    library.check(Calls(), web={FRONT: art("amber")})
    library.run("insert into library.album_edition_pictures (library_id, album_key, url, thumbnail_url, source, found_by, year, edition,"
                " album_url, signature) select library_id, album_key, url, url, 'cover_art_archive', %s, 1991, '1991, DE', album_url, signature"
                " from library.album_cover_pictures", GROUP)
    exported = {}
    for kind in FINDINGS:
        rows, after = export_cover_findings(library.config, library.library_id, kind)
        assert rows and export_cover_findings(library.config, library.library_id, kind, after=after) == ([], after)
        exported[kind] = json.loads(json.dumps(rows))  # As a file carries them.
    lines = [row for rows in exported.values() for row in rows]
    read = lambda: [export_cover_findings(library.config, library.library_id, kind)[0] for kind in FINDINGS]  # noqa: E731
    before, state = read(), library.state_of()
    assert import_cover_findings(library.config, library.library_id, lines) == 0
    for table in ("library.album_cover_pictures", "library.album_edition_pictures", "integration.cover_art_archive_fronts",
                  "integration.release_group_namesakes"):
        library.run(f"delete from {table}")
    unknown = [{**row, "album_key": "no such album"} for row in lines if "album_key" in row]
    # The same line twice in one page counts once.
    assert import_cover_findings(library.config, library.library_id, [*lines, *unknown, *lines]) == len(lines)
    assert (read(), library.state_of()) == (before, state)
    older = [{**row, "looked_at": "2001-01-01T00:00:00+00:00"} for row in lines if "looked_at" in row]
    assert older and import_cover_findings(library.config, library.library_id, older) == 0


def test_a_re_recording_that_shows_the_originals_cover_is_found_and_told_while_covers_are_not_checked(library):
    original = "00000000-0000-4000-8000-0000000000b2"
    blue, amber = (read_picture(art(kind))[0] for kind in ("blue", "amber"))
    others = [{"id": original, "title": TITLE, "year": 1975, "signature": blue}]
    library.repository.save_other_recordings(GROUP, others, now=datetime.now(timezone.utc))
    assert library.repository.other_recordings(GROUP, since=datetime.now(timezone.utc) - timedelta(days=1)) == others
    assert matched_cover_facts(library.config, [library.track]) is None  # Without a match, the free search is as before.
    library.cover("blue", 600, cover_selection_origin="automatic")
    library.matched()
    _cover_fixes(library, "off")  # Told only: this library lets the app change no cover by itself.
    # Its own cover is on its way only where a worker runs that fetches it.
    for runs in (True, False):
        library.config["MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED"] = runs
        assert matched_cover_facts(library.config, [library.track])["by_id_open"] is runs
    library.found(candidate(FOUND))
    before, calls = (library.row(), library.files()), Calls()
    stop_cover_checks(library.config)

    library.check(calls, web={FRONT: art("amber"), FOUND: art("blue")}, times=2)

    assert calls.asked == [] and (library.row(), library.files()) == before and library.state_of()["state"] == NOT_SURE
    found, told = with_cover_check(library.config, library.id, library.run(
        "select candidates from library.local_album_cover_candidate_snapshots where album_id = %s", library.id)[0])
    page = "https://musicbrainz.org/release-group/"
    assert told["other_recording"] == {"title": TITLE, "year": 1975, "url": page + original, "own_url": page + GROUP}
    assert found is not None
    assert matched_cover_facts(library.config, [library.track]) == {"year": 1993, "by_id_open": False, "others": others, "own": [amber]}
    # An own front that cannot be used, a gatefold say, is no measure for what a search finds.
    library.run("update library.album_cover_pictures set problem = 'not_square' where url = %s", FRONT)
    assert matched_cover_facts(library.config, [library.track])["own"] == []
    # A cover found by name that is the original's is marked in Cover Look Up.
    library.repository.save_picture(library.repository.album(library.id), {
        "url": FOUND, "source": "deezer", "by_id": None, "entity_id": None, "album_url": None, "width": 1400, "height": 1400,
        "signature": blue, "problem": None})
    listed = with_cover_check(library.config, library.id, {"candidates": [candidate(FOUND)]})[0]["candidates"]
    assert listed[0]["check"] == {"verdict": WRONG, "reason": "This is the cover of “Amber Cedar” (1975), another recording."}


def test_the_originals_cover_told_before_is_judged_in_the_next_round_and_replaced_with_undo(library):
    others = [{"id": "00000000-0000-4000-8000-0000000000b2", "title": TITLE, "year": 1975, "signature": read_picture(art("blue"))[0]}]
    library.repository.save_other_recordings(GROUP, others, now=datetime.now(timezone.utc))
    library.cover("blue", 600, cover_selection_origin="user")
    library.matched()
    _cover_fixes(library, "off")  # Else the free look itself puts the album's own cover in.
    old = library.files()["cover.jpg"]
    queue_existing_cover_checks(library.config)
    stop_cover_checks(library.config)
    library.check(Calls(), web={FRONT: art("amber")}, times=2)
    assert library.state_of()["state"] == NOT_SURE and library.files()["cover.jpg"] == old and len(library.files()) == 2

    # The paid answer changes nothing either while the library lets the app fix no cover: it is told, and stays.
    approve_cover_checks(library.config, albums=50, cost_limit_usd=50)
    assert queue_existing_cover_checks(library.config) == 1
    calls = Calls(said("wrong", release="another"))
    library.check(calls, web={FRONT: art("amber")}, times=2)
    assert len(calls.asked) == 1 and library.state_of()["state"] == NOT_SURE
    assert library.files()["cover.jpg"] == old and len(library.files()) == 2
    # Turned on, the album's next look puts its own cover in, free of charge, with Undo.
    _cover_fixes(library, "automatic")
    assert ask_for_cover_check(library.config, library.id)
    calls = Calls()
    library.check(calls, web={FRONT: art("amber")}, times=2)
    assert calls.asked == [] and library.state_of()["state"] == CONFIRMED
    assert library.files()["cover-existing-1.jpg"] == old != library.files()["cover.jpg"]
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] and told["candidate_cover_path"] == str(library.root / "cover-existing-1.jpg") and told["other_recording"] is None
    assert told["can_undo"] is True and told["undo_until"] is not None


# --- Another recording's cover, and the album's own one a file of its folder ---

def _anothers_cover_shown(library, **metadata):
    """The album shows the blue cover of another recording of its name; the front of its certain release is amber."""
    others = [{"id": "00000000-0000-4000-8000-0000000000b2", "title": TITLE, "year": 1975, "signature": read_picture(art("blue"))[0]}]
    library.repository.save_other_recordings(GROUP, others, now=datetime.now(timezone.utc))
    library.cover("blue", 600, **metadata)
    library.matched()


def _in_folder(library, kind, edge=1000, name="front.jpg"):
    path = library.root / name
    path.write_bytes(art(kind, edge))
    return path


def _listed(library, *names, signed=True, indexed=1, kept_by=None):
    """The folder's stored listing of these image files, as the local cover inventory keeps it. ``kept_by``: another
    folder the listing is kept by, the one resolved for the album's tracks."""
    from music_app.services.local_cover_inventory import root_key
    from music_app.services.picture_signature import picture_signature

    listing = []
    for name in names:
        _signature, width, height = read_picture((library.root / name).read_bytes())
        listing.append({"path": str(library.root / name), "filename": name, "width": width, "height": height,
                        **({"picture_signature": picture_signature(library.root / name)} if signed else {})})
    library.run("""insert into library.local_cover_inventories (library_id, root_path, candidates, revision, indexed_revision)
                   values (%s, %s, %s::jsonb, 1, %s) on conflict (library_id, root_path) do update
                   set candidates = excluded.candidates, indexed_revision = excluded.indexed_revision""",
                library.library_id, root_key(kept_by or library.root), json.dumps(listing), indexed)
    if kept_by:
        from music_app.services.local_cover_inventory import context_key

        library.run("insert into library.local_cover_inventory_contexts (library_id, context_key, track_paths, root_path)"
                    " values (%s, %s, %s::jsonb, %s)",
                    library.library_id, context_key([library.track]), json.dumps([root_key(library.track)]), root_key(kept_by))


def _cover_fixes(library, value):
    """The library's "Fix certain cover problems automatically", stored with its other settings."""
    library.run("""insert into library.library_root_settings (library_id, settings_payload) values (%s, %s::jsonb)
                   on conflict (library_id) do update
                   set settings_payload = library.library_root_settings.settings_payload || excluded.settings_payload""",
                library.library_id, json.dumps({"cover_fixes": value}))


def _own_selected(library, **how):
    """One look, on a server that lets no paid answer replace a cover, and in a library whose settings say nothing of cover fixes."""
    queue_existing_cover_checks(library.config)
    calls = Calls()
    library.check(calls, web={FRONT: art("amber")}, **how)
    return calls


@pytest.mark.parametrize("origin, checks_on", [("user", True), (None, False), ("automatic", True)])
def test_another_recordings_cover_gives_way_to_the_albums_own_file_in_its_folder_and_undo_brings_it_back(library, origin, checks_on):
    _anothers_cover_shown(library, **({"cover_selection_origin": origin} if origin else {}))
    own = _in_folder(library, "amber")
    _in_folder(library, "green", name="back.jpg")
    _listed(library, "cover.jpg", "back.jpg", "front.jpg")
    if not checks_on:  # No question is asked, so no approval is needed.
        stop_cover_checks(library.config)
    before, files = library.row(), library.files()

    calls = _own_selected(library)

    # The selection moved to the file that was there, and no file was written, changed or removed.
    row, metadata = library.row(), library.row()["metadata"]
    assert calls.asked == [] and library.files() == files
    assert Path(row["cover_path"]).resolve() == own.resolve() and metadata["cover_revision"] == files["front.jpg"]
    assert [(cover["kind"], Path(cover["path"]).resolve()) for cover in metadata["selected_covers"]] == [("local", own.resolve())]
    assert metadata["selected_covers_by"] == "app" and metadata["cover_selection_origin"] == "automatic"
    assert metadata.get("cover_selection_provenance") != "explicit"
    assert library.state["file_cache"][library.track]["cover_path"] == row["cover_path"]
    # An automatic change is no save of the user's.
    assert library.run("select accepted_order from library.album_cover_save_orders where album_id = %s", library.id) == [{"accepted_order": None}]
    state = library.state_of()
    assert (state["state"], state["reason"], state["lease_owner"]) == (CONFIRMED, OWN_FROM_FOLDER, None)
    # Cover Look Up tells it with Undo, which is given the cover the album had.
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] and told["candidate_cover_path"] == before["cover_path"] and told["other_recording"] is None
    assert (told["state"], told["reason"], told["added_covers"]) == (CONFIRMED, OWN_FROM_FOLDER, None)

    # Undo, as Cover Look Up saves it: the old file is selected again, as the user's choice.
    _chosen(library, "cover.jpg")
    undone = library.row()
    assert Path(undone["cover_path"]).resolve() == Path(before["cover_path"]).resolve() and library.files() == files
    assert undone["metadata"]["cover_revision"] == before["metadata"]["cover_revision"]
    assert undone["metadata"]["cover_selection_provenance"] == "explicit" and "selected_covers_by" not in undone["metadata"]
    told = with_cover_check(library.config, library.id, None)[1]
    assert library.state_of()["state"] == "chosen" and not told["put_in"] and told["candidate_cover_path"] is None

    # Looked at again, the own cover is not selected a second time.
    assert queue_existing_cover_checks(library.config) == 1
    library.check(None, web={FRONT: art("amber")}, times=2)
    assert (library.row(), library.files()) == (undone, files)


def test_with_the_librarys_automatic_cover_fixes_off_the_cover_is_only_told_and_turned_on_again_its_own_file_is_selected(library):
    _anothers_cover_shown(library)
    own = _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    _cover_fixes(library, "off")
    stop_cover_checks(library.config)  # Else the cover waits for the question about it.
    before = library.row(), library.files()

    assert _own_selected(library).asked == [] and (library.row(), library.files()) == before
    told = with_cover_check(library.config, library.id, None)[1]
    assert (told["state"], bool(told["other_recording"]), bool(told["put_in"])) == (NOT_SURE, True, False)

    # Turned on again, the album's next look selects it: an album told as another recording's waits for the pass again.
    _cover_fixes(library, "automatic")
    assert _own_selected(library).asked == [] and library.files() == before[1]
    assert Path(library.row()["cover_path"]).resolve() == own.resolve() and library.state_of()["reason"] == OWN_FROM_FOLDER


def test_without_a_claude_key_and_while_cover_checks_are_off_the_own_file_is_still_selected(library):
    _anothers_cover_shown(library)
    own = _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    stop_cover_checks(library.config)
    files = library.files()
    assert queue_existing_cover_checks(library.config) == 1

    library.check(None, web={FRONT: art("amber")})  # None: this server has no key to ask anyone with.

    assert Path(library.row()["cover_path"]).resolve() == own.resolve() and library.files() == files
    state = library.state_of()
    assert (state["state"], state["reason"], state["lease_owner"]) == (CONFIRMED, OWN_FROM_FOLDER, None)
    assert library.run("select count(*) as asked from library.album_cover_verdicts")[0]["asked"] == 0


def test_check_cover_brings_the_free_look_while_cover_checks_are_off_and_no_one_is_asked(library):
    _anothers_cover_shown(library)
    own = _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    stop_cover_checks(library.config)
    files = library.files()

    assert with_cover_check(library.config, library.id, None)[1]["can_check"] is True
    assert ask_for_cover_check(library.config, library.id) and library.state_of()["priority"] == 0
    calls = Calls()
    library.check(calls, web={FRONT: art("amber")}, times=2)

    assert calls.asked == [] and library.files() == files
    assert Path(library.row()["cover_path"]).resolve() == own.resolve() and library.state_of()["reason"] == OWN_FROM_FOLDER
    assert library.run("select count(*) as asked from library.album_cover_verdicts")[0]["asked"] == 0


def test_check_cover_while_cover_checks_are_off_leaves_no_question_waiting_for_when_they_are_on_again(library):
    library.matched()
    library.cover("blue", 700)  # Its release's front is another picture, and nothing free tells which is right.
    stop_cover_checks(library.config)
    assert ask_for_cover_check(library.config, library.id)

    library.check(None, web={FRONT: art("amber")}, times=2)  # The free look, on a server without a key.

    # The album is where one nobody asked about is: not checked, not waiting, and it can be asked for again.
    state, told = library.state_of(), with_cover_check(library.config, library.id, None)[1]
    assert (state["state"], state["lease_owner"]) == ("not_checked", None) and (told["asked"], told["can_check"]) == (False, True)
    # With a key and the switch on again, nothing waits to be asked about it.
    approve_cover_checks(library.config, albums=50, cost_limit_usd=50)
    calls = Calls()
    ran = library.check(calls, web={FRONT: art("amber")}, times=2)
    assert calls.asked == [] and not any(result["processed"] for result in ran)
    assert library.state_of()["state"] == "not_checked"
    assert library.run("select count(*) as asked from library.album_cover_verdicts")[0]["asked"] == 0


_SAID = ("select state, priority, reason, places, page_url, marked, nothing_against, other_recording, checked_at, looked_at_cover,"
         " web_search, lease_owner from library.album_cover_states where album_id = %s")


@pytest.mark.parametrize("before", [NOT_SURE, CONFIRMED])
def test_check_cover_while_cover_checks_are_off_leaves_an_album_with_all_that_was_said_of_its_cover(library, before):
    """Said by an earlier paid answer: the free look finds nothing stronger, and takes nothing away."""
    library.matched()
    library.cover("blue", 700)  # Its release's front is another picture, and nothing free tells which is right.
    library.run("""update library.album_cover_states set state = %s, priority = 2, reason = 'The title on it is another one.',
                   places = '["Discogs", "the web"]'::jsonb, checked_at = now() - interval '3 days', lease_owner = null
                   where album_id = %s""", before, library.id)
    said = library.run(_SAID, library.id)[0]
    stop_cover_checks(library.config)
    assert ask_for_cover_check(library.config, library.id) and library.state_of()["priority"] == 0

    library.check(None, web={FRONT: art("amber")}, times=2)  # The free look, on a server without a key.

    assert library.run(_SAID, library.id)[0] == said
    told = with_cover_check(library.config, library.id, None)[1]
    assert (told["state"], told["reason"], list(told["places"]), told["asked"], told["can_check"]) == (
        before, "The title on it is another one.", ["Discogs", "the web"], False, True)
    # With a key and the switch on again, nothing waits to be asked about it.
    approve_cover_checks(library.config, albums=50, cost_limit_usd=50)
    calls = Calls()
    assert not any(result["processed"] for result in library.check(calls, web={FRONT: art("amber")}, times=2))
    assert calls.asked == [] and library.run(_SAID, library.id)[0] == said
    assert library.run("select asked_from_state, asked_from_priority from library.album_cover_states where album_id = %s",
                       library.id) == [{"asked_from_state": None, "asked_from_priority": None}]


def test_check_cover_while_cover_checks_are_off_leaves_an_album_without_a_cover_with_what_its_search_found(library):
    """A paid search found no cover for it. Asked again while nothing is paid for, it is not found still, by that search."""
    library.run("update library.album_cover_states set waiting_since = now() - interval '8 days' where album_id = %s", library.id)
    answer = _searched_earlier(library)
    assert import_cover_answers(library.config, library.library_id, [answer]) == 1
    calls = Calls()
    library.check(calls, times=2)
    assert calls.asked == [] and library.state_of()["state"] == NOT_FOUND
    known = "select state, reason, page_url, web_search, lease_owner from library.album_cover_states where album_id = %s"
    said = library.run(known, library.id)[0]
    assert (said["reason"], said["web_search"]) == ("Two shops were read.", answer["web_search"])
    searched_on = with_cover_check(library.config, library.id, None)[1]["checked_at"]
    stop_cover_checks(library.config)
    assert ask_for_cover_check(library.config, library.id) and library.state_of()["priority"] == 0

    library.check(None, times=2)  # The free look, on a server without a key.

    # Said again from the stored search or put back as it was: either way the album knows what it knew.
    assert library.run(known, library.id)[0] == said
    told = with_cover_check(library.config, library.id, None)[1]
    assert (told["state"], told["reason"], told["checked_at"], told["asked"]) == (NOT_FOUND, "Two shops were read.", searched_on, False)
    # Nothing was left on the line of paid work: with a key and the switch on again, no one is asked about it.
    approve_cover_checks(library.config, albums=50, cost_limit_usd=50)
    assert library.repository.claim(worker_id="v", now=datetime.now(timezone.utc) + timedelta(seconds=5), judging=True) is None
    calls = Calls()
    assert not any(result["processed"] for result in library.check(calls, times=2))
    assert calls.asked == [] and library.run(known, library.id)[0] == said


def test_check_cover_is_offered_without_a_claude_key_and_brings_the_free_look_alone(library):
    """The free look is the app's own; a key adds only the paid half. Added later, it asks nothing about this album."""
    no_key = {name: value for name, value in library.config.items() if name not in KEY or name == "MUSICBRAINZ_ENRICHMENT_ENABLED"}
    assert covers_are_looked_at(no_key) and not covers_are_judged(no_key)
    library.matched()
    library.cover("blue", 700)  # Its release's front is another picture, and nothing free tells which is right.
    library.run("""update library.album_cover_states set state = 'not_sure', priority = 2, reason = 'The title on it is another one.',
                   places = '["Discogs", "the web"]'::jsonb, checked_at = now() - interval '3 days', lease_owner = null
                   where album_id = %s""", library.id)
    said = library.run(_SAID, library.id)[0]
    told = with_cover_check(no_key, library.id, None)[1]
    assert (told["asked"], told["can_check"]) == (False, True)

    assert ask_for_cover_check(no_key, library.id) and library.state_of()["priority"] == 0
    told = with_cover_check(no_key, library.id, None)[1]
    assert (told["asked"], told["can_check"]) == (True, True)  # "Next in line": the free look is still to come.
    library.check(None, web={FRONT: art("amber")}, times=2)  # A server without a key asks no one.

    # As it was before it was asked for: the free look found nothing stronger.
    assert library.run(_SAID, library.id)[0] == said
    told = with_cover_check(no_key, library.id, None)[1]
    assert (told["state"], told["reason"], told["asked"], told["can_check"]) == (NOT_SURE, "The title on it is another one.", False, True)
    # A key is added, with the switch on: nothing is claimed for this album and no question is asked.
    assert library.repository.claim(worker_id="v", now=datetime.now(timezone.utc) + timedelta(seconds=5), judging=True) is None
    calls = Calls()
    assert not any(result["processed"] for result in library.check(calls, web={FRONT: art("amber")}, times=2))
    assert calls.asked == [] and library.run(_SAID, library.id)[0] == said


def test_the_columns_the_cover_check_reads_are_there_after_the_migrations(library):
    from music_app.services.cover_judgment_postgres import missing_cover_check_migration

    assert missing_cover_check_migration(library.config) is None
    column = library.run("""select data_type, is_nullable, column_default from information_schema.columns
                            where table_schema = 'library' and table_name = 'album_cover_states' and column_name = 'free_look'""")
    assert column == [{"data_type": "boolean", "is_nullable": "NO", "column_default": "false"}]
    seen = library.run("""select data_type, is_nullable, column_default from information_schema.columns
                          where table_schema = 'library' and table_name = 'album_cover_verdicts' and column_name = 'seen'""")
    assert seen == [{"data_type": "jsonb", "is_nullable": "YES", "column_default": None}]


def test_what_the_model_saw_on_a_cover_is_kept_with_its_answer_and_old_answers_have_none(library):
    library.cover("blue", 700)
    names = AlbumNames.of(library.repository.album(library.id))
    album_row = library.repository.album(library.id)
    answer = said("wrong", album="different", artwork="different", words="Quiet Harbour", additions=["sticker"])
    verdict = check_verdict(answer, references=1)
    kept = dict(provider="claude", model="m", now=datetime.now(timezone.utc))
    library.repository.save_verdict(album_row, "new", verdict, names=names, **kept)
    library.repository.save_verdict(album_row, "old", Verdict("not_sure", "Said before it was kept."), names=names, **kept)

    stored = {row["signature"]: row["seen"] for row in library.run(
        "select signature, seen from library.album_cover_verdicts where album_key = %s", library.key)}
    assert stored == {"old": None, "new": {
        "kind": "front_cover", "artist_words": None, "artist_named": "same", "album_words": "Quiet Harbour", "album_named": "different",
        "additions": ["sticker"], "artwork": "different", "release": "this_one", "verdict": "wrong"}}
    # Asked again, the newer answer's own is kept.
    library.repository.save_verdict(album_row, "new", check_verdict(said(), references=0), names=names, **kept)
    assert library.run("select seen ->> 'verdict' as said from library.album_cover_verdicts where signature = 'new'") == [{"said": "right"}]


def test_a_stored_doubt_about_the_certain_releases_own_front_is_dropped_free_of_charge_and_only_when_told_to(library):
    from music_app.services.cover_stored_doubts import REASON, reread_stored_doubts

    library.matched()
    library.cover("blue", 700)
    album_row = library.repository.album(library.id)
    names, kept = AlbumNames.of(album_row), dict(provider="claude", model="m", now=datetime.now(timezone.utc))
    signature = lambda kind, edge=700: read_picture(art(kind, edge))[0]  # noqa: E731
    words = 'The line "music inspired by Amber Cedar" names another kind of release.'
    library.repository.save_verdict(album_row, signature("amber"), Verdict(WRONG, words, clear=True, second_look="could_agree"),
                                    names=names, second_opinion_due=True, **kept)
    library.repository.save_verdict(album_row, signature("blue"), Verdict(NOT_SURE, 'It reads "Quiet Harbour".'), names=names, **kept)
    # Neither a doubt: nothing speaks against the one, and the other was found right.
    library.repository.save_verdict(album_row, signature("green"), Verdict(NOT_SURE, 'It reads "x y z".', nothing_against=True), names=names, **kept)
    library.repository.save_verdict(album_row, "the right one", Verdict(RIGHT, "It names the album."), names=names, **kept)
    # The front of the release the album certainly is, as its look stored it: the same picture in another size.
    front, width, height = read_picture(art("amber", 500))
    library.run("""insert into library.album_cover_pictures (library_id, album_key, url, source, by_id, entity_id, width, height, signature)
                   values (%s, %s, %s, 'cover_art_archive', 'release', %s, %s, %s, %s)""",
                library.library_id, library.key, FRONT, RELEASE, width, height, front)
    stored = "select signature, verdict, reason, nothing_against, clearly_wrong, second_look, second_opinion_due from library.album_cover_verdicts order by id"
    before, state = library.run(stored), library.state_of()
    found = {"looked_at": 2, "dropped": 1, "albums_changed": 0, "left": 1, "words_without_reference": 0,
             "albums_with_words_without_reference": 0}

    assert reread_stored_doubts(library.config) == found
    assert library.run(stored) == before  # Read only.
    assert reread_stored_doubts(library.config, apply=True, batch=1) == found
    # The doubt that is left stands, and is marked as read again; the answers that were no doubt are not.
    assert library.run("select reread_at is not null as stands from library.album_cover_verdicts order by id") == [
        {"stands": False}, {"stands": True}, {"stands": False}, {"stands": False}]

    amber, blue, *others = library.run(stored)
    assert amber == {"signature": signature("amber"), "verdict": NOT_SURE, "reason": REASON, "nothing_against": True, "clearly_wrong": False,
                     "second_look": None, "second_opinion_due": False}
    assert [blue, *others] == before[1:] and library.state_of() == state  # No album's state changes by it.
    assert reread_stored_doubts(library.config, apply=True) == {**found, "looked_at": 1, "dropped": 0}
    # Nothing stored can settle a doubt about words where no front of a certain release is stored.
    library.matched("cautious")
    assert reread_stored_doubts(library.config) == {
        "looked_at": 1, "dropped": 0, "albums_changed": 0, "left": 1, "words_without_reference": 1,
        "albums_with_words_without_reference": 1}


def _doubted_own_front(library, *, verdict=WRONG, suggested=True):
    """An album that shows the front of the release it certainly is, with a paid doubt about that very picture told on it,
    as a look left it: "Cover looks wrong" with another cover suggested, or a plain doubt."""
    words = 'The line "music inspired by Amber Cedar" names another kind of release.'
    library.matched()
    library.cover("amber", 700)
    queue_existing_cover_checks(library.config)
    album_row = library.repository.album(library.id)
    library.repository.save_verdict(album_row, read_picture(art("amber", 700))[0], Verdict(verdict, words), names=AlbumNames.of(album_row),
                                    provider="claude", model="m", now=datetime.now(timezone.utc))
    front, width, height = read_picture(art("amber", 500))
    library.run("""insert into library.album_cover_pictures (library_id, album_key, url, source, by_id, entity_id, width, height, signature)
                   values (%s, %s, %s, 'cover_art_archive', 'release', %s, %s, %s, %s)""",
                library.library_id, library.key, FRONT, RELEASE, width, height, front)
    told = f"This cover looks wrong. {words}" if verdict == WRONG else words
    library.run("""update library.album_cover_states states
                   set state = 'not_sure', reason = %s, nothing_against = %s, lease_owner = null, lease_expires_at = null, other_recording = null,
                       looked_at_cover = library.shown_cover_key(albums.cover_path, albums.metadata),
                       suggested_over = case when %s then library.shown_cover_key(albums.cover_path, albums.metadata) end,
                       suggested_because = case when %s then 'It says so.' end
                   from library.local_albums albums where albums.id = states.album_id and states.album_id = %s""",
                told, verdict == WRONG, suggested, suggested, library.id)
    return told


def _listed_as_looking_wrong(library):
    """The albums under the cover filter of Problematic Files, read from its index once it has taken every mark."""
    from music_app.services import problematic_index

    browse = PostgresLibraryBrowseRepository({**library.config, problematic_index.ENABLED_KEY: "1"})
    problematic_index._maintain(browse)
    page = browse.build_problematic_files_page(limit=50, reasons=("Cover looks wrong",), musicbrainz_owner=True)
    assert page["projection_cache_status"] == "indexed"
    return [item["problem_reasons"] for item in page["items"]]


_SHOWN = ("select state, reason, nothing_against, suggested_over, suggested_because, other_recording, replaced_cover_path, lease_owner"
          " from library.album_cover_states where album_id = %s")


def test_a_dropped_doubt_leaves_its_albums_state_and_its_label_in_the_same_pass_and_only_when_told_to(library):
    from music_app.services.cover_stored_doubts import REASON, reread_stored_doubts

    _doubted_own_front(library)
    assert "Cover looks wrong" in problematic_index_labels() and "Cover may be wrong" not in problematic_index_labels()
    listed = _listed_as_looking_wrong(library)
    assert len(listed) == 1 and "Cover looks wrong" in listed[0]
    before = library.run(_SHOWN, library.id)[0]

    # Without --apply nothing changes: neither the answer, nor the album's state, nor its label.
    assert reread_stored_doubts(library.config)["albums_changed"] == 0
    assert library.run(_SHOWN, library.id)[0] == before and len(_listed_as_looking_wrong(library)) == 1

    library.run("delete from library.problematic_index_dirty_albums where album_id = %s", library.id)
    counts = reread_stored_doubts(library.config, apply=True)

    assert (counts["dropped"], counts["albums_changed"]) == (1, 1)
    assert library.run(_SHOWN, library.id)[0] == {**before, "reason": REASON, "nothing_against": True, "suggested_over": None,
                                                  "suggested_because": None}
    # The state row's own trigger marked the album; the index follows it, and the album is no longer under the filter.
    assert library.run("select 1 from library.problematic_index_dirty_albums where album_id = %s", library.id)
    assert _listed_as_looking_wrong(library) == []
    told = with_cover_check(library.config, library.id, None)[1]
    assert (told["state"], told["reason"], told["looks_wrong"], told["asked"]) == (NOT_SURE, REASON, None, False)
    # No look was started and none waits; a second pass finds nothing to do.
    assert library.state_of()["state"] == NOT_SURE
    assert reread_stored_doubts(library.config, apply=True)["albums_changed"] == 0


def test_a_plain_doubt_that_is_dropped_is_no_doubt_on_its_album_any_more(library):
    from music_app.services.cover_stored_doubts import REASON, reread_stored_doubts

    _doubted_own_front(library, verdict=NOT_SURE, suggested=False)
    library.run("delete from library.problematic_index_dirty_albums where album_id = %s", library.id)
    assert reread_stored_doubts(library.config, apply=True)["albums_changed"] == 1
    state = library.state_of()
    assert (state["state"], state["reason"], state["nothing_against"]) == (NOT_SURE, REASON, True)
    # It listed no label, so there is none to take away.
    assert not library.run("select 1 from library.problematic_index_dirty_albums where album_id = %s", library.id)


@pytest.mark.parametrize("standing", [
    "another recording was proven", "its cover was put in for a wrong one", "the user chose the cover", "it shows another cover now",
    "it says something else", "a look is running"])
def test_an_album_with_another_standing_reason_keeps_its_state_when_its_doubt_is_dropped(library, standing):
    from music_app.services.cover_stored_doubts import reread_stored_doubts

    _doubted_own_front(library)
    change = {
        "another recording was proven": "other_recording = '{\"title\": \"Amber Cedar\", \"year\": 1975}'::jsonb",
        "its cover was put in for a wrong one": "replaced_cover_path = 'cover-existing-1.jpg'",
        "it shows another cover now": "looked_at_cover = md5('another cover')",
        "it says something else": "reason = 'The album has no folder of its own.'",
        "a look is running": "lease_owner = 'w', lease_expires_at = now() + interval '1 hour'",
    }.get(standing)
    if change:
        library.run(f"update library.album_cover_states set {change} where album_id = %s", library.id)
    else:
        library.run("update library.local_albums set metadata = metadata || %s::jsonb where id = %s",
                    json.dumps({"cover_selection_provenance": "explicit"}), library.id)
        library.run("update library.album_cover_states set state = 'not_sure' where album_id = %s", library.id)
    before = library.run(_SHOWN, library.id)[0]

    counts = reread_stored_doubts(library.config, apply=True)

    # The answer is corrected all the same; the album's state is another matter's.
    assert (counts["dropped"], counts["albums_changed"]) == (1, 0) and library.run(_SHOWN, library.id)[0] == before


@pytest.mark.parametrize("metadata, chosen", [
    ({"cover_selection_origin": "user"}, False),  # Said of every cover by an older version: nobody's choice.
    ({}, False), ({"cover_selection_origin": "automatic"}, False),
    ({"cover_selection_origin": "automatic", "selected_covers": [{"kind": "local"}]}, False),
    ({"cover_selection_origin": "user", "selected_covers": [{"kind": "local"}], "selected_covers_by": "app"}, False),
    ({"cover_selection_origin": "user", "selected_covers": [{"kind": "local"}]}, True),
    ({"cover_selection_origin": "user", "selected_covers": []}, True),
    ({"cover_selection_provenance": "explicit"}, True),
    ({"cover_selection_origin": "user", "cover_selection_provenance": "explicit"}, True)])
def test_the_one_test_of_a_choice_reads_metadata_as_the_database_does(library, metadata, chosen):
    from music_app.services.cover_choice import metadata_says_chosen, user_chose_the_cover

    in_sql = library.run("select library.cover_is_chosen(%s::jsonb) as chosen", json.dumps(metadata))[0]["chosen"]
    assert in_sql is metadata_says_chosen(metadata) is chosen
    # A save of the user's that was accepted is a choice whatever the metadata says.
    assert user_chose_the_cover(by_metadata=in_sql, save_accepted=False) is chosen
    assert user_chose_the_cover(by_metadata=in_sql, save_accepted=True) is True


def _told_as_anothers(library):
    """The album was told, free of charge, that it shows another recording's cover, in a library that lets the app change
    no cover by itself."""
    _anothers_cover_shown(library)
    _cover_fixes(library, "off")
    stop_cover_checks(library.config)
    queue_existing_cover_checks(library.config)
    library.check(None, web={FRONT: art("amber")})
    assert library.state_of()["state"] == NOT_SURE and with_cover_check(library.config, library.id, None)[1]["other_recording"]


def _waits(library):
    return library.run("select state, priority, by_id_done, free_look from library.album_cover_states where album_id = %s", library.id)[0]


def test_an_album_told_of_another_recordings_cover_is_looked_at_again_free_of_charge_when_its_decided_release_changes(library):
    _told_as_anothers(library)
    library.matched()  # Decided again, and the same: nothing new.
    assert _waits(library)["state"] == NOT_SURE

    library.matched("cautious")  # No longer certainly that release.

    assert _waits(library) == {"state": "waiting", "priority": 3, "by_id_done": False, "free_look": True}
    # The free look comes while covers are not checked, and leaves nothing waiting for an answer.
    library.check(None, web={FRONT: art("amber")}, times=2)
    after = _waits(library)
    assert after["state"] in (NOT_SURE, "not_checked") and after["free_look"] is False
    approve_cover_checks(library.config, albums=50, cost_limit_usd=50)
    calls = Calls()
    assert not any(result["processed"] for result in library.check(calls, web={FRONT: art("amber")}, times=2)) and calls.asked == []


@pytest.mark.parametrize("state", ["not_checked", "confirmed", "not_sure without another recording", "chosen"])
def test_a_release_change_brings_no_free_look_to_an_album_that_was_not_told_of_another_recordings_cover(library, state):
    _told_as_anothers(library)
    library.run("update library.album_cover_states set state = %s, other_recording = case when %s then other_recording end"
                " where album_id = %s", state.split()[0], state in ("not_checked", "confirmed", "chosen"), library.id)
    before = _waits(library)

    library.matched("cautious")

    assert _waits(library) == before and before["free_look"] is False


def _found_right_for_another_release(library, **metadata):
    """The blue cover came with the album and was found right while the album was matched to the recording of 1975."""
    earlier_group, earlier_release = "00000000-0000-4000-8000-0000000000b2", "00000000-0000-4000-8000-0000000000c2"
    library.cover("blue", 700, **metadata)
    library.run("insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
                " values (%s, %s, '1975', now()) on conflict do nothing", earlier_group, TITLE)
    library.run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, refreshed_at)"
                " values (%s, %s, %s, '1975', now()) on conflict do nothing", earlier_release, earlier_group, TITLE)
    library.run("update library.local_album_musicbrainz_releases set state = 'release', diagnostic = null, release_mbid = %s,"
                " release_group_mbid = %s where album_key = %s", earlier_release, earlier_group, library.key)
    library.run("""update library.album_cover_states set state = 'confirmed', priority = 2, by_id_done = true, free_look = false,
                   reason = 'The title and the artist on it are right.', places = '["Discogs"]'::jsonb,
                   checked_at = now() - interval '3 days', lease_owner = null, lease_expires_at = null where album_id = %s""", library.id)
    return library.run(_SAID, library.id)[0]


def test_a_cover_found_right_for_another_recording_gives_way_free_of_charge_when_the_match_is_corrected(library):
    _found_right_for_another_release(library)
    others = [{"id": "00000000-0000-4000-8000-0000000000b2", "title": TITLE, "year": 1975, "signature": read_picture(art("blue"))[0]}]
    library.repository.save_other_recordings(GROUP, others, now=datetime.now(timezone.utc))
    old = library.files()["cover.jpg"]

    library.matched()

    assert _waits(library) == {"state": "waiting", "priority": 3, "by_id_done": False, "free_look": True}
    calls = Calls()  # Covers are checked: a question could be asked, and none is.
    library.check(calls, web={FRONT: art("amber")}, times=2)
    assert calls.asked == [] and library.files()["cover-existing-1.jpg"] == old
    assert (library.state_of()["state"], library.state_of()["reason"]) == (CONFIRMED, OWN_FROM_RELEASE)


def test_a_right_cover_nothing_free_speaks_against_is_right_as_before_after_another_match_and_nobody_is_asked(library):
    said_before, files = _found_right_for_another_release(library), library.files()
    library.matched()
    assert _waits(library)["state"] == "waiting"
    # Matched anew once more before its look: where it was is kept.
    library.matched("cautious")
    library.matched()

    calls = Calls()
    library.check(calls, web={FRONT: art("amber")}, times=3)

    assert calls.asked == [] and library.files() == files and library.run(_SAID, library.id)[0] == said_before
    assert library.run("select free_look, asked_from_state, asked_from_priority from library.album_cover_states where album_id = %s",
                       library.id) == [{"free_look": False, "asked_from_state": None, "asked_from_priority": None}]


@pytest.mark.parametrize("back_by", ["the next match", "key"])
def test_a_right_cover_is_left_alone_while_its_albums_match_stays_or_goes_and_comes_back_by_the_next_match_or_by_key(library, back_by):
    _found_right_for_another_release(library)
    before = _waits(library)
    # Every run writes its decision again; another certainty is no other release, and a match taken away tells nothing.
    library.run("update library.local_album_musicbrainz_releases set observed_at = now(), updated_at = now() where album_key = %s", library.key)
    library.run("update library.local_album_musicbrainz_releases set certainty_tier = 'cautious', uncertain_evidence = array['lengths']"
                " where album_key = %s", library.key)
    assert _waits(library) == before
    library.undecided()  # The row is deleted, as when the user unlinks the album.
    assert _waits(library) == before

    if back_by == "key":
        library.run("select library.look_again_at_right_covers(%s, array[%s]::text[])", library.library_id, library.key)
    else:
        library.matched()
    assert _waits(library) == {"state": "waiting", "priority": 3, "by_id_done": False, "free_look": True}


def test_a_cover_the_user_chose_is_not_looked_at_again_when_its_album_comes_to_another_release(library):
    chosen = {"cover_selection_origin": "user", "cover_selection_provenance": "explicit"}
    _found_right_for_another_release(library, **chosen)
    before = _waits(library), library.row(), library.files()

    library.matched()
    library.run("select library.look_again_at_right_covers(%s, array[%s]::text[])", library.library_id, library.key)

    assert (_waits(library), library.row(), library.files()) == before


def test_the_own_file_is_found_in_the_listing_kept_by_the_folder_resolved_for_the_albums_tracks(library):
    _anothers_cover_shown(library)
    own = _in_folder(library, "amber")
    # As for an album in part folders: its listing is kept by the folder above the one covers are written into.
    _listed(library, "cover.jpg", "front.jpg", kept_by=library.root.parent)

    assert _own_selected(library).asked == []

    assert Path(library.row()["cover_path"]).resolve() == own.resolve() and library.state_of()["reason"] == OWN_FROM_FOLDER


def test_a_second_look_at_an_album_that_shows_its_own_cover_from_its_folder_changes_nothing(library):
    _anothers_cover_shown(library, cover_selection_origin="user")
    _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    _own_selected(library)
    after = library.row(), library.files()
    kept = with_cover_check(library.config, library.id, None)[1]["candidate_cover_path"]
    assert kept == str(library.root / "cover.jpg") and library.state_of()["state"] == CONFIRMED

    # Nothing is left for another run of the check of existing covers, and a look the user asks for changes nothing.
    assert queue_existing_cover_checks(library.config) == 0
    assert ask_for_cover_check(library.config, library.id)
    library.check(None, web={FRONT: art("amber")}, times=2)
    assert (library.row(), library.files()) == after
    # A look that did not end is taken up again: it is told as what was done, and Undo stays.
    library.run("update library.album_cover_states set state = 'waiting', priority = 2, by_id_done = false, reason = null,"
                " next_attempt_at = now(), lease_owner = null, lease_expires_at = null where album_id = %s", library.id)
    library.check(None, web={FRONT: art("amber")})
    told = with_cover_check(library.config, library.id, None)[1]
    assert (library.row(), library.files()) == after
    assert (told["state"], told["reason"], told["candidate_cover_path"]) == (CONFIRMED, OWN_FROM_FOLDER, kept) and told["put_in"]


@pytest.mark.parametrize("users", ["a save that was accepted", "an ordered selection", "chosen in the app"])
def test_a_cover_the_user_chose_or_saved_is_never_replaced_by_one_in_the_folder(library, users):
    _anothers_cover_shown(library, **(OWNERS["chosen in the app"] if users == "chosen in the app" else {"cover_selection_origin": "user"}))
    if users == "an ordered selection":
        _chosen(library, "cover.jpg")
    elif users == "a save that was accepted":
        library.run("insert into library.album_cover_save_orders (album_id, accepted_order, changed_revision)"
                    " values (%s, nextval('library.cover_save_order'), 0) on conflict (album_id) do update"
                    " set accepted_order = excluded.accepted_order", library.id)
    _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    stop_cover_checks(library.config)
    before = library.row(), library.files()

    calls = _own_selected(library, times=2)

    assert calls.asked == [] and (library.row(), library.files()) == before
    assert not with_cover_check(library.config, library.id, None)[1]["put_in"]
    if users == "a save that was accepted":  # Told as before: only suggested.
        assert library.state_of()["state"] == NOT_SURE and with_cover_check(library.config, library.id, None)[1]["other_recording"]


@pytest.mark.parametrize("since, selected", [
    ("nothing", True), ("a save that was accepted", False), ("chosen in the app", False), ("an ordered selection", False),
    ("another origin", False)])
def test_the_own_file_is_selected_only_for_the_cover_as_it_was_judged_and_never_over_a_users_save_made_since(library, since, selected):
    """Read under the album's lock: what changed since the album was read refuses the selection."""
    library.cover("blue", 600, cover_selection_origin="user")
    own = _in_folder(library, "amber")
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    old = files.cover.read_bytes()
    if since == "a save that was accepted":
        library.run("insert into library.album_cover_save_orders (album_id, accepted_order, changed_revision)"
                    " values (%s, nextval('library.cover_save_order'), 0) on conflict (album_id) do update"
                    " set accepted_order = excluded.accepted_order", library.id)
    elif since == "chosen in the app":
        library.cover("blue", 600, **OWNERS["chosen in the app"])
    elif since == "an ordered selection":
        _chosen(library, "cover.jpg")
    elif since == "another origin":
        library.cover("blue", 600, cover_selection_origin="automatic")
    before, noted = (library.row(), library.files()), []

    done = covers.write_covers(asked, files, [own], over=old, instead=True, noted=lambda _connection, chosen: noted.append(len(chosen)))

    assert done is selected and noted == ([1] if selected else []) and library.files() == before[1]
    if selected:
        assert Path(library.row()["cover_path"]).resolve() == own.resolve()
    else:
        assert library.row() == before[0]


@pytest.mark.parametrize("known", ["not sure", "called wrong by a paid answer"])
def test_a_cover_that_is_not_proven_another_recordings_by_its_picture_is_never_replaced_by_one_in_the_folder(library, known):
    library.repository.save_other_recordings(GROUP, [], now=datetime.now(timezone.utc))
    library.cover("blue", 600, cover_selection_origin="user")
    library.matched()
    _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    album = library.repository.album(library.id)
    signature = read_picture((library.root / "cover.jpg").read_bytes())[0]
    library.repository.save_verdict(
        album, signature, Verdict(NOT_SURE, "It says so.") if known == "not sure" else Verdict(WRONG, "It says so.", clear=True),
        names=AlbumNames.of(album), provider="claude", model=FIRST_MODEL, now=datetime.now(timezone.utc))
    stop_cover_checks(library.config)
    assert queue_existing_cover_checks(library.config) == 1
    before = library.row(), library.files()

    library.check(None, web={FRONT: art("amber")}, times=2)

    assert (library.row(), library.files()) == before and not with_cover_check(library.config, library.id, None)[1]["put_in"]


@pytest.mark.parametrize("folder", ["another picture", "not listed", "listed without signatures", "a listing never read",
                                    "the setting is off", "not certainly its release"])
def test_only_a_listed_file_that_is_the_same_picture_as_the_certain_releases_front_is_selected(library, folder):
    _anothers_cover_shown(library, cover_selection_origin="user")
    if folder == "not certainly its release":
        library.matched("cautious")
    _in_folder(library, "green" if folder == "another picture" else "amber")
    if folder != "not listed":
        _listed(library, "cover.jpg", "front.jpg", signed=folder != "listed without signatures",
                indexed=0 if folder == "a listing never read" else 1)
    stop_cover_checks(library.config)
    queue_existing_cover_checks(library.config)
    before = library.row(), library.files()

    if folder == "the setting is off":
        _cover_fixes(library, "off")
    library.check(None, web={FRONT: art("amber")})

    told = with_cover_check(library.config, library.id, None)[1]
    if folder in ("the setting is off", "not certainly its release"):  # Told as before.
        assert (library.row(), library.files()) == before
        assert (told["state"], bool(told["other_recording"]), bool(told["put_in"])) == (NOT_SURE, True, False)
    else:
        # No file of the folder is selected as it is. The front its release's id proves is written, and the old picture kept.
        assert "selected_covers" not in library.row()["metadata"] and library.files()["cover-existing-1.jpg"] == before[1]["cover.jpg"]
        assert told["put_in"] and (told["state"], told["reason"]) == (CONFIRMED, OWN_FROM_RELEASE)
    # Nothing asks for the folder to be listed.
    assert library.run("select count(*) as listings from library.local_cover_inventories")[0]["listings"] == (folder != "not listed")


# --- Another recording's cover, and the album's own one by its certain release's id ---

_CHANGES = "select count(*) as changes from library.album_cover_changes where album_id = %s"


@pytest.mark.parametrize("origin", ["user", "automatic"])
def test_another_recordings_cover_gives_way_to_the_certain_releases_own_front_which_is_recorded_and_undo_brings_the_old_one_back(library, origin):
    from music_app.services.cover_changes import applied_cover_changes, last_cover_change
    from music_app.services.picture_signature import same_picture

    _anothers_cover_shown(library, cover_selection_origin=origin)
    stop_cover_checks(library.config)  # No question is asked, so no approval is needed.
    before, old, names = library.row(), library.files()["cover.jpg"], sorted(library.files())

    calls = _own_selected(library)

    # The front was written as the album's cover, and the picture it had is kept beside it.
    files, row = library.files(), library.row()
    assert calls.asked == [] and sorted(files) == sorted([*names, "cover-existing-1.jpg"])
    assert files["cover-existing-1.jpg"] == old != files["cover.jpg"]
    assert Path(row["cover_path"]).resolve() == (library.root / "cover.jpg").resolve()
    assert same_picture(read_picture((library.root / "cover.jpg").read_bytes())[0], read_picture(art("amber"))[0])
    metadata = row["metadata"]
    assert metadata["cover_selection_origin"] == "automatic" and metadata.get("cover_selection_provenance") != "explicit"
    assert "selected_covers" not in metadata and (metadata["local_cover_width"], metadata["local_cover_height"]) == (1400, 1400)
    assert Path(library.state["file_cache"][library.track]["cover_path"]).resolve() == Path(row["cover_path"]).resolve()
    # An automatic change is no save of the user's.
    assert not library.run("select 1 from library.album_cover_save_orders where album_id = %s and accepted_order is not null", library.id)
    state = library.state_of()
    assert (state["state"], state["reason"], state["lease_owner"]) == (CONFIRMED, OWN_FROM_RELEASE, None)
    # Cover Look Up tells it with Undo, which is given the file that keeps the cover the album had.
    kept = str(library.root / "cover-existing-1.jpg")
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] and told["candidate_cover_path"] == kept and told["other_recording"] is None
    # One row of what was done, and one Log History entry, written with it.
    recorded = library.run("select kind, reason, previous_cover_path, previous_cover_revision, previous_cover_origin, kept_cover_path,"
                           " new_cover_path, new_cover_width, new_cover_height, ended_as from library.album_cover_changes"
                           " where album_id = %s", library.id)
    assert len(recorded) == 1 and Path(recorded[0].pop("new_cover_path")).resolve() == (library.root / "cover.jpg").resolve()
    assert recorded == [{"kind": "own_from_release", "reason": OWN_FROM_RELEASE, "previous_cover_path": before["cover_path"],
                         "previous_cover_revision": before["metadata"]["cover_revision"], "previous_cover_origin": origin,
                         "kept_cover_path": kept, "new_cover_width": 1400, "new_cover_height": 1400, "ended_as": None}]
    change = last_cover_change(library.config, library.id)
    assert (change["kind"], change["reason"], change["ended_as"], change["can_undo"]) == ("own_from_release", OWN_FROM_RELEASE, None, True)
    assert datetime.fromisoformat(change["undo_until"]) - datetime.fromisoformat(change["changed_at"]) == timedelta(days=7)
    page = applied_cover_changes(library.config, library.library_id)
    # Another library's list holds none of it.
    assert applied_cover_changes(library.config, library.library_id + 1) == {"changes": [], "next_before": None}
    listed = page["changes"]
    assert [(item["id"], item["album_id"], item["album_key"], item["album_title"], item["can_undo"], item["ended_as"])
            for item in listed] == [(change["id"], library.id, library.key, TITLE, True, None)]
    assert page["next_before"] is None and listed[0]["undo_until"] == change["undo_until"]
    assert applied_cover_changes(library.config, library.library_id, before=change["id"]) == {"changes": [], "next_before": None}
    assert not any("path" in name for name in listed[0])  # No path leaves the readers.
    # Newest first, a page at a time: the next page starts before the last row of this one.
    library.run("insert into library.album_cover_changes (library_id, album_id, kind, reason, kept_cover_path, new_cover_path)"
                " select library_id, album_id, 'recorded_later', 'Replaced by the cover check.', 'an older file', new_cover_path"
                " from library.album_cover_changes where id = %s", change["id"])
    first = applied_cover_changes(library.config, library.library_id, limit=1)
    assert first["next_before"] == first["changes"][0]["id"] > change["id"] and first["changes"][0]["can_undo"] is False
    assert [item["id"] for item in applied_cover_changes(library.config, library.library_id, before=first["next_before"], limit=1)["changes"]] == [change["id"]]
    library.run("delete from library.album_cover_changes where id = %s", first["next_before"])
    logged = library.run("select payload ->> 'message' as message, payload ->> 'action' as action from ops.log_history_events"
                         " where payload ->> 'event_type' = 'cover_replaced'")
    assert logged == [{"message": OWN_FROM_RELEASE, "action": "Cover replaced"}]
    # Cover Look Up is told until when Undo is offered.
    assert (told["can_undo"], told["undo_until"]) == (True, change["undo_until"])
    # After seven days the change is listed as applied, without Undo, and Cover Look Up offers none.
    library.run("update library.album_cover_changes set changed_at = now() - interval '8 days' where album_id = %s", library.id)
    assert last_cover_change(library.config, library.id)["can_undo"] is False
    late = with_cover_check(library.config, library.id, None)[1]
    assert late["put_in"] and late["can_undo"] is False and datetime.fromisoformat(late["undo_until"]) < datetime.now(timezone.utc)
    library.run("update library.album_cover_changes set changed_at = now() where album_id = %s", library.id)

    # Undo, as Cover Look Up saves it: the kept file is selected, as the user's choice, and the change is stamped.
    _chosen(library, "cover-existing-1.jpg")
    undone = library.row()
    assert Path(undone["cover_path"]).resolve() == (library.root / "cover-existing-1.jpg").resolve() and library.files() == files
    assert undone["metadata"]["cover_revision"] == old and undone["metadata"]["cover_selection_provenance"] == "explicit"
    told = with_cover_check(library.config, library.id, None)[1]
    assert library.state_of()["state"] == "chosen" and not told["put_in"] and told["candidate_cover_path"] is None
    change = last_cover_change(library.config, library.id)
    assert (change["ended_as"], change["can_undo"]) == ("undone", False) and change["ended_at"] is not None

    # Looked at again, the front is not written a second time, and nothing more is recorded.
    queue_existing_cover_checks(library.config)
    library.check(None, web={FRONT: art("amber")}, times=2)
    assert (library.row(), library.files()) == (undone, files) and library.run(_CHANGES, library.id) == [{"changes": 1}]


def test_a_cover_selected_from_the_albums_folder_is_recorded_and_undo_stamps_it(library):
    from music_app.services.cover_changes import last_cover_change

    _anothers_cover_shown(library, cover_selection_origin="user")
    own = _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    before = library.row()

    _own_selected(library)

    recorded = library.run("select kind, reason, previous_cover_path, previous_cover_origin, kept_cover_path, new_cover_path,"
                           " new_cover_width, new_cover_height, ended_as from library.album_cover_changes where album_id = %s", library.id)
    assert len(recorded) == 1 and Path(recorded[0].pop("new_cover_path")).resolve() == own.resolve()
    assert recorded == [{"kind": "own_from_folder", "reason": OWN_FROM_FOLDER, "previous_cover_path": before["cover_path"],
                         "previous_cover_origin": "user", "kept_cover_path": before["cover_path"], "new_cover_width": 1000,
                         "new_cover_height": 1000, "ended_as": None}]
    assert last_cover_change(library.config, library.id)["can_undo"] is True
    assert library.run("select payload ->> 'message' as message from ops.log_history_events"
                       " where payload ->> 'event_type' = 'cover_replaced'") == [{"message": OWN_FROM_FOLDER}]

    _chosen(library, "cover.jpg")

    change = last_cover_change(library.config, library.id)
    assert (change["ended_as"], change["can_undo"]) == ("undone", False) and library.run(_CHANGES, library.id) == [{"changes": 1}]


def test_a_replacement_that_has_no_record_gets_one_from_what_the_album_keeps_when_it_is_next_looked_at(library):
    from music_app.services.cover_changes import last_cover_change

    _anothers_cover_shown(library, cover_selection_origin="user")
    stop_cover_checks(library.config)
    _own_selected(library)
    kept = str(library.root / "cover-existing-1.jpg")
    # As after a replacement made before changes were recorded: the album keeps the old picture, and no row tells of it.
    library.run("delete from library.album_cover_changes where album_id = %s", library.id)
    assert library.repository.album(library.id)["replacement_unrecorded"] is True
    assert with_cover_check(library.config, library.id, None)[1]["undo_until"] is None

    for _look in range(2):  # Once: a second look finds its record.
        assert ask_for_cover_check(library.config, library.id)
        library.check(None, web={FRONT: art("amber")}, times=2)
        recorded = library.run("select kind, reason, kept_cover_path, new_cover_path, new_cover_width, new_cover_height, ended_as"
                               " from library.album_cover_changes where album_id = %s", library.id)
        assert recorded == [{"kind": "recorded_later", "reason": "Replaced by the cover check.", "kept_cover_path": kept,
                             "new_cover_path": library.row()["cover_path"], "new_cover_width": 1400, "new_cover_height": 1400,
                             "ended_as": None}]
        assert library.repository.album(library.id)["replacement_unrecorded"] is False
    # Undo is there as before, for a week from the record.
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] and told["can_undo"] is True and told["undo_until"] == last_cover_change(library.config, library.id)["undo_until"]
    # An album whose cover the app never replaced gets none.
    library.run("delete from library.album_cover_changes where album_id = %s", library.id)
    library.run("update library.album_cover_states set replaced_cover_path = null where album_id = %s", library.id)
    assert library.repository.album(library.id)["replacement_unrecorded"] is False


def test_a_third_cover_chosen_in_the_app_ends_an_automatic_change_as_replaced_by_the_user_and_not_as_undone(library):
    from music_app.services.cover_changes import last_cover_change

    _anothers_cover_shown(library, cover_selection_origin="user")
    stop_cover_checks(library.config)
    _own_selected(library)
    assert last_cover_change(library.config, library.id)["ended_as"] is None
    _in_folder(library, "green", name="third.jpg")

    _chosen(library, "third.jpg")  # Neither the cover the app put in, nor the one the album had.

    change = last_cover_change(library.config, library.id)
    assert (change["ended_as"], change["can_undo"]) == ("replaced_by_user", False) and change["ended_at"] is not None


def test_with_automatic_cover_fixes_off_the_certain_releases_front_is_not_written_and_turned_on_again_it_is(library):
    _anothers_cover_shown(library)
    _cover_fixes(library, "off")
    stop_cover_checks(library.config)  # Else the cover waits for the question about it.
    before = library.row(), library.files()

    assert _own_selected(library).asked == [] and (library.row(), library.files()) == before
    told = with_cover_check(library.config, library.id, None)[1]
    assert (told["state"], bool(told["other_recording"]), bool(told["put_in"])) == (NOT_SURE, True, False)
    assert library.run(_CHANGES, library.id) == [{"changes": 0}]

    # Turned on again, the album's next look writes it: an album told as another recording's waits for the pass again.
    _cover_fixes(library, "automatic")
    assert _own_selected(library).asked == []
    assert library.files()["cover-existing-1.jpg"] == before[1]["cover.jpg"] and library.state_of()["reason"] == OWN_FROM_RELEASE


def test_without_a_claude_key_and_while_cover_checks_are_off_the_certain_releases_front_is_still_written(library):
    _anothers_cover_shown(library)
    stop_cover_checks(library.config)
    old = library.files()["cover.jpg"]
    assert queue_existing_cover_checks(library.config) == 1

    library.check(None, web={FRONT: art("amber")})  # None: this server has no key to ask anyone with.

    assert library.files()["cover-existing-1.jpg"] == old and library.state_of()["reason"] == OWN_FROM_RELEASE
    assert library.run("select count(*) as asked from library.album_cover_verdicts")[0]["asked"] == 0


@pytest.mark.parametrize("users", ["a save that was accepted", "an ordered selection", "chosen in the app"])
def test_a_cover_the_user_chose_or_saved_is_never_replaced_by_the_certain_releases_front(library, users):
    _anothers_cover_shown(library, **(OWNERS["chosen in the app"] if users == "chosen in the app" else {"cover_selection_origin": "user"}))
    if users == "an ordered selection":
        _chosen(library, "cover.jpg")
    elif users == "a save that was accepted":
        library.run("insert into library.album_cover_save_orders (album_id, accepted_order, changed_revision)"
                    " values (%s, nextval('library.cover_save_order'), 0) on conflict (album_id) do update"
                    " set accepted_order = excluded.accepted_order", library.id)
    stop_cover_checks(library.config)
    before = library.row(), library.files()

    calls = _own_selected(library, times=2)

    assert calls.asked == [] and (library.row(), library.files()) == before
    assert not with_cover_check(library.config, library.id, None)[1]["put_in"] and library.run(_CHANGES, library.id) == [{"changes": 0}]


@pytest.mark.parametrize("since, written", [
    ("nothing", True), ("a save that was accepted", False), ("chosen in the app", False), ("an ordered selection", False),
    ("another origin", False)])
def test_a_cover_is_written_only_over_the_one_that_was_judged_and_never_over_a_users_save_made_since(library, since, written):
    """Read with the write itself, under the lock every cover write takes: a save made between the look and the write wins."""
    from music_app.services.cover_judgment_apply import NewCover

    library.cover("blue", 600, cover_selection_origin="user")
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    old = files.cover.read_bytes()
    if since == "a save that was accepted":
        library.run("insert into library.album_cover_save_orders (album_id, accepted_order, changed_revision)"
                    " values (%s, nextval('library.cover_save_order'), 0) on conflict (album_id) do update"
                    " set accepted_order = excluded.accepted_order", library.id)
    elif since == "chosen in the app":
        library.cover("blue", 600, **OWNERS["chosen in the app"])
    elif since == "an ordered selection":
        _chosen(library, "cover.jpg")
    elif since == "another origin":
        library.cover("blue", 600, cover_selection_origin="automatic")
    before = library.row(), library.files()

    kept = covers.replace_cover(asked, files, NewCover(art("amber"), "cover_art_archive"), over=old)

    assert (kept is not None) is written
    if written:
        assert Path(kept).name == "cover-existing-1.jpg" and library.files()["cover-existing-1.jpg"] == before[1]["cover.jpg"]
        assert library.row()["metadata"]["cover_selection_origin"] == "automatic"
    else:
        assert (library.row(), library.files()) == before


class _OnlinePick:
    """An online cover the user picks: downloaded as cover.jpg before the save's transaction, as the route does it."""

    def __init__(self, library, monkeypatch):
        from music_app.routes import api_wave_d_asgi_routes as routes
        from music_app.services.cover_workflow import prepare_remote_cover_bytes_for_authoritative_write

        image = art("green", 900)
        self._library, self._routes, self._generation = library, routes, uuid4()
        self.chosen = prepare_remote_cover_bytes_for_authoritative_write(image)
        monkeypatch.setattr(routes, "fetch_remote_cover_bytes", lambda _url, config: (image, "image/jpeg"))
        self.offer()

    def offer(self):
        run = self._library.run
        run("delete from library.local_album_cover_candidate_snapshots where album_id = %s", self._library.id)
        run("insert into library.local_album_cover_candidate_snapshots (album_id, search_generation, search_kind, status, candidates)"
            " values (%s, %s, 'manual', 'completed', %s::jsonb)", self._library.id, self._generation, json.dumps([{
                "id": "candidate", "source": "itunes", "source_label": "Apple Music", "art_kind": "cover",
                "url": "https://img.example.test/chosen.jpg", "width": 900, "height": 900}]))

    def download(self):
        self.payload = {"expected_revision": 0, "mutation_id": str(uuid4()), "references": [
            {"kind": "remote", "candidate_id": "candidate", "candidate_generation": str(self._generation)}]}
        self._downloads = self._routes._download_online_cover_choices(
            self._library.config, album_id=self._library.id, album_root=self._library.root, payload=self.payload)
        assert (self._library.root / "cover.jpg").read_bytes() == self.chosen

    def save(self):
        try:
            saved = persist_ordered_cover_selection_for_config(
                self._library.config, track_paths={self._library.track}, album_root=self._library.root,
                expected_album_id=self._library.id, **self.payload,
                downloads=self._downloads.paths, settle_written=self._downloads.settle_written)
        except Exception:
            self._downloads.undo()
            raise
        self._downloads.finish()
        return saved


def _downloaded_right_before_the_checks_write(monkeypatch, pick):
    """The user's download lands when the check has found the folder as it judged it, right before it writes."""
    from music_app.services import cover_judgment_apply

    write, landed = cover_judgment_apply.write_prepared_remote_cover_bytes, []

    def write_after_the_download(folder, prepared):
        if not landed:
            pick.download()  # Reads only: the check holds its album's row by now.
            landed.append(folder)
        return write(folder, prepared)
    monkeypatch.setattr(cover_judgment_apply, "write_prepared_remote_cover_bytes", write_after_the_download)
    return landed


def _shows_the_picked_cover(library, pick):
    row, cover = library.row(), library.root / "cover.jpg"
    assert Path(row["cover_path"]).resolve() == cover.resolve() and cover.read_bytes() == pick.chosen
    assert row["metadata"]["cover_revision"] == hashlib.sha256(pick.chosen).hexdigest()
    assert row["metadata"]["cover_selection_origin"] == "user" and len(row["metadata"]["selected_covers"]) == 1
    assert library.state_of()["state"] == "chosen"
    assert library.run("select 1 from library.album_cover_save_orders where album_id = %s and accepted_order is not null", library.id)
    # The check does not put its cover in again over the user's.
    assert not library.check(web={FRONT: art("amber")})[0]["processed"] and cover.read_bytes() == pick.chosen


def test_a_users_downloaded_cover_wins_over_a_cover_the_check_writes_between_its_download_and_its_save(library, monkeypatch):
    """The save recognises the file the check wrote as an automatic write, by the proof every automatic writer leaves on
    the album, puts the user's picture back and is saved."""
    library.matched()
    pick = _OnlinePick(library, monkeypatch)
    landed = _downloaded_right_before_the_checks_write(monkeypatch, pick)
    library.check(web={FRONT: art("amber")})

    # The check's write landed: without it this proves nothing.
    row, written = library.row(), (library.root / "cover.jpg").read_bytes()
    assert len(landed) == 1 and written != pick.chosen and row["metadata"]["cover_selection_origin"] == "automatic"
    assert row["metadata"]["cover_automatic_write"]["revision"] == row["metadata"]["cover_revision"] == hashlib.sha256(written).hexdigest()
    assert library.run(_CHANGES, library.id) == [{"changes": 1}]
    pick.offer()  # The check may have recorded a search of its own.

    assert pick.save()["changed"] is True

    _shows_the_picked_cover(library, pick)
    # What the app did is told truthfully: its change ended by the user's own choice of another cover.
    assert library.run("select ended_as, ended_at is not null as ended from library.album_cover_changes where album_id = %s",
                       library.id) == [{"ended_as": "replaced_by_user", "ended": True}]


def test_a_download_that_meets_the_check_replacing_a_cover_leaves_the_album_as_it_was_and_wins_when_tried_again(library, monkeypatch):
    """Both the download and the check's write keep a copy of the cover they replace. Two copies in one write tell the
    check that somebody else wrote meanwhile: it takes its write back. The save finds its picture gone and is refused."""
    from music_app.services.user_cover_choice import ChosenImageChanged

    _anothers_cover_shown(library)
    stop_cover_checks(library.config)  # No question is asked, so no approval is needed.
    before = library.row(), library.files()
    pick = _OnlinePick(library, monkeypatch)
    landed = _downloaded_right_before_the_checks_write(monkeypatch, pick)
    _own_selected(library)

    assert len(landed) == 1 and (library.row(), library.files()) == before
    assert library.run(_CHANGES, library.id) == [{"changes": 0}]
    pick.offer()  # The check may have recorded a search of its own.
    with pytest.raises(ChosenImageChanged):
        pick.save()
    assert (library.row(), library.files()) == before

    pick.download()
    assert pick.save()["changed"] is True

    _shows_the_picked_cover(library, pick)
    assert before[1]["cover.jpg"] in library.files().values()  # The cover the album came with is still in its folder.


def test_a_users_save_older_than_the_apps_selection_of_the_albums_own_file_is_refused_readably_and_wins_when_tried_again(library, monkeypatch):
    """The app selects the album's own file from its folder while the user's Cover Look Up is open. That is a selection,
    not a file write, so the ordered save's own rule decides: the save that holds the older selection revision is
    refused, and the same choice made again with the revision of now is saved."""
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services.cover_workflow import prepare_remote_cover_bytes_for_authoritative_write
    from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict

    _anothers_cover_shown(library)
    own = _in_folder(library, "amber")
    _listed(library, "cover.jpg", "front.jpg")
    stop_cover_checks(library.config)  # No question is asked, so no approval is needed.
    image, generation = art("green", 900), uuid4()
    chosen = prepare_remote_cover_bytes_for_authoritative_write(image)
    monkeypatch.setattr(routes, "fetch_remote_cover_bytes", lambda _url, config: (image, "image/jpeg"))
    candidate = {"id": "candidate", "source": "itunes", "source_label": "Apple Music", "art_kind": "cover",
                 "url": "https://img.example.test/chosen.jpg", "width": 900, "height": 900}

    def offer_the_candidate():
        library.run("delete from library.local_album_cover_candidate_snapshots where album_id = %s", library.id)
        library.run("insert into library.local_album_cover_candidate_snapshots (album_id, search_generation, search_kind, status, candidates)"
                    " values (%s, %s, 'manual', 'completed', %s::jsonb)", library.id, generation, json.dumps([candidate]))

    def save(revision):
        """As the route does it: the download, the save, and the folder put back when the save is refused."""
        payload = {"expected_revision": revision, "mutation_id": str(uuid4()),
                   "references": [{"kind": "remote", "candidate_id": "candidate", "candidate_generation": str(generation)}]}
        downloads = routes._download_online_cover_choices(library.config, album_id=library.id, album_root=library.root, payload=payload)
        assert (library.root / "cover.jpg").read_bytes() == chosen
        try:
            saved = persist_ordered_cover_selection_for_config(
                library.config, track_paths={library.track}, album_root=library.root, expected_album_id=library.id, **payload,
                downloads=downloads.paths, settle_written=downloads.settle_written)
        except Exception:
            downloads.undo()
            raise
        downloads.finish()
        return saved

    # The user's Look Up is open on the album as it came: its selection revision is 0.
    opened_at = library.row()["metadata"].get("selected_covers_revision", 0)
    _own_selected(library)
    row = library.row()
    assert Path(row["cover_path"]).resolve() == own.resolve() and library.state_of()["reason"] == OWN_FROM_FOLDER
    assert row["metadata"]["selected_covers_revision"] == opened_at + 1 and library.run(_CHANGES, library.id) == [{"changes": 1}]
    offer_the_candidate()
    before = library.row(), library.files()

    with pytest.raises(OrderedCoverSelectionConflict, match="The cover selection changed. Reload before saving again."):
        save(opened_at)

    # Refused: the album and its folder are as the app left them, and what the user picked is still offered.
    assert (library.row(), library.files()) == before
    offered = library.run("select search_generation, candidates from library.local_album_cover_candidate_snapshots where album_id = %s", library.id)
    assert [(str(item["search_generation"]), item["candidates"]) for item in offered] == [(str(generation), [candidate])]
    assert library.run("select ended_as from library.album_cover_changes where album_id = %s", library.id) == [{"ended_as": None}]

    # The same choice with the revision of now is saved: the album shows the user's cover, as chosen.
    assert save(row["metadata"]["selected_covers_revision"])["changed"] is True
    row, files, cover = library.row(), library.files(), library.root / "cover.jpg"
    assert Path(row["cover_path"]).resolve() == cover.resolve() and cover.read_bytes() == chosen
    assert row["metadata"]["cover_selection_origin"] == "user" and len(row["metadata"]["selected_covers"]) == 1
    assert row["metadata"]["cover_revision"] == hashlib.sha256(chosen).hexdigest() and library.state_of()["state"] == "chosen"
    # Both pictures the album had are still files of its folder, and the app's change ended by the user's choice of another
    # cover: the download took the name of the file the change kept, and is told from it by its picture.
    assert {before[1]["cover.jpg"], before[1]["front.jpg"]} <= set(files.values())
    assert library.run("select ended_as from library.album_cover_changes where album_id = %s", library.id) == [{"ended_as": "replaced_by_user"}]


@pytest.mark.parametrize("edge, written", [(299, False), (400, True), (800, True)])
def test_the_certain_releases_front_is_written_from_300_px_and_a_small_one_stays_known_as_poor_art_by_its_saved_size(library, edge, written):
    from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge

    _anothers_cover_shown(library)
    stop_cover_checks(library.config)
    queue_existing_cover_checks(library.config)
    before = library.row(), library.files()

    library.check(None, web={FRONT: art("amber", edge)})

    if not written:
        assert (library.row(), library.files()) == before and library.run(_CHANGES, library.id) == [{"changes": 0}]
        return
    assert library.state_of()["reason"] == OWN_FROM_RELEASE and library.files()["cover-existing-1.jpg"] == before[1]["cover.jpg"]
    # What tells poor art reads the saved size of the cover: "Poor art quality" lists a cover under 600 on a side, and
    # the search for better art takes every album whose cover is shorter than the app wants one (0311's index).
    metadata = library.row()["metadata"]
    assert (metadata["local_cover_width"], metadata["local_cover_height"]) == (edge, edge)
    shortest = library.run("select library.album_cover_min_edge(cover_path, metadata) as edge from library.local_albums where id = %s", library.id)
    assert shortest == [{"edge": edge}] and edge < automatic_cover_repair_minimum_edge()


def test_an_uncertain_match_writes_nothing_before_the_check(library):
    library.matched(tier="cautious")
    library.check(web={FRONT: art("amber")})
    assert library.row()["cover_path"] is None and "cover.jpg" not in library.files()
    assert library.state_of()["state"] == "waiting" and library.state_of()["by_id_done"] is True
    # Nothing is judged without a key, nor with the switch off.
    stop_cover_checks(library.config)
    assert not library.check()[0]["processed"] and not library.check(Calls())[0]["processed"]


def test_a_better_cover_replaces_an_automatic_one_after_the_check_and_the_old_file_is_kept(library):
    library.cover("blue", cover_selection_origin="automatic")
    old = library.files()["cover.jpg"]
    library.found(candidate(FOUND))

    library.check(Calls(BAD, said()), web={FOUND: art("amber")}, times=2)

    files = library.files()
    assert files["cover.jpg"] != old and old in files.values()
    assert library.row()["metadata"]["cover_selection_origin"] == "automatic" and library.state_of()["state"] == CONFIRMED


def test_an_album_with_two_covers_shows_both_in_its_first_artbox_original_first(library):
    current = library.cover("blue", 1400, cover_selection_origin="automatic")
    library.found(*TWO_DATED)
    before = library.files()

    library.check(Calls(said(), said(), {"verdict": "two_covers", "reason": "Reissue art."}),
                  web={FOUND: art("amber"), REISSUE: art("blue", 600)}, times=2)

    row = library.row()
    selected = row["metadata"]["selected_covers"]
    assert len(selected) == 2 and selected[1]["path"] == str(current) and row["cover_path"] == selected[0]["path"]
    assert row["metadata"]["cover_selection_origin"] == "automatic" and row["metadata"].get("cover_selection_provenance") != "explicit"
    assert {name: value for name, value in library.files().items() if name in before} == before
    assert len(library.files()) == len(before) + 1
    assert library.run("select count(*) as rows from library.local_album_additional_artworks where album_id = %s", library.id) == [{"rows": 0}]
    # What the app shows now is settled: it never adds or reorders again.
    library.found(candidate("https://images.example/third.jpg"))
    assert library.state_of()["state"] == CONFIRMED and not library.check(Calls())[0]["processed"]


OWNERS = {
    "chosen in the app": {"cover_selection_origin": "user", "cover_selection_provenance": "explicit"},
    "said to be the user's by an older version": {"cover_selection_origin": "user"},
    "explicit without an origin": {"cover_selection_provenance": "explicit"},
    "an ordered selection": {"cover_selection_origin": "user", "cover_selection_provenance": "explicit", "selected_covers_revision": 1},
}


@pytest.mark.parametrize("choice", OWNERS)
@pytest.mark.parametrize("moment", ["before", "queued", "while judging"])
def test_a_cover_the_owner_chose_is_never_changed(library, choice, moment):
    """Whenever the choice is made: before anything is queued, while it waits, or while the question is out."""
    metadata = dict(OWNERS[choice])
    if choice == "an ordered selection":
        metadata["selected_covers"] = [{"selection_id": "one", "kind": "local", "path": str(library.root / "cover.jpg")}]

    def choose_cover():
        library.cover("green", 600, **metadata)

    if moment == "before":
        choose_cover()
    else:
        library.cover("blue", 600, cover_selection_origin="automatic")
    library.matched()
    library.found(candidate(FOUND))
    if moment == "queued":
        choose_cover()
    calls = Calls(BAD, said(), said(), said())
    if moment == "while judging":
        ask = calls.ask_providers

        def ask_while_the_owner_chooses(request):
            if len(calls.asked) == 0:
                choose_cover()
            return ask(request)
        calls.ask_providers = ask_while_the_owner_chooses

    chosen = {}
    if moment != "while judging":
        chosen = {"row": library.row(), "files": library.files()}
    library.check(calls, web={FRONT: art("amber"), FOUND: art("amber")}, times=4)

    row = library.row()
    if chosen:
        assert (row, library.files()) == (chosen["row"], chosen["files"]) and calls.asked == []
    assert row["cover_path"] == str(library.root / "cover.jpg")
    assert (library.root / "cover.jpg").read_bytes() == art("green", 600)
    assert {name: row["metadata"].get(name) for name in metadata} == metadata


def test_an_explicit_choice_of_no_cover_stays(library):
    library.cover(None, cover_selection_origin="user", cover_selection_provenance="explicit", selected_covers=[], selected_covers_revision=1)
    library.matched()
    before = library.row(), library.files()
    library.check(Calls(), web={FRONT: art("amber")}, times=2)
    assert (library.row(), library.files()) == before and library.state_of()["state"] == "chosen"


@pytest.mark.parametrize("writer", ["one", "two"])
def test_both_writers_refuse_a_choice_made_since_the_album_was_read(library, writer):
    from music_app.services.cover_judgment_apply import NewCover

    library.cover("blue", 600, cover_selection_origin="automatic")
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    old = files.cover.read_bytes()
    library.cover("green", 600, cover_selection_origin="user", cover_selection_provenance="explicit")
    before = library.row(), library.files()
    new = NewCover(art("amber"), "deezer")

    written = covers.write_cover(asked, files, new, over=old) if writer == "one" \
        else covers.write_covers(asked, files, [files.cover, new], over=old)

    assert written is False and (library.row(), library.files()) == before


@pytest.mark.parametrize("writer", ["one", "two", "behind"])
@pytest.mark.parametrize("choice", OWNERS)
def test_both_writers_refuse_a_choice_that_left_the_file_as_it_was(library, writer, choice):
    """The user chose the very cover the album showed: no file differs, and only what the album says of it, read
    under its lock, can refuse the writer."""
    from music_app.services.cover_judgment_apply import NewCover

    library.cover("blue", 600, cover_selection_origin="automatic")
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    old = files.cover.read_bytes()
    metadata = dict(OWNERS[choice])
    if choice == "an ordered selection":
        metadata["selected_covers"] = [{"selection_id": "one", "kind": "local", "path": str(library.root / "cover.jpg")}]
    library.cover("blue", 600, **metadata)
    assert files.cover.read_bytes() == old
    before = library.row(), library.files()
    new = NewCover(art("amber"), "deezer")

    written = covers.write_cover(asked, files, new, over=old) if writer == "one" \
        else covers.write_covers(asked, files, [files.cover, new], over=old, behind=writer == "behind")

    if writer == "behind" and choice == "said to be the user's by an older version":
        # No choice made in the app: covers may go behind it, and it stays the first and the user's.
        row = library.row()
        assert written is True and row["cover_path"] == before[0]["cover_path"] and files.cover.read_bytes() == old
        assert row["metadata"]["cover_selection_origin"] == "user" and row["metadata"]["selected_covers"][0]["path"] == str(files.cover)
        return
    assert written is False and (library.row(), library.files()) == before


def test_covers_are_not_put_beside_a_cover_the_album_no_longer_shows(library):
    from music_app.services.cover_judgment_apply import NewCover

    library.cover("blue", 600, cover_selection_origin="automatic")
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    other = library.root / "front.jpg"
    other.write_bytes(files.cover.read_bytes())
    library.run("update library.local_albums set cover_path = %s where id = %s", str(other), library.id)
    before = library.row(), library.files()

    assert covers.write_covers(asked, files, [files.cover, NewCover(art("amber"), "deezer")], over=files.cover.read_bytes()) is False
    assert (library.row(), library.files()) == before


def test_a_file_put_in_the_covers_place_while_the_save_waits_is_not_put_second(library, monkeypatch):
    """The cover is compared once more under the album's lock, just before the save is kept."""
    from music_app.services import cover_judgment_apply
    from music_app.services.cover_judgment_apply import NewCover

    library.cover("blue", 600, cover_selection_origin="automatic")
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    old = files.cover.read_bytes()
    save = cover_judgment_apply.persist_ordered_cover_selection_for_config

    def save_after_the_owner_replaced_the_file(*args, **how):
        files.cover.write_bytes(art("green", 600))
        return save(*args, **how)
    monkeypatch.setattr(cover_judgment_apply, "persist_ordered_cover_selection_for_config", save_after_the_owner_replaced_the_file)

    assert covers.write_covers(asked, files, [NewCover(art("amber"), "deezer"), files.cover], over=old) is False
    assert "selected_covers" not in library.row()["metadata"] and files.cover.read_bytes() == art("green", 600)
    assert sorted(path.name for path in library.root.glob("cover*")) == ["cover.jpg"]


def test_a_try_that_was_stopped_leaves_no_second_copy_of_a_cover(library):
    """The file of a stopped try is found by its content and used: the folder gets one file a cover."""
    from music_app.services.cover_judgment_apply import NewCover
    from music_app.services.cover_workflow import prepare_remote_cover_bytes_for_authoritative_write

    library.cover("blue", 600, cover_selection_origin="automatic")
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    (library.root / "cover-2.jpg").write_bytes(prepare_remote_cover_bytes_for_authoritative_write(art("amber")))

    assert covers.write_covers(asked, files, [files.cover, NewCover(art("amber"), "deezer")], over=files.cover.read_bytes(), behind=True) is True
    assert [item["path"] for item in library.row()["metadata"]["selected_covers"]] == [str(files.cover), str(library.root / "cover-2.jpg")]
    assert sorted(path.name for path in library.root.glob("cover*")) == ["cover-2.jpg", "cover.jpg"]


def test_not_sure_stands_in_cover_look_up_with_its_reason_and_changes_nothing(library):
    library.cover("blue", 600, cover_selection_origin="automatic")
    library.found(candidate(FOUND))
    before = library.row()["cover_path"], library.files()
    silent = said(NOT_SURE, artist="not_shown", album="not_shown", reason="No text on it.")

    library.check(Calls(said(), silent, silent), web={FOUND: art("amber")}, times=2)

    assert (library.row()["cover_path"], library.files()) == before
    snapshot = library.run("select * from library.local_album_cover_candidate_snapshots where album_id = %s", library.id)[0]
    assert snapshot["automatic_improvement_candidate_id"] == FOUND and snapshot["automatic_improvement_revision"] == 1
    shown = with_cover_check(library.config, library.id, snapshot)[0]["candidates"][0]
    assert shown["check"] == {"verdict": NOT_SURE, "reason": "No text on it."}


def test_one_verdict_per_picture_and_album_and_a_new_name_asks_again(library):
    album = library.repository.album(library.id)
    names = AlbumNames("Amberline", "Amber Cedar", 1993)
    for verdict in (NOT_SURE, RIGHT):
        library.repository.save_verdict(album, "v1:1:1:AAAA", Verdict(verdict, "r"), names=names, provider="claude",
                                        model="m", now=datetime.now(timezone.utc))
    for same in (names, AlbumNames("AMBERLINE", "Amber Cedar (Deluxe Edition)", 1993)):
        assert [row["verdict"] for row in library.repository.verdicts(album, same)] == [RIGHT]
    for other in (AlbumNames("Amberline", "Amber Cedar (Live)", 1993), AlbumNames("Amberline", "Amber Cedar", 2013)):
        assert library.repository.verdicts(album, other) == []


def _asked_twice(library):
    """Two paid answers about an album without a certain release: its own cover is wrong, a found one is right."""
    library.cover("blue", 600, cover_selection_origin="automatic")
    library.found(candidate(FOUND))
    library.check(calls := Calls(BAD, said()), web={FOUND: art("amber")}, times=2)
    assert len(calls.asked) == 2 and library.state_of()["state"] == CONFIRMED


def test_an_album_corrected_where_it_stands_is_looked_at_again_without_a_question(library):
    _asked_twice(library)
    library.run("update library.local_albums set corrected_title = upper(title) || ' (Deluxe Edition)' where id = %s", library.id)
    assert library.state_of()["state"] == "waiting"
    library.check(calls := Calls(), web={FOUND: art("amber")}, times=2)
    assert calls.asked == [] and library.state_of()["state"] == CONFIRMED


def test_an_answer_stored_without_its_album_says_it_when_it_is_brought_in_again(library):
    _asked_twice(library)
    exported, _last = export_cover_answers(library.config, library.library_id, "picture")
    library.run("update library.album_cover_verdicts set same_album = null")
    before_it_was_kept = [{name: value for name, value in row.items() if name != "same_album"} for row in exported]
    assert [import_cover_answers(library.config, library.library_id, before_it_was_kept) for _ in range(2)] == [2, 0]
    assert export_cover_answers(library.config, library.library_id, "picture")[0] == exported


def test_the_answers_go_with_an_album_to_its_new_row_and_nothing_is_asked_again(library):
    _asked_twice(library)
    first, second = (row["signature"] for row in library.run("select signature from library.album_cover_verdicts order by id"))
    library.repository.save_pair_verdict(
        library.repository.album(library.id), first, second, PairVerdict("two_covers", "first", "They differ."),
        names=AlbumNames.of(library.repository.album(library.id)), provider="claude", model="m", now=datetime.now(timezone.utc))
    (moved,) = library.run("""insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
        select library_id, artist_id, album_key || ' ii', upper(title), '{}' from library.local_albums where id = %s returning id, album_key""", library.id)
    library.run("update library.local_tracks set album_id = %s where album_id = %s", moved["id"], library.id)
    with _open(library.setup_url, "cover-check-move", dictionaries=True) as connection:
        retire_vacated_local_albums(connection, [(library.id, moved["id"])])
    new = library.repository.album(moved["id"])
    assert sorted(row["verdict"] for row in library.repository.verdicts(new, AlbumNames.of(new))) == ["right", "wrong"]
    assert [row["verdict"] for row in library.repository.pair_verdicts(new, AlbumNames.of(new))] == ["two_covers"]


@pytest.mark.parametrize("writer", ["one", "two"])
@pytest.mark.parametrize("before", ["blue", None])
def test_both_writers_refuse_a_file_put_in_the_folder_since_the_cover_was_judged(library, writer, before):
    """The library owner, or another program, changed the folder; no scan has seen it yet."""
    library.cover(before, 600, **({"cover_selection_origin": "automatic"} if before else {}))
    asked = library.repository.album(library.id)
    covers = CoverWriter(library.config, library.state)
    files = covers.files(asked)
    old = files.cover.read_bytes() if files.cover else None
    (library.root / "cover.jpg").write_bytes(art("green", 600))
    now = library.row(), library.files()
    from music_app.services.cover_judgment_apply import NewCover
    new = NewCover(art("amber"), "deezer")

    written = covers.write_cover(asked, files, new, over=old) if writer == "one" \
        else covers.write_covers(asked, files, [new, new], over=old)

    assert written is False and (library.row(), library.files()) == now


def test_a_marked_cover_is_listed_for_another_search_until_the_owner_chooses(library):
    library.cover("blue", 1400, cover_selection_origin="automatic")
    library.run("update library.album_cover_states set state = 'confirmed', marked = true where album_id = %s", library.id)
    page = open_cover_searches_page(library.config, after=0, limit=5)
    assert page == [(library.id, library.key, {library.track})]
    assert open_cover_searches_page(library.config, after=library.id, limit=5) == []
    stop_cover_checks(library.config)
    assert open_cover_searches_page(library.config, after=0, limit=5) == []
    approve_cover_checks(library.config, albums=50, cost_limit_usd=50)
    library.cover("green", 1400, cover_selection_origin="user", cover_selection_provenance="explicit")
    assert open_cover_searches_page(library.config, after=0, limit=5) == [] and library.state_of()["state"] == "chosen"


def test_a_marked_cover_that_came_with_the_album_is_never_searched_for_again(library):
    library.cover("blue", 1400)
    library.run("update library.album_cover_states set state = 'confirmed', marked = true where album_id = %s", library.id)
    assert open_cover_searches_page(library.config, after=0, limit=5) == []


def test_a_change_while_an_album_is_looked_at_brings_it_back(library):
    now = datetime.now(timezone.utc) + timedelta(seconds=5)
    entry = library.repository.claim(worker_id="w", now=now, judging=True)
    assert library.repository.claim(worker_id="v", now=now, judging=True) is None
    library.matched()
    library.repository.finish(entry, Outcome(NOT_FOUND, "r"), now=now)
    assert library.state_of()["state"] == "waiting"
    assert library.repository.claim(worker_id="v", now=now, judging=False)["by_id_done"] is False


def test_a_cover_that_came_with_the_album_is_never_queued_by_itself_and_a_wrong_one_gives_way_when_asked(library):
    library.cover("blue", 600)
    assert library.state_of()["state"] == "not_checked"
    # Nothing that happens around the album puts it in line.
    library.matched("cautious")
    library.found(candidate(FOUND))
    library.cover("blue", 700)
    library.run("update library.local_albums set title = 'Amber Cedar Again' where id = %s", library.id)
    assert library.state_of()["state"] == "not_checked" and not library.check(Calls(), times=1)[0]["processed"]
    assert cover_is_left_to_check(library.config, {library.track}) is False
    old = library.files()["cover.jpg"]

    assert with_cover_check(library.config, library.id, None)[1]["can_check"] is True
    assert ask_for_cover_check(library.config, library.id) and library.state_of()["priority"] == 0
    assert with_cover_check(library.config, library.id, None)[1]["asked"] is True
    library.check(Calls(BAD, said()), web={FRONT: art("blue", 500), FOUND: art("amber")}, times=2)
    assert library.state_of()["state"] == CONFIRMED and library.files()["cover-existing-1.jpg"] == old
    # It is the app's now, so the check looks after it.
    assert cover_is_left_to_check(library.config, {library.track}) is True


def test_a_file_put_in_while_the_check_runs_is_left_alone(library):
    entry = library.repository.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5), judging=True)
    library.cover("green", 900)
    library.repository.finish(entry, Outcome(NOT_FOUND, "r"), now=datetime.now(timezone.utc))
    assert (library.state_of()["state"], library.state_of()["reason"], library.state_of()["lease_owner"]) == ("not_checked", None, None)


def test_a_cover_the_search_put_in_meanwhile_is_looked_at_later_and_not_called_missing(library):
    entry = library.repository.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5), judging=True)
    library.cover("green", 900, cover_selection_origin="automatic")
    library.repository.finish(entry, Outcome(NOT_FOUND, "r"), now=datetime.now(timezone.utc))
    assert library.state_of()["state"] == "waiting"


@pytest.mark.parametrize("change", ["another release", "unlinked"])
def test_a_cover_settled_by_its_release_is_looked_at_again_when_the_match_changes(library, change):
    library.matched()
    library.check(web={FRONT: art("amber")})
    assert library.state_of()["state"] == CONFIRMED
    if change == "unlinked":
        library.run("delete from library.local_album_musicbrainz_releases where album_key = %s", library.key)
    else:
        other = "00000000-0000-4000-8000-0000000000c2"
        library.run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at) values (%s, %s, %s, now())"
                    " on conflict do nothing", other, GROUP, TITLE)
        library.run("update library.local_album_musicbrainz_releases set release_mbid = %s where album_key = %s", other, library.key)
    assert library.state_of()["state"] == "waiting"


def test_a_picture_from_a_page_never_hides_the_found_covers(library):
    library.found(candidate(FOUND))
    address = "https://shop.example/a.jpg?w=600&h=600"
    library.repository.list_covers(library.repository.album(library.id), [
        {**candidate(address), "id": "web:1", "source": "web", "album_url": "https://shop.example/a"}])
    snapshot = AlbumCoverCandidateSnapshotRepository(library.config).get_for_album_context(album_id=library.id)
    assert [cover["id"] for cover in snapshot["candidates"]] == [FOUND, "web:1"]
    library.repository.suggest_cover(library.repository.album(library.id), address)
    assert library.run("select automatic_improvement_candidate_id as id from library.local_album_cover_candidate_snapshots") == [{"id": "web:1"}]


def test_only_the_matched_releases_own_cover_is_named_in_place_of_a_doubted_one(library):
    def suggested(candidate_id, state="not_sure", nothing_against=False):
        library.run("update library.local_album_cover_candidate_snapshots set automatic_improvement_candidate_id = %s where album_id = %s",
                    candidate_id, library.id)
        library.run("update library.album_cover_states set state = %s, nothing_against = %s where album_id = %s", state, nothing_against, library.id)
        return with_cover_check(library.config, library.id, None)[1]["suggested_id"]

    library.found(candidate(FOUND))
    library.matched()
    for own in (f"release:{RELEASE}", f"release_group:{GROUP}"):
        assert suggested(own) == own
        assert suggested(own, state=CONFIRMED) is None and suggested(own, nothing_against=True) is None
    # The automatic search sets the same mark, for a larger picture that may be the doubted one.
    assert suggested(FOUND) is None and suggested("release:00000000-0000-4000-8000-0000000000c2") is None
    assert suggested(None) is None


def test_a_discogs_match_wakes_its_album_when_it_comes_or_goes_and_not_when_it_is_stored_again(library):
    def store():
        library.run("insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id, observed_at)"
                    " values (%s, %s, 41, now()) on conflict (library_id, album_key) do update set observed_at = now()", library.library_id, library.key)

    library.run("insert into integration.discogs_releases (id, title, refreshed_at) values (41, %s, now()) on conflict do nothing", TITLE)

    def settled_after(change):
        library.run("update library.album_cover_states set state = 'not_sure' where album_id = %s", library.id)
        change()
        return library.state_of()["state"] == "not_sure"
    assert not settled_after(store) and settled_after(store)
    assert not settled_after(lambda: library.run("delete from library.local_album_discogs_releases where album_key = %s", library.key))


def test_an_album_that_waits_already_is_not_written_again_when_its_match_changes(library):
    def rows():
        return library.run("""select states.ctid::text as cover, checks.ctid::text as editions
                              from library.album_cover_states states join library.album_edition_checks checks using (album_id)
                              where album_id = %s""", library.id)

    library.undecided()
    waiting = rows()
    library.matched()
    assert waiting and rows() == waiting
    # One that was tried, or is being looked at, starts anew.
    library.run("update library.album_cover_states set attempt_count = 2, next_attempt_at = now() + interval '1 day' where album_id = %s", library.id)
    library.run("update library.album_edition_checks set state = 'added', lease_owner = 'w', lease_expires_at = now() + interval '1 hour'"
                " where album_id = %s", library.id)
    library.undecided()
    assert library.run("""select attempt_count, next_attempt_at <= now() as due, checks.state, checks.requeued
                          from (select album_id, attempt_count, next_attempt_at from library.album_cover_states) states
                          join (select album_id, state, requeued from library.album_edition_checks) checks using (album_id)
                          where album_id = %s""", library.id) == [{"attempt_count": 0, "due": True, "state": "waiting", "requeued": True}]


def test_a_cautious_match_the_user_confirms_brings_its_cover(library):
    library.matched()
    library.run("update library.local_album_musicbrainz_releases set decision_source = 'automatic', certainty_tier = 'cautious',"
                " uncertain_evidence = array['title'] where album_key = %s", library.key)
    library.run("update library.album_cover_states set state = 'not_sure' where album_id = %s", library.id)
    library.run("update library.local_album_musicbrainz_releases set decision_source = 'manual' where album_key = %s", library.key)
    assert library.state_of()["state"] == "waiting"


def test_an_album_whose_saved_cover_file_is_gone_is_not_looked_at_every_day(library):
    library.run("update library.local_albums set cover_path = 'gone.jpg' where id = %s", library.id)
    library.run("update library.album_cover_states set state = 'waiting' where album_id = %s", library.id)
    entry = library.repository.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5), judging=True)
    library.repository.finish(entry, Outcome(NOT_FOUND, "r"), now=datetime.now(timezone.utc))
    assert library.state_of()["state"] == NOT_FOUND


CORRECTED = {"corrected_title": "Amber Cedars", "corrected_album_artist": "Amberline Trio", "corrected_release_year": 1992}


def _correct(library, **values):
    values = values or CORRECTED
    library.run(f"update library.local_albums set {', '.join(f'{name} = %s' for name in values)} where id = %s", *values.values(), library.id)


# --- An album that research settled by a web page ---

LOOKED_AT = "select state, priority, by_id_done, looks_next, requeued from library.album_cover_states where album_id = %s"


def _researched(library, *, url=TAPE, verdict="same", due=False, proves=True, rejected=False, decided_by=None, hint=None):
    """As research writes it: the answer, then its pages, in one transaction. An answered album leaves its queue."""
    with _open(library.setup_url, "cover-check-research") as connection:
        connection.execute("delete from library.research_queue where album_key = %s", (library.key,))
        connection.execute("update library.research_answers set is_current = false where album_key = %s", (library.key,))
        connection.execute("""insert into library.research_answers (library_id, subject_kind, album_key, evidence_signature, asked_state, verdict,
                              reason, provider, model, answered_at, second_opinion_due)
                              values (%s, 'album', %s, md5(random()::text), 'unresolved', %s, 'r', 'claude', 'm', now(), %s)""",
                           (library.library_id, library.key, verdict, due))
        if hint:
            connection.execute("update library.research_answers set cover_hint = %s::jsonb where album_key = %s and is_current",
                               (json.dumps(hint), library.key))
        connection.execute("""insert into library.web_release_pages (library_id, album_key, url, site, title, artist, proves_album, observed_at, rejected_at,
                                                                     decided_by, file_pairs)
                              values (%s, %s, %s, 'tapes.example', %s, 'Amberline', %s, now(), case when %s then now() end, %s, %s::jsonb)
                              on conflict (library_id, album_key, md5(url)) do update
                              set proves_album = excluded.proves_album, rejected_at = excluded.rejected_at, observed_at = now(),
                                  decided_by = excluded.decided_by, file_pairs = excluded.file_pairs""",
                           (library.library_id, library.key, url, TITLE, proves, rejected, decided_by, "[]" if decided_by else None))


def _pages(url, kinds):
    if kinds == ("image/",):
        return ("image/jpeg", "utf-8", art("amber", 400)) if url == TAPE_FRONT else None
    return ("text/html", "utf-8", SHOWS_IT[url].encode()) if url in SHOWS_IT else None


@pytest.mark.parametrize(("origin", "proof", "priority"), [
    ("automatic", False, 3), ("automatic", True, 2), ("user", False, 3), (None, False, 3)])
def test_research_brings_a_wrong_cover_of_any_unproven_origin_to_its_look_and_the_page_replaces_it(library, origin, proof, priority):
    """``proof``: the app's writer left its proof that the file is its own."""
    library.cover("blue", 600, **({"cover_selection_origin": origin} if origin else {}))
    if not proof:
        library.run("update library.local_albums set metadata = metadata - 'cover_automatic_write' where id = %s", library.id)
    library.run("update library.album_cover_states set state = 'confirmed', reason = 'r', priority = 3 where album_id = %s", library.id)
    old = library.files()["cover.jpg"]
    _researched(library)
    assert (library.state_of()["state"], library.state_of()["priority"]) == ("waiting", priority)

    calls = Calls(BAD, said())
    library.check(calls, read_page=_pages, times=2)

    assert library.state_of()["state"] == CONFIRMED and len(calls.asked) == 2
    assert library.files()["cover-existing-1.jpg"] == old != library.files()["cover.jpg"]
    assert library.row()["metadata"]["cover_selection_origin"] == "automatic"
    # The same answer and page once more are no reason for another look.
    _researched(library)
    assert library.state_of()["state"] == CONFIRMED


def test_a_chosen_cover_of_another_album_stays_and_research_brings_its_suggestion_and_notification(library):
    from music_app.services.cover_lookup_notifications import load_cover_lookup_notifications
    from music_app.services.cover_suggestion_notice import WRONG_COVER, tell_of_suggestion

    library.cover("green", 600)
    _chosen(library, "cover.jpg")
    before = library.row(), library.files()
    _researched(library)
    assert (library.state_of()["state"], library.state_of()["priority"]) == ("waiting", 3)
    library.check(Calls(BAD, said()), read_page=_pages, times=2, tell=partial(tell_of_suggestion, library.config))

    assert (library.row()["cover_path"], library.row()["metadata"], library.files()) == (before[0]["cover_path"], before[0]["metadata"], before[1])
    assert library.state_of()["state"] == "chosen"
    entry, = load_cover_lookup_notifications(library.config)
    assert entry["result_kind"] == WRONG_COVER
    assert with_cover_check(library.config, library.id, None)[1]["looks_wrong"] == "It says so."


def test_a_cover_found_wrong_before_its_page_was_known_is_replaced_without_asking_about_it_again(library):
    library.cover("blue", 600)
    queue_existing_cover_checks(library.config)
    library.check(Calls(BAD), times=2)
    assert library.state_of()["state"] == NOT_SURE and library.files().keys() == {"cover.jpg", "track.flac"}
    _researched(library)
    calls = Calls(said())
    library.check(calls, read_page=_pages, times=2)
    assert library.state_of()["state"] == CONFIRMED and len(calls.asked) == 1 and "cover-existing-1.jpg" in library.files()


@pytest.mark.parametrize("unsettled", [{"due": True}, {"rejected": True}, {"proves": False}, {"verdict": "not_sure"}, {"decided_by": "app"}])
def test_an_album_research_has_not_settled_leaves_its_cover_alone(library, unsettled):
    library.cover("blue", 600)
    _researched(library, **unsettled)
    assert library.state_of()["state"] == "not_checked"
    assert library.repository.album(library.id)["proving_pages"] == []
    _researched(library)
    assert library.state_of()["state"] == "waiting"


@pytest.mark.parametrize("chosen", [True, False])
def test_names_corrected_after_research_bring_a_judged_cover_back(library, chosen):
    library.cover("blue", 600, cover_selection_origin="user")
    if chosen:
        _chosen(library, "cover.jpg")
    _researched(library)
    library.check(Calls(said()), read_page=_pages, times=2)
    settled = library.state_of()["state"]
    assert settled == ("chosen" if chosen else CONFIRMED)
    _correct(library)
    assert (library.state_of()["state"], library.state_of()["priority"]) == ("waiting", 3)
    calls = Calls(said())
    library.check(calls, read_page=_pages, times=2)
    assert "Amber Cedars" in calls.asked[0].question and library.state_of()["state"] == settled
    # Written into the files, the names are the same.
    artist = library.run("insert into library.local_artists (library_id, artist_key, name) values (%s, 'amberline trio', 'Amberline Trio')"
                         " returning id", library.library_id)[0]["id"]
    library.run("update library.local_albums set title = 'Amber Cedars', artist_id = %s, corrected_title = null, corrected_album_artist = null"
                " where id = %s", artist, library.id)
    assert library.state_of()["state"] == settled


def test_a_page_brings_an_album_without_a_cover_and_one_with_the_apps_back_too(library):
    library.found()  # A search was made, and found nothing.
    library.run("update library.album_cover_states set state = 'not_found', reason = 'r' where album_id = %s", library.id)
    _researched(library)
    assert (library.state_of()["state"], library.state_of()["priority"]) == ("waiting", 1)
    library.check(Calls(said()), read_page=_pages, times=2)
    assert "cover.jpg" in library.files()
    _researched(library, url="https://tapes.example/another")
    assert (library.state_of()["state"], library.state_of()["priority"]) == ("waiting", 2)


def test_an_album_that_is_settled_while_its_cover_is_looked_at_is_looked_at_once_more(library):
    library.cover("blue", 600)
    queue_existing_cover_checks(library.config)
    entry = library.repository.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5), judging=True)
    _researched(library)
    library.repository.finish(entry, Outcome(CONFIRMED, "r"), now=datetime.now(timezone.utc))
    row = library.run(LOOKED_AT, library.id)[0]
    assert (row["state"], row["by_id_done"], row["requeued"]) == ("waiting", False, False)
    entry = library.repository.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5), judging=True)
    library.repository.finish(entry, Outcome(CONFIRMED, "r"), now=datetime.now(timezone.utc))
    assert library.state_of()["state"] == CONFIRMED


def test_a_hint_has_its_cover_looked_at_next_only_while_the_album_shows_that_cover(library):
    library.run("alter table library.research_answers add column if not exists cover_hint jsonb")  # Delivery 3's.
    library.cover("blue", 600)
    revision = library.row()["metadata"]["cover_revision"]
    hint = {"belongs_to": "Amberline - Amber Cedar (Harbour Tapes 7)", "url": None, "cover_revision": "0" * 64}
    _researched(library, verdict="not_sure", proves=False, hint=hint)
    assert library.state_of()["state"] == "not_checked"  # It was about another cover.
    _researched(library, verdict="not_sure", proves=False, hint={**hint, "cover_revision": revision})
    row = library.run(LOOKED_AT, library.id)[0]
    assert (row["state"], row["priority"], row["looks_next"]) == ("waiting", 3, True)
    calls = Calls(said())
    library.check(calls, times=2)
    assert "Harbour Tapes 7" in calls.asked[0].question and library.state_of()["state"] == CONFIRMED
    assert library.run(LOOKED_AT, library.id)[0]["looks_next"] is False
    # Weighed, it is not asked about again, here or in another copy of the library.
    exported, _last = export_cover_answers(library.config, library.library_id, "picture")
    library.run("delete from library.album_cover_verdicts")
    assert import_cover_answers(library.config, library.library_id, exported) == 1
    assert ask_for_cover_check(library.config, library.id)
    library.check(Calls(), times=2)
    assert library.state_of()["state"] == CONFIRMED


def test_nothing_is_replaced_from_a_page_while_cover_checks_are_off(library):
    library.cover("blue", 600)
    stop_cover_checks(library.config)
    before = library.row(), library.files()
    _researched(library)
    calls = Calls()
    library.check(calls, read_page=_pages, times=3)
    assert calls.asked == [] and (library.row(), library.files()) == before


def test_the_pages_of_an_artist_do_not_take_the_place_of_the_albums_own(library):
    _researched(library, url="https://z.example/its-own", proves=False)
    _researched(library, url="https://z.example/refused", proves=False, rejected=True)
    library.run("insert into library.web_release_pages (library_id, album_key, url, site, observed_at, origin)"
                " select %s, %s, 'https://a.example/' || number, 'a.example', now(), 'artist_link' from generate_series(1, 5) number",
                library.library_id, library.key)
    pages = library.repository.album(library.id)["web_pages"]
    assert pages[0] == "https://z.example/its-own" and len(pages) == 4 and "https://z.example/refused" not in pages


def test_a_corrected_album_is_asked_about_by_its_corrected_names_and_an_undo_brings_the_tags_back(library):
    library.matched()
    before = AlbumNames.of(library.repository.album(library.id))
    _correct(library)
    names = AlbumNames.of(library.repository.album(library.id))
    assert (names.title, names.artist, names.year) == ("Amber Cedars", "Amberline Trio", 1992)
    assert names.signature != before.signature
    _correct(library, **dict.fromkeys(CORRECTED))
    assert AlbumNames.of(library.repository.album(library.id)).signature == before.signature


@pytest.mark.parametrize("field", CORRECTED)
def test_a_correction_and_its_undo_bring_a_judged_album_back_without_a_paid_call(library, field):
    judged = "update library.album_cover_states set state = 'not_sure', by_id_done = true, checked_at = now() where album_id = %s"
    stop_cover_checks(library.config)
    for value in (CORRECTED[field], None):
        library.run(judged, library.id)
        _correct(library, **{field: value})
        assert library.state_of()["state"] == "waiting"
        calls = Calls()
        library.check(calls, times=2)
        assert calls.asked == [] and library.state_of()["state"] == "waiting"


def test_writing_a_correction_into_the_files_asks_nothing_again(library):
    _correct(library)
    library.run("update library.album_cover_states set state = 'not_sure', checked_at = now() where album_id = %s", library.id)
    artist = library.run("insert into library.local_artists (library_id, artist_key, name) values (%s, 'amberline trio', 'Amberline Trio')"
                         " returning id", library.library_id)[0]["id"]
    library.run("update library.local_albums set title = 'Amber Cedars', artist_id = %s where id = %s", artist, library.id)
    _correct(library, corrected_title=None, corrected_album_artist=None)
    assert library.state_of()["state"] == NOT_SURE


def test_a_year_correction_that_ends_once_it_is_written_asks_nothing_again(library):
    library.matched()
    _correct(library, corrected_release_year=1993)
    library.run("update library.album_cover_states set state = 'confirmed', checked_at = now() where album_id = %s", library.id)
    _correct(library, corrected_release_year=None)
    assert library.state_of()["state"] == CONFIRMED


def test_a_corrected_year_that_musicbrainz_gives_too_asks_nothing_again(library):
    library.matched()
    library.run("update library.album_cover_states set state = 'confirmed', checked_at = now() where album_id = %s", library.id)
    _correct(library, corrected_release_year=1993)
    assert library.state_of()["state"] == CONFIRMED


def test_a_correction_changes_nothing_for_a_chosen_cover_or_one_that_came_with_the_album(library):
    for origin, state in (({}, "not_checked"), ({"cover_selection_origin": "user", "cover_selection_provenance": "explicit"}, "chosen")):
        library.cover("blue", **origin)
        row, files = library.row(), library.files()
        assert library.state_of()["state"] == state
        _correct(library)
        library.check(Calls(), times=2)
        assert (library.state_of()["state"], library.row(), library.files()) == (state, row, files)
        _correct(library, **dict.fromkeys(CORRECTED))
        assert library.state_of()["state"] == state


def test_the_free_searches_read_the_corrected_names_by_album(library):
    assert corrected_names(library.config, [library.id]) == {}
    _correct(library)
    assert corrected_names(library.config, [library.id, 10**9]) == {library.id: {
        "display_title": "Amber Cedars", "display_artist": "Amberline Trio", "display_year": "1992", "artist_corrected": True}}


def test_after_a_correction_the_free_sources_have_their_turn_before_no_cover_is_said(library):
    library.found()
    assert library.repository.album(library.id)["searched"] is True
    library.run("update library.album_cover_states set waiting_since = now() - interval '9 days' where album_id = %s", library.id)
    _correct(library)
    assert library.repository.album(library.id)["searched"] is False
    assert library.run("select waiting_since > now() - interval '1 minute' as anew from library.album_cover_states where album_id = %s",
                       library.id) == [{"anew": True}]
    library.run("update library.local_album_cover_candidate_snapshots set started_at = now() + interval '1 second' where album_id = %s", library.id)
    assert library.repository.album(library.id)["searched"] is True


def test_a_picture_that_was_gone_is_tried_again_after_a_month_or_when_the_user_asks(library):
    album = library.repository.album(library.id)
    gone = {"url": FOUND, "source": "deezer", "by_id": None, "entity_id": None, "album_url": None, "width": 1400, "height": 1400,
            "signature": "v1:1:1:AAAA", "problem": "gone"}
    library.repository.save_picture(album, gone)
    assert FOUND in library.repository.pictures(album)
    library.run("update library.album_cover_pictures set seen_at = now() - interval '31 days'")
    assert library.repository.pictures(album) == {}
    library.repository.save_picture(album, gone)
    assert ask_for_cover_check(library.config, library.id) and library.repository.pictures(album) == {}


@pytest.mark.parametrize("change, state", [
    ("title", "waiting"), ("release", "waiting"), ("search", "waiting"), ("play count", NOT_FOUND)])
def test_nothing_found_is_searched_again_only_after_a_change(library, change, state):
    library.check(Calls(), times=1)
    library.run("update library.album_cover_states set state = 'not_found', reason = 'r', checked_at = now() where album_id = %s", library.id)
    if change == "title":
        library.run("update library.local_albums set title = 'Another Title' where id = %s", library.id)
    elif change == "release":
        library.matched()
    elif change == "search":
        library.found(candidate(FOUND))
    else:
        library.run("update library.local_albums set metadata = metadata || '{\"plays\": 3}' where id = %s", library.id)
    assert library.state_of()["state"] == state


def test_what_was_not_found_is_kept_with_its_date_places_and_reason_without_a_key_or_a_question(library):
    library.found()
    library.run("update app.cover_check_settings set enabled = false")
    library.check(None, times=1)
    assert library.state_of()["state"] == "waiting"  # Research can still bring it a cover by id; not for ever.
    library.run("update library.album_cover_states set waiting_since = now() - interval '8 days', next_attempt_at = now() where album_id = %s", library.id)
    library.check(None, times=1)
    found = with_cover_check(library.config, library.id, None)[1]
    assert (found["state"], found["places"]) == (NOT_FOUND, ["the cover search's sources"]) and found["checked_at"] and found["reason"]


def test_checking_a_cover_again_keeps_the_answer_of_an_earlier_web_search(library):
    answer = _searched_earlier(library)
    import_cover_answers(library.config, library.library_id, [answer])
    assert ask_for_cover_check(library.config, library.id)
    assert library.run("select web_search from library.album_cover_states where album_id = %s", library.id) == [{"web_search": answer["web_search"]}]


def test_a_cover_the_album_gets_later_ends_what_was_said_about_none(library):
    library.run("update library.album_cover_states set state = 'released_without_cover', checked_at = now() where album_id = %s", library.id)
    detail = lambda: PostgresLibraryBrowseRepository(library.config).build_problematic_file_detail_payload(library.key)  # noqa: E731
    assert detail()["cover_not_found"] is True
    by_track = PostgresLibraryBrowseRepository(library.config).build_problematic_file_detail_payload_for_track_path(library.track)
    assert by_track["cover_not_found"] is True
    library.cover("blue", 1400)
    assert library.state_of()["state"] == "not_checked" and "cover_not_found" not in (detail() or {})


def problematic_index_labels():
    from music_app.services.musicbrainz_problem_labels import LABELS

    return LABELS


def test_a_doubted_cover_lists_no_label_and_is_not_marked_for_the_index(library):
    from tests.py.test_musicbrainz_release_identity_postgres import _album_labels

    def labels():
        with _open(library.setup_url, "cover-label", dictionaries=True) as connection:
            try:
                return _album_labels(connection, library.library_id, library.id)
            except KeyError:
                return {"labels": []}

    dirty = lambda: library.run("select 1 from library.problematic_index_dirty_albums where album_id = %s", library.id)  # noqa: E731
    clear = lambda: library.run("delete from library.problematic_index_dirty_albums where album_id = %s", library.id)  # noqa: E731
    library.cover("blue", 600)
    clear()
    queue_existing_cover_checks(library.config)
    assert not dirty() and "Cover may be wrong" not in labels()["labels"]
    library.check(Calls(said("not_sure", artist="different")), times=2)
    told = labels()
    # The doubt stays with the cover's state; Problematic Files lists nothing for it alone.
    assert library.state_of()["state"] == "not_sure" and not library.state_of()["nothing_against"]
    assert not dirty() and not {"Cover may be wrong", "Cover looks wrong"} & set(told["labels"]) and not told.get("cover_doubt")
    from music_app.services import problematic_index

    browse = PostgresLibraryBrowseRepository({**library.config, problematic_index.ENABLED_KEY: "1"})
    problematic_index._maintain(browse)
    page = browse.build_problematic_files_page(limit=50, musicbrainz_owner=True)
    assert page["projection_cache_status"] == "indexed"
    assert all(not reason.startswith("Cover ") for item in page["items"] for reason in item["problem_reasons"])
    assert "Cover may be wrong" not in problematic_index_labels()
    clear()
    library.run("update library.album_cover_states set state = 'confirmed' where album_id = %s", library.id)
    assert not dirty() and "Cover may be wrong" not in labels()["labels"]


def test_albums_without_a_folder_are_not_marked_for_the_index_and_a_suggestion_marks_each_time_it_changes(library):
    dirty = lambda: library.run("delete from library.problematic_index_dirty_albums where album_id = %s returning 1", library.id)  # noqa: E731
    library.run("delete from library.local_track_files files using library.local_tracks tracks"
                " where tracks.id = files.track_id and tracks.album_id = %s", library.id)
    library.matched()
    dirty()
    assert library.check()[0]["processed"]
    state = library.state_of()
    assert (state["state"], state["nothing_against"]) == (NOT_SURE, False) and "no folder of its own" in state["reason"]
    assert not dirty()
    # Waiting for another look, and the same end of it, change no label either.
    library.run("update library.album_cover_states set state = 'waiting', by_id_done = false, next_attempt_at = now() where album_id = %s", library.id)
    assert library.check()[0]["processed"] and library.state_of()["state"] == NOT_SURE and not dirty()
    # The label reads the suggested cover and why it was suggested.
    for change in ("suggested_over = md5('one'), suggested_because = 'It says so.'", "suggested_because = 'It says more.'",
                   "suggested_over = md5('two')", "suggested_over = null"):
        library.run(f"update library.album_cover_states set {change} where album_id = %s", library.id)
        assert dirty(), change
    library.run("update library.album_cover_states set suggested_because = null where album_id = %s", library.id)
    assert not dirty()


def test_covers_that_look_wrong_are_one_list_whose_count_follows_every_change(library):
    from music_app.services.cover_suggestion_notice import covers_that_look_wrong
    from music_app.services import problematic_index

    def listed():
        """What the entry opens: the list under that filter, read from the index once it has taken every mark."""
        browse = PostgresLibraryBrowseRepository({**library.config, problematic_index.ENABLED_KEY: "1"})
        problematic_index._maintain(browse)
        page = browse.build_problematic_files_page(limit=50, reasons=("Cover looks wrong",), musicbrainz_owner=True)
        assert page["projection_cache_status"] == "indexed"
        assert covers_that_look_wrong(library.config) == len(page["items"])
        assert all("Cover may be wrong" not in item["problem_reasons"] for item in page["items"])
        suggested.append(page["items"][0]["cover_suggestion"] if page["items"] else None)
        return page["items"][0]["cover_doubt"] if page["items"] else None

    library.cover("blue", 600)
    library.matched()
    queue_existing_cover_checks(library.config)
    suggested = []
    assert listed() is None
    notices = []
    unclear = said("wrong", release="another", artwork="different")
    library.check(Calls(unclear, NOTHING_USABLE), web={FRONT: art("amber")}, times=2, tell=lambda *_what, **_more: notices.append(1))
    assert listed() == "It says so." and notices == []
    # The opened album shows the suggested cover from its item alone.
    cover = suggested[-1]["cover"]
    assert (cover["id"], cover["url"], cover["page_url"]) == (f"release:{RELEASE}", FRONT, f"https://musicbrainz.org/release/{RELEASE}")
    assert cover["width"] > 0 and cover["source"] and datetime.fromisoformat(suggested[-1]["checked_at"])
    # Chosen in the app, it is no longer one of them; nor is another cover, or one that is found right after all.
    metadata = library.row()["metadata"]
    choose = "update library.local_albums set metadata = metadata || %s::jsonb where id = %s"
    library.run(choose, json.dumps({"cover_selection_provenance": "explicit"}), library.id)
    assert library.run("select library.cover_is_chosen(metadata) as chosen from library.local_albums where id = %s", library.id) == [{"chosen": True}]
    assert listed() is None
    library.run("update library.local_albums set metadata = %s::jsonb where id = %s", json.dumps(metadata), library.id)
    assert listed() == "It says so."
    library.run(choose, json.dumps({"cover_revision": "another"}), library.id)
    assert listed() is None
    library.run("update library.local_albums set metadata = %s::jsonb where id = %s", json.dumps(metadata), library.id)
    assert listed() == "It says so."
    library.run("update library.album_cover_states set suggested_over = null where album_id = %s", library.id)
    assert listed() is None


def test_a_clearly_wrong_cover_with_none_to_replace_it_stays_and_gets_no_label(library):
    library.cover("blue", 600)
    before = library.row(), library.files()
    queue_existing_cover_checks(library.config)
    library.run("delete from library.problematic_index_dirty_albums where album_id = %s", library.id)
    library.check(Calls(BAD), times=2)
    state = library.state_of()
    assert (state["state"], state["nothing_against"]) == (NOT_SURE, True) and (library.row(), library.files()) == before
    assert not library.run("select 1 from library.problematic_index_dirty_albums where album_id = %s", library.id)


def test_an_existing_cover_nothing_speaks_for_or_against_is_not_listed_as_doubtful_and_keeps_its_answer(library):
    from tests.py.test_musicbrainz_release_identity_postgres import _album_labels

    def labels():
        with _open(library.setup_url, "cover-label", dictionaries=True) as connection:
            try:
                return _album_labels(connection, library.library_id, library.id)
            except KeyError:
                return {"labels": []}

    dirty = lambda: library.run("select 1 from library.problematic_index_dirty_albums where album_id = %s", library.id)  # noqa: E731
    clear = lambda: library.run("delete from library.problematic_index_dirty_albums where album_id = %s", library.id)  # noqa: E731
    library.cover("blue", 600)
    queue_existing_cover_checks(library.config)
    clear()
    library.check(Calls(said("not_sure", artist="not_shown", album="not_shown")), times=2)
    told = labels()
    assert not dirty() and "Cover may be wrong" not in told["labels"] and not told.get("cover_doubt")
    # The answer stays, Cover Look Up shows it, and the cover can be changed there as any other.
    state = library.state_of()
    assert (state["state"], state["reason"], state["nothing_against"]) == ("not_sure", "It says so.", True)
    _snapshot, check = with_cover_check(library.config, library.id, None)
    assert (check["state"], check["reason"]) == ("not_sure", "It says so.")
    # Another copy of the library takes the answer over with it; one exported before this was known is taken as a doubt.
    exported, _last = export_cover_answers(library.config, library.library_id, "picture")
    earlier = [{name: value for name, value in row.items() if name != "nothing_against"} for row in exported]
    for rows, nothing_against in ((exported, True), (earlier, False)):
        library.run("delete from library.album_cover_verdicts")
        assert import_cover_answers(library.config, library.library_id, rows) == 1
        assert library.run("select nothing_against from library.album_cover_verdicts") == [{"nothing_against": nothing_against}]
    # Something that speaks against it lists no label either, and marks nothing.
    library.run("update library.album_cover_states set nothing_against = false where album_id = %s", library.id)
    assert not dirty() and "Cover may be wrong" not in labels()["labels"]


def test_an_album_in_one_file_is_read_with_the_songs_of_its_matched_release(library):
    library.matched()
    library.run("update integration.musicbrainz_releases set media = %s::jsonb where mbid = %s", json.dumps(
        [{"position": 1, "tracks": [{"position": 1, "title": "Lanterns", "length": 181000}, {"position": 2, "title": "Farewell"}]}]), RELEASE)
    library.run("update library.local_album_musicbrainz_releases set signals = array['whole_release_in_one_file']")
    assert [song["title"] for song in library.repository.album(library.id)["tracks"]] == ["Lanterns", "Farewell"]


def _paid(library, *outcomes, scope=COVER_CHECKS):
    """The real ledger and calls with a provider that is never reached and says what each call used."""
    outcomes = list(outcomes)
    asked = []

    def ask_model(_key, request, **_how):
        asked.append(request.task)
        return reply(said(), model=request.models["claude"], outcome=outcomes.pop(0) if outcomes else ANSWERED,
                     continuation=[], uses=[TokenUse(request.models["claude"], input=20_000, output=1_000)])
    return asked, ResearchCalls(library.config, ledger=ApprovedCoverLedger(library.config, scope=scope), providers={
        "claude": SimpleNamespace(ask_model=ask_model)}, notices=FakeNotices(), now=lambda: datetime.now(timezone.utc) - timedelta(minutes=3))


def _leased(library):
    """The album as a worker holds it while it asks."""
    library.run("update library.album_cover_states set state = 'waiting', lease_owner = 'w', lease_expires_at = now() + interval '5 minutes'"
                " where album_id = %s", library.id)
    return {"album_id": library.id, "worker_id": "w"}


def test_nothing_more_is_asked_about_an_album_the_worker_no_longer_holds(library):
    """The user chose its cover while the questions were out, or the hour ran out and another worker has it."""
    entry = _leased(library)
    assert library.repository.may_ask(entry)
    kept_until = library.run("select lease_expires_at > now() + interval '50 minutes' as longer from library.album_cover_states where album_id = %s", library.id)
    assert kept_until == [{"longer": True}]
    library.cover("blue", 600, cover_selection_origin="user", cover_selection_provenance="explicit")
    assert library.state_of()["state"] == "chosen" and library.repository.may_ask(entry) is False
    assert library.repository.may_ask({**_leased(library), "worker_id": "another"}) is False


def test_keys_alone_never_start_a_paid_check(library):
    library.run("delete from app.cover_check_settings")
    library.found(candidate(FOUND))
    asked, calls = _paid(library)
    library.check(calls, web={FOUND: art("amber")}, times=3)
    assert asked == [] and library.repository.may_ask(_leased(library)) is False
    with pytest.raises(ResearchStopped):
        calls.ask_providers(check_request(AlbumNames("Amberline", TITLE, 1993), art("amber"), []))
    assert asked == [] and library.run("select count(*) as calls from ops.research_calls")[0]["calls"] == 0


@pytest.mark.parametrize("question", REQUESTS, ids=lambda question: question.task)
def test_with_cover_checks_off_no_kind_of_question_is_sent_and_no_money_is_held(library, question):
    from music_app.services.edition_covers_postgres import approve_edition_covers, stop_edition_covers

    scope, approve, stop = (EDITION_COVERS, approve_edition_covers, stop_edition_covers) if question.task in EDITION_COVERS.tasks \
        else (COVER_CHECKS, approve_cover_checks, stop_cover_checks)
    held = lambda: library.run("select task, reserved_usd > 0 as held from ops.research_calls")  # noqa: E731
    asked, calls = _paid(library, scope=scope)
    # Approved once and switched off again: what is left of that approval lets nothing through.
    approve(library.config, albums=5, cost_limit_usd=50)
    stop(library.config)
    with pytest.raises(ResearchStopped):
        calls.ask_providers(question)
    assert asked == held() == []
    approve(library.config, albums=5, cost_limit_usd=50)
    calls.ask_providers(question)
    assert asked == [question.task] and held() == [{"task": question.task, "held": True}]


def test_switching_ai_off_ends_both_approvals_and_none_is_given_until_it_is_on(library):
    from music_app.services.edition_covers_postgres import approve_edition_covers, edition_cover_settings

    approve_edition_covers(library.config, albums=1, cost_limit_usd=1)
    settings = lambda: [read(library.config)["enabled"] for read in (cover_check_settings, edition_cover_settings)]  # noqa: E731
    assert settings() == [True, True]
    AiRuns(library.config).switch(False)
    asked, calls = _paid(library)
    question = check_request(AlbumNames("Amberline", TITLE, 1993), art("amber"), [])
    assert settings() == [False, False]
    # Not even for an approval that is somehow left.
    library.run("update app.cover_check_settings set enabled = true")
    with pytest.raises(ResearchStopped):
        calls.ask_providers(question)
    library.run("update app.cover_check_settings set enabled = false")
    for approve in (approve_cover_checks, approve_edition_covers):
        with pytest.raises(NotApproved):
            approve(library.config, albums=1, cost_limit_usd=1)
    AiRuns(library.config).switch(True)
    assert settings() == [False, False] and asked == []


def test_an_approval_ends_with_its_albums_or_its_cost(library):
    question = check_request(AlbumNames("Amberline", TITLE, 1993), art("amber"), [])
    asked, calls = _paid(library)
    approve_cover_checks(library.config, albums=1, cost_limit_usd=50)
    entry = _leased(library)
    assert library.repository.may_ask(entry) and library.repository.may_ask(entry)
    calls.ask_providers(question)
    settings = cover_check_settings(library.config)
    assert asked == ["cover_check"] and settings["enabled"] and settings["approval"]["albums_used"] == 1
    # Another album is one too many.
    library.run("update library.album_cover_states set checked_under = null where album_id = %s", library.id)
    assert library.repository.may_ask(entry) is False and not cover_check_settings(library.config)["enabled"]

    assert cover_check_settings(library.config)["approval"]["used_up"] == "albums"


@pytest.mark.parametrize("outcomes", [(), (PAUSED,)])
def test_what_was_spent_counts_toward_the_cost_limit_in_later_rounds_too(library, outcomes):
    """The limit holds the first call and not a second; the app's clock is behind the database's."""
    question = check_request(AlbumNames("Amberline", TITLE, 1993), art("amber"), [])
    asked, calls = _paid(library, *outcomes)
    used = cost_usd([TokenUse(FIRST_MODEL, input=20_000, output=1_000)], 0)
    approve_cover_checks(library.config, albums=5, cost_limit_usd=question.highest_cost(FIRST_MODEL) + used / 2)
    if outcomes:  # It paused, was paid for and cannot go on: asked, and not asked again.
        with pytest.raises(NoAnswer) as nothing:
            calls.ask_providers(question)
        assert nothing.value.final and cover_check_settings(library.config)["enabled"]
    else:
        calls.ask_providers(question)
    with pytest.raises(ResearchStopped):
        calls.ask_providers(question)
    settings = cover_check_settings(library.config)
    spent = library.run("select sum(cost_usd) as usd from ops.research_calls")[0]["usd"]
    assert asked == ["cover_check"] and spent == used > 0
    assert not settings["enabled"] and settings["approval"]["used_up"] == "cost"


def test_the_switch_and_the_waiting_albums_are_counted(library):
    assert cover_check_settings(library.config) == {"enabled": True, "missing": 1, "unsettled": 0, "asked": 0, "approval": {
        "albums": 50, "albums_used": 0, "cost_limit_usd": 50.0, "spent_usd": 0.0, "used_up": None}, "existing": ExistingCovers(), "existing_pass": None}
    stop_cover_checks(library.config)
    assert cover_check_settings(library.config)["enabled"] is False
    # Only the free look is asked for now; a server whose worker does not run looks at nothing.
    assert not ask_for_cover_check({**library.config, "MUSICBRAINZ_ENRICHMENT_ENABLED": False}, library.id)
    assert ask_for_cover_check(library.config, library.id) and library.state_of()["priority"] == 0


def test_the_migration_queues_only_albums_without_a_cover_and_infers_no_choice(library):
    source = (Path(__file__).parents[2] / "migrations/postgres/0700_create_cover_judgments.sql").read_text(encoding="utf-8")
    states = {}
    for name, cover, metadata in (("missing", None, {}), ("had", "blue", {}), ("automatic", "blue", {"cover_selection_origin": "automatic"}),
                                  ("said to be the user's", "blue", {"cover_selection_origin": "user"}),
                                  ("chosen", "blue", OWNERS["chosen in the app"])):
        library.run("update library.local_albums set metadata = metadata - 'cover_selection_origin' where id = %s", library.id)
        library.cover(cover, 600, **metadata)
        library.run("delete from library.album_cover_states where album_id = %s", library.id)
        library.run(source)
        states[name] = library.state_of()["state"]
    assert states == {"missing": "waiting", "had": "not_checked", "automatic": "not_checked", "said to be the user's": "not_checked",
                      "chosen": "chosen"}


# --- The walk over existing covers that starts by itself ---

def _walked(library, **how):
    """Every batch of the walk, an album at a time: how many albums it let wait."""
    from music_app.services.cover_judgment_postgres import queue_next_existing_covers

    taken = []
    while (batch := queue_next_existing_covers(library.config, limit=1, **how)) is not None:
        taken.append(batch)
        assert len(taken) < 1000
    return sum(taken)


_PASS = "select rule_version, after_album_id, walked_albums, total_albums, completed_at is not null as completed from library.existing_cover_pass"


def test_the_walk_over_existing_covers_lets_each_album_wait_once_for_its_free_look_and_then_ends(library):
    from music_app.services.cover_judgment_postgres import queue_next_existing_covers

    library.cover("blue", 600)
    library.matched()
    assert library.run(_PASS) == [] and cover_check_settings(library.config)["existing_pass"] is None

    assert _walked(library) == 1

    assert _waits(library) == {"state": "waiting", "priority": 3, "by_id_done": False, "free_look": True}
    albums = library.run("select count(*) as albums, max(album_id) as last from library.album_cover_states")[0]
    assert library.run(_PASS) == [{"rule_version": 1, "after_album_id": albums["last"], "walked_albums": albums["albums"],
                                   "total_albums": albums["albums"], "completed": True}]
    told = cover_check_settings(library.config)["existing_pass"]
    assert (told["rule_version"], told["walked"], told["total"]) == (1, albums["albums"], albums["albums"]) and told["completed_at"]
    # Ended: nothing is taken again, whatever the album's state.
    library.run("update library.album_cover_states set state = 'not_checked', lease_owner = null, lease_expires_at = null")
    assert queue_next_existing_covers(library.config, limit=1) is None and _waits(library)["state"] == "not_checked"


def test_while_covers_are_not_checked_the_walk_brings_the_free_look_and_leaves_nothing_waiting_for_an_answer(library):
    _anothers_cover_shown(library)
    stop_cover_checks(library.config)
    old = library.files()["cover.jpg"]

    assert _walked(library) == 1
    library.check(None, web={FRONT: art("amber")}, times=2)

    after = _waits(library)
    assert after["state"] != "waiting" and after["free_look"] is False
    # The free rules act: another recording's cover gave way to the front of the release the album certainly is.
    assert library.files()["cover-existing-1.jpg"] == old and library.state_of()["reason"] == OWN_FROM_RELEASE


@pytest.mark.parametrize("looked_at, taken", [("the cover it shows", 0), ("another cover", 1)])
def test_an_album_found_right_is_taken_by_the_next_rule_version_only_when_it_shows_another_cover_than_was_looked_at(library, looked_at, taken):
    library.cover("blue", 600)
    assert _walked(library) == 1
    key = "(select library.shown_cover_key(cover_path, metadata) from library.local_albums where id = %s)"
    library.run(f"update library.album_cover_states set state = 'confirmed', lease_owner = null, lease_expires_at = null,"
                f" looked_at_cover = {key if looked_at == 'the cover it shows' else 'md5(%s::text)'} where album_id = %s",
                library.id, library.id)

    assert _walked(library) == 0  # The same rule version: its walk is over.
    assert _walked(library, rule=2) == taken
    assert library.run(_PASS)[0]["rule_version"] == 2 and _waits(library)["state"] == ("waiting" if taken else "confirmed")


def test_a_higher_rule_version_walks_the_library_again_and_takes_an_album_that_is_not_checked(library):
    library.cover("blue", 600)
    assert _walked(library) == 1
    library.run("update library.album_cover_states set state = 'not_checked', lease_owner = null, lease_expires_at = null")

    assert _walked(library) == 0 and _walked(library, rule=2) == 1
    assert library.run("select looked_under from library.album_cover_states where album_id = %s", library.id) == [{"looked_under": 2}]
    # An album a worker holds is left to it.
    library.run("update library.album_cover_states set lease_owner = 'w', lease_expires_at = now() + interval '1 hour'")
    before = _waits(library)
    assert _walked(library, rule=3) == 0 and _waits(library) == before


# --- An album without a cover gets the front an id proves, by itself ---

PUT_IN = "Put in this album's own cover."
LARGER_COPY = "Replaced with a larger copy of this album's cover."
LARGE = "https://images.example/large.jpg"


def _looked_at_again(library, calls=None, **web):
    """The album's next look in its own line, as a wake-up of its own brings it."""
    library.run("update library.album_cover_states set state = 'waiting', priority = 2, by_id_done = false, attempt_count = 0,"
                " next_attempt_at = now(), waiting_since = now(), lease_owner = null, lease_expires_at = null where album_id = %s", library.id)
    library.check(calls, web={FRONT: art("amber"), **web}, times=2)


def test_an_album_without_a_cover_gets_the_one_front_its_certain_release_has_and_nobody_is_asked(library):
    from music_app.services.cover_changes import applied_cover_changes

    library.matched()
    calls = Calls()

    library.check(calls, web={FRONT: art("amber")}, times=2)

    cover = library.root / "cover.jpg"
    row, state = library.row(), library.state_of()
    assert row["cover_path"] == str(cover) and cover.is_file() and row["metadata"]["cover_selection_origin"] == "automatic"
    assert (state["state"], state["reason"], calls.asked) == (CONFIRMED, PUT_IN, [])
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] is True and told["reason"] == PUT_IN and told["candidate_cover_path"] is None
    # It is recorded as put in: no cover gave way, so no file is kept for Undo.
    recorded = library.run("select kind, reason, previous_cover_path, previous_cover_revision, previous_cover_origin, kept_cover_path,"
                           " new_cover_width, new_cover_height, ended_as from library.album_cover_changes where album_id = %s", library.id)
    assert recorded == [{"kind": "put_in", "reason": PUT_IN, "previous_cover_path": None, "previous_cover_revision": None,
                         "previous_cover_origin": None, "kept_cover_path": None, "new_cover_width": 1400, "new_cover_height": 1400, "ended_as": None}]
    listed = applied_cover_changes(library.config, library.library_id)["changes"]
    assert [(change["kind"], change["can_undo"]) for change in listed] == [("put_in", True)]
    assert (told["can_undo"], told["undo_until"]) == (True, listed[0]["undo_until"])
    logged = library.run("select payload ->> 'message' as message, payload ->> 'action' as action from ops.log_history_events"
                         " where payload ->> 'event_type' = 'cover_put_in'")
    assert logged == [{"message": PUT_IN, "action": "Cover found"}]

    # A second look changes nothing, and asks nobody.
    before = library.row(), library.files()
    _looked_at_again(library, calls)
    state = library.state_of()
    assert (library.row(), library.files()) == before and (state["state"], state["reason"], calls.asked) == (CONFIRMED, PUT_IN, [])
    assert library.run(_CHANGES, library.id) == [{"changes": 1}]


def _no_cover_chosen(library):
    persist_ordered_cover_selection_for_config(
        library.config, track_paths={library.track}, album_root=library.root, expected_album_id=library.id, expected_revision=0,
        mutation_id=str(uuid4()), references=[])


def test_undo_of_a_cover_put_in_where_there_was_none_leaves_none_and_it_is_not_put_in_again(library):
    from music_app.services.cover_changes import last_cover_change

    library.matched()
    library.check(web={FRONT: art("amber")}, times=2)
    # Undo is offered for seven days, in the list and in Cover Look Up.
    library.run("update library.album_cover_changes set changed_at = now() - interval '8 days' where album_id = %s", library.id)
    assert last_cover_change(library.config, library.id)["can_undo"] is False
    assert with_cover_check(library.config, library.id, None)[1]["can_undo"] is False
    library.run("update library.album_cover_changes set changed_at = now() where album_id = %s", library.id)
    files = library.files()

    _no_cover_chosen(library)

    change = last_cover_change(library.config, library.id)
    assert library.row()["cover_path"] is None and library.state_of()["state"] == "chosen"
    assert (change["ended_as"], change["can_undo"]) == ("undone", False) and change["ended_at"] is not None
    assert library.files() == files  # The file stays in the folder.
    library.check(web={FRONT: art("amber")}, times=2)
    assert library.row()["cover_path"] is None and library.run(_CHANGES, library.id) == [{"changes": 1}]


def test_another_cover_chosen_over_one_that_was_put_in_ends_it_as_replaced_by_the_user(library):
    from music_app.services.cover_changes import last_cover_change

    library.matched()
    library.check(web={FRONT: art("amber")}, times=2)
    _in_folder(library, "green")

    _chosen(library, "front.jpg")

    change = last_cover_change(library.config, library.id)
    assert (change["kind"], change["ended_as"], change["can_undo"]) == ("put_in", "replaced_by_user", False)


def test_a_missing_cover_is_put_in_also_where_the_library_fixes_no_cover_problems_by_itself(library):
    """As built: the library's setting governs what the app changes about a cover that is there. An album without a
    cover gets its release's own as before the setting was."""
    library.matched()
    _cover_fixes(library, "off")
    calls = Calls()

    library.check(calls, web={FRONT: art("amber")}, times=2)

    assert library.row()["cover_path"] == str(library.root / "cover.jpg") and calls.asked == []
    assert (library.state_of()["state"], library.state_of()["reason"]) == (CONFIRMED, PUT_IN)


def test_a_small_proven_front_is_put_in_and_a_larger_copy_at_the_next_look_takes_its_place_recorded_and_with_undo(library):
    from PIL import Image

    from music_app.services.cover_changes import applied_cover_changes, last_cover_change

    library.matched()
    calls = Calls()
    library.check(calls, web={FRONT: art("amber", 300)}, times=2)

    cover = library.root / "cover.jpg"
    with Image.open(cover) as written:
        assert written.size == (300, 300)
    assert (library.state_of()["state"], library.state_of()["reason"], calls.asked) == (CONFIRMED, PUT_IN, [])
    assert library.run(_CHANGES, library.id) == [{"changes": 1}]
    small = library.files()["cover.jpg"]

    # A search finds the same picture larger: the album's next look takes it.
    library.found(candidate(LARGE, width=1400, height=1400))
    _looked_at_again(library, calls, **{FRONT: art("amber", 300), LARGE: art("amber", 1400)})

    with Image.open(cover) as written:
        assert written.size == (1400, 1400)
    assert library.files()["cover-existing-1.jpg"] == small and calls.asked == []
    assert (library.state_of()["state"], library.state_of()["reason"]) == (CONFIRMED, LARGER_COPY)
    change = last_cover_change(library.config, library.id)
    assert (change["kind"], change["reason"], change["can_undo"], change["ended_as"]) == ("better_copy", LARGER_COPY, True, None)
    assert (change["width"], change["height"]) == (1400, 1400)
    # The first change is still listed, but it is the last one that Undo takes back.
    assert [(item["kind"], item["can_undo"]) for item in applied_cover_changes(library.config, library.library_id)["changes"]] == [
        ("better_copy", True), ("put_in", False)]
    told = with_cover_check(library.config, library.id, None)[1]
    assert told["put_in"] and told["candidate_cover_path"] == str(library.root / "cover-existing-1.jpg") and told["can_undo"] is True

    # Undo makes the small one the user's choice, and no larger copy takes the place of a choice.
    _chosen(library, "cover-existing-1.jpg")
    assert last_cover_change(library.config, library.id)["ended_as"] == "undone"
    before = library.row(), library.files()
    _looked_at_again(library, calls, **{FRONT: art("amber", 300), LARGE: art("amber", 1400)})
    assert (library.row(), library.files()) == before and calls.asked == [] and library.run(_CHANGES, library.id) == [{"changes": 2}]


def test_a_front_under_300_px_is_not_put_in(library):
    library.matched()
    library.check(None, web={FRONT: art("amber", 299)}, times=2)
    assert library.row()["cover_path"] is None and "cover.jpg" not in library.files()


@pytest.mark.parametrize("checked", [False, True], ids=["never checked", "checked and left in doubt"])
def test_a_lone_candidate_that_no_id_proves_is_listed_and_never_written(library, checked):
    """Found by name alone, for an album matching found no release for: it stays a candidate in Cover Look Up."""
    library.found(candidate(FOUND))
    if not checked:
        stop_cover_checks(library.config)
    calls = Calls(*[said("not_sure")] * 4) if checked else None  # Both models, and to spare.

    library.check(calls, web={FOUND: art("amber")}, times=3)

    assert library.row()["cover_path"] is None and "cover.jpg" not in library.files()
    assert library.state_of()["state"] != CONFIRMED and library.run(_CHANGES, library.id) == [{"changes": 0}]
    listed = library.run("select candidates from library.local_album_cover_candidate_snapshots where album_id = %s", library.id)
    assert FOUND in [cover["url"] for cover in listed[0]["candidates"]]
