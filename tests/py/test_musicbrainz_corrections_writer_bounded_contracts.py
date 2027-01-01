"""The MusicBrainz corrections writer: an album's write costs the same in any library (BI-07, BI-08).

One pass of the writer's task (the hourly check, then the run it starts) writes each album with approved
corrections through the real Edit Tags pipeline, reads the written fields back from the file, records the write
for its Undo and in Log History, and has the album compared again. The contract runs that pass over a library
of 20 and of 160,000 tracks and counts every repository call, row, file probe and open through stand-ins: the
same at both sizes for one album, and growing only with the albums to write. No database.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from datetime import timedelta
import os
from types import SimpleNamespace

import pytest

from music_app.routes import musicbrainz_corrections_writer_asgi as writer_module
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_library_route_bounded_contracts import (  # noqa: F401 (library_app is a fixture)
    _correction_library,
    _install_edit_tags_database,
    _registered,
    library_app,
)
from tests.py.test_musicbrainz_corrections_writer import NOW, SWITCHED_ON, Repository, Steps, Tries

pytestmark = pytest.mark.usefixtures("whole_alias_maps_bridge")

WRITER = "py:routes/musicbrainz_corrections_writer_asgi.py#MusicBrainzCorrectionsWriter._run_writer"
ACTOR = int(SWITCHED_ON["changed_by_account_id"])
WRITTEN_TITLE = "Lantern Song"


def _rows(result) -> int:
    """The rows a repository call returned: an album's rows and tracks, a page's albums, one settings row."""
    if isinstance(result, int):  # rows_to_write: the total
        return 1
    if isinstance(result, list):
        return len(result)
    if isinstance(result, dict):
        return len(result["rows"]) + len(result["tracks"]) if "rows" in result else 1
    return 0


class _CountedRepository(Repository):
    """The corrections repository of the writer's own tests; each call is one statement and counts its rows."""

    def __init__(self, albums, database):
        super().__init__(albums, settings=SWITCHED_ON, total=len(albums))
        self.database = database

    def refresh(self, *, album_ids):
        super().refresh(album_ids=album_ids)
        self.database.statement(written=len(album_ids))

    def save_sheet_catch_up(self, *, after, observed_at):
        self.database.statement(written=1)


def _counted_read(name):
    def read(self, **kwargs):
        result = getattr(Repository, name)(self, **kwargs)
        self.database.statement(read=_rows(result))
        return result

    return read


for _name in ("write_albums", "album_write", "auto_submit", "rows_to_write", "sheet_catch_up", "one_file_sheet_albums"):
    setattr(_CountedRepository, _name, _counted_read(_name))


class _NoLooseTracks:
    """No loose track is owed a title: the run's one keyed read of them finds none."""

    def due(self, **_page):
        return []


class _CountedTries(Tries):
    """The tries of a started write (0972): each call is one statement. Its start keeps one row an album and reads the
    first page of them."""

    def __init__(self, repository, database):
        super().__init__()
        self.repository, self.database = repository, database

    def start_all(self, *, limit, **started):
        _page, before = super().start_all(limit=limit, **started)
        page = Repository.write_albums(self.repository, after=None, limit=limit)
        self.database.statement(read=len(page), written=len(self.repository.albums))
        return page, before

    def done(self, done):
        self.database.statement(written=len(done))
        super().done(done)

    def due(self, *, done, **page):
        self.database.statement(written=len(done))
        self.left.append(dict(done))
        return super().due(done={}, **page)


class _CountedSteps(Steps):
    """The file steps: the check for renames a crash left half done is one statement."""

    def __init__(self, database):
        super().__init__()
        self.database = database

    def recover(self, **options):
        self.database.statement()
        return super().recover(**options)


def _undo_store(database):
    """Stands in for the connection the Undo records are written through: one statement each."""
    recorded = []

    @contextmanager
    def connect(_database_url):
        def execute(_sql, params):
            recorded.append(params)
            database.statement(read=1, written=1)
            return SimpleNamespace(fetchone=lambda: {"id": len(recorded)})

        yield SimpleNamespace(execute=execute)

    return connect, recorded


class _CountedRuns:
    """The write run's end (0976): its writes read, then its entry and its end in one statement."""

    def __init__(self, database):
        self.database, self.ended = database, []

    def end(self, run_id, *, now):
        self.database.statement(read=1)
        self.database.statement(written=1)
        self.ended.append(run_id)


def _approved_albums(database) -> dict[str, dict[str, object]]:
    """Each album of the library with one approved correction: its first track's title."""
    return {
        album_key: {
            "library_id": 1, "album_id": album_id, "album_title": album_key, "artist_name": "Fixture Band",
            "rows": [{"library_id": 1, "album_id": album_id, "field": "title", "disc_number": 1, "track_number": 1,
                      "current_value": database.entries[paths[0]]["title"], "proposed_value": WRITTEN_TITLE}],
            "tracks": [{"track_id": 100 * album_id + number, "path": path, "disc_number": 1, "track_number": number}
                       for number, path in enumerate(paths, start=1)],
        }
        for album_id, (album_key, paths) in enumerate(database.albums.items(), start=1)
    }


def _measure_writer(library_app, tmp_path, monkeypatch, track_count: int, albums_to_write: int) -> OperationCounts:
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services import edit_state, ignored_repairs, library_browse_postgres, storage_devices
    from music_app.services.metadata import read_editable_tag_values
    from music_app.services.storage_devices import volume_has_this_computers_clock

    monkeypatch.setattr(ignored_repairs, "load_ignored_repair_keys", lambda _config: set())
    # Whose clock a volume's files follow is looked up once a volume and kept for the process (one path resolve on
    # Windows): each size looks it up itself, or only the first size measured would count it.
    monkeypatch.setattr(storage_devices, "_OWN_CLOCK_VOLUMES", {})
    monkeypatch.setattr(api_wave_a_asgi_routes, "library_root_cache_identity", lambda _config: "contract-root")
    database, counts = _correction_library(
        library_app, tmp_path / f"musicbrainz-{track_count}-{albums_to_write}", track_count, albums_to_write)
    # A process asks once per volume whose clock its files' times come from, and that resolves a path: whichever test
    # is first would count it. An album's write resolves none.
    first_song = next(iter(database.albums.values()))[0]
    assert volume_has_this_computers_clock(first_song, os.stat(first_song).st_dev)
    # The real builder even when an earlier size of the same test counted it: each size counts its own calls.
    builder = edit_state.build_albums_from_file_cache
    real_builder = getattr(builder, "__wrapped__", builder)

    def counted_builder(*args, **kwargs):
        counts.builder_calls += 1
        return real_builder(*args, **kwargs)

    counted_builder.__wrapped__ = real_builder
    monkeypatch.setattr(edit_state, "build_albums_from_file_cache", counted_builder)
    _install_edit_tags_database(monkeypatch, database)
    monkeypatch.setattr(library_browse_postgres, "PostgresLibraryBrowseRepository", lambda _config: database)
    repository = _CountedRepository(_approved_albums(database), database)
    monkeypatch.setattr(writer_module, "_repository", lambda _config: repository)
    monkeypatch.setattr(writer_module, "_loose_edits", lambda _config: _NoLooseTracks())
    monkeypatch.setattr(writer_module, "_file_steps", lambda _config: _CountedSteps(database))
    tries = _CountedTries(repository, database)
    monkeypatch.setattr(writer_module, "_write_tries", lambda _config: tries)
    runs = _CountedRuns(database)
    monkeypatch.setattr(writer_module, "_write_runs", lambda _config: runs)
    connect, recorded = _undo_store(database)
    for name in ("record_tag_write", "record_write_rows"):
        real = getattr(writer_module, name)
        real = getattr(real, "__wrapped__", real)

        def through_stand_in(*args, _real=real, **kwargs):
            return _real(*args, connect=connect, **kwargs)

        through_stand_in.__wrapped__ = real
        monkeypatch.setattr(writer_module, name, through_stand_in)
    monkeypatch.setitem(library_app.state.config, "ALBUM_HAVEN_MB_FILE_WRITES_ENABLED", True)
    clock = {"now": NOW}
    writer = writer_module.MusicBrainzCorrectionsWriter(library_app, now=lambda: clock["now"])

    async def one_pass():
        assert await writer.auto_submit_if_due() is None  # Learns the next hour, before the measured pass.
        clock["now"] = NOW + timedelta(minutes=31)
        counts.sql_statements = counts.returned_rows = 0
        with count_filesystem_and_media(monkeypatch, counts):
            # The body of one turn of the writer's task.
            await writer.auto_submit_if_due()
            await writer.write_requested()

    asyncio.run(one_pass())
    progress = writer.progress()
    assert {key: progress[key] for key in ("origin", "written", "albums", "failed", "running")} == {
        "origin": "auto_submit", "written": albums_to_write, "albums": albums_to_write, "failed": 0, "running": False}
    first_tracks = [paths[0] for paths in database.albums.values()]
    assert sorted(database.persisted_paths, key=sorted) == sorted(({path} for path in first_tracks), key=sorted)
    # Written to the files themselves, and recorded for Undo: the tag write, then the rows it wrote.
    assert [read_editable_tag_values(path, {"title"})["title"] for path in first_tracks] == (
        [WRITTEN_TITLE] * albums_to_write)
    assert len(recorded) == 2 * albums_to_write
    # Each write is linked to its run inside the statement that records its rows.
    assert [json.loads(params["run_writes"])[0]["position"] for params in recorded if "run_writes" in params] == list(
        range(1, albums_to_write + 1))
    assert len(runs.ended) == int(albums_to_write > 1), "a run of one write has no entry of its own"
    # What was written goes off the tries with the read a minute later, so in no statement of this pass.
    assert tries.left == [] and len(writer._done) == albums_to_write
    assert sorted(repository.refreshed) == [[album_id] for album_id in range(1, albums_to_write + 1)]
    return counts


def _counters(counts: OperationCounts) -> dict[str, object]:
    return {name: value for name, value in vars(counts).items() if name != "by_thread"}


def test_musicbrainz_corrections_writer_contract_writes_one_album_alike_at_production_track_count(
    library_app, tmp_path, monkeypatch,  # noqa: F811
):
    """One pass writes one album's approved correction with the same work at 20 and 160,000 tracks: every
    counter equal.

    Measured in stand-in repository calls, not SQL: 22 at either size, 6 for the pass (the hourly setting and
    its row count, unfinished renames, the page of albums, the CUE sheet catch-up's two) and 16
    for the album (its rows, the Edit Tags save, its Undo records, Log History, its comparison).
    """
    measured = []

    def run(track_count):
        counts = _measure_writer(library_app, tmp_path, monkeypatch, track_count, 1)
        measured.append(counts)
        return counts

    measure_scale_pair(run=run, **_registered(WRITER))
    small, large = (_counters(counts) for counts in measured)
    # With the threads each counted operation ran on: a difference names where it came from.
    threads = [getattr(counts, "by_thread", {}) for counts in measured]
    assert small == large, f"an album's write grew with the library; by thread, small then large: {threads}"


@pytest.mark.parametrize("albums_to_write", [1, 4, 16])
def test_musicbrainz_corrections_writer_contract_grows_only_with_the_albums_to_write(
    library_app, tmp_path, monkeypatch, albums_to_write,  # noqa: F811
):
    counts = _measure_writer(library_app, tmp_path, monkeypatch, 2000, albums_to_write)
    # A run of more than one write ends with its own entry: two statements more, however many albums it wrote.
    assert counts.sql_statements == 6 + 16 * albums_to_write + (2 if albums_to_write > 1 else 0)
    assert counts.path_resolves == 0
    assert counts.membership_rows == 0


def _measure_idle_passes(library_app, tmp_path, monkeypatch, track_count: int) -> list[int]:
    """The statements of the writer's passes with nothing to write and no open file step: the first pass after a
    start (its retry of unfinished file steps is due, and the CUE sheet catch-up ends), one a minute later (no
    retry due), and one five minutes later (the retry due again)."""
    database, counts = _correction_library(library_app, tmp_path / f"idle-{track_count}", track_count, 1)
    repository = _CountedRepository({}, database)
    repository.settings = {**SWITCHED_ON, "auto_submit_bulks": False}
    steps = _CountedSteps(database)
    monkeypatch.setattr(writer_module, "_repository", lambda _config: repository)
    monkeypatch.setattr(writer_module, "_file_steps", lambda _config: steps)
    monkeypatch.setattr(writer_module, "_write_tries", lambda _config: _CountedTries(repository, database))
    monkeypatch.setitem(library_app.state.config, "ALBUM_HAVEN_MB_FILE_WRITES_ENABLED", True)
    clock = {"now": NOW}
    writer = writer_module.MusicBrainzCorrectionsWriter(library_app, now=lambda: clock["now"])
    measured = []

    async def passes():
        for minutes in (0, 1, 5):
            clock["now"] += timedelta(minutes=minutes)
            counts.sql_statements = 0
            await writer.auto_submit_if_due()
            await writer.write_requested()
            await writer._retry_writes_if_due()
            measured.append(counts.sql_statements)

    asyncio.run(passes())
    assert [event[0] for event in steps.events] == ["recover", "recover"]
    return measured


def test_musicbrainz_corrections_writer_contract_idle_retry_pass_costs_one_statement_at_any_library_size(
    library_app, tmp_path, monkeypatch,  # noqa: F811
):
    """With nothing to write and no open step, the retry of unfinished file steps adds one statement (the read of
    the open steps by their partial index) to the pass it is due in, at 20 and at 160,000 tracks alike."""
    small = _measure_idle_passes(library_app, tmp_path, monkeypatch, 20)
    large = _measure_idle_passes(library_app, tmp_path, monkeypatch, 160_000)
    assert small == large, "an idle pass grew with the library"
    start, between, retry = small
    assert retry - between == 1, "the retry is one statement"
    # One of each is the read of the failed writes that are due, by their index (0972).
    assert (start, between, retry) == (5, 2, 3)
