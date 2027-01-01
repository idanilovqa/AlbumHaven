"""Album research on real isolated PostgreSQL: the queue's triggers, answers and where they show, tags and the ledger.

One freshly migrated database for the file; each test owns its album. The app's own runtime role does the work.
"""
from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest
from psycopg.errors import ConnectionTimeout

from music_app.services.ai_notices import AiNotices
from music_app.services.ai_runs import AiRuns, AiScope, NoRoom, TryLater
from music_app.services.album_connected_resources import BY_YOU, NOT_READ, NO_TRACK_LIST, PASTED, ConnectedResources
from music_app.services.album_page_lists import PAGE_LISTS, album_keys, listed_pages
from music_app.services.album_page_lists_postgres import AlbumPageListStore
from music_app.services.album_research import AlbumResearchProcessor
from music_app.services.album_research_calls import KeysPaused, NotApproved, ResearchCalls
from music_app.services.album_research_check import Checked, check_discogs_release, named_page
from music_app.services.album_research_keys import ResearchKey, TokenUse
from music_app.services.album_research_ledger_postgres import Held, ResearchLedger, Unavailable
from music_app.services.ai_first_runs import FirstRuns, on_switch
from music_app.services.album_research_postgres import (
    ALBUM_WEB_PAGES_COLUMN, AlbumResearchPostgresRepository, current_answer, release_pages, shown_page, web_facts)
from music_app.services.album_research_providers import ProviderError, ResearchRequest
from music_app.services.album_research_runs import run_items
from music_app.services.album_page_copies_postgres import AlbumPageCopyStore
from music_app.services.album_page_requests_postgres import AlbumPageRequests
from music_app.services.album_web_page import AlbumWebPageRepository
from music_app.services.musicbrainz_album_discogs_lookup_postgres import SEARCH_VERSION
from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_VERSION
from music_app.services.musicbrainz_release_identity_postgres import last_scoped
from music_app.services.musicbrainz_problem_labels import LABEL_PARAMETERS, album_labels_column, edition_details
from music_app.services.waited_connections import waited_connection
from tests.e2e.support import isolatedPostgres
from tests.py.album_research_fakes import KEYS, FakeNotices, FakeProvider, reply
from tests.py.test_album_research_check import _answer as _provider_answer
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip
from tests.py.test_musicbrainz_release_identity_postgres import _album_labels

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
RELEASE = "00000000-0000-4000-8000-0000000000c1"
GROUP = "00000000-0000-4000-8000-0000000000b1"
NEWEST = RELEASE_MATCHER_VERSION
UNCERTAIN = last_scoped("uncertain")  # This version checked again only what the ones before it were not certain of.
PAGE = {"url": "https://www.progarchives.com/album", "site": "progarchives.com", "title": "Amber Cedar", "artist": "Amberline",
        "year": 1993, "label": "Fixture Records", "lineup": [{"name": "A. Player", "role": "bass", "written": "Bass"}], "proves_album": True,
        "names_tracks": False, "match_kind": "exact", "difference": 0, "match_note": None, "cuts": [], "file_count": 2,
        "tracks": [{"disc": 1, "title": "Song 1", "length": 200_000}, {"disc": 1, "title": "Song 2", "length": 200_000}]}
SOURCES = ({"url": PAGE["url"], "site": PAGE["site"], "title": PAGE["title"]},)


@pytest.fixture(scope="module")
def database():
    monkeypatch = pytest.MonkeyPatch()
    try:
        setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = connection.execute(
                "select libraries.id from app.bootstrap_owners owners join library.libraries libraries"
                " on libraries.owner_account_id = owners.account_id where owners.owner_key = 'local-bootstrap-owner'"
            ).fetchone()["id"]
            connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
                               " values (%s, 'Amber Cedar', '1993', %s)", (GROUP, NOW))
            connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date,"
                               " refreshed_at) values (%s, %s, 'Amber Cedar', '1993', %s)", (RELEASE, GROUP, NOW))
            lists = connection.execute("select coalesce(jsonb_agg(to_jsonb(lists)), '[]')::text as seeded"
                                       " from integration.album_page_lists lists").fetchone()["seeded"]
            assert [row["state"] for row in json.loads(lists)] == ["not_loaded"]
            connection.execute("update integration.album_page_lists set state = 'off'")  # Albums would wait for it.
        config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "DISCOGS_CONSUMER_KEY": "x", "DISCOGS_CONSUMER_SECRET": "x"}

        def connect(_url):
            return isolatedPostgres._connect(runtime_url)
        research = AlbumResearchPostgresRepository(config, connect=connect)
        # No maintenance pass runs here, so each album's own files tell its copies apart; one test waits for a pass.
        research.album = partial(research.album, waits_for_copies=False)
        yield SimpleNamespace(
            library_id=library_id, setup=lambda: isolatedPostgres._connect(setup_url), runtime=lambda: connect(""),
            config=config, connect=connect, runs=AiRuns(config, connect=connect), research=research)
        # The rows 0510 seeded are the migration's own: they are put back as they were for the tests after this file.
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("delete from integration.album_page_lists")
            connection.execute("insert into integration.album_page_lists select * from"
                               " jsonb_populate_recordset(null::integration.album_page_lists, %s::jsonb)", (lists,))
    finally:
        monkeypatch.undo()


@pytest.fixture()
def album(database):
    """A new album of its own artist, which Discogs was asked about and lacks, alone in the queue's world: every older entry is gone."""
    with database.setup() as connection:
        connection.execute("delete from library.research_queue")
        connection.execute("delete from library.album_research_states")
        connection.execute("delete from ops.ai_first_runs")
        connection.execute("delete from ops.ai_runs")
        connection.execute("delete from app.ai_settings")
        connection.execute("delete from library.web_facts")  # They queue their albums when a shared release is read anew.
        # Research rests while the matcher has work, and an album marked a copy of another in an earlier test left it some.
        connection.execute("delete from ops.metadata_enrichment_jobs")
        artist_id = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, metadata)"
            " values (%s, 'research-' || gen_random_uuid(), 'Amberline', '{}') returning id", (database.library_id,)).fetchone()["id"]
        album = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " values (%s, %s, 'research-' || gen_random_uuid(), 'Amber Cedar', 1993, '{}') returning id, album_key",
            (database.library_id, artist_id)).fetchone()
        for number in (1, 2):
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,"
                " duration_seconds, metadata) values (%s, %s, %s, gen_random_uuid()::text, %s, 1, %s, 200, '{}')",
                (database.library_id, album["id"], artist_id, f"Song {number}", number))
    album = SimpleNamespace(id=album["id"], key=album["album_key"], artist_id=artist_id)
    _look_up(database, album)
    return album


@pytest.fixture()
def automatic(database, monkeypatch):
    """A server that lets research start by itself, with a key that exists in this test only."""
    monkeypatch.setitem(database.config, "ALBUM_HAVEN_AI_AUTOMATIC_RUNS_ENABLED", True)
    monkeypatch.setattr(database, "runs", AiRuns(database.config, connect=database.connect))
    monkeypatch.setattr(database.research, "_automatic", True)


@pytest.fixture()
def doubtful(database):
    """Doubtful matches are asked about too."""
    database.research.save_settings(doubtful_matches=True)
    yield
    database.research.save_settings(doubtful_matches=False)


def _look_up(database, album, release_id=None):
    """Discogs' answer about the album: that release, or none."""
    with database.setup() as connection:
        connection.execute("insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
                           " searched_signature, observed_at, search_version) values (%s, %s, %s, %s, 's', %s, %s) on conflict (library_id, album_key) do update"
                           " set state = excluded.state, discogs_release_id = excluded.discogs_release_id",
                           (database.library_id, album.key, "found" if release_id else "not_found", release_id, NOW, SEARCH_VERSION))


@pytest.mark.parametrize("title, waits_for", [("Amber Cedar", None), ("Amber Cedar 2", "discogs")])
def test_an_album_waits_only_for_a_discogs_answer_that_is_asked_for_again(database, album, title, waits_for):
    """The newest search asks again only for a title that names a part."""
    _decide(database, album)
    _look_up(database, album)
    with database.setup() as connection:
        connection.execute("update library.local_albums set title = %s where id = %s", (title, album.id))
        connection.execute("update library.local_album_discogs_lookups set search_version = 4 where album_key = %s", (album.key,))
    assert database.research.album(database.library_id, album.key)["waits_for"] == waits_for


def _forget_look_up(database, album):
    with database.setup() as connection:
        connection.execute("delete from library.local_album_discogs_lookups where album_key = %s", (album.key,))


def _decide(database, album, state="unresolved", source="automatic", *, tier=None, release=None, group=None):
    with database.setup() as connection:
        connection.execute("""
            insert into library.local_album_musicbrainz_releases (
              library_id, album_key, state, release_mbid, release_group_mbid, decision_source, matcher_version, decided_at,
              diagnostic, certainty_tier, uncertain_evidence, observed_at, created_at, updated_at)
            values (%(library_id)s, %(key)s, %(state)s, %(release)s, %(group)s, %(source)s, %(version)s, %(now)s,
                    case when %(state)s::text = 'unresolved' then 'tracks_differ' end, %(tier)s,
                    case when %(tier)s::text is not null then array['lengths'] end, %(now)s, %(now)s, %(now)s)
            on conflict (library_id, album_key) do update
            set state = excluded.state, release_mbid = excluded.release_mbid, release_group_mbid = excluded.release_group_mbid,
                decision_source = excluded.decision_source, diagnostic = excluded.diagnostic, certainty_tier = excluded.certainty_tier,
                uncertain_evidence = excluded.uncertain_evidence, updated_at = now()""",
            {"library_id": database.library_id, "key": album.key, "state": state, "release": release, "group": group,
             "source": source, "tier": tier, "version": NEWEST, "now": NOW})


def _approve(database, kind="albums", research=None, *, items=100, cost="1000", looked=True):
    """AI is on, and a new run of this kind covers what waits now; None where nothing does."""
    if looked:
        _looked_at(database)  # A run takes in only what every free step has answered for.
    database.runs.switch(True)
    database.runs.stop(kind)
    return database.runs.start(kind, item_limit=items, cost_limit_usd=Decimal(cost), account_id=_owner(database),
                               items=run_items(kind, research or database.research))


def _another_album(database, album):
    """One more unmatched album of the same artist, which Discogs lacks, added to the library now."""
    with database.setup() as connection:
        row = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'research-' || gen_random_uuid(), 'Low Water ' || gen_random_uuid(), '{}') returning id, album_key",
            (database.library_id, album.artist_id)).fetchone()
    another = SimpleNamespace(id=row["id"], key=row["album_key"], artist_id=album.artist_id)
    _look_up(database, another)
    _decide(database, another)
    return another


def _claim(database, now=None, *, kind="albums"):
    _looked_at(database)  # A run takes in only what every free step has answered for.
    _approve(database, kind)
    return _next(database, now)


def _free_look(database):
    """The next entry a step that costs nothing looks at, as the worker gets it."""
    return database.research.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5), facts_only=True)


def _group(database, name="unmatched"):
    """What the switch of that group shows: (albums, searched, waiting, changed since)."""
    found = database.research.settings()["groups"][name]
    return found["albums"], found["albums_searched"], found["albums_waiting"], found["changed"]


def _looked_at(database):
    with database.setup() as connection:
        connection.execute("update library.research_queue set compared_at = now() where priority > 0")


def _next(database, now=None):
    """The next entry as the worker gets it, approved or not, once every free look is done."""
    _looked_at(database)
    return database.research.claim(worker_id="w", now=now or datetime.now(timezone.utc) + timedelta(seconds=5))


def test_each_entry_gets_one_free_look_when_it_is_queued_and_only_then_waits_for_a_run(database, album):
    def claim():
        return database.research.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5))

    _decide(database, album)
    entry = claim()
    assert (entry["album_key"], entry["priority"], entry["run_id"]) == (album.key, 1, None), "AI is off"
    database.research.put_back(entry, at=NOW, counted=False, compared=True)
    assert claim() is None
    _decide(database, album, source="automatic")  # Decided again.
    entry = claim()
    _decide(database, album)  # And once more meanwhile.
    database.research.put_back(entry, at=NOW, counted=False, compared=True)
    entry = claim()
    assert entry["run_id"] is None
    database.research.put_back(entry, at=NOW, counted=False, compared=True)
    _approve(database)
    assert claim()["run_id"]


def test_a_run_for_new_albums_passes_over_the_ones_it_had_and_starting_nothing_leaves_no_run(database, album, automatic):
    assert _approve(database) is None and database.runs.recent() == []
    _approve(database, "new_albums", items=2)
    first = _another_album(database, album)
    entry = _next(database)
    assert entry["album_key"] == first.key
    database.research.finish(entry)
    _decide(database, first)  # Queued again, before the next one.
    second = _another_album(database, album)
    assert _next(database)["album_key"] == second.key


def _answer(database, album, checked):
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    database.research.save_answer(entry, asked, checked, provider="claude", model="claude-opus-5-6", now=NOW)
    database.research.finish(entry)
    return asked


def test_what_an_answer_noticed_about_the_shown_cover_is_kept_with_it_and_nothing_else_changes(database, album):
    with database.setup() as connection:
        connection.execute("update library.local_albums set metadata = metadata || '{\"cover_revision\": \"r7\"}' where id = %s", (album.id,))
    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    assert asked["cover_revision"] == "r7"
    hint = {"belongs_to": "Mara Voss - Slate Songs", "url": None, "cover_revision": "r7"}
    for kept in (hint, None):
        database.research.save_answer(entry, asked, Checked("not_sure", "r"), provider="claude", model="m", now=NOW, history={"round": 1, "cover_hint": kept})
        assert database.research.stored_answer(entry, asked["signature"])["cover_hint"] == kept
        assert database.research.album(database.library_id, album.key)["signature"] == asked["signature"]


def _current(database, album):
    with database.runtime() as connection:
        return current_answer(connection, database.library_id, album.key)


def _labels(database, album):
    with database.runtime() as connection:
        try:
            return _album_labels(connection, database.library_id, album.id)
        except KeyError:  # Only an album with a label is listed.
            return {"labels": []}


def test_an_album_not_found_is_queued_asked_once_and_its_page_kept_as_evidence(database, album):
    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)

    assert entry["album_key"] == album.key and asked["priority"] == 1 and _claim(database) is None
    assert [track["title"] for track in asked["tracks"]] == ["Song 1", "Song 2"] and asked["artist"] == "Amberline"
    database.research.save_answer(entry, asked, Checked("same", "Listed there.", sources=SOURCES, pages=(PAGE,)),
                                  provider="claude", model="claude-opus-5-6", now=NOW)
    database.research.finish(entry)

    assert _claim(database) is None
    assert _current(database, album)["reason"] == "Listed there."
    with database.runtime() as connection:
        (page,) = release_pages(connection, database.library_id, album.key)
        flags = connection.execute("select reason from library.musicbrainz_contribution_flags where album_key = %s",
                                   (album.key,)).fetchall()
    assert (page["url"], page["label"], page["tracks"]) == (PAGE["url"], "Fixture Records", PAGE["tracks"])
    assert [flag["reason"] for flag in flags] == ["missing_from_musicbrainz"]
    # The matcher looks again and decides the same: found answered by its signature, and in no run.
    _decide(database, album)
    entry = _free_look(database)
    assert _claim(database) is None
    assert database.research.stored_answer(entry, database.research.album(database.library_id, album.key)["signature"])
    # A changed album is another question.
    with database.setup() as connection:
        connection.execute("update library.local_tracks set duration_seconds = 260 where album_id = %s and track_number = 2", (album.id,))
    assert not database.research.stored_answer(entry, database.research.album(database.library_id, album.key)["signature"])


@pytest.mark.parametrize("verdict, label", [("not_found", "MBID: Album not found"), ("not_sure", "MBID: Match not confirmed"),
                                            ("not_same", "MBID: Match not confirmed")])
def test_an_unsettled_answer_labels_the_album_until_its_decision_changes(database, album, doubtful, verdict, label):
    _decide(database, album, "release", tier="cautious", release=RELEASE, group=GROUP)
    _answer(database, album, Checked(verdict, "Two pages disagree.", sources=SOURCES))

    found = _labels(database, album)
    assert label in found["labels"] and found["research_answer"]["reason"] == "Two pages disagree."
    assert found["research_answer"]["visited"] == [] and found["research_answer"]["song_titles"] is None
    note = edition_details(found)["musicbrainz_research"]
    assert (note["verdict"], note["searches"], note["provider"]) == (verdict, 0, "claude") and [page["site"] for page in note["related"]] == ["Prog Archives"], \
        "a known site by its name"

    _decide(database, album, "release", source="manual", release=RELEASE, group=GROUP)
    assert _current(database, album) is None and label not in _labels(database, album)["labels"]
    assert database.research.album(database.library_id, album.key)["priority"] is None


def test_a_certain_match_and_an_owners_choice_are_never_queued(database, album):
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    assert _claim(database) is None
    _decide(database, album, "release", source="manual", tier=None, release=RELEASE, group=GROUP)
    assert _claim(database) is None


def test_a_proposed_release_waits_in_the_edits_queue_and_leaves_it_with_its_answer(database, album):
    corrections = MusicBrainzCorrectionsPostgresRepository(database.config, connect=database.connect)
    _decide(database, album)
    _answer(database, album, Checked("same", "Every length agrees.", sources=SOURCES,
                                     release={"mbid": RELEASE, "title": "Amber Cedar (1993)"}))

    def rows():
        with database.runtime() as connection:
            return connection.execute("select field, kind, mode, proposed_value from library.local_album_musicbrainz_correction_rows"
                                      " where album_key = %s", (album.key,)).fetchall()
    with database.runtime() as connection:
        assert connection.execute("select 1 from library.musicbrainz_correction_refresh_marks where album_id = %s", (album.id,)).fetchone()
    corrections.refresh(album_ids=[album.id])
    assert [tuple(row.values()) for row in rows()] == [
        ("release", "research_release", "review", f"Amber Cedar (1993) · https://musicbrainz.org/release/{RELEASE}")]
    page = corrections.album_write(album_key=album.key, picked=False)
    assert page["rows"] == []  # Nothing is written before it is approved.

    # A release found by sound is stored under the same field, and listed once the proven one is refused: each row
    # keeps its own note.
    _found_by_sound(database, album)
    corrections.refresh(album_ids=[album.id])
    assert sorted(row["kind"] for row in rows()) == ["research_release", "sound_release"]
    waiting = _release_rows(corrections, album)
    assert list(waiting) == ["research_release"]
    assert waiting["research_release"]["research"]["reason"] == "Every length agrees." and not waiting["research_release"].get("sound")
    _decide_row(corrections, album, "research_release", "undone")
    waiting = _release_rows(corrections, album)
    assert list(waiting) == ["sound_release"]
    assert not waiting["sound_release"].get("research") and waiting["sound_release"]["sound"]["title"] == "Amber Cedar"

    _decide(database, album, "release", release=RELEASE, group=GROUP)
    corrections.refresh(album_ids=[album.id])
    assert not [row for row in rows() if row["field"] == "release"]


PROVEN, OTHER_GROUP = "00000000-0000-4000-8000-0000000000c7", "00000000-0000-4000-8000-0000000000b7"


def _found_by_sound(database, album):
    with database.runtime() as connection:
        connection.execute(
            "insert into library.sound_lookups (library_id, album_key, result, release_group_mbid, release_group_title,"
            " songs, asked, agreeing, due_at, finished_at) values (%s, %s, 'suggested', %s, 'Amber Cedar', 3, 3, 3, now(), now())",
            (database.library_id, album.key, GROUP))


def _release_rows(corrections, album):
    """The album's release rows as the Edits Queue lists and counts them for approval, by kind."""
    kinds = ["research_release", "sound_release"]
    listed = [*kinds, "whole_album"]  # Where a doubtful match's rows are listed together.
    pages = corrections.kind_pages(section="review", kinds=listed, after=None, limit=500, rows=5000)
    return {row["kind"]: row for kind in listed for found in pages[kind]["albums"] if found["album_key"] == album.key
            for row in found["rows"] if row["kind"] in kinds}


def _decide_row(corrections, album, kind, decision):
    row = _release_rows(corrections, album)[kind]
    named = {name: row[name] for name in ("field", "disc_number", "track_number", "current_value", "proposed_value")}
    assert corrections.decide(decision=decision, from_states=("pending",), actor_account_id=None, observed_at=NOW,
                              rows=[{"album_key": album.key, **named}]) == 1


def _proven(database, album, *, sound_approved=False, group=GROUP, matched=False):
    """An album, unmatched or matched to RELEASE with doubt, whose songs' sound suggests GROUP, and whose research names
    the exact release PROVEN."""
    corrections = MusicBrainzCorrectionDecisionRuns(database.config, connect=database.connect)
    if matched:
        _decide(database, album, "release", tier="cautious", release=RELEASE, group=GROUP)
    else:
        _decide(database, album)
    _found_by_sound(database, album)
    corrections.refresh(album_ids=[album.id])
    if sound_approved:
        _decide_row(corrections, album, "sound_release", "approved")
    _answer(database, album, Checked("same", "Every length agrees.", sources=SOURCES,
                                     release={"mbid": PROVEN, "group": group, "title": "Amber Cedar (1993)"}))
    corrections.refresh(album_ids=[album.id])
    return corrections


def test_approving_everything_approves_the_proven_release_and_not_the_one_found_by_sound(database, album):
    corrections = _proven(database, album)
    assert list(_release_rows(corrections, album)) == ["research_release"]

    assert corrections.start(action="approve", sections=["review"], actor_account_id=_owner(database),
                             observed_at=datetime.now(timezone.utc))
    while corrections.decide_next(observed_at=datetime.now(timezone.utc))[0]:
        pass
    with database.runtime() as connection:
        decided = connection.execute("select proposed_value, decision from library.local_album_musicbrainz_correction_decisions"
                                     " where album_key = %s and field = 'release'", (album.key,)).fetchall()
    assert [tuple(row.values()) for row in decided] == [
        (f"Amber Cedar (1993) · https://musicbrainz.org/release/{PROVEN}", "approved")]
    rows = _release_rows(corrections, album)
    assert {kind: row["state"] for kind, row in rows.items()} == {"research_release": "approved"}


def test_a_release_found_by_sound_is_listed_again_once_the_answer_is_no_longer_current(database, album):
    corrections = _proven(database, album)
    with database.runtime() as connection:
        connection.execute("update library.research_answers set is_current = false where album_key = %s", (album.key,))
    corrections.refresh(album_ids=[album.id])
    assert list(_release_rows(corrections, album)) == ["sound_release"]


@pytest.mark.parametrize("saved", [{"state": "release_group"}, {"state": "release", "release": RELEASE}],
                         ids=["the group alone", "with another edition of it"])
def test_an_approved_group_stays_the_users_choice_and_the_answer_that_names_its_exact_release_stays(database, album, saved):
    corrections = _proven(database, album, sound_approved=True)
    assert {kind: row["state"] for kind, row in _release_rows(corrections, album).items()} == {
        "research_release": "pending", "sound_release": "approved"}

    # The sound worker saves the group, with an edition where one certainly fits; later passes write the row again.
    for _again in range(2):
        _decide(database, album, saved["state"], source="manual", release=saved.get("release"), group=GROUP)
    corrections.refresh(album_ids=[album.id])
    assert _current(database, album)["proposed_release_mbid"] == PROVEN
    assert list(_release_rows(corrections, album)) == ["research_release"]

    # A release picked by hand after that is the newer choice.
    other = "00000000-0000-4000-8000-0000000000c8"
    with database.setup() as connection:
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, 'Amber Cedar', %s) on conflict do nothing", (other, GROUP, NOW))
    _decide(database, album, "release", source="manual", release=other, group=GROUP)
    assert _current(database, album) is None


@pytest.mark.parametrize("decision, state", [("approved", "approved"), ("undone", None)])
@pytest.mark.parametrize("matched, saved", [(True, None), (False, RELEASE)],
                         ids=["a doubtful match, then the group alone", "no match, then another edition"])
def test_a_decision_about_the_proven_release_outlives_the_save_of_its_group(
        database, album, doubtful, decision, state, matched, saved):
    corrections = _proven(database, album, sound_approved=True, matched=matched)
    before = _release_rows(corrections, album)["research_release"]
    assert before["current_value"] == ("Amber Cedar" if matched else "")
    _decide_row(corrections, album, "research_release", decision)

    _decide(database, album, "release" if saved else "release_group", source="manual", release=saved, group=GROUP)
    corrections.refresh(album_ids=[album.id])
    listed = _release_rows(corrections, album)
    assert {kind: row["state"] for kind, row in listed.items()} == ({"research_release": state} if state else {})
    if state:
        assert listed["research_release"]["current_value"] == ("" if matched else "Amber Cedar")
        written = corrections.album_write(album_key=album.key, picked=False)["rows"]
        assert [row["kind"] for row in written] == ["research_release"]
        # Another release proposed is another question.
        with database.runtime() as connection:
            connection.execute("update library.research_answers set proposed_release_mbid = %s where album_key = %s and is_current",
                               ("00000000-0000-4000-8000-0000000000c9", album.key))
        corrections.refresh(album_ids=[album.id])
        assert _release_rows(corrections, album)["research_release"]["state"] == "pending"


def test_an_answer_of_another_group_than_the_approved_one_goes_with_it(database, album):
    corrections = _proven(database, album, sound_approved=True, group=OTHER_GROUP)
    _decide(database, album, "release_group", source="manual", group=GROUP)
    corrections.refresh(album_ids=[album.id])
    assert _current(database, album) is None and _release_rows(corrections, album) == {}


def test_a_refused_release_does_not_come_back_with_its_own_group(database, album):
    corrections = _proven(database, album)
    _decide_row(corrections, album, "research_release", "undone")
    _decide_row(corrections, album, "sound_release", "approved")
    _decide(database, album, "release_group", source="manual", group=GROUP)
    corrections.refresh(album_ids=[album.id])
    assert _current(database, album) is None and _release_rows(corrections, album) == {}


def test_the_proven_release_saved_ends_its_answer(database, album):
    corrections = _proven(database, album)
    with database.setup() as connection:
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, 'Amber Cedar', %s) on conflict do nothing", (PROVEN, GROUP, NOW))
    _decide_row(corrections, album, "research_release", "approved")
    assert list(_release_rows(corrections, album)) == ["research_release"]
    _decide(database, album, "release", source="manual", release=PROVEN, group=GROUP)
    corrections.refresh(album_ids=[album.id])
    assert _current(database, album) is None and _release_rows(corrections, album) == {}


def test_a_change_while_asked_keeps_the_album_queued_and_a_put_back_waits(database, album):
    _decide(database, album)
    entry = _claim(database)
    _decide(database, album)
    database.research.finish(entry)
    again = _claim(database)
    assert again["id"] == entry["id"] and again["attempt_count"] == 1

    later = datetime.now(timezone.utc) + timedelta(days=1)
    database.research.put_back(again, at=later, counted=True)
    _decide(database, album)  # The same decision written again brings no question forward.
    assert _claim(database) is None
    assert _claim(database, later + timedelta(seconds=1))["attempt_count"] == 2


def test_a_doubtful_match_waits_with_its_reason_until_the_setting_covers_it(database, album):
    _decide(database, album, "release", release=RELEASE, group=GROUP, tier="cautious")
    _looked_at(database)  # It counts as waiting once the free steps are through.
    try:
        before = database.research.settings()
        assert (before["doubtful_matches"], before["groups"]["doubtful_matches"]["albums_waiting"], before["albums_waiting"]) == (False, 1, 0)
        assert _claim(database) is None
        asked = database.research.album(database.library_id, album.key)
        assert (asked["priority"], asked["doubt"]) == (2, "incomplete_evidence")

        database.research.save_settings(doubtful_matches=True)
        assert database.research.settings()["doubtful_matches"] is True
        assert _claim(database)["album_key"] == album.key
    finally:
        database.research.save_settings(doubtful_matches=False)


def test_a_run_for_one_group_takes_in_no_album_of_another(database, album, doubtful):
    other = _another_album(database, album).key
    _decide(database, album, "release", release=RELEASE, group=GROUP, tier="cautious")
    _looked_at(database)
    database.runs.switch(True)

    def covered(group):
        run_id = database.runs.start("albums", item_limit=100, cost_limit_usd=Decimal(1000), account_id=_owner(database),
                                     items=run_items("albums", database.research, group))
        with database.setup() as connection:
            keys = {row["item_key"] for row in connection.execute("select item_key from ops.ai_run_items where run_id = %s", (run_id,))}
        database.runs.stop("albums")
        return keys & {album.key, other}
    assert covered("doubtful_matches") == {album.key}
    assert covered("unmatched") == {other}
    assert covered(None) == {album.key, other}
    assert database.runs.start("albums", item_limit=100, cost_limit_usd=Decimal(1000), account_id=_owner(database),
                               items=run_items("albums", database.research, "extra_tracks")) is None, "that group is off"


def test_a_claim_reads_only_the_runs_open_items_however_long_the_queue_is(database, album):
    from music_app.services import album_research_postgres as queries

    _decide(database, album)
    with database.setup() as connection:
        connection.execute("""
            insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
            select %(library)s, %(artist)s, 'doubtful-' || number || gen_random_uuid(), 'Amber Cedar ' || number, '{}' from generate_series(1, 4000) number""",
            {"library": database.library_id, "artist": album.artist_id})
        connection.execute("insert into library.research_queue (library_id, subject_kind, album_key, priority)"
                           " select library_id, 'album', album_key, 2 from library.local_albums where album_key like 'doubtful-%%'")
    try:
        _approve(database)
        with database.setup() as connection:
            connection.execute("analyze library.research_queue, ops.ai_runs, ops.ai_run_items")
        with database.runtime() as connection:
            for sql in (queries._CLAIM_FREE_SQL, queries._CLAIM_PAID_SQL):
                plan = "\n".join(row["QUERY PLAN"] for row in connection.execute(
                    "explain (analyze, costs off, timing off, summary off) " + sql,
                    {"worker_id": "w", "now": datetime.now(timezone.utc) + timedelta(seconds=5), "lease_expires_at": NOW,
                     "discogs": True, "kinds": ["albums"]}).fetchall())
                assert "Seq Scan on research_queue" not in plan and "Rows Removed by Filter: 4" not in plan, plan
            connection.rollback()
    finally:
        with database.setup() as connection:
            connection.execute("delete from library.local_albums where album_key like 'doubtful-%%'")


def test_the_counts_read_no_table_of_answers_or_pages_whole(database, album):
    from music_app.services import album_research_postgres as queries

    before = database.research.settings()
    with database.setup() as connection:
        connection.execute("""
            insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
            select %(library)s, %(artist)s, 'counted-' || number, 'Amber Cedar ' || number, '{}' from generate_series(1, 4000) number""",
            {"library": database.library_id, "artist": album.artist_id})
        # Forty wait; no page proved thirty of them in two rounds.
        connection.execute("insert into library.research_queue (library_id, subject_kind, album_key, priority, compared_at)"
                           " select %s, 'album', 'counted-' || number, 1, now() from generate_series(1, 40) number", (database.library_id,))
        connection.execute("""
            insert into library.research_answers (library_id, subject_kind, album_key, evidence_signature, asked_state, round, verdict,
                                                  reason, provider, model, answered_at)
            select %s, 'album', 'counted-' || number, md5(number::text), 'unresolved', case when number <= 30 then 2 else 1 end,
                   case when number <= 30 then 'not_found' else 'same' end, 'r', 'claude', 'm', now()
            from generate_series(1, 4000) number where number not between 31 and 40""", (database.library_id,))
        connection.execute("insert into library.album_research_states (library_id, album_key, research_group)"
                           " select %s, 'counted-' || number, 1 from generate_series(1, 40) number"
                           " on conflict (library_id, album_key) do update set research_group = 1", (database.library_id,))
        connection.execute("""
            insert into library.web_release_pages (library_id, album_key, url, site, observed_at)
            select %s, 'counted-' || number, 'https://a.example/' || number, 'a.example', now() from generate_series(1, 4000) number""",
            (database.library_id,))
    try:
        with database.setup() as connection:
            connection.execute("analyze library.research_queue, library.research_answers, library.web_release_pages, library.album_research_states")
        found = database.research.settings()
        assert found["albums_waiting"] - before["albums_waiting"] == 10
        assert [found["groups"]["unmatched"][name] - before["groups"]["unmatched"][name]
                for name in ("albums", "albums_searched", "albums_waiting", "again")] == [40, 30, 10, 30]
        assert found["open_after"]["2"] - before["open_after"].get("2", 0) == 30
        with database.runtime() as connection:
            plan = "\n".join(row["QUERY PLAN"] for row in connection.execute(
                "explain (analyze, costs off, timing off, summary off) " + queries._SETTINGS_SQL, {}).fetchall())
        assert "Seq Scan on research_answers" not in plan and "Seq Scan on web_release_pages" not in plan, plan
        assert "Seq Scan on album_research_states" not in plan and "Seq Scan on local_albums" not in plan and "album_research_states_group_idx" in plan, plan
    finally:
        with database.setup() as connection:
            connection.execute("delete from library.local_albums where album_key like 'counted-%%'")


def test_an_artist_not_found_queues_its_undecided_albums_which_carry_its_question(database, album):
    _artist_not_found(database, album)
    assert _claim(database)["album_key"] == album.key and _claim(database) is None
    asked = database.research.album(database.library_id, album.key)
    assert (asked["priority"], asked["unknown_artist_id"]) == (1, album.artist_id)
    artist = database.research.queued_artist(database.library_id, album.artist_id)
    assert (artist["name"], artist["priority"], [item["title"] for item in artist["albums"]]) == ("Amberline", 1, ["Amber Cedar"])
    entry = {"library_id": database.library_id, "subject_kind": "artist", "album_key": None, "local_artist_id": album.artist_id}
    database.research.save_answer(entry, artist, Checked("same", "A band of that name.", sources=SOURCES),
                                  provider="openai", model="m", now=NOW)
    from music_app.services.album_research_postgres import current_artist_answer
    with database.runtime() as connection:
        assert current_artist_answer(connection, database.library_id, album.key)["provider"] == "openai"


def test_corrected_names_come_with_the_album_and_make_no_new_question(database, album):
    _artist_not_found(database, album)
    before = database.research.album(database.library_id, album.key)
    assert before["corrected_title"] is None and before["tracks"][0]["corrected_title"] is None
    of_artist = database.research.queued_artist(database.library_id, album.artist_id)

    def correct(title, artist, year, song):
        with database.setup() as connection:
            connection.execute("update library.local_albums set corrected_title = %s, corrected_album_artist = %s, corrected_release_year = %s where id = %s",
                               (title, artist, year, album.id))
            connection.execute("update library.local_tracks set corrected_title = %s where album_id = %s and track_number = 1", (song, album.id))
        return database.research.album(database.library_id, album.key)

    after = correct("Amber Cedars", "The Amberline", 1994, "Song One")
    assert (after["corrected_title"], after["corrected_artist"], after["corrected_year"]) == ("Amber Cedars", "The Amberline", 1994)
    assert (after["title"], after["artist"], after["year"]) == ("Amber Cedar", "Amberline", 1993), "what a page is held against"
    assert [(track["title"], track["corrected_title"]) for track in after["tracks"]] == [("Song 1", "Song One"), ("Song 2", None)]
    assert after["signature"] == before["signature"]
    artist = database.research.queued_artist(database.library_id, album.artist_id)
    assert artist["albums"] == [{"title": "Amber Cedar", "corrected_title": "Amber Cedars", "year": 1994}] and artist["signature"] == of_artist["signature"]
    assert correct(None, None, None, None) == before, "an undo leaves nothing of it"


def test_the_note_names_songs_as_they_are_shown_now_and_links_a_page_the_reason_names(database, album):
    _decide(database, album)
    with database.setup() as connection:
        song = connection.execute("select id from library.local_tracks where album_id = %s and track_number = 1", (album.id,)).fetchone()["id"]
    fit = {"title": "Amber", "artist": None, "files": 2, "listed": 2, "same": 1, "by_title": 0, "apart": [{"id": song, "title": "Song 1", "seconds": 73}],
           "apart_count": 1, "has_lengths": True, "from_search": False}
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    database.research.save_steps(entry, 1, "claude", [{"query": "amberline", "links": []}, {"url": "https://www.amberfund.example/7", "opened": True}], now=NOW)
    database.research.save_answer(entry, asked, Checked("not_sure", "Amberfund may have it."), provider="claude", model="m", now=NOW, history={
        "round": 1, "tried": [{"url": PAGE["url"], "site": PAGE["site"], "problem": "x", "names_tracks": False, "fit": fit}]})
    database.research.finish(entry)

    def shown():
        return edition_details(_labels(database, album))["musicbrainz_research"]
    assert [page["site"] for page in shown()["related"]] == ["amberfund.example"]
    assert shown()["pages"][0]["fit"]["apart"][0]["title"] == "Song 1"
    for corrected, name in (("Song One", "Song One"), (None, "Song 1")):  # Queued, then undone.
        with database.setup() as connection:
            connection.execute("delete from library.problematic_index_dirty_albums where album_id = %s", (album.id,))
            connection.execute("update library.local_tracks set corrected_title = %s where id = %s", (corrected, song))
            assert connection.execute("select 1 from library.problematic_index_dirty_albums where album_id = %s", (album.id,)).fetchone(), "its row is built again"
        assert shown()["pages"][0]["fit"]["apart"][0]["title"] == name


def test_a_researched_tag_class_holds_through_a_reclassification_and_is_asked_once(database):
    from music_app.services.musicbrainz_genre_catalog_postgres import _RECLASSIFY_BATCH_SQL

    with database.setup() as connection:
        connection.execute("select integration.classify_new_musicbrainz_tags(array['zz harbor words', 'zz unclear'])")
    assert database.research.run_tags(500) is None
    _approve(database, "tags", items=100_000)
    run_id, tags = database.research.run_tags(100_000)
    assert [tag for tag in tags if tag.startswith("zz ")] == ["zz harbor words", "zz unclear"]
    database.research.save_tags(run_id, [
        {"tag": "zz harbor words", "class": "mood", "genre": None, "reason": "Used so.", "url": PAGE["url"]},
        {"tag": "zz unclear", "class": "not_sure", "genre": None, "reason": "Nothing.", "url": None}],
        provider="claude", model="m", now=NOW)

    with database.runtime() as connection:
        rows = connection.execute(_RECLASSIFY_BATCH_SQL, {"after": "zy", "limit": 10, "now": NOW}).fetchall()
        assert {row["tag_normalized"] for row in rows} >= {"zz harbor words", "zz unclear"}
        classes = connection.execute("select tag_normalized, tag_class, rule from integration.musicbrainz_tag_classes"
                                     " where tag_normalized like 'zz %%' order by 1").fetchall()
    assert [(row["tag_class"], row["rule"]) for row in classes][0] == ("mood", "research")
    assert classes[1]["tag_class"] == "unclassified"
    left = database.research.run_tags(100_000)
    assert left is None or not [tag for tag in left[1] if tag.startswith("zz ")]
    database.runs.stop("tags")


def test_tags_one_process_took_to_ask_about_are_not_taken_by_another(database):
    with database.setup() as connection:
        connection.execute("select integration.classify_new_musicbrainz_tags(array['zz taken words', 'zz taken too'])")
    _approve(database, "tags", items=100_000)
    try:
        _run, first = database.research.run_tags(100_000)
        assert {"zz taken words", "zz taken too"} <= set(first) and database.research.run_tags(100_000) is None
        assert database.runs.recent()[0]["state"] == "running", "a run does not end under a question that is being asked"
        with database.setup() as connection:
            connection.execute("update ops.ai_run_items set taken_until = now() - interval '1 second' where item_key = 'zz taken too'")
        assert database.research.run_tags(100_000)[1] == ["zz taken too"], "what was taken and never answered is asked about later"
    finally:
        database.runs.stop("tags")


def test_the_site_pool_ranks_by_how_often_a_site_was_named(database):
    database.research.record_sites(["zz-one.example", "zz-two.example", "zz-two.example"], now=NOW)
    database.research.record_sites(["zz-two.example"], now=NOW)

    assert database.research.top_sites(2) == ["zz-two.example", "zz-one.example"]


def test_a_site_is_learned_after_two_albums_and_forgotten_when_the_owner_refuses_its_page(database, album):
    keys = [album.key, album.key + "-2"]

    def change(sql, *params):
        with database.setup() as connection:
            connection.execute(sql, params)

    def store(key, site, **flags):
        with database.setup() as connection:
            connection.execute("insert into library.web_release_pages (library_id, album_key, url, site, proves_album, match_kind, file_count, observed_at, artists_own)"
                               " values (%s, %s, %s, %s, true, 'exact', 2, now(), %s)",
                               (database.library_id, key, f"https://{site}/{key}", site, flags.get("own", False)))
    change("insert into library.local_albums (library_id, artist_id, album_key, title, metadata) values (%s, %s, %s, 'Янтарь', '{}')",
           database.library_id, album.artist_id, keys[1])
    change("update library.local_albums set title = 'Янтарный кедр' where album_key = %s", keys[0])

    def learned():
        return [site for site in database.research.learned_sites({"library_id": database.library_id, "album_key": keys[0]})[0] if site.startswith("zz-")]

    store(keys[0], "zz-tapes.example")
    assert learned() == []
    store(keys[1], "zz-tapes.example")
    for key in keys:
        store(key, "zz-amberline.example", own=True)
    assert learned() == ["zz-tapes.example"], "an artist's own website is no site for others"
    change("update library.web_release_pages set rejected_at = now() where album_key = %s and site = 'zz-tapes.example'", keys[1])
    assert learned() == []
    change("update library.web_release_pages set rejected_at = null where album_key = %s", keys[1])
    assert learned() == ["zz-tapes.example"]
    change("delete from library.web_release_pages where site like 'zz-%%' and album_key = any(%s)", keys)
    with database.runtime() as connection:
        left = connection.execute("select albums_confirmed, lists_with_lengths, lists_from_search from integration.music_sites where host = 'zz-tapes.example'").fetchone()
    assert learned() == [] and set(left.values()) == {0}


def test_a_decided_page_the_owner_chooses_keeps_its_list_and_pairs_together(database, album):
    _decide(database, album)
    pairs = [{"local_track_id": 1, "disc": 1, "number": 1, "artist": None}]
    _store_pages(database, album, _page("zz-chosen.example", file_pairs=pairs, decided_by="m", pairs_wait=False))
    account = _owner(database)

    def choose(files):
        AlbumWebPageRepository(database.config, connect=database.connect).choose(
            library_id=database.library_id, album_key=album.key, account_id=account, now=NOW, request_ref="r",
            page={**named_page("https://zz-chosen.example/album", "The page lists other tracks."), "file_count": files})
        with database.runtime() as connection:
            return connection.execute("select chosen_at is not null as chosen, file_pairs, jsonb_array_length(tracks) as tracks"
                                      " from library.web_release_pages where album_key = %s", (album.key,)).fetchone()

    assert choose(2) == {"chosen": True, "file_pairs": pairs, "tracks": 2}
    assert choose(3) == {"chosen": True, "file_pairs": None, "tracks": 0}


def test_a_question_counts_the_sites_it_searched_for_nothing_and_the_pages_that_did_not_open(database, album):
    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    database.research.save_steps(entry, 1, "claude", [{"url": "https://zz-shut.example/a", "opened": False}], now=NOW)
    for _again in range(20):
        database.research.save_answer(entry, asked, Checked("same", "Listed there.", pages=(_page("zz-found.example"),)), provider="claude", model="m",
                                      now=NOW, history={"round": 1, "sites_in_vain": ["zz-idle.example"]})
    with database.runtime() as connection:
        rows = {row["host"]: row for row in connection.execute("select * from integration.music_sites where host like 'zz-%%'").fetchall()}

    assert (rows["zz-shut.example"]["refused_count"], rows["zz-shut.example"]["refused_at"]) == (1, NOW)
    assert (rows["zz-found.example"]["searched_in_vain"], rows["zz-found.example"]["albums_confirmed"], rows["zz-idle.example"]["searched_in_vain"]) == (0, 1, 20)
    in_vain = database.research.learned_sites(entry)[1]
    assert "zz-idle.example" in in_vain and "zz-found.example" not in in_vain


def _store_pages(database, album, *pages):
    entry = _claim(database)
    database.research.save_answer(entry, database.research.album(database.library_id, album.key),
                                  Checked("same", "Listed there.", pages=pages), provider="claude", model="m", now=NOW)


def _page(host, *, proves=True, tracks=2, **changes):
    return {**PAGE, "url": f"https://{host}/album", "site": host, "proves_album": proves,
            "match_kind": "exact" if proves else None, "file_count": tracks,
            "tracks": [{"disc": 1, "title": f"Song {n}", "length": 200_000} for n in range(tracks)], **changes}


def test_album_details_shows_the_best_three_pages_that_prove_the_album_one_for_each_site(database, album):
    from music_app.services.library_browse_postgres import _album_release_pages

    _decide(database, album)
    _store_pages(database, album, _page("reviews.example", proves=False), _page("tapes.example", year=None), _page("vinyl.example"),
                 _page("amberline.bandcamp.com"), _page("bandcamp.com", label=None), _page("metal-archives.com"))
    with database.runtime() as connection:
        links = _album_release_pages(connection, album.id)[1]
    assert links == [{"provider": "web", "url": "https://amberline.bandcamp.com/album", "name": "Bandcamp",
                      "icon": "/static/images/icons/bandcamp-button-circle-aqua-64.png"},
                     {"provider": "web", "url": "https://metal-archives.com/album", "name": "Metal Archives",
                      "icon": "/static/images/icons/metalarchives-favicon-16.png"},
                     {"provider": "web", "url": "https://vinyl.example/album", "name": "vinyl.example"}]
    # A third file makes it another album than the one the pages proved.
    with database.setup() as connection:
        connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                           " track_number, duration_seconds, metadata) values (%s, %s, %s, gen_random_uuid()::text, 'Song 3', 1, 3, 200, '{}')",
                           (database.library_id, album.id, album.artist_id))
    with database.runtime() as connection:
        assert _album_release_pages(connection, album.id)[1] == []


STEPS = [{"query": "amber cedar tracks", "links": ["https://pages.example/a", "https://pages.example/b"]},
         {"url": "https://pages.example/a", "opened": True}, {"url": "https://pages.example/b", "opened": False}]


def test_every_search_and_page_of_an_album_is_kept_in_order_and_read_by_its_key_alone(database, album):
    _decide(database, album)
    entry = _claim(database)
    database.research.save_steps(entry, 1, "claude", STEPS, now=NOW)
    database.research.save_steps(entry, 2, "openai", STEPS[1:2], now=NOW)
    database.research.finish(entry)

    found = database.research.steps(album.key)

    assert [(step["round"], step["provider"], step["query"], step["links"], step["url"], step["opened"]) for step in found] == [
        (1, "claude", "amber cedar tracks", STEPS[0]["links"], None, None), (1, "claude", None, [], STEPS[1]["url"], True),
        (1, "claude", None, [], STEPS[2]["url"], False), (2, "openai", None, [], STEPS[1]["url"], True)]
    assert database.research.steps("another album") == []


def test_tags_move_to_another_database_outside_any_run(database):
    from scripts.move_album_research import _import_tags

    tag = {"tag": "zz moved groove", "class": "not_sure", "genre": None, "url": None, "reason": "Unknown.", "provider": "claude", "model": "m",
           "answered_at": NOW.isoformat()}
    with database.setup() as connection:
        connection.execute("insert into integration.musicbrainz_tag_classes (tag_normalized, computed_class, rule, classified_at)"
                           " values (%s, 'unclassified', 'none', %s) on conflict do nothing", (tag["tag"], NOW))
    with database.runtime() as connection:
        assert _import_tags(database.research, connection, [tag]) == 1


def test_research_moves_to_another_database_once_and_leaves_a_changed_album_out(database, album):
    import json
    from collections import Counter

    from scripts.move_album_research import export_research, import_research

    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    database.research.save_answer(entry, asked, Checked("same", "Listed there.", sources=SOURCES, pages=(PAGE,), facts=(
        *FACTS, {**_fact("genre", "art rock"), "basis": "stated"}, {**_fact("genre", "folk", subject="artist"), "basis": "judged"})),
                                  provider="claude", model="m", now=NOW)
    told = _stored_told(database)
    database.research.save_steps(entry, 1, "claude", STEPS, now=NOW)
    database.research.finish(entry)
    lines = []
    with database.runtime() as connection:
        assert export_research(connection, lambda row: lines.append(json.dumps(row)))["albums"] >= 1
    before = (_current(database, album), _open_facts(database, album), _flags(database, album))
    lines = [lines[0], *(line for line in lines if json.loads(line).get("key") == album.key)]

    def arrive():
        with database.runtime() as connection:
            return import_research(database.research, connection, lines)

    assert arrive() == Counter({"albums already answered": 1})
    # The other database: the same album, never asked about.
    with database.setup() as connection:
        for table in ("research_answers", "web_release_pages", "web_facts", "musicbrainz_contribution_flags", "research_steps"):
            connection.execute(f"delete from library.{table} where album_key = %s", (album.key,))
        connection.execute("delete from library.web_facts where told_by_album_key = %s", (album.key,))
    assert arrive() == Counter({"albums imported": 1})
    assert _stored_told(database) == told and ("artist", "genre", "folk", "judged", album.key) in told
    assert [step["query"] for step in database.research.steps(album.key)] == ["amber cedar tracks", None, None]
    kept = [[{name: value for name, value in fact.items() if name != "id"} for fact in facts]
            for facts in (before[1], _open_facts(database, album))]
    assert (_current(database, album), kept[1], _flags(database, album)) == (before[0], kept[0], before[2])
    with database.runtime() as connection:
        assert [page["url"] for page in release_pages(connection, database.library_id, album.key)] == [PAGE["url"]]
    _decide(database, album)
    entry = _free_look(database)
    if entry["album_key"] is None:  # Its artist, queued by what the answer told of it, comes first.
        database.research.finish(entry)
        entry = _free_look(database)
    assert entry["album_key"] == album.key and database.research.stored_answer(entry, asked["signature"])
    database.research.put_back(entry, at=NOW, counted=False, compared=True)
    assert _claim(database) is None, "it was asked about there"

    # A page refused there is refused here too, and the answer given after it is the one that arrives.
    account = _owner(database)
    AlbumWebPageRepository(database.config, connect=database.connect).choose(
        library_id=database.library_id, album_key=album.key, page={"url": PAGE["url"]}, refused=True, account_id=account, now=NOW, request_ref="r")
    entry, asked = _claim(database, kind="again_unmatched"), database.research.album(database.library_id, album.key)
    database.research.save_answer(entry, asked, Checked("not_found", "Nothing else."), provider="claude", model="m", now=NOW)
    database.research.finish(entry)
    lines = lines[:1]
    with database.runtime() as connection:
        export_research(connection, lambda row: lines.append(json.dumps(row)))
    lines = [lines[0], *(line for line in lines if json.loads(line).get("key") == album.key)]
    with database.setup() as connection:
        for table in ("research_answers", "web_release_pages"):
            connection.execute(f"delete from library.{table} where album_key = %s", (album.key,))
        # The page itself is here already, from the import before.
        connection.execute("insert into library.web_release_pages (library_id, album_key, url, site, tracks, proves_album, match_kind,"
                           " file_count, observed_at) values (%s, %s, %s, %s, '[]', true, 'exact', 2, %s)",
                           (database.library_id, album.key, PAGE["url"], PAGE["site"], NOW))
        connection.execute("delete from library.research_queue")
    assert arrive() == Counter({"albums imported": 1}) and _current(database, album)["reason"] == "Nothing else."
    assert _claim(database) is None and _claim(database, kind="again_unmatched")["album_key"] == album.key
    assert database.research.album(database.library_id, album.key)["rejected"] == [PAGE["url"]]
    # Discogs has it by now: nothing is imported over that.
    with database.setup() as connection:
        connection.execute("delete from library.research_answers where album_key = %s", (album.key,))
    _on_discogs(database, album, 9_003, [])
    assert arrive() == Counter({"albums with nothing left to ask": 1})
    _look_up(database, album)

    with database.setup() as connection:
        connection.execute("delete from library.research_answers where album_key = %s", (album.key,))
        connection.execute("update library.local_tracks set title = 'Another song' where album_id = %s and track_number = 1", (album.id,))
    assert arrive() == Counter({"albums changed": 1}) and _current(database, album) is None


# --- An album the provider decided: its page corrects the tags ---

def _decided(database, album, *, waits=False, **changes):
    """A page the provider decided on, with the pairs of the album's files as they stand now."""
    with database.setup() as connection:
        ids = [row["id"] for row in connection.execute(
            "select id from library.local_tracks where album_id = %s order by track_number, id", (album.id,)).fetchall()]
    return {**PAGE, "title": "Amber Cedar", "tracks": [{"disc": 1, "title": title, "length": 200_000} for title in ("song 1", "Harbor Lights")],
            "match_kind": None, "file_count": len(ids), "decided_by": "claude-sonnet-5-6", "pairs_wait": waits,
            "file_pairs": [{"local_track_id": file, "disc": 1, "number": number, "artist": None} for number, file in enumerate(ids, 1)], **changes}


def _corrections_of(database):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    return MusicBrainzCorrectionsPostgresRepository(database.config, connect=database.connect)


def _changes(corrections, album):
    corrections.refresh(observed_at=NOW)
    return sorted((row["source"], row["mode"], row["field"], row["proposed_value"]) for row in corrections.album_rows(album_key=album.key))


def _summary(database, album):
    with database.runtime() as connection:
        row = connection.execute("select source, web_page_url, discogs_release_id, release_mbid::text as mbid from"
                                 " library.local_album_musicbrainz_corrections where album_key = %s", (album.key,)).fetchone()
    return row and dict(row)


def test_a_decided_pages_differences_wait_in_the_edits_queue_until_a_release_takes_its_place(database, album):
    corrections = _corrections_of(database)
    _decide(database, album)
    _answer(database, album, Checked("same", "Listed there.", sources=SOURCES, pages=(_decided(database, album),)))

    # Another title waits. The page's "song 1" changes nothing: where no language says how a title is capitalised, a page's
    # capitals never replace the tag's. What applies by itself is in test_web_correction_source.
    assert _changes(corrections, album) == [("web", "review", "title", "Harbor Lights")]
    assert _summary(database, album) == {"source": "web", "web_page_url": PAGE["url"], "discogs_release_id": None, "mbid": None}

    # A Discogs release found later is the source from then on. The link stays.
    _on_discogs(database, album, 9_104, [{"disc": 1, "title": title, "length": 200_000, "position": str(n), "artists": [], "section": None}
                                        for n, title in enumerate(("Song 1", "Song 2"), 1)])
    assert not {row for row in _changes(corrections, album) if row[0] == "web"} and (_summary(database, album) or {}).get("source") == "discogs"
    with database.runtime() as connection:
        assert [page["url"] for page in release_pages(connection, database.library_id, album.key)] == [PAGE["url"]]


def test_a_proven_page_in_the_files_order_marks_a_reordered_album_and_its_numbers_then_wait(database, album):
    corrections = _corrections_of(database)
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    with database.setup() as connection:
        connection.execute("update integration.musicbrainz_releases set media = %s where mbid = %s", (json.dumps([{"position": 1, "tracks": [
            {"position": n, "title": title, "length": 200_000} for n, title in enumerate(("Song 2", "Song 1"), 1)]}]), RELEASE))
        connection.execute("update library.local_album_musicbrainz_releases set match_quality = 'reordered', track_order_differs = true, track_pairing = %s"
                           " where album_key = %s", (json.dumps([{"disc_number": 1, "track_number": own, "release_disc": 1, "release_position": 3 - own}
                                                                 for own in (1, 2)]), album.key))
        for own in (1, 2):
            connection.execute("insert into library.local_album_musicbrainz_proposals (library_id, album_key, field, disc_number, track_number, current_value,"
                               " proposed_value, kind, observed_at) values (%s, %s, 'track_number', 1, %s, %s, %s, 'track_order', %s)",
                               (database.library_id, album.key, own, str(own), str(3 - own), NOW))
    assert {row[1:3] for row in _changes(corrections, album)} == {("auto", "track_number")}

    def change(sql):
        with database.setup() as connection:
            connection.execute(sql, {"library_id": database.library_id, "key": album.key, "tracks": json.dumps(PAGE["tracks"])})
        return {row[1] for row in _changes(corrections, album) if row[2] == "track_number"}
    # The page has no pairs of its own: that it proves the album is what marks it.
    assert change("insert into library.web_release_pages (library_id, album_key, url, site, tracks, proves_album, match_kind, file_count, observed_at)"
                  " values (%(library_id)s, %(key)s, 'https://a.example/album/amber', 'a.example', %(tracks)s, true, 'exact', 2, now())") == {"review"}
    assert change("update library.web_release_pages set rejected_at = now() where album_key = %(key)s") == {"auto"}
    assert change("update library.web_release_pages set rejected_at = null where album_key = %(key)s") == {"review"}
    assert change("delete from library.web_release_pages where album_key = %(key)s") == {"auto"}


def test_a_doubtful_decision_a_refused_page_and_other_files_correct_nothing_by_themselves(database, album):
    corrections = _corrections_of(database)
    _decide(database, album)
    _answer(database, album, Checked("same", "Listed there.", sources=SOURCES, pages=(_decided(database, album, waits=True),)))
    assert {row[1] for row in _changes(corrections, album)} == {"review"}

    def change(sql):
        with database.setup() as connection:
            connection.execute(sql, (album.key,))
    change("update library.web_release_pages set rejected_at = now() where album_key = %s")
    assert _changes(corrections, album) == [] and _summary(database, album) is None
    change("update library.web_release_pages set rejected_at = null where album_key = %s")
    assert _changes(corrections, album) == [("web", "review", "title", "Harbor Lights")]
    # Another file than it was about: the page says nothing of these files any more.
    with database.setup() as connection:
        connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,"
                           " duration_seconds, metadata) values (%s, %s, %s, gen_random_uuid()::text, 'Song 3', 1, 3, 200, '{}')",
                           (database.library_id, album.id, album.artist_id))
    assert _changes(corrections, album) == []


def test_a_proven_page_nobody_decided_on_corrects_nothing(database, album):
    _decide(database, album)
    _answer(database, album, Checked("same", "Listed there.", sources=SOURCES, pages=(PAGE,)))

    assert _changes(_corrections_of(database), album) == []


def test_the_pairs_of_a_decided_page_move_by_the_files_own_keys(database, album):
    import json

    from scripts.move_album_research import export_research, import_research

    _decide(database, album)
    _answer(database, album, Checked("same", "Listed there.", sources=SOURCES, pages=(_decided(database, album),)))
    lines = []
    with database.runtime() as connection:
        export_research(connection, lambda row: lines.append(json.dumps(row)))
    lines = [lines[0], *(line for line in lines if json.loads(line).get("key") == album.key)]
    # The other database holds the same files as other rows.
    with database.setup() as connection:
        for table in ("research_answers", "web_release_pages"):
            connection.execute(f"delete from library.{table} where album_key = %s", (album.key,))
        connection.execute("with old as (delete from library.local_tracks where album_id = %s returning *) insert into library.local_tracks"
                           " (library_id, album_id, artist_id, track_key, title, disc_number, track_number, duration_seconds, metadata)"
                           " select library_id, album_id, artist_id, track_key, title, disc_number, track_number, duration_seconds, metadata"
                           " from old order by track_number desc", (album.id,))
        new = {row["track_number"]: row["id"] for row in connection.execute(
            "select id, track_number from library.local_tracks where album_id = %s", (album.id,)).fetchall()}
    with database.runtime() as connection:
        import_research(database.research, connection, lines)
        page = connection.execute("select file_pairs, decided_by from library.web_release_pages where album_key = %s", (album.key,)).fetchone()

    assert ({pair["number"]: pair["local_track_id"] for pair in page["file_pairs"]}, page["decided_by"]) == (new, "claude-sonnet-5-6")


# --- Web facts and what a provider lacks ----------------------------------------------------------------------------

def _fact(field, value, *, subject="release", track=None, role=None):
    return {"subject": subject, "disc": 1 if track else None, "track": track, "field": field, "value": value, "role": role, "written": role and role.title(),
            "url": PAGE["url"], "site": PAGE["site"], "page_title": PAGE["title"], "confidence": "high"}


FACTS = (_fact("label", "Fixture Records"), _fact("length", "200000", subject="track", track=1),
         _fact("person", "A. Player", role="bass"), _fact("note", "Taped in a lighthouse."))


def _flags(database, album):
    with database.runtime() as connection:
        return {(row["target_kind"], row["provider"], row["reason"]) for row in connection.execute(
            "select target_kind, provider, reason from library.musicbrainz_contribution_flags"
            " where library_id = %s and (album_key = %s or local_artist_id = %s)",
            (database.library_id, album.key, album.artist_id)).fetchall()}


def _open_facts(database, album):
    with database.runtime() as connection:
        return web_facts(connection, database.library_id, album.key)


def test_facts_of_an_album_raise_the_flags_and_labels_and_become_history_once_musicbrainz_has_them(database, album, doubtful):
    _decide(database, album, "release", tier="cautious", release=RELEASE, group=GROUP)
    _answer(database, album, Checked("same", "Listed there.", sources=SOURCES, facts=FACTS))
    entry = {"library_id": database.library_id, "subject_kind": "album", "album_key": album.key, "local_artist_id": None}
    facts = {fact["field"]: fact["id"] for fact in database.research.facts(entry)}
    shown = _open_facts(database, album)
    assert {(fact["field"], fact["value"], fact["confidence"], fact["model"]) for fact in shown} >= {
        ("label", "Fixture Records", "high", "claude-opus-5-6")} and len(shown) == 4

    with database.setup() as connection:
        connection.execute("delete from library.problematic_index_dirty_albums where album_id = %s", (album.id,))
    raised = ["musicbrainz_lacks_web_facts", "missing_from_discogs"]
    database.research.settle_facts(entry, has=[facts["length"]], raised=raised, cleared=["discogs_lacks_web_facts"], now=NOW)
    database.research.settle_facts(entry, has=[facts["length"]], raised=raised, cleared=["discogs_lacks_web_facts"], now=NOW)

    assert _flags(database, album) == {("album", "musicbrainz", raised[0]), ("album", "discogs", raised[1])}
    assert "length" not in {fact["field"] for fact in _open_facts(database, album)}
    found = _labels(database, album)
    # What Discogs lacks is said by the labels of its own check alone; the flag feeds the contributions.
    assert "MBID: Remote info update needed" in found["labels"] and not any(label.startswith("Discogs") for label in found["labels"])
    assert [(gap["field"], gap["count"], gap["url"]) for gap in found["web_facts"]] == [
        ("label", 1, PAGE["url"]), ("person", 1, PAGE["url"])]
    with database.setup() as connection:
        assert connection.execute("select 1 from library.problematic_index_dirty_albums where album_id = %s", (album.id,)).fetchone()

    # A new reading replaces what is open and keeps what MusicBrainz took over.
    database.research.save_answer({**entry, "id": 0}, {**database.research.album(database.library_id, album.key), "signature": "a" * 32},
                                  Checked("same", "Again.", facts=(_fact("date", "1993"),)), provider="claude", model="m", now=NOW)
    assert {(fact["field"], fact["musicbrainz_has_at"] is not None) for fact in database.research.facts(entry)} == {
        ("length", True), ("date", False)}
    database.research.settle_facts(entry, has=[], raised=[], cleared=raised, now=NOW)
    assert not _flags(database, album) and len(_open_facts(database, album)) == 2


def test_what_changes_at_a_provider_queues_only_albums_with_facts_and_asks_nothing(database, album, doubtful):
    def touch(sql, **params):
        with database.setup() as connection:
            connection.execute("delete from library.research_queue")
            connection.execute(sql, {"library_id": database.library_id, "key": album.key, "now": NOW, "release": RELEASE, **params})
        return _claim(database)
    refreshed = "update integration.musicbrainz_releases set refreshed_at = now() where mbid = %(release)s"
    looked_up = ("insert into library.local_album_discogs_lookups (library_id, album_key, state, searched_signature, observed_at)"
                 " values (%(library_id)s, %(key)s, 'not_found', 's', %(now)s) on conflict (library_id, album_key) do update"
                 " set observed_at = now()")
    checked = ("insert into library.local_album_discogs_editions (library_id, album_key, state, reasons, searched_signature,"
               " scorer_version, observed_at) values (%(library_id)s, %(key)s, 'not_found', %(reasons)s::jsonb, 's', 1, %(now)s)"
               " on conflict (library_id, album_key) do update set reasons = excluded.reasons")
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    assert touch(refreshed) is None and touch(looked_up) is None and touch(checked, reasons="[]") is None

    _decide(database, album, "release", tier="cautious", release=RELEASE, group=GROUP)
    _answer(database, album, Checked("same", "Listed there.", facts=FACTS))
    _decide(database, album, "release", source="manual", release=RELEASE, group=GROUP)
    with database.setup() as connection:
        connection.execute("delete from library.local_album_discogs_editions where album_key = %s", (album.key,))
    for change in (refreshed, looked_up):
        assert (entry := touch(change))["priority"] == 0 and entry["album_key"] == album.key
    assert database.research.discogs(entry) is None  # A lookup's miss alone does not say that Discogs lacks the album.
    for reasons, answer in (([{"key": "tracks", "agrees": False, "text": "Other tracks"}], None), ([], {"state": "not_found"})):
        assert (entry := touch(checked, reasons=json.dumps(reasons)))["priority"] == 0 and entry["album_key"] == album.key
        assert database.research.discogs(entry) == answer
    # Research found it there since, if only without lengths: Discogs does not lack it.
    release = {**PAGE, "url": "https://www.discogs.com/release/9004", "site": "discogs.com", "proves_album": False, "names_tracks": True, "match_kind": None}
    database.research.save_discogs_page(entry, release, now=NOW)
    assert database.research.discogs(entry) is None
    with database.setup() as connection:
        connection.execute("delete from library.web_release_pages where album_key = %s and url = %s", (album.key, release["url"]))
    # While every key rests, only such entries are taken.
    _decide(database, album, "release", tier="cautious", release=RELEASE, group=GROUP)
    database.research.put_back(entry, at=NOW, counted=False)
    look = database.research.claim(worker_id="w", now=datetime.now(timezone.utc), facts_only=True)
    assert (look["priority"], look["run_id"]) == (2, None), "its free look comes first"
    database.research.put_back(look, at=NOW, counted=False, compared=True)
    assert database.research.claim(worker_id="w", now=datetime.now(timezone.utc), facts_only=True) is None
    assert _claim(database) is None, "it was asked about before"


def test_a_discogs_release_is_read_whole_and_only_once_its_details_are_stored(database, album):
    entry = {"library_id": database.library_id, "subject_kind": "album", "album_key": album.key, "local_artist_id": None}
    _forget_look_up(database, album)
    assert database.research.discogs(entry) is None
    with database.setup() as connection:
        number = connection.execute(
            "insert into integration.discogs_releases (id, title, labels, tracks, refreshed_at)"
            " values (%s, 'Amber Cedar', '[{\"name\": \"Fixture\"}]', '[]', %s) returning id", (900_000 + album.id, NOW)).fetchone()["id"]
    _look_up(database, album, number)
    assert database.research.discogs(entry) is None
    with database.setup() as connection:
        connection.execute("update integration.discogs_releases set details_version = 1, released = '1993-03' where id = %s", (number,))
    found = database.research.discogs(entry)
    assert (found["state"], found["released"], found["labels"]) == ("found", "1993-03", [{"name": "Fixture"}])
    # The edition check's release counts too when the album is that release, not when it is only the closest one.
    with database.setup() as connection:
        connection.execute("delete from library.local_album_discogs_lookups where album_key = %s", (album.key,))
        connection.execute("insert into library.local_album_discogs_editions (library_id, album_key, state, discogs_release_id, score,"
                           " fit, searched_signature, scorer_version, observed_at) values (%s, %s, 'matched', %s, 95, 'exact', 's', 1, %s)",
                           (database.library_id, album.key, number, NOW))
    assert database.research.discogs(entry) == found
    with database.setup() as connection:
        connection.execute("update library.local_album_discogs_editions set state = 'partial' where album_key = %s", (album.key,))
    assert database.research.discogs(entry) is None


def test_an_artists_flags_stand_beside_each_other_and_its_match_queues_a_comparison(database, album):
    entry = {"library_id": database.library_id, "subject_kind": "artist", "album_key": None, "local_artist_id": album.artist_id}
    with database.setup() as connection:
        connection.execute("insert into library.musicbrainz_contribution_flags (library_id, target_kind, local_artist_id, source, reason)"
                           " values (%s, 'artist', %s, 'automatic', 'missing_from_musicbrainz')", (database.library_id, album.artist_id))
        connection.execute("insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, observed_at)"
                           " values (%s, %s, 'not_found', %s)", (database.library_id, album.artist_id, NOW))
    claimed = _claim(database)
    assert (claimed["subject_kind"], claimed["priority"], claimed["local_artist_id"]) == ("artist", 0, album.artist_id)
    assert database.research.discogs(entry) is None  # Nothing says whether Discogs has the name.
    for listed, answer in ((True, None), (False, {"state": "not_found"})):
        with database.setup() as connection:
            connection.execute("update library.local_artist_discogs_identities set name_on_discogs = %s where local_artist_id = %s",
                               (listed, album.artist_id))
        assert database.research.discogs(entry) == answer
    database.research.save_answer(entry, {"signature": "b" * 32}, Checked("same", "A band.", names_provider=True, facts=(
        _fact("country", "Norway", subject="artist"),)), provider="claude", model="m", now=NOW)
    database.research.settle_facts(entry, has=[], raised=["missing_from_discogs"], cleared=[], now=NOW)

    assert _flags(database, album) == {("artist", "musicbrainz", "missing_from_musicbrainz"), ("artist", "discogs", "missing_from_discogs")}
    assert [fact["value"] for fact in _open_facts(database, album)] == ["Norway"]
    database.research.settle_facts(entry, has=[], raised=[], cleared=["missing_from_musicbrainz", "missing_from_discogs"], now=NOW)
    assert not _flags(database, album)


def _stored_told(database):
    with database.runtime() as connection:
        return {(row["subject_kind"], row["field"], row["value"], row["basis"], row["told_by_album_key"]) for row in connection.execute(
            "select * from library.web_facts where library_id = %s", (database.library_id,)).fetchall()}


def test_genres_and_what_an_album_tells_of_its_artist_are_kept_with_it_and_shown_nowhere(database, album):
    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    assert asked["lacks_genre"] == ["album", "artist"]
    genre = {**_fact("genre", "art rock"), "basis": "judged"}
    of_artist = ({**genre, "subject": "artist", "basis": "stated"}, _fact("note", "They like organs.", subject="artist"))
    save = {"provider": "claude", "model": "m", "now": NOW}
    database.research.save_answer(entry, asked, Checked("same", "First.", facts=(genre, *of_artist)), **save)

    assert _stored_told(database) == {
        ("release", "genre", "art rock", "judged", None), ("artist", "genre", "art rock", "stated", album.key),
        ("artist", "note", "They like organs.", None, album.key)}
    assert [fact["field"] for fact in _open_facts(database, album)] == ["note"]
    # The artist's own answer leaves them, the album's next one replaces them.
    database.research.save_answer({**entry, "subject_kind": "artist", "album_key": None, "local_artist_id": album.artist_id},
                                  {"signature": "c" * 32}, Checked("same", "A band."), **save)
    assert len(_stored_told(database)) == 3
    database.research.save_answer(entry, asked, Checked("same", "Again."), **save)
    assert _stored_told(database) == set()


def test_two_albums_tell_the_same_of_their_artist_each_for_itself_and_a_judgement_replaces_no_statement(database, album):
    with database.setup() as connection:
        other = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata) values (%s, %s, 'research-' || gen_random_uuid(),"
            " 'Winter Atlas', '{}') returning album_key", (database.library_id, album.artist_id)).fetchone()["album_key"]
    stated = {**_fact("genre", "art rock", subject="artist"), "basis": "stated"}
    judged = {**stated, "basis": "judged", "confidence": "low"}
    save = {"provider": "claude", "model": "m", "now": NOW}

    def tell(key, *facts, **options):
        entry = {"library_id": database.library_id, "subject_kind": "album", "album_key": key, "local_artist_id": None}
        database.research.save_answer(entry, {"signature": "d" * 32, "artist_id": album.artist_id}, Checked("same", "Told.", facts=facts), **save, **options)

    tell(album.key, stated)
    tell(other, judged)
    tell(album.key, judged, is_second=True)
    assert _stored_told(database) == {("artist", "genre", "art rock", "stated", album.key), ("artist", "genre", "art rock", "judged", other)}
    tell(other)
    assert _stored_told(database) == {("artist", "genre", "art rock", "stated", album.key)}


def test_various_artists_are_no_artist_to_find_a_genre_for(database, album):
    _decide(database, album)
    with database.setup() as connection:
        connection.execute("update library.local_artists set name = 'Various Artists' where id = %s", (album.artist_id,))
    assert database.research.album(database.library_id, album.key)["lacks_genre"] == ["album"]


def test_a_file_that_names_a_genre_leaves_no_gap(database, album):
    _decide(database, album)
    with database.setup() as connection:
        connection.execute("insert into library.local_track_files (track_id, private_path) select id, 'genre-gap/' || track_key"
                           " from library.local_tracks where album_id = %s", (album.id,))
    for genre, lacking in (("Unknown", ["album", "artist"]), ("(13)", ["album", "artist"]), ("Рок", [])):
        with database.setup() as connection:
            connection.execute("update library.local_track_files files set metadata = jsonb_build_object('scan_cache', jsonb_build_object("
                               "'file_entry', jsonb_build_object('genre', %s::text))) from library.local_tracks tracks"
                               " where tracks.id = files.track_id and tracks.library_id = %s", (genre, database.library_id))
        assert database.research.album(database.library_id, album.key)["lacks_genre"] == lacking


def test_a_first_answer_that_waits_for_a_second_opinion_is_kept_or_replaced(database, album):
    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    save = {"provider": "claude", "now": NOW}
    database.research.save_answer(entry, asked, Checked("same", "First.", pages=(PAGE,), facts=FACTS, sources_disagree=True),
                                  model="first", second_opinion_due=True, **save)
    first = database.research.stored_answer(entry, asked["signature"])
    assert first["second_opinion_due"] and database.research.current_verdict(entry) is None and not _flags(database, album)

    database.research.keep_answer(first["id"])
    assert database.research.current_verdict(entry) == "same"
    database.research.save_answer(entry, asked, Checked("same", "Second.", pages=(PAGE,), facts=FACTS[:1]), model="second",
                                  is_second=True, **save)
    assert _current(database, album)["model"] == "second" and len(_open_facts(database, album)) == 4
    assert _flags(database, album) == {("album", "musicbrainz", "missing_from_musicbrainz")}


def test_what_a_first_look_found_is_kept_until_the_decision_and_the_second_search_is_a_setting(database, album):
    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    found = {"pages": [{"url": PAGE["url"], "tracks": [{"disc": None, "title": "Harbor", "length": ""}]}], "song_lengths": []}
    save = {"provider": "claude", "model": "m", "now": NOW}
    database.research.save_answer(entry, asked, Checked("not_sure", "Open."), second_opinion_due=True, evidence=found, **save)
    first = database.research.stored_answer(entry, asked["signature"])
    assert first["evidence"] == found and first["second_opinion_due"]
    database.research.keep_answer(first["id"])
    assert database.research.stored_answer(entry, asked["signature"])["evidence"] is None

    assert asked["second_search"] is False and database.research.settings()["second_search"] is False
    try:
        database.research.save_settings(second_search=True)
        assert database.research.album(database.library_id, album.key)["second_search"] and database.research.settings()["second_search"]
        database.research.save_settings(doubtful_matches=False)
        assert database.research.settings()["second_search"], "only what is given changes"
    finally:
        database.research.save_settings(second_search=False)


# --- Further rounds and the owner's own page ---

def _history(number, **changes):
    return {"round": number, "rounds": [{"round": number}], "tried": [], "searched": [], **changes}


def test_a_deeper_run_queues_only_the_albums_no_page_proves_and_each_goes_on_once(database, album):
    with database.setup() as connection:
        connection.execute("delete from app.album_research_settings")
        connection.execute("delete from library.research_answers")  # The counts and a deeper run are about the whole library.
    _decide(database, album)
    entry = _claim(database)
    asked = database.research.album(database.library_id, album.key)
    tried = [{"url": PAGE["url"], "site": PAGE["site"], "round": 2, "problem": "It gives no track lengths.", "names_tracks": True}]
    database.research.save_answer(entry, asked, Checked("not_sure", "Open."), provider="claude", model="m", now=NOW, is_second=True,
                                  history=_history(2, tried=tried, searched=["amber cedar"]))
    database.research.finish(entry)
    assert _claim(database) is None and database.research.settings()["open_after"].get("2") == 1

    entry = _claim(database, kind="deep_search")
    assert (entry["album_key"], entry["run_kind"]) == (album.key, "deep_search") and _next(database) is None
    stored = database.research.stored_answer(entry, asked["signature"])
    assert (stored["round"], stored["tried"], stored["searched"]) == (2, tried, ["amber cedar"])
    database.research.keep_answer(stored["id"], number=3, due=False)
    database.research.finish(entry)
    assert database.runs.recent()[0]["state"] == "done" and _claim(database, kind="deep_search") is None


def _owner(database):
    with database.runtime() as connection:
        return connection.execute("select account_id from app.bootstrap_owners limit 1").fetchone()["account_id"]


def test_the_owners_page_ends_the_search_survives_research_and_its_end_brings_the_answer_back(database, album):
    _decide(database, album)
    _answer(database, album, Checked("not_sure", "Open."))
    account = _owner(database)
    pages = AlbumWebPageRepository(database.config, connect=database.connect)
    page = {"url": "https://shop.example/amber", "site": "shop.example", "title": None, "artist": None, "tracks": [],
            "proves_album": False, "names_tracks": False, "match_kind": None, "difference": 0, "match_note": "x", "cuts": [],
            "file_count": 2, "problem": "x"}
    save = {"library_id": database.library_id, "album_key": album.key, "account_id": account, "now": NOW, "request_ref": "r"}
    pages.choose(page={**page, "url": "https://shop.example/other"}, **save)

    with database.runtime() as connection:
        assert shown_page(connection, database.library_id, album.key) == {
            "url": "https://shop.example/other", "site": "shop.example", "chosen": True, "proves_album": False, "match_note": None}
        assert len(release_pages(connection, database.library_id, album.key)) == 1
        shown = connection.execute(f"select {ALBUM_WEB_PAGES_COLUMN} as pages from library.local_albums album where album.id = %s",
                                   (album.id,)).fetchone()["pages"]
    assert [item["url"] for item in shown] == ["https://shop.example/other"]
    assert _current(database, album) is None
    asked = database.research.album(database.library_id, album.key)
    assert asked["priority"] is None

    # An answer that comes while the page is chosen is kept, and is not the album's.
    running = {"library_id": database.library_id, "subject_kind": "album", "album_key": album.key, "local_artist_id": None}
    database.research.save_answer(running, asked, Checked("not_found", "Late."), provider="claude", model="m", now=NOW)
    assert _current(database, album) is None

    # The refused page is not proposed again, and the album is another question now.
    pages.choose(page={"url": "https://shop.example/elsewhere"}, refused=True, **save)  # Not shown any more: nothing happens.
    pages.choose(page={"url": "https://shop.example/other"}, refused=True, **save)
    assert _claim(database) is None, "it was asked about before: only its owner has it searched again"
    entry, now = _claim(database, kind="again_unmatched"), database.research.album(database.library_id, album.key)
    assert entry["priority"] == 1 and now["priority"] == 1 and now["rejected"] == ["https://shop.example/other"]
    assert database.research.stored_answer(entry, now["signature"]) is None
    _page_again = {**PAGE, "url": "https://shop.example/other"}
    database.research.save_answer(entry, now, Checked("same", "There.", pages=(_page_again,)), provider="claude", model="m", now=NOW)
    with database.runtime() as connection:
        assert shown_page(connection, database.library_id, album.key) is None
        assert release_pages(connection, database.library_id, album.key) == []
    # Another page that proves the album does not bring the answer from before the refusal back.
    database.research.save_answer(entry, now, Checked("same", "Elsewhere.", pages=(PAGE,)), provider="claude", model="m", now=NOW)
    again = database.research.album(database.library_id, album.key)
    assert again["signature"] == now["signature"] and again["still_proven"]
    assert database.research.stored_answer(entry, again["signature"])["reason"] == "Elsewhere."
    # Its address given once more is the owner's word against the refusal, and the newest reading counts.
    pages.choose(page={**_page_again, "problem": None}, **save)
    with database.runtime() as connection:
        assert shown_page(connection, database.library_id, album.key)["proves_album"]
    pages.choose(page={**page, "url": "https://shop.example/other"}, **save)
    with database.runtime() as connection:
        assert not shown_page(connection, database.library_id, album.key)["proves_album"]


def _on_discogs(database, album, release_id, tracks):
    with database.setup() as connection:
        connection.execute("insert into integration.discogs_releases (id, title, artists, tracks, refreshed_at)"
                           " values (%s, 'Amber Cedar', '[{\"name\": \"Amberline\"}]', %s, %s) on conflict (id) do nothing",
                           (release_id, json.dumps(tracks), NOW))
    _look_up(database, album, release_id)


def test_a_discogs_release_that_is_no_proof_leaves_the_album_among_those_not_found(database, album):
    _on_discogs(database, album, 5, [])
    with database.setup() as connection:
        priority = lambda: connection.execute("select library.unmatched_research_priority(%s, %s) as priority", (database.library_id, album.key)).fetchone()["priority"]  # noqa: E731
        assert priority() == 0, "not compared yet"
        connection.execute("""insert into library.web_release_pages (library_id, album_key, url, site, proves_album, observed_at)
                              values (%s, %s, 'https://www.discogs.com/release/5', 'discogs.com', false, %s)""", (database.library_id, album.key, NOW))
        assert priority() == 1
        connection.execute("update library.web_release_pages set proves_album = true where album_key = %s", (album.key,))
        assert priority() == 0


def test_an_album_is_read_with_the_recorded_source_of_its_cover_file(database, album):
    assert database.research.album(database.library_id, album.key)["cover_file_source"] is None
    with database.setup() as connection:
        connection.execute("update library.local_albums set cover_path = 'covers/invented.jpg' where album_key = %s", (album.key,))
        connection.execute("""insert into library.local_cover_provenance (library_id, path, source, album_url)
                              values (%s, 'covers/invented.jpg', 'discogs', 'https://www.discogs.com/release/1')""", (database.library_id,))
    read = database.research.album(database.library_id, album.key)
    assert (read["cover_file_source"], read["cover_file_page"]) == ("discogs", "https://www.discogs.com/release/1")


def test_an_album_whose_release_lists_tracks_it_does_not_hold_is_a_match_in_doubt_and_a_full_one_is_not(database, album):
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    assert database.research.album(database.library_id, album.key)["priority"] is None
    def pair(paired, unpaired):
        with database.setup() as connection:
            connection.execute("""update library.local_album_musicbrainz_releases set track_pairing = %s::jsonb, unpaired_release_positions = %s::jsonb
                                  where album_key = %s""", (paired, unpaired, album.key))
    held = '[{"release_disc": 1, "release_position": 1, "track_number": 1}]'
    # A disc the album holds no file of is a missing CD, not a shorter edition.
    pair(held, '[{"release_disc": 2, "release_position": 1}]')
    assert database.research.album(database.library_id, album.key)["priority"] is None
    pair(held, '[{"release_disc": 1, "release_position": 3}]')
    asked = database.research.album(database.library_id, album.key)
    assert (asked["priority"], asked["doubt"]) == (2, "missing_tracks") and _group(database, "doubtful_matches")[0] == 1
    # A file the release does not list is another question.
    with database.setup() as connection:
        connection.execute("update library.local_album_musicbrainz_releases set unpaired_release_positions = %s::jsonb where album_key = %s",
                           ('[{"track_number": 9}]', album.key))
    assert database.research.album(database.library_id, album.key)["priority"] is None


def test_every_album_left_unmatched_is_in_the_group_once_and_a_copy_of_another_album_is_not(database, album):
    """A soundtrack whose track list fits no release, of many artists and so of none Discogs is asked about; an album of one
    artist that MusicBrainz and Discogs both lack; and not an album that is a copy of another."""
    priority = lambda about: database.research.album(database.library_id, about.key)["priority"]  # noqa: E731
    soundtrack, copy, stray = (_another_album(database, album) for _ in range(3))
    _decide(database, album)
    with database.setup() as connection:
        connection.execute("update library.local_albums set artist_id = null where id = %s", (soundtrack.id,))
        connection.execute("delete from library.local_album_discogs_lookups where album_key = %s", (soundtrack.key,))
        connection.execute("update library.local_album_musicbrainz_releases set diagnostic = 'duplicate' where album_key = %s", (copy.key,))
        connection.execute("update library.local_albums set metadata = jsonb_build_object('stray_duplicate_of', %s::text) where id = %s",
                           (album.key, stray.id))
    assert [priority(about) for about in (album, soundtrack, copy, stray)] == [1, 1, None, None]
    assert _group(database)[0] == 2
    run_id = _approve(database)
    with database.setup() as connection:
        items = [row["item_key"] for row in connection.execute(
            "select item_key from ops.ai_run_items where run_id = %s order by item_key", (run_id,)).fetchall()]
    assert items == sorted([album.key, soundtrack.key]), "one question for each, and none for a copy"
    database.runs.stop("albums")


def test_an_unmatched_album_waits_for_discogs_and_is_not_asked_about_when_discogs_has_it(database, album):
    _forget_look_up(database, album)
    _decide(database, album)
    def in_line():
        with database.setup() as connection:
            connection.execute("update library.research_queue set compared_at = null, waits_for = null where album_key = %s", (album.key,))
        return database.research.settings()["free_waiting"]
    assert _claim(database) is None and in_line() == {"discogs": 1}
    # What Discogs says about the artist is no answer about the album.
    with database.setup() as connection:
        connection.execute("insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, observed_at)"
                           " values (%s, %s, 'not_found', %s)", (database.library_id, album.artist_id, NOW))
    assert _claim(database) is None
    # A server without a Discogs key cannot ask it, so the album waits there for good.
    alone = AlbumResearchPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": database.config["ALBUM_HAVEN_APP_DATABASE_URL"]},
                                            connect=database.connect)
    assert alone.album(database.library_id, album.key)["waits_for"] == "discogs"
    assert alone.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5)) is None

    _look_up(database, album)
    assert database.research.album(database.library_id, album.key)["waits_for"] is None
    assert alone.album(database.library_id, album.key)["waits_for"] == "discogs"
    # Asked by older rules, it is still to be asked by the newest.
    with database.setup() as connection:
        connection.execute("update library.local_album_discogs_lookups set search_version = 1 where album_key = %s", (album.key,))
    assert database.research.album(database.library_id, album.key)["waits_for"] == "discogs"
    _look_up(database, album)
    with database.setup() as connection:
        connection.execute("update library.local_album_discogs_lookups set search_version = %s where album_key = %s", (SEARCH_VERSION, album.key))
    entry = _claim(database)
    assert entry["priority"] == 1 and not database.research.first_look_waits(entry)
    asked = database.research.album(database.library_id, album.key)
    database.research.save_answer(entry, asked, Checked("not_found", "Nowhere."), provider="claude", model="m", now=NOW)
    database.research.finish(entry)

    before = database.research.settings()
    _on_discogs(database, album, 9_001, [{"title": f"Song {n}", "length": 900_000} for n in (1, 2)])
    entry = _claim(database)
    assert entry["priority"] == 0 and _current(database, album) is None
    held = database.research.album(database.library_id, album.key)
    release = database.research.discogs_release(entry)
    assert held["priority"] == 0 and (release["release_id"], release["title"]) == (9_001, "Amber Cedar")
    database.research.save_discogs_page(entry, check_discogs_release(held, release), now=NOW)
    database.research.finish(entry)
    counts = database.research.settings()
    assert (counts["discogs_open"] - before["discogs_open"], counts["discogs_matched"] - before["discogs_matched"]) == (1, 0)

    # The release is read anew, now with its lengths: compared again.
    with database.setup() as connection:
        connection.execute("update integration.discogs_releases set tracks = %s where id = 9001",
                           (json.dumps([{"title": f"Song {n}", "length": 200_000} for n in (1, 2)]),))
    entry = _claim(database)
    database.research.save_discogs_page(entry, check_discogs_release(held, database.research.discogs_release(entry)), now=NOW)
    database.research.finish(entry)
    assert database.research.settings()["discogs_matched"] - before["discogs_matched"] == 1
    with database.runtime() as connection:
        assert shown_page(connection, database.library_id, album.key)["url"] == "https://www.discogs.com/release/9001"

    # Refused, it is no reason to leave the album out.
    account = _owner(database)
    AlbumWebPageRepository(database.config, connect=database.connect).choose(
        library_id=database.library_id, album_key=album.key, page={"url": "https://www.discogs.com/release/9001"}, refused=True,
        account_id=account, now=NOW, request_ref="r")
    entry = _free_look(database)
    assert entry["priority"] == 1
    database.research.put_back(entry, at=NOW, counted=False, compared=True)
    # It was searched before, so only its owner's run to search again asks about it once more.
    assert _claim(database) is None and database.research.settings()["groups"]["unmatched"]["again"] == 1
    assert _claim(database, kind="again_unmatched")["priority"] == 1


def _artist_not_found(database, album, source="automatic"):
    with database.setup() as connection:
        connection.execute("""
            insert into library.local_artist_musicbrainz_matches (
              library_id, local_artist_id, state, decision_source, confidence, evidence_summary, matcher_version,
              first_observed_at, last_observed_at, created_at, updated_at, last_verified_at)
            values (%(library_id)s, %(artist_id)s, 'not_found', %(source)s, 0, 'none', 5, %(now)s, %(now)s, %(now)s, %(now)s, %(now)s)
            """, {"library_id": database.library_id, "artist_id": album.artist_id, "now": NOW, "source": source})


def test_an_album_whose_new_lookup_waits_for_discogs_is_not_asked_about_yet(database, album):
    _decide(database, album)
    with database.setup() as connection:
        connection.execute("insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, job_kind, reason, state, next_attempt_at)"
                           " values (%s, %s, 'album_discogs_lookup', 'fixture', 'retry_wait', now() + interval '1 hour')",
                           (database.library_id, album.artist_id))
    assert database.research.album(database.library_id, album.key)["waits_for"] == "discogs"
    with database.setup() as connection:
        connection.execute("update ops.metadata_enrichment_jobs set state = 'exhausted' where local_artist_id = %s", (album.artist_id,))
    assert database.research.album(database.library_id, album.key)["waits_for"] is None


def test_an_album_waits_for_each_free_step_that_has_not_answered_and_no_run_takes_it(database, album):
    def waits():
        return database.research.album(database.library_id, album.key)["waits_for"]

    def change(sql, *values):
        with database.setup() as connection:
            connection.execute(sql, values)

    _decide(database, album)
    assert waits() is None
    change("update library.local_album_musicbrainz_releases set matcher_version = %s where album_key = %s", UNCERTAIN - 1, album.key)
    assert waits() == "matching"
    change("update library.local_album_musicbrainz_releases set matcher_version = %s where album_key = %s", NEWEST, album.key)
    change("insert into integration.album_page_lists (site, state) values ('lists.example', 'loading')")
    try:
        assert waits() == "page_lists"
        entry = database.research.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5))
        later = datetime.now(timezone.utc) + timedelta(days=1)
        database.research.put_back(entry, at=later, counted=False, waits_for="page_lists")
        found = database.research.settings()
        assert (found["free_waiting"], found["groups"]["unmatched"]["free"], found["albums_waiting"]) == ({"page_lists": 1}, 1, 0)
        assert _approve(database, looked=False) is None, "a run has nothing to take"
        assert database.research.claim(worker_id="w", now=later + timedelta(seconds=5))["run_id"] is None
    finally:
        change("delete from integration.album_page_lists where site = 'lists.example'")
    # What it waited for changes: it is looked at again at once.
    change("update library.research_queue set lease_owner = null, lease_expires_at = null, next_attempt_at = %s, waits_for = 'matching'"
           " where album_key = %s", later, album.key)
    _decide(database, album)
    assert database.research.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5))["album_key"] == album.key


def _list_state(database, state):
    with database.setup() as connection:
        connection.execute("update integration.album_page_lists set state = %s where site = 'musify.club'", (state,))


def test_a_kept_list_is_filled_file_by_file_looked_up_by_name_and_has_the_open_albums_looked_at_again(database, album):
    store = AlbumPageListStore("", connect=database.connect)
    pages = listed_pages(PAGE_LISTS["musify.club"], " ".join(f"https://musify.club/release/{slug}" for slug in (
        "amberline-amber-cedar-2003-1", "amberline-amber-cedar-1993-2", "amberline-amber-cedar-3", "someone-amber-cedar-1993-4")))
    _decide(database, album)
    keys = album_keys("Amberline", "Amber Cedar")
    try:
        _list_state(database, "not_loaded")
        assert database.research.album(database.library_id, album.key)["waits_for"] is None, "a list nobody loaded holds no album back"
        _list_state(database, "loading")
        assert database.research.album(database.library_id, album.key)["waits_for"] == "page_lists"
        _list_state(database, "not_loaded")
        with database.setup() as connection:
            connection.execute("update library.research_queue set waits_for = 'page_lists', next_attempt_at = now() + interval '1 day'")
        store.start_list("musify.club")
        store.save_list_file("musify.club", "file-1", "2026-01-01", pages)
        store.save_list_file("musify.club", "file-1", "2026-02-01", pages)
        store.list_progress("musify.club", total=2, read=1)
        assert store.loaded_lists() == [] and store.list_files("musify.club") == {"file-1": "2026-02-01"}
        assert database.research.settings()["page_lists"] == [{"site": "musify.club", "state": "loading", "files_total": 2, "files_read": 1, "rests_until": None}]
        store.finish_list("musify.club")
        assert store.loaded_lists() == ["musify.club"]
        address = "https://musify.club/release/amberline-amber-cedar"
        assert store.listed_addresses("musify.club", keys, 1993, 3) == [f"{address}-1993-2", f"{address}-2003-1", f"{address}-3"]
        assert len(store.listed_addresses("musify.club", keys, None, 2)) == 2 and store.listed_addresses("musify.club", [], 1993, 3) == []
        assert database.research.album(database.library_id, album.key)["waits_for"] is None
        entry = database.research.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5))
        assert entry["album_key"] == album.key and entry["run_id"] is None
        store.leave_out("musify.club")
        assert store.loaded_lists() == [] and database.research.album(database.library_id, album.key)["waits_for"] is None
    finally:
        _list_state(database, "off")


def test_every_program_takes_its_turn_at_a_site_from_one_line_and_none_while_it_rests(database):
    one, other = (AlbumPageListStore("", connect=database.connect) for _program in range(2))

    def change(sql):
        with database.setup() as connection:
            connection.execute(sql)
    try:
        change("insert into integration.site_request_times values ('old.example', now() - interval '2 days')")
        assert one.take_turn("lines.example", None, 10.0) == pytest.approx(0, abs=0.5)
        assert other.take_turn("lines.example", None, 30.0) == pytest.approx(10, abs=2)
        assert one.take_turn("lines.example", None, 10.0) == pytest.approx(40, abs=4)
        assert other.take_turn("quiet.example", None, 10.0) == pytest.approx(0, abs=0.5)
        with database.setup() as connection:
            assert not connection.execute("select 1 from integration.site_request_times where site = 'old.example'").fetchone()
        change("update integration.album_page_lists set state = 'loaded', files_total = 1, files_read = 1, refusals = 0, rests_until = null where site = 'musify.club'")
        assert one.take_turn("Musify", "musify.club", 10.0) is not None
        for _refusal in range(3):
            one.turned_away("musify.club")
        assert other.take_turn("Musify", "musify.club", 10.0) is None
        one.turned_away("musify.club")
        assert other.take_turn("Musify", "musify.club", 10.0) == float("inf")
    finally:
        change("delete from integration.site_request_times where site in ('lines.example', 'quiet.example', 'old.example', 'Musify')")
        change("update integration.album_page_lists set state = 'off', refusals = 0, rests_until = null, files_total = 0, files_read = 0 where site = 'musify.club'")


def test_a_refusing_site_rests_three_times_stays_out_after_that_and_is_tried_again_for_the_albums_it_was_not_asked_about(database, album):
    store, site = AlbumPageListStore("", connect=database.connect), "musify.club"
    _decide(database, album)

    def change(sql, *params):
        with database.setup() as connection:
            connection.execute(sql, params)

    def listed():
        return next((row for row in store.whole_lists() if row["site"] == site), None)
    try:
        change("update integration.album_page_lists set state = 'loaded', files_total = 2, files_read = 2, refusals = 0, rests_until = null where site = %s", site)
        for hours in (6, 24, 72):
            assert store.turned_away(site) == pytest.approx(hours * 3600, abs=60)
            assert listed()["state"] == "loaded" and listed()["rests"] > 0
            assert database.research.settings()["page_lists"][0]["rests_until"]
        store.let_in(site)
        assert (listed()["refusals"], listed()["rests"]) == (0, None)
        for _refusal in range(3):
            store.turned_away(site)
        assert store.turned_away(site) is None and (listed()["state"], listed()["rests"]) == ("refused", None)

        entry = database.research.claim(worker_id="w", now=datetime.now(timezone.utc) + timedelta(seconds=5))
        signature = database.research.album(database.library_id, album.key)["signature"]

        def ready(steps):
            database.research.save_found(entry, {}, now=NOW, signature=signature, steps=steps)
            change("update library.research_queue set compared_at = now(), lease_owner = null, lease_expires_at = null where album_key = %s", album.key)

        def waits():
            with database.setup() as connection:
                return connection.execute("select compared_at is null as waits from library.research_queue where album_key = %s", (album.key,)).fetchone()["waits"]
        ready(["discogs", "page_lists"])
        assert store.try_again(site) and not waits(), "it was looked up there before"
        assert (listed()["state"], listed()["refusals"]) == ("loaded", 1) and not store.try_again(site)
        for _refusal in range(3):
            store.turned_away(site)
        ready(["discogs"])
        assert store.try_again(site) and waits()
    finally:
        change("update integration.album_page_lists set state = 'off', refusals = 0, rests_until = null, files_total = 0, files_read = 0 where site = %s", site)


def test_an_album_waits_a_day_at_most_for_the_stored_copies_and_the_wait_is_kept_until_it_is_done(database, album):
    waiting = AlbumResearchPostgresRepository(database.config, connect=database.connect)
    _decide(database, album)
    now = datetime.now(timezone.utc)
    entry = database.research.claim(worker_id="w", now=now + timedelta(seconds=5))
    found = waiting.album(database.library_id, album.key)
    assert (found["waits_for"], found["tracks"]) == ("copies", [])
    database.research.put_back(entry, at=now, counted=False, waits_for="copies")

    def since():
        with database.setup() as connection:
            return connection.execute("select waits_for, copies_waiting_since from library.research_queue where album_key = %s", (album.key,)).fetchone()
    first = since()
    assert first["waits_for"] == "copies" and first["copies_waiting_since"] is not None
    database.research.put_back(database.research.claim(worker_id="w", now=now + timedelta(hours=1)), at=now, counted=False, waits_for="copies")
    assert since() == first
    with database.setup() as connection:
        connection.execute("update library.research_queue set copies_waiting_since = now() - interval '25 hours' where album_key = %s", (album.key,))
    found = waiting.album(database.library_id, album.key)
    assert found["waits_for"] != "copies" and len(found["tracks"]) == found["file_count"] > 0


def test_an_album_the_question_left_open_is_looked_at_once_by_the_steps_after_it(database, album):
    def due():
        found = database.research.next_later_look()
        return found and found["album_key"]

    with database.setup() as connection:
        connection.execute("update library.research_answers set later_looked_at = now()")
    _decide(database, album)
    _answer(database, album, Checked("not_sure", "Nothing fits."))
    with database.setup() as connection:
        connection.execute("update library.research_answers set round = 1 where album_key = %s and is_current", (album.key,))
    assert due() is None
    with database.setup() as connection:
        connection.execute("update library.research_answers set round = 2, second_opinion_due = false where album_key = %s and is_current", (album.key,))
    assert due() == album.key
    entry = database.research.next_later_look()
    asked = database.research.album(database.library_id, album.key)
    video = {**named_page("https://www.youtube.com/playlist?list=P", "A YouTube playlist presents this album."), "proves_album": True, "match_kind": "exact", "file_count": 2}
    with database.setup() as connection:
        connection.execute("update library.research_answers set evidence_signature = %s where album_key = %s and is_current", (asked["signature"], album.key))
    database.research.save_answer(entry, asked, Checked("same", "YouTube has it.", pages=(video,)), provider="app", model="app", now=NOW, is_second=True,
                                  history={"round": 2})
    database.research.later_looked(entry, now=NOW)
    assert due() is None and _current(database, album)["verdict"] == "same"
    # A deeper round that leaves it open does not send it there again.
    database.research.save_answer(entry, asked, Checked("not_sure", "Still open."), provider="claude", model="m", now=NOW, is_second=True,
                                  history={"round": 3, "later_looked_at": NOW})
    assert due() is None and database.research.stored_answer(entry, asked["signature"])["later_looked_at"] == NOW
    with database.runtime() as connection:
        assert shown_page(connection, database.library_id, album.key)["url"] == video["url"]


def test_a_page_says_whether_its_list_is_from_a_search_result_or_had_its_titles_cleaned_and_such_a_one_comes_last(database, album):
    _decide(database, album)
    cleaned = {**PAGE, "url": "https://lists.example/1", "site": "lists.example", "titles_cleaned": True}
    searched = {**PAGE, "url": "https://closed.example/1", "site": "closed.example", "from_search": True, "year": 1994}
    _answer(database, album, Checked("same", "Listed there.", pages=(cleaned, searched)))
    with database.runtime() as connection:
        assert [(page["site"], page["from_search"], page["titles_cleaned"]) for page in release_pages(connection, database.library_id, album.key)] == [
            ("closed.example", True, False), ("lists.example", False, True)]
        assert shown_page(connection, database.library_id, album.key)["site"] == "closed.example"


def test_what_the_free_look_found_stays_beside_every_answer_and_albums_without_lengths_are_counted_apart(database, album):
    _decide(database, album)
    entry = _claim(database)
    link, look = "https://www.metal-archives.com/albums/1", "https://www.progarchives.com/album.asp?id=1"
    database.research.save_found(entry, {"own_look": [{**named_page(look, "It gives no track lengths."), "names_tracks": True}],
                                         "artist_link": [named_page(link, "MusicBrainz links to it from the artist.")], "album_link": []}, now=NOW)
    assert database.research.found_pages(entry) == [
        {"url": look, "site": "progarchives.com", "problem": "It gives no track lengths.", "names_tracks": True,
         "title": None, "artist": None, "tracks": []}]
    before = database.research.settings()["without_lengths"]
    asked = database.research.album(database.library_id, album.key)
    untimed = {**PAGE, "lacks_lengths": True, "match_note": "The page gives no lengths."}
    database.research.save_answer(entry, asked, Checked("same", "Listed there.", pages=(untimed,), tried=(
        {"url": link, "site": "metal-archives.com", "problem": "The page could not be read.", "names_tracks": False},
        {"url": "https://blog.example/a", "site": "blog.example", "problem": "It lists no tracks.", "names_tracks": False})),
        provider="claude", model="m", now=NOW)
    with database.setup() as connection:
        kept = {row["url"]: (row["origin"], row["proves_album"], row["match_note"]) for row in connection.execute(
            "select url, origin, proves_album, match_note from library.web_release_pages where album_key = %s", (album.key,)).fetchall()}
    assert kept == {link: ("artist_link", False, "MusicBrainz links to it from the artist."), look: ("own_look", False, "It gives no track lengths."),
                    PAGE["url"]: (None, True, "The page gives no lengths."), "https://blog.example/a": (None, False, "It lists no tracks.")}
    assert database.research.settings()["without_lengths"] == before + 1


def test_the_free_steps_an_album_had_stay_with_it_until_its_user_repeats_them(database, album):
    _decide(database, album)
    entry = _claim(database)
    signature = database.research.album(database.library_id, album.key)["signature"]
    seen = {**named_page("https://www.progarchives.com/album.asp?id=1", "It gives no track lengths."), "names_tracks": True}
    listed = {**named_page("https://shop.example/a", "It gives no track lengths."), "names_tracks": True}
    assert database.research.free_steps_done(entry, signature) == ()
    database.research.save_found(entry, {"own_look": [seen]}, now=NOW, signature=signature, steps=["discogs"])
    database.research.save_found(entry, {"own_look": [listed]}, now=NOW, signature=signature, steps=["discogs", "page_lists"], adds=True)
    assert {page["url"] for page in database.research.found_pages(entry)} == {seen["url"], listed["url"]}
    assert database.research.free_steps_done(entry, signature) == ("discogs", "page_lists")
    assert database.research.free_steps_done(entry, "another question") == ()

    # YouTube has its turn once the entry waits for a run, and only once.
    def due():
        with database.setup() as connection:
            connection.execute("update library.album_research_states set free_steps = free_steps || array['youtube']"
                               " where album_key <> %s and not free_steps @> array['youtube']", (album.key,))
            connection.execute("update library.research_answers set later_looked_at = now() where later_looked_at is null")
        return database.research.next_later_look()
    assert due() is None
    database.research.put_back(entry, at=NOW, counted=False, compared=True)
    later = due()
    assert (later["album_key"], later["answer_id"], later["evidence_signature"]) == (album.key, None, signature)
    database.research.later_looked(later, now=NOW)
    assert due() is None and database.research.free_steps_done(entry, signature) == ("discogs", "page_lists", "youtube")

    # Addresses a list gained are new to it: that one step is due again.
    try:
        AlbumPageListStore("", connect=database.connect).finish_list("musify.club")
    finally:
        _list_state(database, "off")
    assert database.research.free_steps_done(entry, signature) == ("discogs", "youtube")

    assert database.research.search_free_again() >= 1
    assert database.research.free_steps_done(entry, signature) == ()
    with database.setup() as connection:
        assert connection.execute("select compared_at from library.research_queue where album_key = %s", (album.key,)).fetchone()["compared_at"] is None


def test_a_refused_page_leaves_the_answer_while_another_proves_the_album(database, album):
    _decide(database, album)
    second = {**PAGE, "url": "https://shop.example/second", "site": "shop.example"}
    _answer(database, album, Checked("same", "Listed there.", pages=(PAGE, second)))
    refuse = {"library_id": database.library_id, "album_key": album.key, "account_id": _owner(database), "now": NOW,
              "request_ref": "r", "refused": True}
    pages = AlbumWebPageRepository(database.config, connect=database.connect)
    pages.choose(page={"url": second["url"]}, **refuse)
    assert _current(database, album)["reason"] == "Listed there." and _flags(database, album)
    pages.choose(page={"url": PAGE["url"]}, **refuse)
    assert _current(database, album) is None and not _flags(database, album)


def test_an_album_discogs_will_never_be_asked_about_waits_for_nothing(database, album):
    _forget_look_up(database, album)
    _artist_not_found(database, album, "manual")
    _decide(database, album)
    assert _claim(database)["priority"] == 1


def test_an_album_whose_artist_musicbrainz_lacks_waits_for_discogs_too(database, album):
    _forget_look_up(database, album)
    _artist_not_found(database, album)
    assert _claim(database) is None
    _on_discogs(database, album, 9_002, [])
    assert _claim(database)["priority"] == 0 and database.research.album(database.library_id, album.key)["priority"] == 0


def test_a_match_with_extra_tracks_waits_for_its_own_setting_and_labels_nothing(database, album):
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    with database.setup() as connection:
        track = connection.execute("select id from library.local_tracks where album_id = %s and track_number = 2", (album.id,)).fetchone()["id"]
        connection.execute("insert into library.local_album_musicbrainz_leftovers (library_id, album_key, folder, track_ids, outcome, observed_at)"
                           " values (%s, %s, 'a', %s, 'none', %s)", (database.library_id, album.key, [track], NOW))
    try:
        assert _claim(database) is None and database.research.settings()["groups"]["extra_tracks"]["albums_waiting"] == 1
        database.research.save_settings(extra_tracks=True)
        settings = database.research.settings()
        assert settings["extra_tracks"] and not settings["doubtful_matches"]
        entry, asked = _claim(database), database.research.album(database.library_id, album.key)
        assert entry["priority"] == asked["priority"] == 3 and [track["title"] for track in asked["extra"]] == ["Song 2"]
        database.research.save_answer(entry, {**asked, "about": "extra_tracks"}, Checked("not_found", "No edition has it."),
                                      provider="claude", model="m", now=NOW)
        assert _current(database, album)["about"] == "extra_tracks"
        labels = _labels(database, album)
        assert "MBID: Album not found" not in labels["labels"] and labels["research_answer"] is None
        # The extra track is gone: nothing is left to ask, and the answer is history.
        with database.setup() as connection:
            connection.execute("delete from library.local_album_musicbrainz_leftovers where album_key = %s", (album.key,))
        assert _current(database, album) is None
    finally:
        database.research.save_settings(doubtful_matches=False, extra_tracks=False)


def test_a_match_the_newest_rules_have_not_made_waits_for_them_unless_they_leave_it_alone(database, album):
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    with database.setup() as connection:
        track = connection.execute("select id from library.local_tracks where album_id = %s and track_number = 2", (album.id,)).fetchone()["id"]
        connection.execute("insert into library.local_album_musicbrainz_leftovers (library_id, album_key, folder, track_ids, outcome, observed_at)"
                           " values (%s, %s, 'a', %s, 'none', %s)", (database.library_id, album.key, [track], NOW))

    def waits(version, quality):
        with database.setup() as connection:
            connection.execute("update library.local_album_musicbrainz_releases set matcher_version = %s, match_quality = %s,"
                               " track_order_differs = %s where album_key = %s", (version, quality, quality == "reordered", album.key))
        found = database.research.album(database.library_id, album.key)
        return found["priority"], found["waits_for"]
    assert [waits(NEWEST, "reordered"), waits(UNCERTAIN - 1, "reordered"), waits(UNCERTAIN - 1, "order_exact"), waits(6, "order_exact")] == [
        (3, None), (3, "matching"), (3, None), (3, "matching")]


@pytest.mark.parametrize("kind, label", [("missing", "MBID: Missing tracks"), ("longer", "MBID: Missing tracks"),
                                         ("extra", "MBID: Extra local tracks"), ("joined", "File split suggested")])
def test_a_page_that_fits_with_a_difference_labels_the_album_and_says_what_differs(database, album, kind, label):
    _decide(database, album)
    cuts = [{"disc": 1, "number": 1, "start": 0}, {"disc": 1, "number": 1, "start": 200_000}] if kind == "joined" else []
    with database.setup() as connection:
        connection.execute("delete from library.problematic_index_dirty_albums where album_id = %s", (album.id,))
    _answer(database, album, Checked("same", "There.", pages=({**PAGE, "match_kind": kind, "difference": 1, "match_note": "Differs.", "cuts": cuts},)))

    found = _labels(database, album)
    assert label in found["labels"] and (found["web_match_kind"], found["web_match_note"]) == (kind, "Differs.")
    match = edition_details({**found, "album_key": album.key})["musicbrainz_web_match"]
    assert [track["start_s"] for track in match["tracks"]] == ([0, 200] if kind == "joined" else [])
    with database.setup() as connection:
        assert connection.execute("select 1 from library.problematic_index_dirty_albums where album_id = %s", (album.id,)).fetchone()
    # Another number of files: the page no longer says anything about them.
    with database.setup() as connection:
        connection.execute("delete from library.local_tracks where album_id = %s and track_number = 2", (album.id,))
    assert label not in _labels(database, album)["labels"]


def test_a_round_starts_also_for_an_album_that_is_queued_to_wait(database, album):
    _decide(database, album)
    entry, asked = _claim(database), database.research.album(database.library_id, album.key)
    database.research.save_answer(entry, asked, Checked("not_sure", "Open."), provider="claude", model="m", now=NOW, is_second=True,
                                  history=_history(2))
    _approve(database, "deep_search")
    database.research.finish(entry)
    assert _next(database)["id"] == entry["id"]


def test_a_copy_of_an_album_is_never_asked_about_and_shows_that_albums_page(database, album):
    _decide(database, album)
    _answer(database, album, Checked("same", "Found.", pages=(PAGE,)))
    with database.setup() as connection:
        copy = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'research-' || gen_random_uuid(), 'Amber Cedar', jsonb_build_object('stray_duplicate_of',"
            " jsonb_build_object('album_id', %s::text))) returning id, album_key",
            (database.library_id, album.artist_id, album.id)).fetchone()
    _decide(database, SimpleNamespace(key=copy["album_key"]))

    assert database.research.album(database.library_id, copy["album_key"])["priority"] is None
    with database.runtime() as connection:
        shown = connection.execute(f"select {ALBUM_WEB_PAGES_COLUMN} as pages from library.local_albums album where album.id = %s",
                                   (copy["id"],)).fetchone()["pages"]
    assert shown == [{"url": PAGE["url"], "site": PAGE["site"], "own": False, "chosen": False}]


def test_the_cost_of_a_question_counts_every_call_that_went_on_with_it(database):
    (ledger, key), scope = _ledger(database, 7), _scope(database)
    with database.setup() as connection:
        connection.execute("delete from ops.research_calls where task = 'deep_search'")
    for cost, continues in (("1", False), ("0.5", True), ("0.5", False)):
        ledger.settle(ledger.hold(key, task="deep_search", model="m", scope=scope, amount=Decimal("2"), now=NOW, continues=continues),
                      cost=Decimal(cost), now=NOW)
    # A call refused before it cost anything, or whose cost was never learned, says nothing about the price.
    for unknown in (Decimal("0"), None):
        ledger.settle(ledger.hold(key, task="deep_search", model="m", scope=scope, amount=Decimal("2"), now=NOW), cost=unknown, now=NOW)
    assert ledger.average_costs(["deep_search", "never_asked"]) == {"deep_search": Decimal("1")}


# --- The ledger -----------------------------------------------------------------------------------------------------

def _scope(database, cost="1000"):
    """An approved run about one thing, as a feature of its own would ask."""
    database.runs.switch(True)
    database.runs.stop("fixture")
    run_id = database.runs.start("fixture", item_limit=1, cost_limit_usd=Decimal(cost), account_id=_owner(database),
                                 items=[("insert into ops.ai_run_items (run_id, item_key) values (%(run_id)s, 'one')", {})])
    return AiScope(run_id, ("one",))


def _ledger(database, slot, cap="10"):
    with database.setup() as connection:
        connection.execute("delete from ops.research_calls where key_slot = %s", (slot,))
        connection.execute("delete from ops.research_key_months where key_slot = %s", (slot,))
    return ResearchLedger(database.config, connect=database.connect, cap=Decimal(cap)), ResearchKey("claude", slot, "x")


def test_calls_held_at_once_never_pass_the_cap_and_a_settled_one_makes_room(database):
    (ledger, key), scope = _ledger(database, 3), _scope(database)

    def hold(_n):
        return ledger.hold(key, task="album_search", model="m", scope=scope, amount=Decimal("3"), now=NOW)
    with ThreadPoolExecutor(6) as pool:
        held = list(pool.map(hold, range(6)))
    calls = [call for call in held if isinstance(call, Held)]
    assert len(calls) == 3
    assert {call.until for call in held if isinstance(call, Unavailable)} == {datetime(2027, 1, 1, tzinfo=timezone.utc)}

    for call in calls:
        ledger.settle(call, cost=Decimal("0.5"), now=NOW)
    (month,) = ledger.month((key,), now=NOW)
    assert month["spent_usd"] == Decimal("1.5") and month["paused_reason"] == "capped"
    # A new month starts from nothing.
    (january,) = ledger.month((key,), now=NOW + timedelta(days=20))
    assert january["spent_usd"] == 0 and january["paused_reason"] is None
    assert isinstance(ledger.hold(key, task="tag_class", model="m", scope=scope, amount=Decimal("3"), now=NOW + timedelta(days=20)), Held)


def test_a_paid_answer_is_stored_once_though_every_connection_after_it_is_refused_at_first(database, album):
    """The computer is overloaded from the moment the reply comes: each connection is had at the second try only."""
    asked, waited = [], []
    state = SimpleNamespace(overloaded=False, refused=False)

    def connect(_url, *, workload):
        state.refused = state.overloaded and not state.refused
        if state.refused:
            raise ConnectionTimeout()
        return database.connect("")

    def answers(request):
        asked.append(request.task)
        state.overloaded = True
        return reply(_provider_answer("not_sure", []), uses=[TokenUse("claude-opus-5-6", input=100_000, output=2_000)])
    _decide(database, album)
    _approve(database)
    waiting = waited_connection(wait=waited.append, should_stop=lambda: False, connect=connect)
    research = AlbumResearchPostgresRepository(database.config, connect=waiting)
    research.album = partial(research.album, waits_for_copies=False)
    _ledger(database, 1)  # No call before this one.
    ledger = ResearchLedger(database.config, connect=waiting)
    calls = ResearchCalls({**database.config, **KEYS}, ledger=ledger, notices=FakeNotices(), now=lambda: NOW,
                          providers={"claude": FakeProvider(answers), "openai": FakeProvider()})
    processor = AlbumResearchProcessor(repository=research, calls=calls, musicbrainz=SimpleNamespace(), discogs=None, linked=None,
                                       read_page=lambda _url: (None, False), read_bytes=lambda _url, _kinds: None, wait=lambda _seconds: None)

    assert processor.process_next(worker_id="w")["processed"]

    with database.setup() as connection:
        stored = connection.execute("select verdict from library.research_answers where album_key = %s", (album.key,)).fetchall()
        paid = connection.execute("select state, cost_usd from ops.research_calls where key_slot = 1").fetchall()
        entry = connection.execute("select lease_owner from library.research_queue where album_key = %s", (album.key,)).fetchone()
    assert asked == ["album_search"] and [row["verdict"] for row in stored] == ["not_sure"] and waited
    assert [(row["state"], row["cost_usd"]) for row in paid] == [("settled", Decimal("0.44"))]
    assert entry is None, "it names no page to decide from, so the album is done with and nobody is asked again"


def test_a_call_whose_cost_was_never_learned_counts_as_all_it_held(database):
    """Counted as less, the approved limit would not hold after a crash in the middle of a call."""
    (ledger, key), scope = _ledger(database, 4), _scope(database, "9")

    def hold(amount, at=NOW):
        return ledger.hold(key, task="album_match", model="fixture-lost", scope=scope, amount=Decimal(amount), now=at)

    def spent():
        return ledger.month((key,), now=NOW)[0]["spent_usd"]
    ledger.settle(hold("3"), cost=Decimal("0.4"), now=NOW)
    ledger.settle(hold("2"), cost=None, now=NOW)
    assert spent() == Decimal("2.4")
    hold("3")  # Its process stopped.
    with pytest.raises(TryLater):
        hold("4")
    hold("1", NOW + timedelta(minutes=31))
    assert spent() == Decimal("5.4")
    with pytest.raises(NoRoom):
        hold("4", NOW + timedelta(minutes=31))
    with database.setup() as connection:
        assert connection.execute("select reserved_usd from ops.research_key_months where key_slot = 4").fetchone()["reserved_usd"] == 1


def test_a_blocked_key_rests_and_returns(database):
    (ledger, key), scope = _ledger(database, 5), _scope(database)
    blocked = ledger.block(key, reason="out_of_credit", now=NOW)

    assert ledger.hold(key, task="album_match", model="m", scope=scope, amount=Decimal("1"), now=NOW) == blocked
    assert ledger.month((key,), now=NOW)[0]["paused_reason"] == "out_of_credit"
    assert isinstance(ledger.hold(key, task="album_match", model="m", scope=scope, amount=Decimal("1"), now=blocked.until), Held)


def test_a_dearer_call_that_did_not_fit_leaves_the_key_open_for_a_cheaper_one(database):
    (ledger, key), scope = _ledger(database, 6), _scope(database)
    assert isinstance(ledger.hold(key, task="second_opinion", model="m", scope=scope, amount=Decimal("11"), now=NOW), Unavailable)
    assert ledger.month((key,), now=NOW)[0]["paused_reason"] == "capped"

    assert isinstance(ledger.hold(key, task="album_search", model="m", scope=scope, amount=Decimal("1"), now=NOW), Held)
    assert ledger.month((key,), now=NOW)[0]["paused_reason"] is None


# --- What the server's owner approved --------------------------------------------------------------------------------

def _ask(database, claude, scope, now=NOW):
    return _calls(database, claude, now, cap="200").ask_providers(SMALL, scope=scope)


def test_with_keys_and_no_approval_nothing_is_asked_also_after_a_restart(database, album, quiet):
    """Keys are set and an album waits; the application starts again and again."""
    _decide(database, album)
    claude = FakeProvider(reply({"a": 1}))
    assert database.runs.enabled() is False
    for _restart in range(3):
        assert _next(database) is None and database.research.run_tags(10) is None
        for scope in (None, AiScope(1, (album.key,)), AiScope(1, ())):
            with pytest.raises(NotApproved):
                _ask(database, claude, scope)
    # Switched on, it is allowed and still not approved.
    database.runs.switch(True)
    assert _next(database) is None and not database.runs.recent()
    with pytest.raises(NotApproved):
        _ask(database, claude, None)
    with database.runtime() as connection:
        assert not connection.execute("select 1 from ops.research_calls").fetchone(), "refused before anything is held"
    assert not claude.asked


def test_a_run_is_about_its_own_albums_only_and_ends_with_the_last(database, album, quiet):
    _decide(database, album)
    run_id = _approve(database, items=1)
    second = _another_album(database, album)
    claude = FakeProvider(reply({"a": 1}))

    with pytest.raises(NotApproved):
        _ask(database, claude, AiScope(run_id, (second.key,)))
    entry = _next(database)
    assert (entry["album_key"], entry["run_id"], entry["run_kind"]) == (album.key, run_id, "albums") and _next(database) is None
    _ask(database, claude, AiScope(run_id, (album.key,)))
    database.research.finish(entry)

    (run,) = database.runs.recent()
    assert (run["state"], run["items"], run["finished"]) == ("done", 1, 1) and _next(database) is None
    with pytest.raises(NotApproved):
        _ask(database, claude, AiScope(run_id, (album.key,)))
    assert len(claude.asked) == 1


def test_the_cost_limit_ends_the_run_before_the_call_that_could_pass_it(database, album, quiet):
    _decide(database, album)
    most = SMALL.highest_cost("claude-sonnet-5-6")
    run_id = _approve(database, cost=str(most * Decimal("1.5")))
    uses = [TokenUse("claude-sonnet-5-6", output=int(most * 1_000_000 / 10))]  # As dear as it could be.
    claude = FakeProvider(reply({"a": 1}, uses=uses), reply({"a": 1}))
    scope = AiScope(run_id, (album.key,))

    _ask(database, claude, scope)
    for _again in range(2):
        with pytest.raises(NotApproved):
            _ask(database, claude, scope)

    (run,) = database.runs.recent()
    assert run["state"] == "limit_reached" and 0 < run["used_usd"] <= run["cost_limit_usd"] and len(claude.asked) == 1
    assert _next(database) is None and database.research.settings()["albums_waiting"] == 1


def test_calls_at_once_never_pass_the_runs_limit_together(database, quiet):
    (ledger, key), scope = _ledger(database, 3, "1000"), _scope(database, "10")

    def hold(_n):
        try:
            return ledger.hold(key, task="album_search", model="m", scope=scope, amount=Decimal("3"), now=NOW)
        except TryLater:
            return None
    with ThreadPoolExecutor(6) as pool:
        held = [call for call in pool.map(hold, range(6)) if call]
    assert len(held) == 3 and database.runs.recent()[0]["state"] == "running", "the others wait for what these really cost"
    for call in held:
        ledger.settle(call, cost=Decimal("0.5"), now=NOW)
    assert hold(0) and hold(0) and database.runs.recent()[0]["used_usd"] <= 10


def test_a_call_that_only_goes_on_never_ends_the_run(database, quiet):
    (ledger, key), scope = _ledger(database, 3, "1000"), _scope(database, "2")

    def hold(amount, **more):
        return ledger.hold(key, task="album_search", model="m", scope=scope, amount=Decimal(amount), now=NOW, **more)
    ledger.settle(hold("1"), cost=Decimal("1"), now=NOW)
    with pytest.raises(NoRoom):
        hold("1.5", may_end_run=False)
    assert database.runs.recent()[0]["state"] == "running"
    ledger.settle(hold("0.5"), cost=Decimal("0.5"), now=NOW)
    with pytest.raises(NoRoom):
        hold("1.5")
    assert database.runs.recent()[0]["state"] == "limit_reached"


def test_switching_off_stops_the_run_and_on_again_brings_none_back(database, album, quiet):
    _decide(database, album)
    run_id = _approve(database)
    entry = _next(database)
    claude = FakeProvider(reply({"a": 1}))
    database.runs.switch(False)

    with pytest.raises(NotApproved):  # Also what a running answer would go on with.
        _ask(database, claude, AiScope(run_id, (album.key,)))
    database.research.put_back(entry, at=NOW, counted=False)
    assert _next(database) is None and database.runs.recent()[0]["state"] == "stopped"
    database.runs.switch(True)
    assert _next(database) is None and not claude.asked


def test_off_what_costs_nothing_goes_on(database, album):
    _decide(database, album)
    _on_discogs(database, album, 9_061, [])
    assert database.runs.enabled() is False
    entry = _next(database)
    assert (entry["priority"], entry["run_id"]) == (0, None)
    database.research.finish(entry)


def test_new_albums_join_only_a_run_for_new_albums_up_to_its_limit(database, album, automatic):
    _decide(database, album)
    run_id = _approve(database, "new_albums", items=1)
    assert _next(database) is None, "an album that was there before is not new"
    second = _another_album(database, album)
    third = _another_album(database, album)

    entry = _next(database)
    assert (entry["album_key"], entry["run_id"], entry["run_kind"]) == (second.key, run_id, "new_albums") and _next(database) is None
    database.research.finish(entry)
    assert database.runs.recent()[0]["state"] == "limit_reached" and _next(database) is None
    assert third.key != second.key


def test_the_groups_that_are_off_join_no_run_and_one_run_of_a_kind_goes_on_at_a_time(database, album):
    _decide(database, album)
    try:
        database.research.save_settings(unmatched=False)
        assert _approve(database) is None and not database.runs.recent()
    finally:
        database.research.save_settings(unmatched=True)
    assert _approve(database) is not None
    assert database.runs.start("albums", item_limit=5, cost_limit_usd=Decimal(9), account_id=None, items=run_items("albums", database.research)) is None


def test_a_group_switched_off_leaves_the_run_the_owner_approved(database, album):
    _decide(database, album)
    _approve(database)
    try:
        _switch(database, NOW, unmatched=False)
        assert _next(database) is None and database.runs.recent()[0]["state"] == "done", "nothing of that group is asked about any more"
    finally:
        database.research.save_settings(unmatched=True)


def test_an_album_matched_meanwhile_leaves_the_run(database, album):
    _decide(database, album)
    _approve(database)
    with database.setup() as connection:
        connection.execute("delete from library.research_queue where album_key = %s", (album.key,))
    assert _next(database) is None and database.runs.recent()[0]["state"] == "done"


# --- Each album is asked about once ---------------------------------------------------------------------------------

def _work(database, *script, at=None, cap="200", research=None):
    """The worker after a (re)start, until it has nothing to do: free looks and the approved runs, with invented answers. What
    was asked, by task. ``at``: what its clock says."""
    from tests.py.test_album_research import MusicBrainz, _processor

    research = research or database.research
    research.matching = lambda *, now: False  # Research rests while albums of the library are still being matched.
    provider = FakeProvider(*script)
    calls = _calls(database, provider, at or datetime.now(timezone.utc), cap=cap)
    processor = _processor(research, calls, MusicBrainz(links=()), clock=lambda: at or datetime.now(timezone.utc))
    for _step in range(40):
        if not processor.process_next(worker_id="w")["processed"]:
            return [request.task for _key, request, _continuation in provider.asked]
    raise AssertionError("it never comes to rest")


def _with_songs(database, album):
    with database.setup() as connection:
        connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number, duration_seconds, metadata)"
                           " select %s, %s, %s, gen_random_uuid()::text, 'Tide ' || number, 1, number, 180, '{}' from generate_series(1, 2) number",
                           (database.library_id, album.id, album.artist_id))
    return album


def _nothing_found(count=1):
    """An answer that finds nothing, in either form a question has."""
    def answer(request):
        found = _provider_answer("not_sure", [])
        return reply({name: found[name] for name in request.schema["properties"]})
    return [answer] * count


def _in_group(database, album, group):
    if group == "unmatched":
        _decide(database, album)
    elif group == "doubtful_matches":
        _decide(database, album, "release", tier="cautious", release=RELEASE, group=GROUP)
    else:
        with database.setup() as connection:
            track = connection.execute("select id from library.local_tracks where album_id = %s and track_number = 2", (album.id,)).fetchone()["id"]
            connection.execute("insert into library.local_album_musicbrainz_leftovers (library_id, album_key, folder, track_ids, outcome, observed_at)"
                               " values (%s, %s, 'a', %s, 'none', %s) on conflict do nothing", (database.library_id, album.key, [track], NOW))
        _decide(database, album, "release", release=RELEASE, group=GROUP)


@pytest.fixture()
def groups_on(database, quiet):
    database.research.save_settings(unmatched=True, doubtful_matches=True, extra_tracks=True)
    with database.setup() as connection:
        connection.execute("delete from library.album_research_states")
    yield
    database.research.save_settings(unmatched=True, doubtful_matches=False, extra_tracks=False)


GROUP_NAMES = ("unmatched", "doubtful_matches", "extra_tracks")


@pytest.mark.parametrize("group", GROUP_NAMES)
def test_an_album_is_asked_about_once_whatever_starts_again(database, album, automatic, groups_on, group):
    _in_group(database, album, group)
    assert _work(database) == [] and _group(database, group) == (1, 0, 1, 0), "looked at for nothing, and waiting"
    assert _approve(database, looked=False) is not None
    assert len(_work(database, *_nothing_found(4))) >= 1
    assert _group(database, group) == (1, 1, 0, 0)

    def rests(why):
        assert _group(database, group) == (1, 1, 0, 0), why
        for kind in ("albums", "new_albums"):
            _approve(database, kind, looked=False)
            assert _work(database) == [], (why, kind)
        assert _group(database, group) == (1, 1, 0, 0), why

    rests("a second run, after a restart")
    _in_group(database, album, group)
    rests("the matcher decided the same again")
    with database.setup() as connection:
        connection.execute("update library.local_tracks set metadata = metadata, title = title where album_id = %s", (album.id,))
        connection.execute("update library.local_albums set last_seen_at = now(), title = title where id = %s", (album.id,))
        connection.execute("select library.requeue_album_research(%s, %s)", (database.library_id, album.key))
    rests("a rescan without a change")
    database.research.save_settings(**{group: False})
    database.research.save_settings(**{group: True})
    rests("its group switched off and on")


def test_a_limit_stops_a_run_and_what_it_never_reached_still_waits(database, album, groups_on):
    _decide(database, album)
    _with_songs(database, _another_album(database, album))
    _work(database)
    assert _group(database) == (2, 0, 2, 0) and _approve(database, items=1, looked=False)
    _work(database, *_nothing_found(3))
    assert _group(database) == (2, 1, 1, 0) and _approve(database, looked=False)
    _work(database, *_nothing_found(3))
    assert _group(database) == (2, 2, 0, 0) and _approve(database, looked=False) is None


@pytest.mark.parametrize("group", GROUP_NAMES)
def test_a_changed_album_is_counted_apart_and_asked_again_only_by_its_owner(database, album, automatic, groups_on, group):
    _in_group(database, album, group)
    _work(database)
    _approve(database, looked=False)
    _work(database, *_nothing_found(4))
    with database.setup() as connection:
        connection.execute("update library.local_tracks set duration_seconds = 260 where album_id = %s and track_number = 2", (album.id,))
    _in_group(database, album, group)  # The matcher looks at a changed album again.
    assert _work(database) == [] and _group(database, group) == (1, 0, 0, 1)
    for kind in ("albums", "new_albums"):
        _approve(database, kind, looked=False)
        assert _work(database) == [], kind
    assert _approve(database, f"again_{group}", looked=False)
    assert len(_work(database, *_nothing_found(4))) >= 1
    assert _group(database, group) == (1, 1, 0, 0) and _work(database) == []


def test_another_way_to_sign_a_question_makes_no_searched_album_wait(database, album, groups_on):
    _decide(database, album)
    _work(database)
    _approve(database, looked=False)
    _work(database, *_nothing_found(3))
    with database.setup() as connection:  # As if a later version of the application signed every question in another way.
        connection.execute("update library.research_answers set evidence_signature = md5(evidence_signature)")
    _decide(database, album)
    assert _work(database) == [] and _group(database) == (1, 0, 0, 1) and _approve(database, looked=False) is None


def test_an_album_whose_group_changes_after_it_was_searched_does_not_wait_again(database, album, groups_on):
    _decide(database, album)
    _work(database)
    _approve(database, looked=False)
    _work(database, *_nothing_found(3))
    _in_group(database, album, "doubtful_matches")
    assert _work(database) == [] and _group(database, "doubtful_matches") == (1, 0, 0, 1) and _group(database) == (0, 0, 0, 0)


def test_a_renamed_album_with_the_same_files_was_asked_about(database, album, automatic, groups_on):
    _decide(database, album)
    _work(database)
    _approve(database, looked=False)
    _work(database, *_nothing_found(3))
    _approve(database, "new_albums", looked=False)
    renamed = _another_album(database, album)
    with database.setup() as connection:
        connection.execute("update library.local_tracks set album_id = %s where album_id = %s", (renamed.id, album.id))
        connection.execute("delete from library.local_albums where id = %s", (album.id,))
    assert _work(database) == [] and _group(database) == (1, 0, 0, 1)


def test_search_again_takes_what_nothing_proves_and_what_changed_and_never_what_the_owner_settled(database, album, groups_on):
    others = {name: _another_album(database, album) for name in ("proven", "changed", "chosen", "unlinked", "waiting")}
    _decide(database, album)
    with database.setup() as connection:
        for name, verdict in (("open", "not_sure"), ("proven", "same"), ("changed", "not_found"), ("chosen", "not_sure"), ("unlinked", "not_sure")):
            connection.execute("""
                insert into library.research_answers (library_id, subject_kind, album_key, evidence_signature, asked_state, round, verdict,
                                                      reason, provider, model, answered_at)
                values (%s, 'album', %s, %s, 'unresolved', 2, %s, 'r', 'claude', 'm', %s)""",
                (database.library_id, others.get(name, album).key, "a" * 32, verdict, NOW))
        connection.execute("update library.album_research_states set state = 'changed' where album_key = %s", (others["changed"].key,))
        connection.execute("insert into library.web_release_pages (library_id, album_key, url, site, observed_at, chosen_at)"
                           " values (%s, %s, 'https://a.example/1', 'a.example', now(), now())", (database.library_id, others["chosen"].key))
        connection.execute("insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at) values (%s, %s, now())",
                           (database.library_id, others["unlinked"].key))
    found = database.research.settings()["groups"]["unmatched"]
    assert (found["albums"], found["again"], found["changed"]) == (4, 2, 1)
    run_id = _approve(database, "again_unmatched")
    with database.runtime() as connection:
        items = {row["item_key"] for row in connection.execute("select item_key from ops.ai_run_items where run_id = %s", (run_id,)).fetchall()}
    assert items == {album.key, others["changed"].key}


def test_an_album_leaves_its_group_for_the_owners_decision_and_is_back_when_it_is_undone(database, album, groups_on):
    from music_app.services.musicbrainz_album_unlink import end_suggestions_only, unlink

    _decide(database, album)
    assert _group(database)[0] == 1
    pasted = _given(database, album, url=PASTED_PAGE, added_by="pasted", genres=[], catalogue_number=None, date=None)
    for page in (LINK, _given(database, album), pasted):
        _choose(database, album, page)
        assert _group(database)[0] == 0, ("chosen", page["url"])
        _choose(database, album, {"url": page["url"]}, refused=True)
        assert _group(database)[0] == 1, ("taken off", page["url"])

    _in_group(database, album, "doubtful_matches")
    assert (_group(database)[0], _group(database, "doubtful_matches")[0]) == (0, 1)
    with database.setup() as connection:
        assert unlink(connection, database.library_id, album.key, _owner(database), NOW)
    assert _group(database, "doubtful_matches")[0] == 0, "none of MusicBrainz' releases"
    _decide(database, album)
    assert _group(database)[0] == 0, "the matcher looking again does not undo that"
    with database.setup() as connection:
        end_suggestions_only(connection, database.library_id, album.key)
    _in_group(database, album, "doubtful_matches")
    assert _group(database, "doubtful_matches")[0] == 1


def _refuse(database, album, *, one, release=RELEASE):
    """An unlink of the album (0271) from every release, or from this one alone (0973); without ``release``, from its group."""
    with database.setup() as connection:
        connection.execute("""insert into library.local_album_release_unlinks
                                (library_id, album_key, unlinked_release_mbid, unlinked_release_group_mbid, unlinked_at, only_this_release)
                              values (%s, %s, %s, %s, %s, %s) on conflict (library_id, album_key) do update
                              set unlinked_release_mbid = excluded.unlinked_release_mbid, only_this_release = excluded.only_this_release""",
                           (database.library_id, album.key, release, GROUP, NOW, one))


def _found_only_the_refused(database, album, discogs_release_id=None):
    """The look-up's one transaction: a suggestion, no decision, and then what the Discogs release is."""
    with database.setup() as connection, connection.transaction():
        connection.execute("""insert into library.local_album_musicbrainz_release_suggestions
                                (library_id, album_key, rank, release_group_mbid, title_agrees, tracks_agree, track_count, matcher_version, observed_at)
                              values (%s, %s, 1, %s, true, 2, 2, %s, %s)""", (database.library_id, album.key, GROUP, NEWEST, NOW))
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = %s", (album.key,))
        if discogs_release_id:
            _same_release(connection, discogs_release_id)


def _same_release(connection, discogs_release_id):
    connection.execute("""insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state, release_mbid, how, checked_at)
                          values (%s, 'found', %s, 'url_relation', %s) on conflict (discogs_release_id) do update
                          set release_mbid = excluded.release_mbid""", (discogs_release_id, RELEASE, NOW))


SONGS_ON_DISCOGS = [{"disc": 1, "title": title, "length": 200_000, "position": str(n), "artists": [], "section": None}
                    for n, title in enumerate(("Song 1", "Harbor Lights"), 1)]


@pytest.mark.parametrize("one, albums, priority", [(True, 1, 1), (False, 0, None)])
def test_an_album_that_refuses_one_release_stays_open_and_one_that_refuses_all_is_settled(database, album, groups_on, one, albums, priority):
    _decide(database, album)
    _refuse(database, album, one=one)
    assert (_group(database)[0], database.research.album(database.library_id, album.key)["priority"]) == (albums, priority)
    _decide(database, album)
    assert _group(database)[0] == albums, "nor does the next look-up change that"


@pytest.mark.parametrize("one, albums, priority", [(True, 1, 1), (False, 0, None)])
def test_an_album_whose_look_up_finds_only_the_refused_release_is_looked_for_elsewhere(database, album, groups_on, one, albums, priority):
    """It has no decision then, as every unlinked album."""
    _refuse(database, album, one=one)
    assert _group(database)[0] == 0, "not looked up yet"
    _found_only_the_refused(database, album)
    read = database.research.album(database.library_id, album.key)
    assert (_group(database)[0], read["priority"], read["unlinked_release_mbid"]) == (albums, priority, RELEASE if one else None)
    assert (_free_look(database) is not None) is one


def test_an_album_that_comes_to_refuse_every_release_leaves_its_group(database, album, groups_on):
    _decide(database, album)
    _refuse(database, album, one=True)
    _refuse(database, album, one=False)
    assert _group(database)[0] == 0 and database.research.album(database.library_id, album.key)["priority"] is None


@pytest.mark.parametrize("release, same, priority", [(RELEASE, True, 1), (None, True, 1), (RELEASE, False, 0)])
def test_the_refused_release_on_discogs_is_no_release_discogs_has_for_the_album(database, album, groups_on, release, same, priority):
    """Known as the same release it leaves the album to the other steps; any other release of Discogs' is compared first."""
    _on_discogs(database, album, 9_301, SONGS_ON_DISCOGS)
    with database.setup() as connection:
        connection.execute("delete from integration.discogs_release_musicbrainz_releases where discogs_release_id = 9301")
    _refuse(database, album, one=True, release=release)
    _found_only_the_refused(database, album, discogs_release_id=9_301 if same else None)
    assert database.research.album(database.library_id, album.key)["priority"] == priority
    with database.setup() as connection:
        assert connection.execute("select priority from library.research_queue where album_key = %s", (album.key,)).fetchone()["priority"] == priority


def test_an_answer_that_names_the_refused_release_is_history(database, album, groups_on):
    _decide(database, album)
    _answer(database, album, Checked("same", "Listed there.", sources=SOURCES, release={"mbid": RELEASE, "group": GROUP, "title": "Amber Cedar (1993)"}))
    assert _current(database, album)
    _refuse(database, album, one=True)
    assert not _current(database, album)


def test_a_stopped_run_to_search_again_leaves_nothing_waiting_and_pays_for_no_album_twice(database, album, groups_on):
    _decide(database, album)
    _work(database)
    _approve(database, looked=False)
    first = len(_work(database, *_nothing_found(3)))
    _approve(database, "again_unmatched", looked=False)
    database.runs.stop("again_unmatched")
    assert _work(database) == [] and _group(database) == (1, 1, 0, 0) and _approve(database, looked=False) is None
    _approve(database, "again_unmatched", looked=False)
    assert len(_work(database, *_nothing_found(3))) == first, "asked from the start"
    assert _work(database) == [] and database.runs.recent()[0]["state"] == "done"


# --- A switch's first run -------------------------------------------------------------------------------------------

HOUR = timedelta(hours=1)
ALL_GROUPS = ("unmatched", "doubtful_matches", "extra_tracks", "genres")


def _switch(database, now, payable=ALL_GROUPS, **switches):
    """The owner turns these on or off at ``now``, as the route does it; ``enabled`` is the main one."""
    for name, on in switches.items():
        before = on_switch(name, on, database.config, payable=payable, account_id=_owner(database), now=now)
        if name == "enabled":
            database.runs.switch(on, before=before)
        else:
            database.research.save_settings(**{name: on}, before=before)


def _first(database, group="unmatched"):
    found = FirstRuns(database.config, connect=database.connect).states()[group]
    return found["state"], found["items"], found["finished"]


def _starts_at(database, group="unmatched"):
    found = FirstRuns(database.config, connect=database.connect).states()[group]["starts_at"]
    return found and datetime.fromisoformat(found)


def _start_now(database, now, group="unmatched"):
    return FirstRuns(database.config, connect=database.connect).start_now(group, account_id=_owner(database), now=now)


@pytest.fixture()
def switches_off(database, groups_on):
    """AI is off, and of the groups only the unmatched albums are on: the state of a new installation."""
    database.research.save_settings(doubtful_matches=False, extra_tracks=False)
    with database.setup() as connection:
        connection.execute("delete from app.ai_settings")
    return datetime.now(timezone.utc)


def test_a_first_run_starts_an_hour_after_the_switch_asks_once_and_never_starts_again(database, album, automatic, switches_off):
    on = switches_off
    _decide(database, album)
    _switch(database, on, enabled=True)
    assert (_first(database), _starts_at(database)) == (("scheduled", 0, 0), on + HOUR)
    assert _work(database, at=on + HOUR - timedelta(seconds=1)) == [] and _first(database)[0] == "scheduled"
    restarted = AlbumResearchPostgresRepository(database.config, connect=database.connect)
    restarted.album = database.research.album
    assert len(_work(database, *_nothing_found(3), at=on + HOUR, research=restarted)) >= 1
    assert _first(database) == ("finished", 1, 1) and _group(database) == (1, 1, 0, 0)
    with database.runtime() as connection:
        run = connection.execute("select kind, approved_by_account_id, item_limit, cost_limit_usd from ops.ai_runs").fetchone()
    assert (run["kind"], run["approved_by_account_id"], run["item_limit"], run["cost_limit_usd"]) == ("first_unmatched", _owner(database), None, None)
    assert database.runs.recent() == [], "it is shown under its switch"

    _with_songs(database, _another_album(database, album))
    for later in (2, 30, 24 * 40):
        _switch(database, on + later * HOUR, unmatched=False)
        _switch(database, on + later * HOUR, unmatched=True)
        _switch(database, on + later * HOUR, enabled=False)
        _switch(database, on + later * HOUR, enabled=True)
        assert _starts_at(database) is None and not _start_now(database, on + later * HOUR)
        assert _work(database, at=on + (later + 2) * HOUR) == [] and _first(database)[0] == "finished"
    assert _group(database) == (2, 1, 1, 0), "one added later waits for a run its owner approves"


@pytest.mark.parametrize("name", ["unmatched", "enabled"])
def test_a_switch_turned_off_within_the_hour_cancels_it_and_on_again_it_starts_a_new_hour(database, album, automatic, switches_off, name):
    on = switches_off
    _decide(database, album)
    _switch(database, on, enabled=True)
    _switch(database, on + HOUR / 2, **{name: True})
    assert _starts_at(database) == on + HOUR, "on already"
    _switch(database, on + HOUR / 2, **{name: False})
    assert _first(database) == ("none", 0, 0) and _work(database, at=on + 2 * HOUR) == []
    _switch(database, on + 3 * HOUR, **{name: True})
    assert _starts_at(database) == on + 4 * HOUR
    assert _work(database, at=on + 3.5 * HOUR) == [] and _work(database, *_nothing_found(3), at=on + 4 * HOUR)


def test_every_switch_has_its_own_hour_and_its_own_first_run(database, album, automatic, switches_off):
    on = switches_off
    _decide(database, album)
    doubtful = _with_songs(database, _another_album(database, album))
    _in_group(database, doubtful, "doubtful_matches")
    _switch(database, on, doubtful_matches=True, extra_tracks=False)
    assert _starts_at(database, "doubtful_matches") is None, "AI is off"
    _switch(database, on, doubtful_matches=False, enabled=True)
    _switch(database, on + HOUR / 2, doubtful_matches=True)
    assert (_starts_at(database), _starts_at(database, "doubtful_matches")) == (on + HOUR, on + 1.5 * HOUR)
    _work(database, *_nothing_found(3), at=on + HOUR)
    assert _group(database) == (1, 1, 0, 0) and _group(database, "doubtful_matches") == (1, 0, 1, 0)
    _work(database, *_nothing_found(4), at=on + 1.5 * HOUR)
    assert _first(database, "doubtful_matches") == ("finished", 1, 1) and _group(database, "doubtful_matches") == (1, 1, 0, 0)


def test_the_main_switch_schedules_each_group_that_is_on_and_a_key_can_pay_for(database, album, automatic, switches_off):
    _switch(database, switches_off, doubtful_matches=True, genres=True)
    _switch(database, switches_off, payable=("unmatched", "doubtful_matches"), enabled=True)
    try:
        assert [_first(database, group)[0] for group in ALL_GROUPS] == ["scheduled", "scheduled", "none", "none"]
    finally:
        database.research.save_settings(genres=False)


def test_start_now_waits_for_no_hour_and_is_refused_when_nothing_may_start(database, album, automatic, switches_off):
    now = switches_off
    _decide(database, album)
    assert not _start_now(database, now), "AI is off"
    _switch(database, now, enabled=True)
    assert not _start_now(database, now, "doubtful_matches"), "its switch is off"
    assert _start_now(database, now) and _work(database, *_nothing_found(3), at=now + timedelta(seconds=1))
    assert _first(database)[0] == "finished" and not _start_now(database, now)


def test_while_the_server_lets_nothing_start_by_itself_nothing_does_and_lifting_that_starts_nothing(database, album, switches_off):
    now = switches_off
    _decide(database, album)
    _switch(database, now, enabled=True, doubtful_matches=True)
    assert [_first(database, group)[0] for group in ALL_GROUPS] == ["none"] * 4 and not _start_now(database, now)
    assert database.runs.start("new_albums", item_limit=5, cost_limit_usd=Decimal(20), account_id=None) is None
    assert _work(database, at=now + 3 * HOUR) == []
    with database.setup() as connection:  # From before the server setting was turned off: a schedule, and two runs.
        connection.execute("insert into ops.ai_first_runs (library_id, research_group, approved_at, starts_at) values (%s, 'unmatched', %s, %s)",
                           (database.library_id, now, now))
        connection.execute("insert into ops.ai_runs (library_id, kind, item_limit, cost_limit_usd, approved_at) values (%(id)s, 'new_albums', 5, 20, %(now)s),"
                           " (%(id)s, 'first_doubtful_matches', null, null, %(now)s)", {"id": database.library_id, "now": now})
    assert _work(database, at=now + 3 * HOUR) == [] and _starts_at(database) is None

    lifted = AlbumResearchPostgresRepository({**database.config, "ALBUM_HAVEN_AI_AUTOMATIC_RUNS_ENABLED": True}, connect=database.connect)
    lifted.album = database.research.album
    assert _work(database, at=now + 50 * HOUR, research=lifted) == [] and _group(database) == (1, 0, 1, 0)


def test_a_server_or_copy_that_had_ai_on_before_starts_nothing_until_a_switch_is_turned_on(database, album, automatic, switches_off):
    now = switches_off
    _decide(database, album)
    database.runs.switch(True)  # As it was stored before the first runs existed.
    database.research.save_settings(doubtful_matches=True)
    assert _work(database, at=now + 50 * HOUR) == [] and _first(database) == ("none", 0, 0)
    _switch(database, now, enabled=True)
    assert _starts_at(database) is None, "saving what is stored already is no switch turned on"
    _switch(database, now, unmatched=False)
    _switch(database, now, unmatched=True)
    assert _starts_at(database) == now + HOUR


def test_imported_answers_leave_a_first_run_nothing_to_ask(database, album, automatic, switches_off):
    now = switches_off
    _decide(database, album)
    _work(database)
    with database.setup() as connection:
        connection.execute("""
            insert into library.research_answers (library_id, subject_kind, album_key, evidence_signature, asked_state, round, verdict,
                                                  reason, provider, model, answered_at)
            values (%s, 'album', %s, %s, 'unresolved', 2, 'not_found', 'r', 'claude', 'm', %s)""",
            (database.library_id, album.key, "a" * 32, NOW))
    assert _group(database) == (1, 1, 0, 0)
    _switch(database, now, enabled=True)
    assert _work(database, at=now + HOUR) == [] and _first(database) == ("finished", 0, 0)


def test_a_first_run_waits_for_the_free_steps_and_leaves_out_what_is_added_later(database, album, automatic, switches_off):
    on = switches_off
    _forget_look_up(database, album)
    _decide(database, album)  # Discogs was not asked about it yet.
    unsorted = _with_songs(database, _another_album(database, album))
    later = _with_songs(database, _another_album(database, album))
    with database.setup() as connection:
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = %s", (unsorted.key,))
        connection.execute("select library.requeue_album_research(%s, %s)", (database.library_id, unsorted.key))
        connection.execute("update library.local_albums set first_seen_at = %s where id = %s", (on + 2 * HOUR, later.id))
        job = connection.execute("insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, job_kind, reason, state, next_attempt_at, created_at)"
                                 " values (%s, %s, 'musicbrainz_album_releases', 'fixture', 'retry_wait', %s, %s) returning id",
                                 (database.library_id, album.artist_id, on + 90 * HOUR, on)).fetchone()["id"]
    _switch(database, on, enabled=True)
    assert _work(database, at=on + HOUR) == [] and _first(database) == ("running", 1, 0)
    _look_up(database, album)
    _decide(database, album)
    assert _work(database, *_nothing_found(3), at=on + 3 * HOUR) and _first(database) == ("running", 1, 1), "MusicBrainz has not sorted the other"
    _decide(database, unsorted)
    with database.setup() as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs where id = %s", (job,))
    assert _work(database, *_nothing_found(3), at=on + 4 * HOUR) and _first(database) == ("finished", 2, 2)
    assert _group(database) == (3, 2, 1, 0)


def test_an_album_matched_or_sorted_elsewhere_leaves_a_first_run(database, album, automatic, switches_off):
    on = switches_off
    _forget_look_up(database, album)
    _decide(database, album)
    _switch(database, on, enabled=True)
    assert _work(database, at=on + HOUR) == [] and _first(database) == ("running", 1, 0)
    _in_group(database, album, "doubtful_matches")
    assert _work(database, at=on + 2 * HOUR) == [] and _first(database) == ("finished", 1, 1)


def test_a_first_run_stops_with_its_switch_and_goes_on_with_what_is_left(database, album, automatic, switches_off):
    on = switches_off
    _decide(database, album)
    second = _with_songs(database, _another_album(database, album))
    _switch(database, on, enabled=True)
    _looked_at(database)
    entry = database.research.claim(worker_id="w", now=on + HOUR)
    assert (entry["album_key"], entry["run_kind"]) == (album.key, "first_unmatched")
    _switch(database, on + HOUR, unmatched=False)
    database.research.put_back(entry, at=on, counted=False)
    assert _first(database)[0] == "stopped" and _work(database, at=on + 2 * HOUR) == []
    _switch(database, on + 3 * HOUR, unmatched=True)
    assert _starts_at(database) == on + 4 * HOUR
    _work(database, *_nothing_found(6), at=on + 4 * HOUR)
    assert _first(database) == ("finished", 2, 2) and _group(database) == (2, 2, 0, 0) and second.key


def test_at_the_monthly_limit_a_first_run_pauses_and_goes_on_next_month_asking_nothing_twice(database, album, automatic, switches_off):
    on = datetime(2099, 12, 30, tzinfo=timezone.utc)
    _decide(database, album)
    _switch(database, on, enabled=True)
    assert _work(database, at=on + HOUR, cap="0.0001") == [] and _first(database) == ("running", 1, 0)
    assert _work(database, at=on + 2 * HOUR, cap="0.0001") == [] and _first(database) == ("running", 1, 0)
    january = datetime(2100, 1, 1, 1, tzinfo=timezone.utc)
    asked = _work(database, *_nothing_found(3), at=january)
    assert asked and _first(database) == ("finished", 1, 1) and _work(database, at=january + HOUR) == []


def test_a_first_run_and_a_run_its_owner_approves_never_ask_about_the_same_album(database, album, automatic, switches_off):
    on = switches_off
    _decide(database, album)
    _switch(database, on, enabled=True)
    _looked_at(database)
    entry = database.research.claim(worker_id="w", now=on + HOUR)
    assert entry["run_kind"] == "first_unmatched" and _group(database) == (1, 0, 1, 0)
    assert database.research.settings()["albums_waiting"] == 0 and _approve(database, looked=False) is None
    added = _with_songs(database, _another_album(database, album))
    with database.setup() as connection:
        connection.execute("update library.local_albums set first_seen_at = %s where id = %s", (on + 2 * HOUR, added.id))
    run_id = _approve(database)
    with database.runtime() as connection:
        items = [row["item_key"] for row in connection.execute("select item_key from ops.ai_run_items where run_id = %s", (run_id,)).fetchall()]
    assert items == [added.key]


def test_a_first_run_about_genres_waits_for_the_look_and_shares_no_album_with_an_approved_run(database, album, automatic, switches_off):
    on = switches_off
    _switch(database, on, enabled=True)
    _switch(database, on, genres=True)
    try:
        assert _next(database, on + HOUR) is None and _first(database, "genres") == ("scheduled", 0, 0), "it is still looked for albums without one"
        while database.research.sweep_genre_gaps():
            pass
        with database.setup() as connection:
            connection.execute("delete from library.genre_gaps where album_key <> %s", (album.key,))
        _approve(database, "genres")
        assert _next(database, on + HOUR) is None and _first(database, "genres") == ("running", 1, 0)
        asked = database.research.run_genre()
        database.research.save_genres(asked, [], artist_id=album.artist_id, provider="claude", model="m", now=NOW)
        assert database.research.run_genre() is None, "the other run had it as well"
        assert _first(database, "genres") == ("finished", 1, 1) and database.runs.recent()[0]["state"] == "done"

        with database.setup() as connection:
            connection.execute("update library.genre_gaps set asked_at = null")
            connection.execute("delete from ops.ai_runs")
        assert _start_now(database, on, "genres") and _next(database, on + HOUR) is None
        assert _first(database, "genres") == ("running", 1, 0)
        assert database.research.settings()["genres_waiting"] == 0 and _approve(database, "genres") is None
    finally:
        database.research.save_settings(genres=False)


def test_new_albums_are_searched_only_when_nothing_matched_them_whatever_else_is_on(database, album, automatic, groups_on):
    _approve(database, "new_albums", looked=False)
    added = {name: _with_songs(database, _another_album(database, album)) for name in ("doubtful_matches", "extra_tracks", "asks_discogs", "unmatched")}
    for name in ("doubtful_matches", "extra_tracks"):
        _in_group(database, added[name], name)
    _forget_look_up(database, added["asks_discogs"])
    _decide(database, added["asks_discogs"])
    database.research.save_settings(unmatched=False)
    _work(database, *_nothing_found(3))
    with database.runtime() as connection:
        items = [row["item_key"] for row in connection.execute("select item_key from ops.ai_run_items").fetchall()]
    assert items == [added["unmatched"].key]
    _decide(database, added["unmatched"])
    assert _work(database) == [], "each is searched once"


# --- What the admins are told ---------------------------------------------------------------------------------------

CLAUDE_KEYS = {"ALBUM_HAVEN_CLAUDE_API_KEY_1": "one", "ALBUM_HAVEN_CLAUDE_API_KEY_2": "two"}
JANUARY = datetime(2027, 1, 1, tzinfo=timezone.utc)
SMALL = ResearchRequest(task="album_search", models={"claude": "claude-sonnet-5-6", "openai": "gpt-6.2-sol"}, instructions="Find it.",
                        question="Amber Cedar", schema={"type": "object"}, max_searches=0, max_pages=0, max_output_tokens=1_000)


def _calls(database, provider, now, cap="0.0001"):
    """As the application builds them at its start, so each new one is a restart."""
    config = {**database.config, **CLAUDE_KEYS}
    return ResearchCalls(config, ledger=ResearchLedger(config, connect=database.connect, cap=Decimal(cap)),
                         notices=AiNotices(config, connect=database.connect), providers={"claude": provider}, now=lambda: now)


def _told(database, now, account_id=None):
    return AiNotices({**database.config, **CLAUDE_KEYS}, connect=database.connect).open(account_id, now=now)


def _logged(database):
    with database.runtime() as connection:
        return [row["message"] for row in connection.execute(
            "select payload ->> 'message' as message from ops.log_history_events where payload ->> 'event_type' = 'ai_service'"
            " order by revision").fetchall()]


@pytest.fixture()
def quiet(database):
    with database.setup() as connection:
        for table in ("ops.research_calls", "ops.ai_runs", "ops.research_key_months", "ops.research_key_blocks", "ops.ai_notices"):
            connection.execute(f"delete from {table}")
        connection.execute("delete from ops.log_history_events where payload ->> 'event_type' = 'ai_service'")


def test_a_used_up_month_is_told_once_across_restarts_and_the_work_goes_on_by_itself_after_it(database, album, quiet):
    _decide(database, album)
    labels = _labels(database, album)
    claude = FakeProvider(reply({"a": 1}), reply({"a": 1}))
    scope = AiScope(_approve(database), (album.key,))
    for restart in range(3):
        with pytest.raises(KeysPaused) as paused:
            _calls(database, claude, NOW + timedelta(hours=restart)).ask_providers(SMALL, scope=scope)
        assert paused.value.until == JANUARY
    assert not claude.asked

    (notice,) = _told(database, NOW)
    assert notice["title"] == "Claude limit reached" and not notice["seen"]
    assert notice["message"].startswith("Claude has reached this month's limit. It resets on 2027-01-01 00:00 UTC. 1 album")
    assert _logged(database) == [notice["message"]]
    # The queue is as it was, and the album has no answer and no flag because of it.
    with database.runtime() as connection:
        assert connection.execute("select attempt_count from library.research_queue where album_key = %s",
                                  (album.key,)).fetchone()["attempt_count"] == 0
    assert _current(database, album) is None and _labels(database, album) == labels

    with database.setup() as connection:
        account = connection.execute("select id from app.accounts order by id limit 1").fetchone()["id"]
    notices = AiNotices({**database.config, **CLAUDE_KEYS}, connect=database.connect)
    notices.mark_seen(notice["key"], account)
    notices.mark_seen(notice["key"], account)
    assert _told(database, NOW, account)[0]["seen"] and not _told(database, NOW, account + 1)[0]["seen"]

    # A cheaper call that still fits under the cap does not end the month.
    _calls(database, claude, NOW, cap="200").ask_providers(SMALL, scope=scope)
    assert len(_told(database, NOW)) == 1 and len(_logged(database)) == 1
    assert not _told(database, JANUARY)
    _calls(database, claude, JANUARY, cap="200").ask_providers(SMALL, scope=scope)
    (_reached, again) = _logged(database)
    assert again.startswith("Claude works again. Waiting: 1 album") and len(claude.asked) == 2


def test_a_keys_own_trouble_is_told_until_it_works_and_told_again_when_it_comes_back(database, quiet):
    scope = _scope(database)

    def fail(moment):
        _calls(database, FakeProvider(ProviderError("key_refused"), reply({"a": 1})), moment, cap="200").ask_providers(SMALL, scope=scope)
    fail(NOW)
    fail(NOW + timedelta(hours=25))  # Tried again after a day, and refused again.
    (notice,) = _told(database, NOW)
    assert notice["message"] == ("Anthropic refuses Claude's first API key. Check it in the Anthropic console and in this server's "
                                 "settings. The other AI work goes on.")
    assert _logged(database) == [notice["message"]]

    _calls(database, FakeProvider(reply({"a": 1})), NOW + timedelta(hours=50), cap="200").ask_providers(SMALL, scope=scope)
    assert not _told(database, NOW) and _logged(database)[1:] == ["Claude's first API key works again."]
    fail(NOW + timedelta(hours=60))
    assert len(_told(database, NOW)) == 1 and len(_logged(database)) == 3


def test_anthropics_own_limit_gives_its_reset_time_or_none(database, quiet):
    scope = _scope(database)

    def stop(resets_at, moment):
        stopped = [ProviderError("provider_limit", resets_at=resets_at) for _key in range(2)]
        with pytest.raises(KeysPaused) as paused:
            _calls(database, FakeProvider(*stopped), moment, cap="200").ask_providers(SMALL, scope=scope)
        return paused.value.until
    assert stop(None, NOW) == NOW + timedelta(hours=24)
    assert "did not say when it resets" in _told(database, NOW)[0]["message"]
    later = NOW + timedelta(hours=30)
    assert stop(JANUARY, later) == later + timedelta(hours=24)
    (notice,) = _told(database, later)
    assert "It resets on 2027-01-01 00:00 UTC." in notice["message"] and len(_logged(database)) == 1


# --- A page the library owner connects the album to (0519) ----------------------------------------------------------


GIVEN = "https://shop.example/given"


def _given(database, album, **changes):
    """The page as our own comparison pairs it with the album's files."""
    return {**_decided(database, album), "url": GIVEN, "site": "shop.example", "decided_by": "owner", "outcome": "fits", "problem": None,
            "difference": 0, "match_note": None, "cuts": [], "proves_album": False, "names_tracks": False, **changes}


def _requests(database):
    return AlbumPageRequests(database.config, connect=database.connect)


def _choose(database, album, page, **values):
    AlbumWebPageRepository(database.config, connect=database.connect).choose(
        library_id=database.library_id, album_key=album.key, page=page, account_id=_owner(database), now=NOW, request_ref="r", **values)


def _link(database, album):
    return _requests(database).link(library_id=database.library_id, album_key=album.key)


def _ask_about_page(database, album, url=GIVEN, now=NOW):
    return _requests(database).ask_claude(library_id=database.library_id, album_key=album.key, url=url, account_id=_owner(database), now=now)


def _runs(database):
    with database.setup() as connection:
        return [dict(row) for row in connection.execute(
            "select state, item_limit, cost_limit_usd::integer as cost, (select count(*) from ops.ai_run_items items where items.run_id = runs.id"
            " and items.finished_at is null)::integer as open from ops.ai_runs runs where kind = 'given_page' order by id").fetchall()]


def test_a_copied_track_list_is_kept_once_a_page_and_goes_with_its_album(database, album):
    store, own = AlbumPageCopyStore(database.config, connect=database.connect), {"library_id": database.library_id, "album_key": album.key}
    answer = {"read_from": "page", "title": "Amber Cedar", "artist": None, "tracks": [{"disc": None, "title": "Dawn", "length": "3:20"}], "reason": "It lists it."}
    assert store.copies(**own) == []

    store.keep(**own, url=GIVEN, page_hash="a" * 64, answer=None, model="m", now=NOW)
    store.keep(**own, url=GIVEN, page_hash="b" * 64, answer=answer, model="m", now=NOW)
    store.keep(**own, url=GIVEN + "/2", page_hash="a" * 64, answer=None, model="m", now=NOW)
    assert sorted((copy["url"], copy["page_hash"][0], copy["answer"]) for copy in store.copies(**own)) == [(GIVEN, "b", answer), (GIVEN + "/2", "a", None)]

    with database.setup() as connection:
        connection.execute("delete from library.local_albums where id = %s", (album.id,))
    assert store.copies(**own) == []


def test_a_given_page_is_asked_about_once_joins_the_run_that_waits_and_ends_it_with_its_answer(database, album):
    another = _another_album(database, album)
    requests = _requests(database)
    assert not _ask_about_page(database, album) and _link(database, album)["state"] is None and _runs(database) == [], "AI is off"
    database.runs.switch(True)

    assert _ask_about_page(database, album) and _ask_about_page(database, album)  # Pressed twice.
    assert _runs(database) == [{"state": "running", "item_limit": 1, "cost": 1, "open": 1}]
    assert _ask_about_page(database, another)
    assert _runs(database) == [{"state": "running", "item_limit": 2, "cost": 2, "open": 2}]
    assert (_link(database, album)["state"], _link(database, album)["url"]) == ("asking", GIVEN)

    first, second = requests.claim(now=NOW), requests.claim(now=NOW)
    assert {first["album_key"], second["album_key"]} == {album.key, another.key} and requests.claim(now=NOW) is None
    assert (first["attempt_count"], first["account_id"]) == (1, _owner(database))
    requests.put_back(first, at=NOW + timedelta(minutes=2))
    assert requests.claim(now=NOW) is None
    again = requests.claim(now=NOW + timedelta(minutes=2))
    assert (again["album_key"], again["attempt_count"]) == (first["album_key"], 2)
    requests.settle(again, state="failed", message="No list.")
    assert _runs(database)[0]["state"] == "running"
    requests.settle(second, state="failed", message="No list.")
    assert [(run["state"], run["open"]) for run in _runs(database)] == [("done", 0)]
    assert (_link(database, album)["state"], _link(database, album)["message"]) == ("failed", "No list.")


def test_an_answer_about_a_page_that_was_replaced_meanwhile_changes_nothing(database, album):
    database.runs.switch(True)
    _ask_about_page(database, album)
    old = _requests(database).claim(now=NOW)
    _ask_about_page(database, album, "https://shop.example/newer", NOW + timedelta(seconds=1))

    _requests(database).settle(old, state="failed", message="Old.")
    _choose(database, album, _given(database, album), asked_at=old["requested_at"])

    link = _link(database, album)
    assert (link["state"], link["url"], link["connected"]) == ("asking", "https://shop.example/newer", None)
    new = _requests(database).claim(now=NOW + timedelta(seconds=2))
    _choose(database, album, {**_given(database, album), "url": new["url"]}, asked_at=new["requested_at"])
    link = _link(database, album)
    assert (link["state"], link["connected"]["url"]) == (None, new["url"]) and {run["state"] for run in _runs(database)} == {"done"}


def test_too_few_songs_wait_with_the_page_until_it_is_confirmed(database, album):
    page = _given(database, album, pairs_wait=True, fit={"same": 0, "by_title": 1, "files": 2})
    _requests(database).keep(library_id=database.library_id, album_key=album.key, url=GIVEN, state="few_fit", message=None, page=page,
                             account_id=_owner(database), now=NOW)
    assert _link(database, album)["fit"]["files"] == 2
    known = partial(_requests(database).read_page, library_id=database.library_id, album_key=album.key)
    assert known(url="https://shop.example/other") is None
    _choose(database, album, known(url=GIVEN))

    assert _link(database, album)["connected"]["site"] == "shop.example" and known(url=GIVEN) is None
    assert {mode for _source, mode, _field, _value in _changes(_corrections_of(database), album)} == {"review"}


@pytest.mark.parametrize(("source", "state", "wins"), [("automatic", "release", True), ("manual", "release", False), ("automatic", "unresolved", True)])
def test_the_owners_page_outranks_what_was_found_and_yields_only_to_a_release_chosen_by_hand(database, album, source, state, wins):
    corrections = _corrections_of(database)
    _decide(database, album, state, source, **({"release": RELEASE, "group": GROUP} if state == "release" else {}))
    _choose(database, album, _given(database, album))
    corrections.refresh(observed_at=NOW)
    summary = _summary(database, album)

    assert (summary is not None and summary["source"] == "web") is wins
    if not wins:
        return
    assert summary == {"source": "web", "web_page_url": GIVEN, "discogs_release_id": None, "mbid": None}
    assert ("web", "review", "title", "Harbor Lights") in _changes(corrections, album)
    # A Discogs release found later does not take its place, and with the page gone it does.
    _on_discogs(database, album, 9_105, [{"disc": 1, "title": title, "length": 200_000, "position": str(n), "artists": [], "section": None}
                                        for n, title in enumerate(("Song 1", "Song 2"), 1)])
    corrections.refresh(observed_at=NOW)
    assert _summary(database, album)["source"] == "web"
    _choose(database, album, {"url": GIVEN}, refused=True)
    corrections.refresh(observed_at=NOW)
    assert (_summary(database, album) or {}).get("source") != "web" and _link(database, album)["connected"] is None


def test_the_field_is_offered_for_an_album_without_a_certain_match_only(database, album):
    def offered():
        with database.runtime() as connection:
            row = connection.execute(
                f"select {album_labels_column(library_id='shown.library_id', album_id='shown.id')} as labels from library.local_albums shown where shown.id = %(id)s",
                {**LABEL_PARAMETERS, "id": album.id}).fetchone()["labels"]
        return bool(row and row["link"])
    _decide(database, album)
    assert offered()
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    assert not offered()
    _choose(database, album, _given(database, album))
    assert offered()  # It can be taken back there.


def test_a_request_marks_its_album_for_the_problematic_files_index(database, album):
    def marked():
        with database.setup() as connection:
            found = connection.execute("delete from library.problematic_index_dirty_albums where album_id = %s returning 1", (album.id,)).fetchall()
        return bool(found)
    database.runs.switch(True)
    marked()
    _ask_about_page(database, album)
    assert marked()
    row = _requests(database).claim(now=NOW)
    assert not marked(), "taking it up shows nothing new"
    _requests(database).settle(row, state="failed", message="No list.")
    assert marked()
    with database.setup() as connection:
        connection.execute("update library.album_page_requests set pasted = not pasted where album_key = %s", (album.key,))
    assert marked(), "the panel says whether a page or pasted text is read"


LINK = {"url": "https://shop.example/link", "site": "shop.example", "title": None, "artist": None, "tracks": [], "proves_album": False,
        "names_tracks": False, "match_kind": None, "difference": 0, "match_note": "x", "cuts": [], "file_count": 2, "problem": "x"}
PASTED_PAGE = "https://shop.example/pasted"


def test_a_page_added_as_a_link_alone_marks_its_album_for_the_problematic_files_index(database, album):
    """The opened album reads its link from the index item, so the item is built again for a page that fits nothing too."""
    with database.setup() as connection:
        connection.execute("delete from library.problematic_index_dirty_albums where album_id = %s", (album.id,))
    _choose(database, album, LINK)
    with database.setup() as connection:
        assert connection.execute("select 1 from library.problematic_index_dirty_albums where album_id = %s", (album.id,)).fetchone()


def test_a_page_that_proves_the_album_without_a_kind_marks_it_for_the_problematic_files_index(database, album):
    """The link is offered only while no page proves the album, whoever decided on the page."""
    def marked(statement):
        with database.setup() as connection:
            connection.execute("delete from library.problematic_index_dirty_albums where album_id = %s", (album.id,))
            connection.execute(statement, {"library": database.library_id, "album": album.key})
            return bool(connection.execute("select 1 from library.problematic_index_dirty_albums where album_id = %s", (album.id,)).fetchone())
    where = "where library_id = %(library)s and album_key = %(album)s"
    assert marked("""insert into library.web_release_pages (library_id, album_key, url, site, tracks, proves_album, names_tracks, difference, cuts, observed_at)
                     values (%(library)s, %(album)s, 'https://shop.example/proof', 'shop.example', '[]', true, false, 0, '[]', now())""")
    assert marked(f"update library.web_release_pages set proves_album = false {where}")
    assert marked(f"update library.web_release_pages set proves_album = true {where}")
    assert marked(f"delete from library.web_release_pages {where}")


def _resources(database, album, source="web"):
    rows = ConnectedResources(database.config, connect=database.connect).list(library_id=database.library_id, album_key=album.key)
    return [row for row in rows if source in (None, row["source"])]


def test_every_page_the_owner_adds_stays_and_the_first_with_a_track_list_speaks_until_it_is_taken_off(database, album):
    _decide(database, album)
    _choose(database, album, LINK)
    assert _link(database, album)["connected"]["url"] == LINK["url"]
    _choose(database, album, _given(database, album))  # A link alone gives way to a page the files are paired with.
    assert _link(database, album)["connected"]["url"] == GIVEN
    _choose(database, album, _given(database, album, url=PASTED_PAGE, added_by="pasted", genres=[], catalogue_number="CW 014", date=None))

    assert _link(database, album)["connected"]["url"] == GIVEN, "a page added later does not take the first one's place"
    assert {row["url"]: (row["how"], row["removable"]) for row in _resources(database, album)} == {
        LINK["url"]: (BY_YOU, True), GIVEN: (BY_YOU, True), PASTED_PAGE: (PASTED, True)}
    with database.runtime() as connection:
        assert len(release_pages(connection, database.library_id, album.key)) == 3

    _choose(database, album, {"url": GIVEN}, refused=True)
    assert _link(database, album)["connected"]["url"] == PASTED_PAGE, "the next page with a track list speaks"
    assert sorted(row["url"] for row in _resources(database, album)) == [LINK["url"], PASTED_PAGE]


def _owner_facts(database, album):
    with database.setup() as connection:
        return sorted((row["field"], row["value"]) for row in connection.execute(
            "select field, value from library.web_facts where library_id = %s and album_key = %s and provider = 'owner'",
            (database.library_id, album.key)).fetchall())


def test_a_suggested_release_is_read_with_its_tracks_and_the_source_that_proves_the_albums_own_titles(database, album):
    from music_app.services.album_suggested_matches import RENAME, SuggestedMatches

    def matches():
        return SuggestedMatches(database.config, connect=database.connect).list(
            library_id=database.library_id, album_key=album.key, artist="Amberline", year=1993)

    group, release = str(uuid.uuid4()), str(uuid.uuid4())
    assert matches() == []
    more = ("Cedar Lantern", "Winter Mile")
    with database.setup() as connection:
        for number, title in enumerate(more, 3):
            connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,"
                               " duration_seconds, metadata) values (%s, %s, %s, gen_random_uuid()::text, %s, 1, %s, 200, '{}')",
                               (database.library_id, album.id, album.artist_id, title, number))
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
                           " values (%s, 'Amber Cedar', '1993', %s)", (group, NOW))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, artist_credit, media,"
                           " refreshed_at) values (%s, %s, 'Amber Cedar', '1993', %s, %s, %s)", (
                               release, group, json.dumps([{"name": "Amberline", "join_phrase": ""}]), json.dumps([{"position": 1, "tracks": [
                                   {"position": 1, "title": "Song 1", "length": 200_000}, {"position": 2, "title": "Harbour Bell", "length": 200_000},
                                   *({"position": number, "title": title, "length": 200_000} for number, title in enumerate(more, 3))]}]), NOW))
        connection.execute("insert into library.local_album_musicbrainz_release_suggestions (library_id, album_key, rank, release_group_mbid,"
                           " title_agrees, tracks_agree, track_count, matcher_version, observed_at) values (%s, %s, 1, %s, true, 1, 2, 1, %s)",
                           (database.library_id, album.key, group, NOW))
    # Claude is given only a release group that has the songs: this one shares the title and one song of two.
    assert database.research.album(database.library_id, album.key)["candidates"] == []
    match, = matches()
    assert (match["release_mbid"], match["year"], match["comparison"]["finding"], match["titles_proven_by"]) == (release, "1993", RENAME, None)
    assert match["comparison"]["rows"][1]["change"] == {"field": "title", "old": "Song 2", "new": "Harbour Bell"}

    _on_discogs(database, album, 9_306, [{"title": title, "length": "3:20"} for title in ("Song 1", "Song 2", *more)])
    assert matches()[0]["titles_proven_by"]["url"] == "https://www.discogs.com/release/9306"


def test_pasted_facts_without_a_track_list_are_kept_with_their_page_which_cannot_be_the_tag_source(database, album):
    _decide(database, album)
    facts = {**LINK, "url": "https://shop.example/facts", "outcome": "facts", "added_by": "pasted", "match_note": "Label saved.", "problem": None,
             "label": "Cedar Works", "year": 2019, "date": "2019", "lineup": [], "catalogue_number": "CW 014", "genres": []}
    _choose(database, album, facts)

    row, = _resources(database, album)
    assert (row["url"], row["how"], row["has_tracks"], row["removable"], row["tag_source"]) == (facts["url"], PASTED, False, True, False)
    assert ("label", "Cedar Works") in _owner_facts(database, album)
    with database.runtime() as connection:
        assert shown_page(connection, database.library_id, album.key) is None, "it proves nothing and stands for nothing"
    source = ConnectedResources(database.config, connect=database.connect).source(
        library_id=database.library_id, album_key=album.key, source="web", reference=facts["url"], album={})
    assert (source["can"], source["reason"], source["fit"]) == (False, NO_TRACK_LIST, None)

    _choose(database, album, {"url": facts["url"]}, refused=True)
    assert _resources(database, album) == [] and _owner_facts(database, album) == []


def test_an_album_page_nobody_could_read_is_kept_as_a_link_that_proves_nothing_and_is_not_proposed_again(database, album):
    _decide(database, album)
    unread = named_page("https://www.metal-archives.com/albums/Amberline/Amber_Cedar/123", "Amberline – Amber Cedar")
    _answer(database, album, Checked("not_found", "Nothing.", unread_links=(unread,)))

    row, = _resources(database, album)
    assert (row["url"], row["how"], row["has_tracks"], row["removable"], row["tag_source"]) == (unread["url"], NOT_READ, False, True, False)
    with database.runtime() as connection:
        assert shown_page(connection, database.library_id, album.key) is None
    assert _current(database, album)["verdict"] == "not_found", "the album still counts as not matched"

    _choose(database, album, {"url": unread["url"]}, refused=True)
    assert _resources(database, album) == []
    assert _current(database, album)["verdict"] == "not_found", "taking the link off asks nothing again"
    running = {"library_id": database.library_id, "subject_kind": "album", "album_key": album.key, "local_artist_id": None}
    asked = database.research.album(database.library_id, album.key)
    database.research.save_answer(running, asked, Checked("not_found", "Again.", unread_links=(unread,)), provider="claude", model="m", now=NOW)
    assert _resources(database, album) == []


def test_the_tag_source_the_owner_chooses_outranks_the_order_and_is_the_one_marked(database, album):
    corrections = _corrections_of(database)
    _decide(database, album)
    _choose(database, album, _given(database, album))
    _on_discogs(database, album, 9_205, [{"disc": 1, "title": title, "length": 200_000, "position": str(n), "artists": [], "section": None}
                                        for n, title in enumerate(("Song 1", "Song 2"), 1)])
    marks = lambda: {row["source"]: (row["tag_source"], row["tag_source_by"]) for row in _resources(database, album, None)}  # noqa: E731
    corrections.refresh(observed_at=NOW)
    assert _summary(database, album)["source"] == "web" and marks() == {"discogs": (False, None), "web": (True, "app")}

    resources = ConnectedResources(database.config, connect=database.connect)
    chosen = {"library_id": database.library_id, "album_key": album.key, "account_id": _owner(database), "now": NOW, "request_ref": "r"}
    resources.choose(source="discogs", reference="9205", **chosen)
    corrections.refresh(observed_at=NOW)
    assert _summary(database, album)["source"] == "discogs" and marks() == {"discogs": (True, "you"), "web": (False, None)}
    assert not any(source == "web" for source, _mode, _field, _value in _changes(corrections, album))

    resources.choose(source="web", reference=GIVEN, **chosen)
    corrections.refresh(observed_at=NOW)
    assert _summary(database, album)["source"] == "web" and marks() == {"discogs": (False, None), "web": (True, "you")}
    # With the chosen page taken off, the choice goes with it and the app's own order holds again.
    _choose(database, album, {"url": GIVEN}, refused=True)
    corrections.refresh(observed_at=NOW)
    assert _summary(database, album)["source"] == "discogs" and marks() == {"discogs": (True, "app")}


def test_a_musicbrainz_release_the_owner_chooses_keeps_discogs_out_though_its_track_list_is_malformed(database, album):
    corrections = _corrections_of(database)
    _decide(database, album, "release", release=RELEASE, group=GROUP)
    with database.setup() as connection:
        connection.execute("update library.local_album_musicbrainz_releases set signals = array['musicbrainz_tracklist_malformed']"
                           " where album_key = %s", (album.key,))
    _on_discogs(database, album, 9_206, [{"disc": 1, "title": title, "length": 200_000, "position": str(n), "artists": [], "section": None}
                                        for n, title in enumerate(("Song 1", "Song 2"), 1)])
    corrections.refresh(observed_at=NOW)
    assert _summary(database, album)["source"] == "discogs", "the app's own order goes round a malformed track list"

    ConnectedResources(database.config, connect=database.connect).choose(
        library_id=database.library_id, album_key=album.key, source="musicbrainz", reference=RELEASE, account_id=_owner(database), now=NOW,
        request_ref="r")
    corrections.refresh(observed_at=NOW)
    assert (_summary(database, album) or {}).get("source") not in ("discogs", "web"), "and no page takes its place"


def test_what_its_owner_did_for_an_album_nobody_was_asked_about_moves_to_another_database(database, album):
    import json

    from scripts.move_album_research import export_research, import_research

    _decide(database, album)
    _choose(database, album, _given(database, album))
    ConnectedResources(database.config, connect=database.connect).choose(
        library_id=database.library_id, album_key=album.key, source="web", reference=GIVEN, account_id=_owner(database), now=NOW, request_ref="r")
    corrections = _corrections_of(database)

    def shown():
        corrections.refresh(observed_at=NOW)  # The mark is on the source the album was last compared with.
        return [(row["url"], row["how"], row["tag_source"], row["tag_source_by"]) for row in _resources(database, album)]
    assert shown() == [(GIVEN, BY_YOU, True, "you")]
    lines = []
    with database.runtime() as connection:
        export_research(connection, lambda row: lines.append(json.dumps(row, default=str)))
    lines = [lines[0], *(line for line in lines if json.loads(line).get("key") == album.key)]
    assert len(lines) == 2, "it is exported though no answer is about it"

    # The other database: the same album, where its owner has done nothing yet.
    with database.setup() as connection:
        for table in ("album_tag_sources", "web_release_pages", "web_facts"):
            connection.execute(f"delete from library.{table} where album_key = %s", (album.key,))
    assert shown() == []
    with database.runtime() as connection:
        import_research(database.research, connection, lines)
    assert shown() == [(GIVEN, BY_YOU, True, "you")]


def test_albums_without_a_genre_are_found_a_batch_at_a_time_and_asked_about_once_in_their_own_run(database, album):
    from music_app.services.album_research_postgres import web_genres

    _decide(database, album)
    assert database.research.sweep_genre_gaps() is False, "nothing is looked for while the switch is off"
    database.research.save_settings(genres=True)
    try:
        assert database.research.settings()["genres_checking"] is True
        for _batch in range(500):
            if not database.research.sweep_genre_gaps():
                break
        settings = database.research.settings()
        assert settings["genres_checking"] is False and settings["genres_checked"] > 0 and settings["genres_waiting"] >= 1
        with database.setup() as connection:
            assert connection.execute("select lacks from library.genre_gaps where album_key = %s", (album.key,)).fetchone()["lacks"] == ["album", "artist"]
            connection.execute("delete from library.genre_gaps where album_key <> %s", (album.key,))

        assert _approve(database, "genres") is not None
        asked = database.research.run_genre()
        assert asked["album_key"] == album.key
        genre = {**_fact("genre", "art rock"), "basis": "stated"}
        database.research.save_genres(asked, [genre, {**genre, "subject": "artist", "value": "folk", "basis": "judged"}],
                                      artist_id=album.artist_id, provider="claude", model="m", now=NOW)
        with database.runtime() as connection:
            assert [(fact["subject_kind"], fact["value"], fact["basis"]) for fact in web_genres(connection, database.library_id, album.key)] == [
                ("release", "art rock", "stated"), ("artist", "folk", "judged")]
        assert database.research.run_genre() is None and database.research.settings()["genres_waiting"] == 0
        counted = database.research.settings()["groups"]["genres"]
        assert (counted["albums"], counted["albums_searched"], counted["artists"], counted["artists_searched"], counted["again"]) == (1, 1, 1, 1, 0)
        assert _approve(database, "genres") is None and _approve(database, "again_genres") is None, "a genre was found"
        with database.setup() as connection:
            connection.execute("delete from library.web_facts where field = 'genre'")
        assert _approve(database, "genres") is None and _approve(database, "again_genres") is not None
        asked = database.research.run_genre()
        assert asked["album_key"] == album.key
        database.research.save_genres(asked, [], artist_id=album.artist_id, provider="claude", model="m", now=NOW)
        assert database.research.run_genre() is None and _approve(database, "genres") is None
        # Renamed outside the application: another album with the same files.
        renamed = _another_album(database, album)
        with database.setup() as connection:
            connection.execute("update library.local_tracks set album_id = %s where album_id = %s", (renamed.id, album.id))
            connection.execute("delete from library.genre_gaps where album_key = %s", (album.key,))
        while database.research.sweep_genre_gaps():
            pass
        assert database.research.settings()["genres_waiting"] == 0
        with database.setup() as connection:
            connection.execute("update library.local_tracks set album_id = %s where album_id = %s", (album.id, renamed.id))
            connection.execute("delete from library.genre_gaps where album_key = %s", (renamed.key,))
            connection.execute("insert into library.genre_gaps (library_id, album_key, lacks, asked_at) values (%s, %s, '{album,artist}', now())",
                               (database.library_id, album.key))
        # An album added after the look reached the end is the next one looked at.
        assert database.research.sweep_genre_gaps() is False
        added = _another_album(database, album)
        assert database.research.sweep_genre_gaps() is True and database.research.sweep_genre_gaps() is False
        with database.setup() as connection:
            assert connection.execute("select lacks from library.genre_gaps where album_key = %s", (added.key,)).fetchone()["lacks"] == ["album"]
            connection.execute("delete from library.genre_gaps where album_key = %s", (added.key,))
        # Asked once: another look for albums without a genre leaves it as it is.
        database.research.save_settings(genres=False)
        database.research.save_settings(genres=True)
        for _batch in range(500):
            if not database.research.sweep_genre_gaps():
                break
        with database.setup() as connection:
            assert connection.execute("select asked_at from library.genre_gaps where album_key = %s", (album.key,)).fetchone()["asked_at"] is not None
    finally:
        database.research.save_settings(genres=False)
        database.runs.stop("genres")
        with database.setup() as connection:
            connection.execute("delete from library.genre_gaps")
