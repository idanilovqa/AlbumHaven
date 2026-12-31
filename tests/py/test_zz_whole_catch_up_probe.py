"""Throwaway, never merged: a save that waits for a catch-up, main 0.12.240 against the chosen covers as
they were (78f285d47) and with one change to their proof. The rule was written before: catch-up-measurement-rule-3.txt."""
import os
import statistics
import threading
import time
from pathlib import Path

import psycopg
import pytest

from music_app.routes.api_cover_helpers import persist_cover_selection_for_tracks
from music_app.services import postgres_connections, save_tasks, scan_cache_persistence, targeted_library_reconciliation
from music_app.services.cover_workflow import cover_revision_for_path
from music_app.services.edit_tag_timings import collect_persistence_stages
from tests.e2e.support import isolatedPostgres
from tests.py import test_edits_always_save_postgres as tests_of_saves
from tests.py import (
    zz_before_scan_cache_persistence, zz_main_scan_cache_persistence, zz_main_targeted_library_reconciliation,
)
from tests.py.test_catch_up_publishes_only_changes_live import library  # noqa: F401
from tests.py.test_cover_delete_selection_postgres import _Logger
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

VERSIONS = {
    "main": (zz_main_scan_cache_persistence, zz_main_targeted_library_reconciliation),
    "before": (zz_before_scan_cache_persistence, targeted_library_reconciliation),
    "covers": (scan_cache_persistence, targeted_library_reconciliation),
}
SONGS, WITH_CHOICE = 10, 10
SLOW_ANSWER_SECONDS = 0.3
PARTS = ("reservation", "publication lock", "commit")


class Pass:
    """The root's catch-up as each version runs it, on connections of the app's own pool."""

    def __init__(self, library, monkeypatch):
        self.library, self.publications, self.on_publish = library, [], lambda: None
        self.reconcilers = {}
        for name, (persistence, reconciliation) in VERSIONS.items():
            adapter = persistence.PostgresScanCacheAdapter(library.fixture.config)
            monkeypatch.setattr(adapter, "persist_targeted_inventory_mutation", self._timed(
                adapter.persist_targeted_inventory_mutation))
            self.reconcilers[name] = reconciliation.TargetedLibraryReconciler(
                library.fixture.config, repository=adapter, root_definitions=library.fixture.roots,
                metadata_reader=library._read, wait=lambda _seconds: None, reservation_acquirer=library._reserve)

    def _timed(self, publish):
        def timed(**mutation):
            self.on_publish()
            started = time.perf_counter()
            try:
                return publish(**mutation)
            finally:
                self.publications.append((time.perf_counter() - started) * 1000)
        return timed

    def run(self, version, changed=None):
        """Milliseconds of the pass and of its publication."""
        library, title = self.library, f"Changed {time.perf_counter_ns()}"
        if changed:
            library.retag(changed, title=title)
        library.reconciler = self.reconcilers[version]
        self.publications.clear()
        started = time.perf_counter()
        library.catch_up()
        spent = (time.perf_counter() - started) * 1000
        assert bool(self.publications) == bool(changed), (version, self.publications)
        if changed:
            with isolatedPostgres._connect(library.fixture.setup_url) as connection:
                stored = connection.execute(
                    """select tracks.title from library.local_track_files files
                       join library.local_tracks tracks on tracks.id = files.track_id
                       where files.private_path = %s""", (changed,)).fetchone()
            assert stored["title"] == title
        return spent, sum(self.publications)


def _choose(library, songs, cover):
    persist_cover_selection_for_tracks(
        set(songs), cover_path=Path(cover), cover_revision=cover_revision_for_path(Path(cover)), explicit_selection=True,
        config=library.fixture.config, logger=_Logger())


def _library_of(library, albums):
    """Albums of ten songs; the first ten have a cover the user chose. Their songs, album by album."""
    songs = [[library.add(f"Artist {n // 10:03d}/Album {n:04d}/{m + 1:02d}.flac", artist=f"Artist {n // 10:03d}",
                          album=f"Album {n:04d}", track_number=m + 1) for m in range(SONGS)] for n in range(albums)]
    covers = [library.picture(str(Path(songs[n][0]).with_name("chosen.png").relative_to(library.root)))
              for n in range(WITH_CHOICE)]
    library.scan()
    for n, cover in enumerate(covers):
        _choose(library, songs[n], cover)
    library.catch_up()
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute("analyze library.local_albums, library.local_tracks, library.local_track_files")
        chosen = connection.execute("""select count(*) as n from library.local_albums
            where metadata ->> 'cover_selection_origin' = 'user' and cover_path is not null""").fetchone()["n"]
    assert chosen == WITH_CHOICE
    return songs, covers


def _report(capsys, label, unit, version, pairs):
    """``pairs``: (main, ``version``) of each turn."""
    more = [covers - main for main, covers in pairs]
    main = statistics.median(pair[0] for pair in pairs)
    low, _middle, high = statistics.quantiles(more, n=4)
    with capsys.disabled():
        print(f"\nPROBE {label} | {unit}: main {main:.1f}, {version} {statistics.median(pair[1] for pair in pairs):.1f} ms"
              f" | difference {statistics.median(more):+.1f} ms, quarters {low:+.1f} to {high:+.1f}"
              f" | slower in {sum(value > 0 for value in more)} of {len(pairs)}"
              f" | highest main {max(pair[0] for pair in pairs):.1f}, {version} {max(pair[1] for pair in pairs):.1f}")


def _in_turns(rounds, once):
    """Every version once in each turn, the first one changing; the first three turns warm up."""
    names, turns = list(VERSIONS), []
    for turn in range(rounds + 3):
        first = turn % len(names)
        found = {version: once(version, turn) for version in names[first:] + names[:first]}
        if turn > 2:
            turns.append(found)
    return turns


def _time_the_saves_waits(monkeypatch):
    """Where a save's thread spends its time: a dict of PARTS in milliseconds, once the thread has set it."""
    timed = threading.local()

    def part_of(owner, name, part_for):
        step = getattr(owner, name)

        def measured(*args, **options):
            parts, part = getattr(timed, "parts", None), part_for(args)
            if parts is None or part is None:
                return step(*args, **options)
            started = time.perf_counter()
            try:
                return step(*args, **options)
            finally:
                parts[part] += (time.perf_counter() - started) * 1000
        monkeypatch.setattr(owner, name, measured)

    part_of(save_tasks, "acquire_structural_tag_edit_reservation", lambda _args: "reservation")
    part_of(psycopg.Cursor, "execute", lambda args: "publication lock" if (
        "pg_advisory_xact_lock" in str(args[1]) and "album-haven:local-inventory-publication" in str(args[1])) else None)
    part_of(psycopg.Connection, "commit", lambda _args: "commit")
    return timed


@pytest.fixture(autouse=True)
def own_pools(monkeypatch):
    tests_of_saves._hold_background_owners(monkeypatch)
    yield
    postgres_connections.close_pools()


@pytest.mark.parametrize(("kind", "disk", "pairs"), [
    ("tag save", "fast", 60), ("cover save", "fast", 60)])
def test_a_save_that_waits(library, monkeypatch, capsys, kind, disk, pairs):  # noqa: F811
    """A cover save of another album, begun up to 60 ms after the publication: the case the rule decides on. A cover
    save takes no reservation, so a tag save of another song of the changed album is reported beside it.
    ``slow``: the disk's first answer about the changed album's chosen cover takes 0.3 s once the publication has begun."""
    songs, covers = _library_of(library, 30)
    passes, saved_songs = Pass(library, monkeypatch), songs[20]
    pictures = [library.picture(str(Path(saved_songs[0]).with_name(f"pick{n}.png").relative_to(library.root)), color)
                for n, color in enumerate(("blue", "green"))]
    _choose(library, saved_songs, pictures[0])
    library.catch_up()
    waits, guard, real_stat, real_is_file = set(), threading.Lock(), os.stat, Path.is_file
    again = dict.fromkeys(VERSIONS, 0)

    def answer_slowly(path):
        if waits:
            asked = str(path) if isinstance(path, (str, Path)) else ""
            with guard:
                slow = asked in waits
                waits.discard(asked)
            if slow:
                time.sleep(SLOW_ANSWER_SECONDS)

    def slow_stat(path, *args, **options):
        answer_slowly(path)
        return real_stat(path, *args, **options)

    def slow_is_file(path, *args, **options):
        answer_slowly(path)
        return real_is_file(path, *args, **options)

    if disk == "slow":
        monkeypatch.setattr(os, "stat", slow_stat)
        monkeypatch.setattr(Path, "is_file", slow_is_file)
    count, timed = iter(range(10_000)), _time_the_saves_waits(monkeypatch)

    def once(version, turn):
        number, result = next(count), dict.fromkeys(PARTS, 0.0)
        album, song = number % WITH_CHOICE, number // WITH_CHOICE % SONGS

        def save():
            time.sleep(turn % 4 * 0.02)
            timed.parts, started = result, time.perf_counter()
            try:
                if kind == "tag save":
                    library.save_title(songs[album][(song + 1) % SONGS], f"Saved {number}")
                else:
                    _choose(library, saved_songs, pictures[number % 2])
                result["ms"] = (time.perf_counter() - started) * 1000
            except Exception as error:  # reported by the pass's own thread
                result["error"] = error

        saver = threading.Thread(target=save)

        def begin():
            if saver.ident:  # the save came in between and the pass publishes again
                again[version] += 1
                return
            if disk == "slow":
                waits.add(covers[album])
            saver.start()

        passes.on_publish = begin
        with collect_persistence_stages() as steps:
            spent, publication = passes.run(version, songs[album][song])
        saver.join(60)
        assert "error" not in result, result
        assert not waits, "the disk was never asked about the chosen cover"
        return {"the save": result["ms"], "whole pass": spent, "publication": publication,
                **{part: result[part] for part in PARTS}, "steps": steps}

    turns, label = _in_turns(pairs, once), f"a {kind} waiting, {disk} disk"
    for version in ("before", "covers"):
        for unit in ("the save", *PARTS, "publication", "whole pass"):
            _report(capsys, label, unit, version, [(turn["main"][unit], turn[version][unit]) for turn in turns])
        # The publication's own steps, where the two versions differ or the cover proof runs.
        for step in sorted({step for turn in turns for found in turn.values() for step in found["steps"]}):
            of_step = [(turn["main"]["steps"].get(step, 0.0), turn[version]["steps"].get(step, 0.0)) for turn in turns]
            if "user_covers" in step or abs(statistics.median(more - main for main, more in of_step)) >= 0.5:
                _report(capsys, label, f"step {step}", version, of_step)
    with capsys.disabled():
        print(f"PROBE a {kind} waiting, {disk} disk | passes that published again: {again}")
