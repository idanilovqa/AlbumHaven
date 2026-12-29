"""Evidence only, never merged: the decisions of loose tracks and of albums, one at a time and by the page, on one kept
connection as the app's pool gives them, after a first use that is not timed. The paired comparison copies this file into
the commit it compares with."""

from __future__ import annotations

import os
import time

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_corrections_scale_postgres import _add_albums
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _picked, _seed
from tests.py.test_musicbrainz_loose_tracks_live import DUE, _kept, _run, _seeded, _title
from tests.py.test_musicbrainz_release_identity_postgres import NOW as ALBUMS_NOW, _seed as _seed_albums
from tests.py.test_musicbrainz_untagged_folders_live import HARBOUR, library  # noqa: F401

COUNT = 150
# The queue's page and Approve all's batches of loose tracks and of albums.
PAGE, TRACK_BATCH, ALBUM_BATCH = 50, 125, 50
_CHANGES = "library.local_track_musicbrainz_corrections"


def _without_the_folders_lock():
    """This commit's decisions without taking the folders first."""
    from music_app.services import musicbrainz_loose_track_edits_postgres as edits

    assert callable(edits.hold_folders)
    edits.hold_folders = lambda _connection, _statement, _params: None


if os.environ.get("LOOSE_FORM") == "folders":
    _without_the_folders_lock()


class _Kept:
    """One connection for every use, committed after each as a leased one is."""

    def __init__(self):
        self._connection = None

    def __call__(self, database_url):
        if self._connection is None:
            self._connection = isolatedPostgres._connect(database_url)
        return self

    def __enter__(self):
        return self._connection

    def __exit__(self, error, *_rest):
        if error is None:
            self._connection.commit()
        else:
            self._connection.rollback()
        return False

    def close(self):
        if self._connection is not None:
            self._connection.close()


def _median(taken):
    return sorted(taken)[len(taken) // 2] * 1000


def _timed(taken, call, expected):
    started = time.perf_counter()
    result = call()
    taken.append(time.perf_counter() - started)
    assert result == expected


def _tell(capsys, *lines):
    with capsys.disabled():
        print("".join(f"\n[time] {name}: {taken:.3f} ms" for name, taken in lines), flush=True)


def _batches(runs, now, *, whole, total):
    """The run to its end: the times of the batches that decided as many as one holds. What the pages before it approved
    still stands in the queue, so the run passes it by first."""
    more, taken, decided = True, [], []
    while more:
        started = time.perf_counter()
        more, changes, _account = runs.decide_next(observed_at=now)
        taken.append(time.perf_counter() - started)
        decided.append(changes)
    assert sum(decided) == total
    times = [time_of for time_of, changes in zip(taken, decided) if changes == whole]
    assert len(times) >= 3, decided
    return times


def _with_artists(fixture):
    """Each track's artist beside its title, both waiting."""
    _run(fixture, f"insert into {_CHANGES} (library_id, track_id, field, state, current_value, proposed_value, sort_title)"
                  " select library_id, track_id, 'artist', 'review', 'old artist', 'new artist', sort_title"
                  f" from {_CHANGES} where field = 'title'")


def _artist(track):
    return {"track_id": track, "field": "artist", "current_value": "old artist", "proposed_value": "new artist"}


def test_live_one_loose_decision(watcher_repair_inventory, capsys):
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    tracks = _seed(watcher_repair_inventory, *["review"] * (COUNT + 1))
    _with_artists(watcher_repair_inventory)
    kept = _Kept()
    title, artist, undone = [], [], []
    try:
        edits = LooseTrackEdits(watcher_repair_inventory.config, connect=kept)
        both = dict(actor_account_id=None, now=NOW)
        for times, change in ((title, _picked), (artist, _artist)):
            for track in tracks:
                _timed(times, lambda: edits.decide(decision="approved", from_states=("pending",), picked=[change(track)],
                                                   **both), 1)
        for track in tracks:
            _timed(undone, lambda: edits.decide(decision="undone", from_states=("approved",), picked=[_picked(track)],
                                                **both), 1)
    finally:
        kept.close()
    _tell(capsys, ("loose, one title approved", _median(title[1:])), ("loose, one artist approved", _median(artist[1:])),
          ("loose, one title undone", _median(undone[1:])), ("loose, the first on a connection", title[0] * 1000))


def test_live_one_decision_in_an_untagged_folder(library, capsys):  # noqa: F811
    """One song's artist undone and done again: with it the album and artist of every song of the folder."""
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    row = library.changes("artist")[0]
    picked = [{key: row[key] for key in ("track_id", "field", "current_value", "proposed_value")}]
    kept = _Kept()
    undone, redone = [], []
    try:
        edits = LooseTrackEdits(library.fixture.config, connect=kept)
        for _time in range(41):
            _timed(undone, lambda: edits.decide(decision="undone", from_states=("applied",), picked=picked,
                                                actor_account_id=None, now=library.now), 2 * len(HARBOUR))
            assert library.folder()[2] == "undone"
            _timed(redone, lambda: edits.decide(decision="redo", from_states=("undone",), picked=picked,
                                                actor_account_id=None, now=library.now), 2 * len(HARBOUR))
    finally:
        kept.close()
    _tell(capsys, ("folder, one song undone", _median(undone[1:])), ("folder, one song redone", _median(redone[1:])))


def test_live_a_page_of_loose_decisions(watcher_repair_inventory, capsys):
    """The queue's page picked, and a batch of Approve all: a title and an artist of each track."""
    from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    pages, batches = 6, 5
    tracks = _seed(watcher_repair_inventory, *["review"] * (pages * PAGE + batches * TRACK_BATCH))
    _with_artists(watcher_repair_inventory)
    kept = _Kept()
    page = []
    try:
        edits = LooseTrackEdits(watcher_repair_inventory.config, connect=kept)
        for at in range(0, pages * PAGE, PAGE):
            picked = [change(track) for track in tracks[at:at + PAGE] for change in (_picked, _artist)]
            _timed(page, lambda: edits.decide(decision="approved", from_states=("pending",), picked=picked,
                                              actor_account_id=None, now=NOW), 2 * PAGE)
        runs = MusicBrainzCorrectionDecisionRuns(watcher_repair_inventory.config, connect=kept)
        assert runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW) is not None
        assert runs.decide_next(observed_at=NOW) == (True, 0, None)  # The albums first: there are none.
        batch = _batches(runs, NOW, whole=2 * TRACK_BATCH, total=2 * batches * TRACK_BATCH)
    finally:
        kept.close()
    _tell(capsys, ("loose, a page of 100 changes", _median(page[1:])), ("loose, a batch of Approve all", _median(batch)))


def test_live_album_decisions(monkeypatch, capsys):
    from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns

    singles, pages, batches = 61, 6, 5
    waiting = singles + (pages + batches) * PAGE
    setup_url, *_rest = _seed_albums(monkeypatch)
    _add_albums(setup_url, 1, waiting + 50, waiting=waiting)

    def row(number):
        return {"album_key": f"scale::{number}", "field": "edition", "disc_number": 0, "track_number": 0,
                "current_value": "", "proposed_value": "Deluxe"}

    kept = _Kept()
    one, undone, page = [], [], []
    try:
        runs = MusicBrainzCorrectionDecisionRuns({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=kept,
                                                 on_change=lambda _keys: None)
        both = dict(actor_account_id=None, observed_at=ALBUMS_NOW)
        for number in range(1, singles + 1):
            _timed(one, lambda: runs.decide(decision="approved", from_states=("pending",), rows=[row(number)], **both), 1)
        for number in range(1, singles + 1):
            _timed(undone, lambda: runs.decide(decision="undone", from_states=("approved",), rows=[row(number)], **both), 1)
        for at in range(singles + 1, singles + 1 + pages * PAGE, PAGE):
            rows = [row(number) for number in range(at, at + PAGE)]
            _timed(page, lambda: runs.decide(decision="approved", from_states=("pending",), rows=rows, **both), PAGE)
        assert runs.start(action="approve", sections=["review"], **both)["total_changes"] == batches * ALBUM_BATCH
        batch = _batches(runs, ALBUMS_NOW, whole=ALBUM_BATCH, total=batches * ALBUM_BATCH)
    finally:
        kept.close()
    _tell(capsys, ("album, one approved", _median(one[1:])), ("album, one undone", _median(undone[1:])),
          ("album, a page of 50", _median(page[1:])), ("album, a batch of Approve all", _median(batch)))


def test_live_a_loose_tracks_stored_match(watcher_repair_inventory, capsys):
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    tracks = _seeded(watcher_repair_inventory, *["review"] * (COUNT + 1))
    (owner,) = _run(watcher_repair_inventory, "select library_id from library.local_tracks where id = %s", (tracks[0],))
    kept = _Kept()
    rounds = []
    try:
        jobs = LooseTrackJobs(watcher_repair_inventory.config, connect=kept)
        for _round in range(2):
            taken = []
            for track in tracks:
                change = dict(zip(("field", "current_value", "proposed_value", "state"),
                                  _title(track, f"Harbour Glass {track}!")))
                started = time.perf_counter()
                jobs.store({"library_id": owner["library_id"], "track_id": track, "title": f"Harbuor Glass {track}",
                            "artist": "Copper Tide", "album": "", "year": "", "duration_seconds": 200},
                           {"state": "certain"}, [change], reason="matched", observed_at=DUE)
                taken.append(time.perf_counter() - started)
            rounds.append(taken)
    finally:
        kept.close()
    assert all(_kept(watcher_repair_inventory, track)["title"][0] == f"Harbour Glass {track}!" for track in tracks)
    _tell(capsys, ("background, a changed match saved", _median(rounds[0][1:])),
          ("background, the same match saved again", _median(rounds[1])))
