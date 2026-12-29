"""Evidence only, never merged: the folder's case fails with a deadlock when its songs are not held first."""
from __future__ import annotations

import psycopg
import pytest

from music_app.services import musicbrainz_untagged_folders_postgres as module
from tests.py import test_musicbrainz_untagged_folders_live as cases
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_untagged_folders_live import library  # noqa: F401


@pytest.mark.parametrize("work", ["store", "forget"])
def test_live_without_the_hold_one_side_is_aborted(library, work, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(module, "_HOLD_SONGS_SQL", "select %(id)s::bigint")
    with pytest.raises((psycopg.errors.DeadlockDetected, AssertionError)) as seen:
        cases.test_live_a_decision_that_meets_the_folders_background_work_ends_and_is_kept(library, work)
    with capsys.disabled():
        print(f"\n[folder-deadlock] {work}: {type(seen.value).__name__}: {str(seen.value)[:160]}", flush=True)
    assert "DeadlockDetected" in f"{type(seen.value).__name__} {seen.value}"
