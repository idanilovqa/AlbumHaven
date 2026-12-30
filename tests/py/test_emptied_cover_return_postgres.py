"""The one-time look for covers an earlier version emptied although the user had chosen them.

Real database, generated images, made-up albums. The emptied state is written as that version left it: no cover
path, the user's origin and the bytes' revision kept, no trace of where the file was.
"""
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import time

import pytest

from music_app.services import emptied_cover_return
from music_app.services.chosen_cover_files import file_stamp
from music_app.services.emptied_cover_return import (
    BATCH_SIZE, FIRST_WAIT_SECONDS, PASSES_PER_START, RETRY_SECONDS, SCAN_WAIT_SECONDS, EmptiedCoverReturn,
)
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import (
    CountingConnection, LeaseTracker, OperationCounts, largest_reads, measure_scale_pair,
)
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg, _sha

EDGE = 600
CHOSEN = _jpeg("chosen", EDGE)
OTHER = _jpeg("newer", 1200)


def _album(fixture, title="Emptied Album"):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select id, cover_path, metadata from library.local_albums where title = %s", (title,),
        ).fetchone()


def _write(fixture, title, cover_path, fields, *, without=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.local_albums set cover_path = %s, metadata = (metadata - %s::text[]) || %s::jsonb"
            " where title = %s", (cover_path, list(without), json.dumps(fields), title),
        )


def _empty(fixture, title="Emptied Album", *, ordered_at=None):
    fields = {"cover_selection_origin": "user", "cover_selection_provenance": "explicit", "cover_revision": _sha(CHOSEN)}
    if ordered_at is not None:
        fields.update(selected_covers=[{"selection_id": "first", "kind": "local", "path": str(ordered_at)}],
                      selected_covers_revision=1)
    _write(fixture, title, None, fields, without=("local_cover_width", "local_cover_height", "emptied_cover_looked_for_at"))


def _look(fixture, *, scanning=False):
    return EmptiedCoverReturn(fixture.config, scan_running=lambda: scanning).step()


class _Waits:
    """Stands in for the pass's stop event: notes each wait and never sleeps or stops."""

    def __init__(self):
        self.seconds = []

    def is_set(self):
        return False

    def wait(self, seconds):
        self.seconds.append(seconds)
        assert len(self.seconds) <= PASSES_PER_START + 1, "the look goes on for ever"
        return False


def _whole_start(fixture, monkeypatch, caplog):
    """Everything one start of the app does: its waits, the looks at an album, and its log lines."""
    looks, real = [], emptied_cover_return.find_chosen_file
    with monkeypatch.context() as patch:
        patch.setattr(emptied_cover_return, "find_chosen_file",
                      lambda *args, **options: looks.append(args) or real(*args, **options))
        owner = EmptiedCoverReturn(fixture.config, scan_running=lambda: False, logger=logging.getLogger("emptied-covers"))
        owner._stop = _Waits()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="emptied-covers"):
            owner._run()
    return owner._stop.seconds, len(looks), [record.getMessage() for record in caplog.records
                                             if record.name == "emptied-covers"]


@pytest.fixture
def emptied(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    song = fixture.entry("Owner/Kept/01.flac", album="Emptied Album")
    folder = Path(song["path"]).parent
    (folder / "cover.jpg").write_bytes(OTHER)
    fixture.seed(song)
    _empty(fixture)
    return fixture, folder


@pytest.mark.parametrize("choice", ["older_choice", "ordered_save"])
def test_live_the_file_with_the_chosen_bytes_is_shown_again(emptied, monkeypatch, choice):
    fixture, folder = emptied
    if choice == "ordered_save":
        _empty(fixture, ordered_at=folder / "old name.jpg")
    chosen = folder / "renamed since.jpg"
    chosen.write_bytes(CHOSEN)

    assert _look(fixture) is None, "the look did not finish"

    album = _album(fixture)
    assert album["cover_path"] == str(chosen)
    assert album["metadata"]["cover_selection_origin"] == "user"
    assert album["metadata"]["cover_revision"] == _sha(CHOSEN)
    assert (album["metadata"]["local_cover_width"], album["metadata"]["local_cover_height"]) == (EDGE, EDGE)
    if choice == "ordered_save":
        assert [cover["path"] for cover in album["metadata"]["selected_covers"]] == [str(chosen)]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        entry = connection.execute(
            "select metadata #>> '{scan_cache,file_entry,cover_path}' as cover_path from library.local_track_files",
        ).fetchone()
    assert entry["cover_path"] == str(chosen), "the songs still show no cover"

    # Done for good: a later start neither lists a folder nor reads an image.
    monkeypatch.setattr(emptied_cover_return, "find_chosen_file", None)
    _empty(fixture)
    assert _look(fixture) is None
    assert _album(fixture)["cover_path"] is None


def test_live_a_disc_folders_album_is_searched_beside_and_in_its_discs(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    beside = fixture.entry("Owner/Beside/CD1/01.flac", album="Beside Album")
    inside = fixture.entry("Owner/Inside/CD2/01.flac", album="Inside Album")
    fixture.seed(beside, inside)
    covers = {"Beside Album": Path(beside["path"]).parents[1] / "front.jpg",
              "Inside Album": Path(inside["path"]).parent / "front.jpg"}
    for title, cover in covers.items():
        cover.write_bytes(CHOSEN)
        _empty(fixture, title)

    assert _look(fixture) is None
    assert {title: _album(fixture, title)["cover_path"] for title in covers} == {
        title: str(cover) for title, cover in covers.items()}


def test_live_nothing_found_changes_nothing_and_is_not_looked_for_again(emptied):
    fixture, folder = emptied
    (folder / "Scans").mkdir()
    (folder / "Scans" / "chosen.jpg").write_bytes(CHOSEN)  # not the album's own folder
    (folder.parent / "chosen.jpg").write_bytes(CHOSEN)
    before = _album(fixture)

    assert _look(fixture) is None

    after = _album(fixture)
    assert after["cover_path"] is None
    assert after["metadata"].pop("emptied_cover_looked_for_at")
    assert after["metadata"] == before["metadata"]
    (folder / "chosen.jpg").write_bytes(CHOSEN)
    assert _look(fixture) is None
    assert _album(fixture)["cover_path"] is None, "the album was looked at twice"


@pytest.mark.parametrize("disk", ["refuses", "lists_empty", "image_unreadable"])
def test_live_a_folder_that_does_not_answer_is_tried_again(emptied, monkeypatch, disk):
    fixture, folder = emptied
    chosen = folder / "chosen.jpg"
    chosen.write_bytes(CHOSEN)
    other = fixture.entry("Owner/Second/01.flac", album="Second Album")
    fixture.seed(fixture.entry("Owner/Kept/01.flac", album="Emptied Album"), other)
    _empty(fixture)
    _empty(fixture, "Second Album")
    second_cover = Path(other["path"]).parent / "chosen.jpg"
    second_cover.write_bytes(CHOSEN)

    with monkeypatch.context() as patch:
        if disk == "image_unreadable":
            from music_app.services import cover_workflow
            real_revision = cover_workflow.cover_revision_and_stamp

            def revision(path):
                if Path(path) == chosen:
                    raise PermissionError("refused")
                return real_revision(path)

            patch.setattr(cover_workflow, "cover_revision_and_stamp", revision)
        else:
            real_listdir = os.listdir

            def listdir(path="."):
                if Path(path) == folder:
                    if disk == "refuses":
                        raise PermissionError("refused")
                    return []
                return real_listdir(path)

            patch.setattr(os, "listdir", listdir)
        assert _look(fixture) == RETRY_SECONDS
        album = _album(fixture)
        assert album["cover_path"] is None
        assert "emptied_cover_looked_for_at" not in album["metadata"], "a silent folder counted as looked at"
        assert _album(fixture, "Second Album")["cover_path"] == str(second_cover), "one silent folder held up the rest"

    assert _look(fixture) is None
    assert _album(fixture)["cover_path"] == str(chosen)


@pytest.mark.parametrize("found", [True, False])
@pytest.mark.parametrize("decision", ["another_cover", "remote_cover", "given_up"])
def test_live_a_decision_made_during_the_look_wins(emptied, monkeypatch, decision, found):
    fixture, folder = emptied
    chosen, other = folder / "chosen.jpg", folder / "cover.jpg"
    chosen.write_bytes(CHOSEN)
    decided = {}

    def decide_meanwhile(*_args, **_kwargs):
        if decision == "another_cover":
            _write(fixture, "Emptied Album", str(other), {"cover_revision": _sha(OTHER)})
        elif decision == "remote_cover":
            _write(fixture, "Emptied Album", None,
                   {"cover_revision": None, "remote_cover_url": "https://images.example/cover.jpg"})
        else:
            _write(fixture, "Emptied Album", None, {}, without=("cover_revision", "cover_selection_origin"))
        decided.update(_album(fixture))
        return ((chosen, file_stamp(chosen)) if found else None), True

    monkeypatch.setattr(emptied_cover_return, "find_chosen_file", decide_meanwhile)
    assert _look(fixture) is None
    assert decided and _album(fixture) == decided, "the user's newer decision was changed"


def test_live_a_picture_changed_after_the_look_is_not_shown(emptied, monkeypatch):
    fixture, folder = emptied
    chosen = folder / "chosen.jpg"
    chosen.write_bytes(CHOSEN)
    before, find = _album(fixture), emptied_cover_return.find_chosen_file

    def changed_meanwhile(*args, **options):
        found = find(*args, **options)
        chosen.write_bytes(OTHER)
        return found

    monkeypatch.setattr(emptied_cover_return, "find_chosen_file", changed_meanwhile)
    assert _look(fixture) is None
    assert _album(fixture) == before, "a picture the user did not choose is shown"


def test_live_other_albums_are_never_looked_at(emptied, monkeypatch):
    """An automatic choice, a cover that is shown and one this version found gone each have their own rule."""
    fixture, folder = emptied
    states = [
        (None, {"cover_selection_origin": "automatic"}),
        (str(folder / "cover.jpg"), {"cover_revision": _sha(OTHER)}),
        (None, {"absent_cover": {"path": str(folder / "chosen.jpg"), "cover_revision": _sha(CHOSEN)}}),
    ]
    monkeypatch.setattr(emptied_cover_return, "find_chosen_file", None)
    for cover_path, fields in states:
        _empty(fixture)
        _write(fixture, "Emptied Album", cover_path, fields)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("update library.libraries set metadata = metadata - 'emptied_covers_looked_for_at'")
        before = _album(fixture)
        assert _look(fixture) is None
        assert _album(fixture) == before


@pytest.mark.parametrize("cleared", ["single_cover", "ordered_selection", "no_recorded_bytes"])
def test_live_a_cover_cleared_on_purpose_is_not_brought_back(emptied, cleared):
    """Cleared before the look, through the app's own writes; the picture is still in the album's folder. A choice
    without recorded bytes proves nothing and is left alone too."""
    from music_app.routes.api_cover_helpers import persist_cover_selection_for_tracks
    from music_app.services.ordered_cover_selection import primary_projection
    from music_app.services.scan_cache_persistence import _jsonb, _persist_ordered_cover_selection_sql

    fixture, folder = emptied
    chosen = folder / "chosen.jpg"
    chosen.write_bytes(CHOSEN)
    if cleared == "single_cover":
        persist_cover_selection_for_tracks(
            {str(folder / "01.flac")}, None, config=fixture.config, cover_selection_origin=None, clear_selection=True)
    elif cleared == "ordered_selection":
        _empty(fixture, ordered_at=chosen)
        path, projection = primary_projection([])
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute(_persist_ordered_cover_selection_sql(), {
                "album_id": _album(fixture)["id"], "expected_revision": 1, "cover_path": path, "by_user": True,
                "metadata": _jsonb({**projection, "selected_covers": [], "selected_covers_revision": 2}),
            }).fetchone()
    else:
        _write(fixture, "Emptied Album", None, {}, without=("cover_revision",))
    before = _album(fixture)

    assert _look(fixture) is None
    assert _album(fixture) == before


def test_live_a_folder_that_stays_silent_is_asked_for_a_day_and_at_the_next_start(emptied, monkeypatch, caplog):
    fixture, folder = emptied
    chosen = folder / "chosen.jpg"
    chosen.write_bytes(CHOSEN)
    away = folder.with_name("Away")
    folder.rename(away)

    waits, looks, lines = _whole_start(fixture, monkeypatch, caplog)
    assert waits == [FIRST_WAIT_SECONDS] + [RETRY_SECONDS] * 24
    assert looks == PASSES_PER_START == 25
    assert lines == ["The look for emptied covers ended: 0 albums looked at, 0 brought back, 0 left alone, 1 not answering"]

    away.rename(folder)
    waits, looks, lines = _whole_start(fixture, monkeypatch, caplog)
    assert (waits, looks) == ([FIRST_WAIT_SECONDS], 1)
    assert lines == ["The look for emptied covers ended: 1 albums looked at, 1 brought back, 0 left alone, 0 not answering"]
    assert _album(fixture)["cover_path"] == str(chosen)

    assert _whole_start(fixture, monkeypatch, caplog) == ([FIRST_WAIT_SECONDS], 0, []), "a finished look ran again"


def test_live_an_album_without_song_files_keeps_no_pass_going(emptied, monkeypatch, caplog):
    fixture, folder = emptied
    chosen = folder / "chosen.jpg"
    chosen.write_bytes(CHOSEN)

    def song_files_are(stale):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(
                "update library.local_track_files"
                " set metadata = jsonb_set(metadata, '{scan_cache,stale}', to_jsonb(%s::boolean))", (stale,))
            stored = connection.execute("select distinct scan_cache_stale as stale from library.local_track_files").fetchall()
        assert [row["stale"] for row in stored] == [stale]

    song_files_are(True)
    before = _album(fixture)
    waits, looks, lines = _whole_start(fixture, monkeypatch, caplog)
    assert (waits, looks) == ([FIRST_WAIT_SECONDS], 0)
    assert lines == ["The look for emptied covers ended: 0 albums looked at, 0 brought back, 0 left alone, 0 not answering"]
    assert _album(fixture) == before, "an album that could not be looked at was marked"

    song_files_are(False)
    waits, looks, _lines = _whole_start(fixture, monkeypatch, caplog)
    assert (waits, looks) == ([FIRST_WAIT_SECONDS], 1)
    assert _album(fixture)["cover_path"] == str(chosen)


def test_live_the_look_waits_while_a_scan_runs(emptied):
    fixture, folder = emptied
    (folder / "chosen.jpg").write_bytes(CHOSEN)
    before = _album(fixture)
    assert _look(fixture, scanning=True) == SCAN_WAIT_SECONDS
    assert _album(fixture) == before


def test_the_look_lets_requests_go_first_before_each_pass_batch_and_album(monkeypatch):
    """No connection is held while it waits."""
    events, held = [], []
    batches = [[{"id": 1}, {"id": 2}], [{"id": 3}]]

    class Connection:
        def execute(self, sql, _params=None):
            kind = {emptied_cover_return._LIBRARY_SQL: "pass", emptied_cover_return._ALBUMS_SQL: "batch"}.get(sql, "end")
            events.append(kind)
            self.rows = batches.pop(0) if kind == "batch" else [{"id": 7, "completed": False}]
            return self

        def fetchone(self):
            return self.rows[0]

        def fetchall(self):
            return self.rows

        def commit(self):
            pass

    @contextmanager
    def connection():
        held.append(1)
        yield Connection()
        held.pop()

    def wait(stop):
        assert not held and stop is owner._stop
        events.append("wait")

    owner = EmptiedCoverReturn({}, scan_running=lambda: False)
    monkeypatch.setattr(emptied_cover_return, "BATCH_SIZE", 2)
    monkeypatch.setattr(emptied_cover_return.foreground_requests, "wait_between_requests", wait)
    monkeypatch.setattr(owner, "_connection", connection)
    monkeypatch.setattr(owner, "_look", lambda album: events.append(album["id"]) or (None, False))
    assert owner.step() == RETRY_SECONDS
    assert events == ["wait", "pass", "wait", "batch", "wait", 1, "wait", 2, "wait", "batch", "wait", 3, "end"]


def _emptied_library(fixture, albums, emptied):
    """A library of this size whose last albums lost their chosen cover; the picture still lies beside every
    second one of them, another picture beside the rest."""
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    titles = [f"Album {index:04d}" for index in range(albums)]
    songs = [fixture.entry(f"Artist {title}/{title}/01.flac", artist=f"Artist {title}", album=title) for title in titles]
    fixture.seed(*songs)
    for index, (title, song) in enumerate(list(zip(titles, songs))[-emptied:]):
        (Path(song["path"]).parent / "front.jpg").write_bytes(OTHER if index % 2 else CHOSEN)
        _empty(fixture, title)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.libraries set metadata = metadata - 'emptied_covers_looked_for_at'")
        connection.execute("analyze library.local_albums")
    return titles[-emptied:]


def _counted_start(fixture, monkeypatch, *, scan_rows=False):
    """One whole start of the look, on real rows and files, with its statements, leases and disk work counted."""
    from music_app.services import cover_workflow, covers, gallery_projection_postgres, postgres_connections

    counts = OperationCounts()
    tracker = LeaseTracker(counts, time.perf_counter)
    leased = postgres_connections.leased_connection

    @contextmanager
    def counted_lease(database_url, **options):
        with tracker.lease(), leased(database_url, **options) as connection:
            yield CountingConnection(connection, counts, scan_rows=scan_rows)

    def disk(function):
        def call(*args, **kwargs):
            tracker.blocking_io()
            return function(*args, **kwargs)
        return call

    with monkeypatch.context() as patch:
        patch.setattr(postgres_connections, "leased_connection", counted_lease)
        for owner, name in ((os, "listdir"), (cover_workflow, "cover_revision_and_stamp"), (covers, "image_dimensions")):
            patch.setattr(owner, name, disk(getattr(owner, name)))
        # The drain it wakes is one shared worker with a contract of its own.
        patch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain",
                      lambda _config: counts.count("worker_wakes"))
        owner = EmptiedCoverReturn(fixture.config, scan_running=lambda: False)
        owner._stop = _Waits()
        with count_filesystem_and_media(monkeypatch, counts):
            owner._run()
    assert owner._stop.seconds == [FIRST_WAIT_SECONDS]
    return counts


def test_live_the_look_costs_what_its_emptied_albums_cost_at_any_library_size(watcher_repair_inventory, monkeypatch):
    fixture, emptied = watcher_repair_inventory, 4

    def run(albums):
        titles = _emptied_library(fixture, albums, emptied)
        counts = _counted_start(fixture, monkeypatch, scan_rows=True)
        assert [bool(_album(fixture, title)["cover_path"]) for title in titles] == [True, False] * (emptied // 2)
        print(f"CR {emptied} emptied albums of {albums}: {counts.scanned_rows} rows read, "
              f"{counts.sql_statements} statements, {counts.pool_leases} leases, {counts.open_calls} files opened, "
              f"{counts.filesystem_enumerations} folders listed; {largest_reads(counts)}")
        later = _counted_start(fixture, monkeypatch)
        assert (later.sql_statements, later.pool_leases, later.filesystem_enumerations, later.open_calls) == (1, 1, 0, 0), (
            "a finished look works again at the next start")
        return counts

    measure_scale_pair(
        interaction_id="py:services/emptied_cover_return.py#EmptiedCoverReturn._run",
        small=200,
        large=1_000,
        run=run,
        # Four albums in one batch, two brought back: a listing and a picture read each; of the two shown the
        # size, and their date once more under the lock. A connection for the library, the batch's read, its writes
        # and the completion, one at a time.
        # The 500 rows bound the large library. In the small one the planner may read a table of a few pages whole,
        # which is cheaper and costs more rows than the large one's reads by key: no row limit applies there, and
        # small_reads_by_key proves instead that every such read can go by key.
        budgets={"filesystem_enumerations": 4, "open_calls": 6, "stat_calls": 4, "pool_leases": 4,
                 "leases_held_across_io": 0, "sql_statements": 14, "worker_wakes": 1, "scanned_rows": 500},
        growth=("sql_statements", 0),
        small_reads_by_key=True,  # the planner may read a small library's few-page tables whole
    )


def test_live_each_batch_takes_two_connections_and_none_waits_for_the_disk(
    watcher_repair_inventory, monkeypatch,
):
    fixture = watcher_repair_inventory
    measured = {}
    for emptied in (10, BATCH_SIZE + 10):
        _emptied_library(fixture, emptied, emptied)
        counts = measured[emptied] = _counted_start(fixture, monkeypatch)
        batches = emptied // BATCH_SIZE + 1
        assert counts.pool_leases == 2 + 2 * batches
        assert counts.filesystem_enumerations == emptied
        assert counts.open_calls == emptied + emptied // 2
        assert counts.leases_held_across_io == 0
    few, many = measured.values()
    assert many.sql_statements - few.sql_statements == BATCH_SIZE // 2 * 5 + 2
