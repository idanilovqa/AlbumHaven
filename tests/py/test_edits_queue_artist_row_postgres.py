"""The Edits Queue's routes on real isolated PostgreSQL: one change of an album's artist and album artist, which the page
shows as one row where the answer marks it (artists_joined); what a slow opening logs; and reads beside busy background
work."""
from __future__ import annotations

import ast
import threading
import time
from contextlib import contextmanager
from dataclasses import replace

import pytest

from music_app.services import foreground_requests, postgres_connections
from music_app.services.edits_queue_flat_pages import EditsQueueFlatPages
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService, build_musicbrainz_correction_service
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_asgi import app, owner
from tests.py.test_musicbrainz_corrections_postgres import _credit, _decide, _medium, _store_release
from tests.py.test_musicbrainz_lookup_asgi import request
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, RELEASE, _seed

ROOT = "/api/musicbrainz/corrections"
KEYS = ("field", "disc_number", "track_number", "current_value", "proposed_value")


def _signed_in(setup_url):
    """The library's owner as an account of this database: a decision is stored with who made it."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("""
            insert into app.accounts (display_name, account_kind, username_display, username_normalized,
                                      contact_email, contact_email_normalized)
            values ('Queue Test', 'managed_user', 'queue-test', 'queue-test',
                    'queue-test@example.test', 'queue-test@example.test') on conflict do nothing""")
        account = connection.execute("select id from app.accounts where username_normalized = 'queue-test'").fetchone()
    return replace(owner(), account_id=account["id"])


def _renamed_album(monkeypatch, *, certain):
    """An album whose release names another artist for it and for every song. On a certain match with every song's length
    the same the change applies by itself; held back on, it waits for approval."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
        connection.execute("update library.local_tracks set duration_seconds = 200 where album_id ="
                           " (select id from library.local_albums where album_key = 'rel-cedar')")
        titles = [row["title"] for row in connection.execute(
            "select tracks.title from library.local_tracks tracks join library.local_albums albums"
            " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number")]
        album = connection.execute("select title from library.local_albums where album_key = 'rel-cedar'").fetchone()
        medium = _medium(1, *((title, "Robin Example") for title in titles))
        for track in medium["tracks"]:
            track["length"] = 200_000
        if not certain:
            medium["tracks"][-1]["length"] = 260_000
        _store_release(connection, RELEASE, album["title"], _credit("Robin Example"), [medium])
        _decide(connection, "rel-cedar", signals=("artist_differs",), **({} if certain else {"tier": "cautious"}))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    repository.refresh(observed_at=NOW)
    flat_pages = EditsQueueFlatPages(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return (app(_signed_in(setup_url),
                corrections=MusicBrainzCorrectionService(repository, now=lambda: NOW, flat_pages=flat_pages)),
            len(titles), setup_url)


def _artists(built, path):
    """The album's artist rows of an answer, wherever it lists them: (kind of its page, row)."""
    status, body = request(built, "GET", ROOT + path)
    assert status == 200, body
    sections = body["sections"].values() if "sections" in body else [body]
    pages = [page for section in sections for page in (section["pages"].values() if "pages" in section else [section])]
    return [row for page in pages for album in page["albums"] if album["album_key"] == "rel-cedar"
            for row in album["rows"] if row["field"] in ("artist", "album_artist")]


def _decided(built, action, section, rows):
    status, body = request(built, "POST", f"{ROOT}/rows/{action}", json_body={"section": section, "rows": [
        {"album_key": "rel-cedar", **{key: row[key] for key in KEYS}} for row in rows]})
    assert status == 200, body
    return body["decided"]


@contextmanager
def _busy_background_pool(database_url):
    """Every connection of the background pool lent out, each to a thread of its own, as while albums are matched."""
    lent, done = threading.Barrier(postgres_connections._MAX_SIZE + 1), threading.Event()

    def hold():
        with postgres_connections.pooled_connection(database_url, workload="background"):
            lent.wait(30)
            done.wait(60)

    holders = [threading.Thread(target=hold, daemon=True) for _ in range(postgres_connections._MAX_SIZE)]
    for holder in holders:
        holder.start()
    try:
        lent.wait(30)
        yield
    finally:
        done.set()
        for holder in holders:
            holder.join(30)


def test_the_queue_opens_while_background_work_holds_every_connection_of_its_pool(monkeypatch):
    _built, songs, database_url = _renamed_album(monkeypatch, certain=False)
    built = app(_signed_in(database_url),
                corrections=build_musicbrainz_correction_service({"ALBUM_HAVEN_APP_DATABASE_URL": database_url}))
    leased = []
    real = postgres_connections._lease_connection

    def lease(*args, **kwargs):
        leased.append(kwargs["workload"])
        return real(*args, **kwargs)

    with _busy_background_pool(database_url):
        monkeypatch.setattr(postgres_connections, "_lease_connection", lease)
        for path in ("/edits?section=all", "/edits?section=all&query=robin%20example",
                     "/edits/album_artist_renamed?section=review", "/flat"):
            rows = _artists(built, path)
            assert len(rows) == songs + 1, path
        assert leased and "background" not in leased, "a page's read never waits behind background work"
    # What changes the queue is work of its own and stays in that pool.
    leased.clear()
    assert _decided(built, "approve", "review", rows) == songs + 1
    assert "background" in leased


def test_the_queue_opens_as_fast_beside_busy_matching_as_alone(monkeypatch, capsys):
    """Twelve jobs take turns at the background pool's four connections, half a second each. An opening that read there
    waited its turn anew for each of its five reads, seconds in all, however quick the reads are."""
    _built, songs, database_url = _renamed_album(monkeypatch, certain=False)
    built = app(corrections=build_musicbrainz_correction_service({"ALBUM_HAVEN_APP_DATABASE_URL": database_url}))
    ended = threading.Event()

    def match_albums():
        while not ended.is_set():
            with postgres_connections.pooled_connection(database_url, workload="background"):
                ended.wait(0.5)

    def openings():
        times = []
        for _ in range(3):
            began = time.perf_counter()
            assert len(_artists(built, "/edits?section=all")) == songs + 1
            times.append(time.perf_counter() - began)
        return times

    openings()  # Connects.
    alone = openings()
    jobs = [threading.Thread(target=match_albums, daemon=True) for _ in range(12)]
    for job in jobs:
        job.start()
    try:
        time.sleep(1)  # Every connection lent, and jobs waiting.
        beside = openings()
    finally:
        ended.set()
        for job in jobs:
            job.join(30)
    with capsys.disabled():  # A passing test's numbers are read in the run's log.
        print("[queue-opening] alone", [f"{seconds * 1000:.0f} ms" for seconds in alone],
              "beside matching", [f"{seconds * 1000:.0f} ms" for seconds in beside])
    assert max(beside) < max(alone) + 0.5, "less than one turn of the background pool"


def test_a_slow_opening_of_the_queue_is_logged_with_the_time_of_each_of_its_reads(monkeypatch, caplog):
    built, _songs, _url = _renamed_album(monkeypatch, certain=False)
    monkeypatch.setattr(foreground_requests, "SLOW_REQUEST_LOG_SECONDS", -1)

    with caplog.at_level("WARNING", logger=foreground_requests.__name__):
        _artists(built, "/edits?section=all")

    [line] = [record.getMessage() for record in caplog.records if record.name == foreground_requests.__name__]
    steps = list(ast.literal_eval(line.split(" steps_ms=")[1].split(" leases=")[0]))
    assert [step for step in steps if step.startswith("edits_queue_")] == [
        "edits_queue_started", "edits_queue_settings_read", "edits_queue_searched", "edits_queue_loose_tracks_counted",
        "edits_queue_review_counted", "edits_queue_applied_counted", "edits_queue_review_page_read",
        "edits_queue_applied_page_read"]


@pytest.mark.parametrize("certain", [True, False])
def test_an_artist_and_album_artist_changing_alike_are_marked_one_change_in_every_answer(monkeypatch, certain):
    built, songs, _url = _renamed_album(monkeypatch, certain=certain)
    section, state = ("applied", "applied") if certain else ("review", "pending")
    whole = ["/edits?section=all", "/edits?section=all&query=robin%20example", "/flat"]

    def assert_one_change(section, states):
        for path in [*whole, f"/edits/album_artist_renamed?section={section}"]:
            rows = _artists(built, path)
            assert len(rows) == songs + 1, path
            assert all(row.get("artists_joined") is True for row in rows), path
            assert {row["state"] for row in rows} <= states, path
        return rows

    rows = assert_one_change(section, {state})
    if not certain:
        assert _decided(built, "approve", section, rows) == songs + 1
        rows = assert_one_change(section, {"approved"})
    assert _decided(built, "undo", section, rows) == songs + 1
    # An undone change that had applied by itself stays listed with the applied ones. One that had waited leaves the
    # queue; Problematic Files keeps it, and redoes it from there.
    if certain:
        rows = assert_one_change("applied", {"undone"})
    else:
        assert [_artists(built, path) for path in whole] == [[]] * len(whole)
        status, listed = request(built, "GET", f"{ROOT}/albums")
        assert status == 200 and "musicbrainz-correction:rel-cedar" in [item["key"] for item in listed["items"]], listed
        status, body = request(built, "GET", f"{ROOT}?album_key=rel-cedar")
        assert status == 200, body
        rows = [{**row, "disc_number": row.get("disc_number") or 0, "track_number": row.get("track_number") or 0}
                for row in body["correction"]["corrections"] if row["field"] in ("artist", "album_artist")]
        assert [row["state"] for row in rows] == ["undone"] * (songs + 1)
    assert _decided(built, "redo", "applied", rows) == songs + 1
    # Redone, it applies again, or is approved where it had waited.
    rows = assert_one_change(section, {"applied" if certain else "approved"})

    # Once one song is decided apart they are changes of their own.
    assert _decided(built, "undo", section, [next(row for row in rows if row["track_number"] == 1)]) == 1
    for path in whole:
        apart = _artists(built, path)
        assert len(apart) == (songs + 1 if certain else songs) and not any("artists_joined" in row for row in apart), path


def _at_once(count, work):
    """``work`` on ``count`` threads that start together: the errors, by their thread's number."""
    start, errors = threading.Barrier(count), {}

    def run(number):
        start.wait(30)
        try:
            work(number)
        except Exception as error:  # noqa: BLE001 - what each one met is the test's subject
            errors[number] = error

    threads = [threading.Thread(target=run, args=(number,), daemon=True) for number in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(thread.is_alive() for thread in threads)
    return errors


@pytest.fixture
def cold_pools():
    postgres_connections.close_pools()
    yield
    postgres_connections.close_pools()


@pytest.mark.parametrize("round_number", range(10))
def test_thirty_kind_pages_at_once_on_cold_pools_are_all_answered_beside_waiting_background_work(
        monkeypatch, cold_pools, round_number):
    """A pool refuses a caller at once, without a wait, while 32 wait for its connections. Twelve background jobs and
    thirty pages in one pool of four are more than that; the queue's reads have a pool of their own."""
    _built, _songs, database_url = _renamed_album(monkeypatch, certain=False)
    service = build_musicbrainz_correction_service({"ALBUM_HAVEN_APP_DATABASE_URL": database_url})
    release = threading.Event()

    def background():
        with postgres_connections.pooled_connection(database_url, workload="background"):
            release.wait(30)

    jobs = [threading.Thread(target=background, daemon=True) for _ in range(12)]
    for job in jobs:
        job.start()
    pool = postgres_connections._pools
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not any(
            key[1] == "background" and held.get_stats().get("requests_waiting", 0) >= 8 for key, held in list(pool.items())):
        time.sleep(0.01)
    # The jobs end while the pages wait, as real ones do: a page only waiting for a connection is no failure.
    threading.Timer(1.0, release.set).start()
    try:
        errors = _at_once(30, lambda _number: service.edits_queue_page(
            section="review", kind="album_artist_renamed", after=None, limit=50))
    finally:
        release.set()
        for job in jobs:
            job.join(30)
    assert {type(error).__name__ for error in errors.values()} == set(), f"{len(errors)} of 30 pages failed"


def test_a_pool_refuses_the_caller_after_its_thirty_second_waiting_one_at_once(monkeypatch, cold_pools):
    """What the queue's reads met: every connection lent and 32 callers waiting, the next one is refused without a wait."""
    _built, _songs, database_url = _renamed_album(monkeypatch, certain=False)
    refused, refused_after = threading.Event(), []

    def lease(_number):
        started = time.monotonic()
        try:
            with postgres_connections.pooled_connection(database_url, workload="background"):
                pass
        except Exception:
            refused_after.append(time.monotonic() - started)
            refused.set()
            raise

    def give_back_once_refused():
        with _busy_background_pool(database_url):
            lent.set()
            refused.wait(30)

    lent = threading.Event()
    holder = threading.Thread(target=give_back_once_refused, daemon=True)
    holder.start()
    assert lent.wait(30)
    errors = _at_once(32 + 1, lease)
    holder.join(60)
    assert [type(error).__name__ for error in errors.values()] == ["TooManyRequests"]
    assert refused_after[0] < 5, "refused, not timed out"
