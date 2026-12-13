"""Bounded-interaction contracts for the library root overlap check (design 2026-12-08, section 6).

The check stats each configured root folder and its parents and stores what it found in one statement. It never
walks a root: the files under the roots do not change its work.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from music_app.services import library_root_overlaps
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_library_root_identity_overlap import _link

_REFRESH = "py:services/library_root_overlaps.py#refresh_root_overlaps"
_STARTUP = "py:__init__.py#create_asgi_app.<locals>.lifespan.<locals>.check_root_overlaps_after_start"


def _registered(interaction_id: str) -> dict[str, object]:
    entry = _checked_in_entries()[interaction_id]
    return {
        "interaction_id": interaction_id,
        "small": entry["cardinalities"]["small"],
        "large": entry["cardinalities"]["production"],
        "budgets": entry["budgets"],
        "growth": (entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    }


def _roots(tmp_path: Path, files: int) -> list[dict[str, object]]:
    """A root holding `files` audio files, a link onto it as a second root, and an unrelated third root."""
    base = tmp_path / str(files)
    music = base / "Music" / "Artist" / "Album"
    music.mkdir(parents=True)
    for index in range(files):
        (music / f"{index:05d}.mp3").write_bytes(b"")
    other = base / "Other"
    other.mkdir()
    return [
        {"id": "main", "path": str(base / "Music")},
        {"id": "mapped", "path": str(_link(base / "Mapped", base / "Music"))},
        {"id": "other", "path": str(other)},
    ]


@contextmanager
def _counted_database(monkeypatch, counts: OperationCounts):
    class Connection:
        def execute(self, _sql, _params=None):
            counts.count("sql_statements")
            return SimpleNamespace(fetchall=lambda: [])

        def commit(self):
            pass

    @contextmanager
    def connect():
        counts.count("pool_leases")
        yield Connection()

    with monkeypatch.context() as patch:
        patch.setattr(library_root_overlaps, "_connect_for", lambda _config, _connect: connect)
        yield


def test_the_root_overlap_check_stats_only_the_root_folders_however_many_files_they_hold(tmp_path, monkeypatch):
    def run(files: int) -> OperationCounts:
        roots = _roots(tmp_path, files)
        counts = OperationCounts()
        with _counted_database(monkeypatch, counts), count_filesystem_and_media(monkeypatch, counts):
            found = library_root_overlaps.refresh_root_overlaps({}, roots)
        assert [(item["root_id"], item["overlaps_root_id"]) for item in found] == [("mapped", "main")]
        return counts

    measure_scale_pair(run=run, **_registered(_REFRESH))


def test_the_startup_root_overlap_check_holds_the_overlapping_root_without_walking_any(tmp_path, monkeypatch):
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, library_reconciliation, library_roots, runtime_shutdown, state
    from tests.py.runtime_testing import stub_targeted_reconciliation_repository

    watched: list[list[str]] = []
    stub_targeted_reconciliation_repository(monkeypatch)
    monkeypatch.setattr(library_reconciliation, "WatchdogLibraryEventSource", lambda _roots: None)
    monkeypatch.setattr(library_reconciliation, "LibraryWatchService", lambda *_args: SimpleNamespace(
        start=lambda: True, stop=lambda *_a, **_k: True,
        replace_roots=lambda roots: watched.append([root["id"] for root in roots]) or True,
    ))
    monkeypatch.setattr(state, "hydrate_runtime_library_state_on_startup", lambda _runtime: True)
    monkeypatch.setattr(state, "ensure_runtime_relation_projection_ready", lambda _runtime: None)
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _runtime: True)

    def run(files: int) -> OperationCounts:
        roots = _roots(tmp_path, files)
        monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [dict(root) for root in roots])
        app = create_asgi_app()
        counts = OperationCounts()

        async def start():
            async with app.router.lifespan_context(app):
                app.state.root_overlap_check.join(30)
                watched.clear()
                with _counted_database(monkeypatch, counts), count_filesystem_and_media(monkeypatch, counts):
                    app.state.check_root_overlaps()

        asyncio.run(start())
        assert watched == [["main", "other"]], "the overlapping root is no longer watched"
        return counts

    measure_scale_pair(run=run, **_registered(_STARTUP))
