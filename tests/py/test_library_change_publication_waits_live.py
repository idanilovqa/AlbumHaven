"""Requests that write while a library change is being published, on a real database.

A catch-up of a whole root builds its albums inside the publication's transaction, after it locked the library's row
against new health warnings. A new cover reference or playback claim only names that row and must not wait for it.

Without the isolated database these tests fail rather than skip.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

import psycopg
import pytest

from music_app.services.library import build_albums_from_file_cache
from music_app.services.library_watch_health import (
    _UPSERT_LIBRARY_WATCH_HEALTH_SQL, guard_destructive_library_publication, guard_recovery_library_publication,
)
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
from tests.e2e.support import isolatedPostgres
from tests.py.test_full_rescan_relation_publication_diff import _ROOT_ID, isolated_library  # noqa: F401

_REFERENCE_SQL = """insert into library.cover_references (library_id, private_path, kind)
    select id, 'made up/cover.jpg', 'cover' from library.libraries where name = 'Local Library'"""
_CLAIM_SQL = """insert into app.playback_claims
      (account_id, library_id, client_id, client_surface, token_digest, expires_at, track)
    select owner_account_id, id, gen_random_uuid(), 'private_web', decode(repeat('00', 32), 'hex'),
      now() + interval '1 minute', '{}'::jsonb
    from library.libraries where name = 'Local Library'"""


def _outcome(setup_url: str, sql: str, params=None) -> str:
    """Whether the statement passes beside the open publication, or still waits for it after two seconds."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("set lock_timeout = '2s'")
        try:
            written = connection.execute(sql, params).rowcount
        except psycopg.errors.LockNotAvailable:
            return "waits"
        connection.commit()
        return f"wrote {written}"


@pytest.mark.parametrize("guard", [
    guard_destructive_library_publication,
    partial(guard_recovery_library_publication, detected_before="2026-01-01T00:00:00+00:00"),
], ids=["healthy root", "recovery"])
def test_a_reference_and_a_playback_claim_are_written_while_a_catch_up_builds_its_albums(isolated_library, guard):  # noqa: F811
    setup_url, build = isolated_library
    library = build(7)
    for _ in range(5):
        library.add_album()
    library.full_rescan()
    entries = library.file_cache()
    gone = min(entries)
    del entries[gone]
    Path(gone).unlink()
    now = datetime.now(timezone.utc) + timedelta(minutes=1)
    warning = {"root_id": _ROOT_ID, "state": "overflow", "detected_at_text": now.isoformat(),
               "observed_at_text": now.isoformat(), "observed_at": now, "event_id": "made-up-event"}
    outcomes: dict[str, str] = {}

    def build_albums(*args, **kwargs):
        if not outcomes:
            outcomes["reference"] = _outcome(setup_url, _REFERENCE_SQL)
            outcomes["claim"] = _outcome(setup_url, _CLAIM_SQL)
            outcomes["health warning"] = _outcome(setup_url, _UPSERT_LIBRARY_WATCH_HEALTH_SQL, warning)
        return build_albums_from_file_cache(*args, **kwargs)

    PostgresScanCacheAdapter(
        library.config, connect=isolatedPostgres._connect, build_albums=build_albums,
    ).persist_targeted_inventory_mutation(
        root_id=_ROOT_ID, active_file_entries=entries, deleted_paths=(gone,), publication_guard=guard,
    )
    assert outcomes == {"reference": "wrote 1", "claim": "wrote 1", "health warning": "waits"}
