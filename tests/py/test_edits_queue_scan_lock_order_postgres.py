"""An Edits Queue decision and a scan that changes the same albums' keys never wait for each other.

A scan's publication locks every album whose key changes, by id, and then rewrites the rows that follow the key: the
album's decisions among them ("on update cascade"). A decision wrote its own row first and came to the album
afterwards, so with both in flight each waited for the other and Postgres ended one (40P01). A decision now takes its
albums first, in the scan's order. Every test runs two real transactions and stops each after its first lock.
"""
from __future__ import annotations

import time
from threading import Event, Thread

import pytest

from music_app.services import scan_cache_persistence
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository, recount_albums
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decision_runs
from tests.py.test_musicbrainz_corrections_postgres import _corrections, decide_album
from tests.py.test_musicbrainz_release_identity_postgres import NOW

WAIT_SECONDS = 30


class _Stopped:
    """A connection that calls ``stop`` once, after the first statement ``at`` accepts."""

    def __init__(self, connection, at, stop):
        self._connection, self._at, self._stop = connection, at, stop

    def execute(self, query, *args, **kwargs):
        result = self._connection.execute(query, *args, **kwargs)
        if self._stop is not None and self._at(str(query)):
            stop, self._stop = self._stop, None
            stop()
        return result

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *exc):
        return self._connection.__exit__(*exc)


def _waiting(setup_url):
    """How many of the database's connections wait for a lock."""
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select count(*)::integer as n from pg_stat_activity where datname = current_database()"
            " and wait_event_type = 'Lock'").fetchone()["n"]


def _until(holds, what):
    deadline = time.monotonic() + WAIT_SECONDS
    while not holds():
        assert time.monotonic() < deadline, f"never happened: {what}"
        time.sleep(0.02)


class _Work:
    """One side in a thread of its own; its result, or the error that ended it."""

    def __init__(self, work):
        self.result, self.error = None, None

        def run():
            try:
                self.result = work()
            except BaseException as error:  # reported by the test, from the main thread
                self.error = error
        self._thread = Thread(target=run, daemon=True)
        self._thread.start()
        self.ended = lambda: not self._thread.is_alive()

    def end(self):
        self._thread.join(WAIT_SECONDS)
        assert not self._thread.is_alive(), "still waiting"
        return self.result


def _rekey(setup_url, new_keys, *, stop=None):
    """The scan's own key change of the albums in ``new_keys``, in one transaction, stopped once it holds them."""
    with isolatedPostgres._connect(setup_url) as connection:
        albums = [{"artist_key": row["artist_key"], "album_key": new_keys[row["album_key"]], "title": row["title"],
                   "release_year": row["release_year"], "metadata": row["metadata"]}
                  for row in connection.execute(
                      "select artists.artist_key, albums.album_key, albums.title, albums.release_year, albums.metadata"
                      " from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id"
                      " where albums.album_key = any(%s)", (list(new_keys),)).fetchall()]
        assert len(albums) == len(new_keys)
        scan_cache_persistence._execute_semantic_local_album_key_adoptions(
            _Stopped(connection, lambda query: "for update of albums" in query, stop), albums)


def _stored(setup_url, sql):
    with isolatedPostgres._connect(setup_url) as connection:
        return [tuple(row.values()) for row in connection.execute(sql).fetchall()]


def _decisions(setup_url):
    return set(_stored(setup_url, "select album_key, decision from library.local_album_musicbrainz_correction_decisions"))


def _approved(monkeypatch):
    """The queue with rel-cedar's waiting changes approved: their decisions are stored, so a later one rewrites them."""
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    assert decide_album(MusicBrainzCorrectionService(repository, now=lambda: NOW), "approve", "rel-cedar", "review") > 0
    assert _decisions(setup_url) == {("rel-cedar", "approved")}
    return setup_url


def _service(setup_url, at=None, stop=None):
    return MusicBrainzCorrectionService(MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
        connect=lambda _url: _Stopped(isolatedPostgres._connect(setup_url), at, stop)), now=lambda: NOW)


def _writes_a_decision(query):
    return "decided as (" in query and "correction_decisions" in query


def _undo_row(service):
    decide_album(service, "undo", "rel-cedar", "review")


def _clear_applied(service):
    service.clear_applied(actor_account_id=None)


def _undo_all(service):
    runs = decision_runs(service._repository)
    assert runs.start(action="undo", sections=["review"], actor_account_id=None, observed_at=NOW)
    while runs.decide_next(observed_at=NOW)[0]:
        pass


@pytest.mark.parametrize("undo", [_undo_row, _undo_all], ids=["one row", "Undo all"])
def test_a_decision_and_a_key_change_of_one_album_both_end(monkeypatch, undo):
    setup_url = _approved(monkeypatch)
    scan_holds, decided = Event(), Event()

    def scan_stops():
        scan_holds.set()
        # Until the decision holds its first lock: its own row, or nothing while it waits for the album.
        _until(lambda: decided.is_set() or _waiting(setup_url), "the decision came to its first lock")

    def decision_stops():
        if decided.is_set():
            return
        decided.set()
        _until(lambda: scan.ended() or _waiting(setup_url), "the scan came to the decision's row, or ended")

    scan = _Work(lambda: _rekey(setup_url, {"rel-cedar": "rel-cedar-renamed"}, stop=scan_stops))
    assert scan_holds.wait(WAIT_SECONDS)
    decision = _Work(lambda: undo(MusicBrainzCorrectionService(MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: _Stopped(
            isolatedPostgres._connect(setup_url), _writes_a_decision, decision_stops)), now=lambda: NOW)))
    scan.end()
    decision.end()

    assert (scan.error, decision.error) == (None, None)
    assert _stored(setup_url, "select count(*) from library.local_albums where album_key = 'rel-cedar-renamed'") == [(1,)]
    decisions = _decisions(setup_url)
    assert ("rel-cedar-renamed", "undone") in decisions, "the click counts for the album under its new key"
    assert "rel-cedar" not in {key for key, _decision in decisions}


def test_one_click_over_several_albums_takes_them_in_the_scans_order(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    # The album stored first has the last key: the order by key is not the order by id.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set album_key = 'rel-zinnia' where album_key = 'rel-cedar'")
    repository.refresh(observed_at=NOW)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    picked = [{name: row[name] for name in ("field", "disc_number", "track_number", "current_value", "proposed_value")}
              | {"album_key": key} for key in ("rel-harbor", "rel-zinnia") for row in repository.album_rows(album_key=key)
              if (row["mode"], row["state"]) == ("review", "pending")]
    assert {row["album_key"] for row in picked} == {"rel-harbor", "rel-zinnia"}

    # A third transaction holds the album stored first: the scan waits for it, and behind it the click.
    with isolatedPostgres._connect(setup_url) as holder:
        holder.execute("select id from library.local_albums where album_key = 'rel-zinnia' for update")
        scan = _Work(lambda: _rekey(setup_url, {"rel-zinnia": "rel-zinnia-renamed", "rel-harbor": "rel-harbor-renamed"}))
        _until(lambda: _waiting(setup_url) == 1, "the scan waits for the first album")
        click = _Work(lambda: service.decide_rows(action="approve", section="review", rows=picked, actor_account_id=None))
        _until(lambda: _waiting(setup_url) == 2, "the click waits too")
    scan.end()
    click.end()

    assert (scan.error, click.error) == (None, None)
    assert _stored(setup_url, "select count(*) from library.local_albums where album_key like '%-renamed'") == [(2,)]
    assert _decisions(setup_url) == {("rel-harbor-renamed", "approved"), ("rel-zinnia-renamed", "approved")}


def test_clear_applied_and_a_key_change_of_its_albums_both_end(monkeypatch):
    setup_url = _approved(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        applied = {row["album_key"] for row in connection.execute(
            "select album_key from library.local_album_musicbrainz_correction_groups where section = 'applied'").fetchall()}
    assert applied
    new_keys = {key: f"{key}-renamed" for key in applied}
    scan_holds, cleared = Event(), Event()

    def scan_stops():
        scan_holds.set()
        _until(lambda: cleared.is_set() or _waiting(setup_url), "Clear applied came to its first lock")

    def clear_stops():
        cleared.set()
        _until(lambda: scan.ended() or _waiting(setup_url), "the scan came to a cleared row, or ended")

    # Cleared once before, so that this one rewrites rows that follow the key.
    _clear_applied(_service(setup_url))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_correction_clears set cleared_at = '-infinity'")
        recount_albums(connection, sorted(applied))
    scan = _Work(lambda: _rekey(setup_url, new_keys, stop=scan_stops))
    assert scan_holds.wait(WAIT_SECONDS)
    clear = _Work(lambda: _clear_applied(_service(setup_url, lambda query: "correction_clears" in query and "insert into" in query,
                                                  clear_stops)))
    scan.end()
    clear.end()

    assert (scan.error, clear.error) == (None, None)
    # An album renamed while the click waited for it is cleared by the next one.
    _clear_applied(_service(setup_url))
    listed = _stored(setup_url, "select count(*) from library.local_album_musicbrainz_correction_groups where section = 'applied'")
    assert listed == [(0,)], "every applied change left the queue, under its album's new key"


def test_a_decision_ends_first_when_it_came_first(monkeypatch):
    setup_url = _approved(monkeypatch)
    decided = Event()

    def decision_stops():
        decided.set()
        _until(lambda: _waiting(setup_url), "the scan waits for the album")

    decision = _Work(lambda: _undo_row(MusicBrainzCorrectionService(MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: _Stopped(
            isolatedPostgres._connect(setup_url), _writes_a_decision, decision_stops)), now=lambda: NOW)))
    assert decided.wait(WAIT_SECONDS)
    scan = _Work(lambda: _rekey(setup_url, {"rel-cedar": "rel-cedar-renamed"}))
    decision.end()
    scan.end()

    assert (scan.error, decision.error) == (None, None)
    assert _decisions(setup_url) == {("rel-cedar-renamed", "undone")}, "the decision stands under the new key"
