"""A large announcement through real Postgres NOTIFY: sent in one statement, heard by web's runner, applied
once and whole."""
from __future__ import annotations

import time

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401


def test_live_web_applies_a_watcher_pass_announcement_far_larger_than_one_notification(
        watcher_repair_inventory):  # noqa: F811
    from music_app.services.library_watch_worker import WATCH_COMMIT_ANNOUNCEMENT
    from music_app.worker import announce_to_web, build_runner, connection_factory

    config = watcher_repair_inventory.config
    # A whole-root pass: every album and file it touched, about 500 kB of announcement, with characters outside ASCII.
    fields = {
        "revision": 41,
        "affected_album_keys": [f"artist {index}::album {index}" for index in range(1500)],
        "active_track_paths": [f"/fixture-library/ärtist-{index}/album-{index}/{index:05}.flac" for index in range(6000)],
        "new_track_paths": [f"/fixture-library/added/album-{index:05} — track.mp3" for index in range(3000)],
        "paths_complete": True,
        "health": "healthy",
    }
    heard = []
    web = build_runner(config, mode="web", roles=(), announcements={WATCH_COMMIT_ANNOUNCEMENT: heard.append})
    web.start()
    try:
        deadline = time.monotonic() + 15
        while not web._listener.listening.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert web._listener.listening.is_set()

        with connection_factory(config)() as connection:
            announce_to_web(connection, WATCH_COMMIT_ANNOUNCEMENT, **fields)
            announce_to_web(connection, WATCH_COMMIT_ANNOUNCEMENT, revision=42)  # a small one right after it
            connection.commit()

        deadline = time.monotonic() + 30
        while len(heard) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        web.stop(timeout_seconds=15)

    assert heard == [
        {"kind": WATCH_COMMIT_ANNOUNCEMENT, **fields},
        {"kind": WATCH_COMMIT_ANNOUNCEMENT, "revision": 42},
    ]
