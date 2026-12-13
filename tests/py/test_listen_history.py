from __future__ import annotations

import pytest

from music_app.services.listen_history import (
    append_listen_history_entry,
    build_listen_history_status_counts,
    load_listen_history,
    load_pending_scrobble_entries,
    save_listen_history,
    update_listen_history_entry,
)
from music_app.services import listen_history
from music_app.services.listen_history_postgres import PendingListenEntry


@pytest.fixture
def fake_listen_history_adapter(monkeypatch):
    stored: list[dict[str, object]] = []

    class PostgresSelection:
        effective_backend = "postgres"

    class FakeListenHistoryAdapter:
        def __init__(self, _config):
            pass

        def load_items(self):
            return [dict(item) for item in stored]

        def save_items(self, items):
            stored[:] = [dict(item) for item in items]

        def load_pending_entries(self, *, limit, eligible=None, connection=None, include_unverified=False):
            entries = [PendingListenEntry(dict(item), account_id=7, library_id=9, row_id=index + 1)
                       for index, item in enumerate(stored)
                       if listen_history.is_pending_scrobble_entry(item)]
            return entries[:max(1, int(limit))]

    monkeypatch.setattr(
        listen_history,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: PostgresSelection(),
    )
    monkeypatch.setattr(listen_history, "PostgresListenHistoryAdapter", FakeListenHistoryAdapter)
    return stored


def test_listen_history_runtime_rejects_non_postgres_selection(tmp_path, monkeypatch):
    config = {"DATA_DIR": tmp_path}

    class FileSelection:
        effective_backend = "file"

    monkeypatch.setattr(
        listen_history,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: FileSelection(),
    )

    with pytest.raises(ValueError, match="Postgres-only"):
        load_listen_history(config)

    with pytest.raises(ValueError, match="Postgres-only"):
        save_listen_history(config, [])


def test_append_listen_history_entry_adds_identity_and_preserves_shape(
    tmp_path,
    fake_listen_history_adapter,
):
    config = {"DATA_DIR": tmp_path}
    entry = {
        "track_ref": "C:/Music/song.mp3",
        "segments": [{"start": 0, "end": 12}],
        "scrobble_eligible": True,
        "scrobbled": False,
        "source_provenance": {"kind": "local_playback"},
    }

    saved = append_listen_history_entry(config, entry)

    assert saved["id"]
    assert saved["recorded_at"]
    assert saved["segments"] == [{"start": 0, "end": 12}]
    assert saved["scrobble_eligible"] is True
    assert saved["scrobbled"] is False
    assert saved["source_provenance"] == {"kind": "local_playback"}


def test_update_listen_history_entry_and_pending_scrobble_filter(
    tmp_path,
    fake_listen_history_adapter,
):
    config = {"DATA_DIR": tmp_path}
    first = append_listen_history_entry(
        config,
        {"track_ref": "first", "scrobble_eligible": True, "scrobbled": False},
    )
    append_listen_history_entry(
        config,
        {"track_ref": "second", "scrobble_eligible": True, "scrobbled": True},
    )
    append_listen_history_entry(
        config,
        {"track_ref": "third", "scrobble_eligible": False, "scrobbled": False},
    )

    updated = update_listen_history_entry(
        config,
        str(first["id"]),
        {"scrobble_retry_count": 2},
    )

    assert updated is not None
    assert updated["scrobble_retry_count"] == 2
    assert update_listen_history_entry(config, "", {"x": 1}) is None
    assert [item.entry["track_ref"] for item in load_pending_scrobble_entries(config)] == [
        "first"
    ]
    assert load_pending_scrobble_entries(config, limit=0)[0].entry["track_ref"] == "first"


def test_build_listen_history_status_counts_uses_one_history_snapshot(monkeypatch):
    config = {"DATA_DIR": "unused"}
    load_calls: list[object] = []

    def fake_load_listen_history(received_config):
        load_calls.append(received_config)
        return [
            {"scrobble_eligible": True, "scrobbled": True},
            {"scrobble_eligible": True, "scrobbled": False},
            {"scrobble_eligible": False, "scrobbled": False},
        ]

    monkeypatch.setattr(listen_history, "load_listen_history", fake_load_listen_history)

    counts = build_listen_history_status_counts(config)

    assert load_calls == [config]
    assert counts == {"listen_history_count": 1, "pending_scrobble_count": 1, "too_old_scrobble_count": 0}


def test_selected_postgres_listen_history_append_update_pending_leaves_stale_json_untouched(
    tmp_path,
    monkeypatch,
):
    config = {
        "DATA_DIR": tmp_path,
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"listen_history": "postgres"},
    }
    history_path = tmp_path / "listen_history.json"
    history_path.write_text('{"items":[{"id":"stale","track_ref":"old"}]}', encoding="utf-8")
    stored = [
        {
            "id": "existing",
            "track_ref": "existing-track",
            "recorded_at": "2026-07-02T10:00:00+00:00",
            "scrobble_eligible": True,
            "scrobbled": False,
        }
    ]

    class FakeListenHistoryAdapter:
        def __init__(self, _config):
            pass

        def load_items(self):
            return [dict(item) for item in stored]

        def save_items(self, items):
            stored[:] = [dict(item) for item in items]

        def load_pending_entries(self, *, limit, eligible=None, connection=None, include_unverified=False):
            entries = [PendingListenEntry(dict(item), account_id=7, library_id=9, row_id=index + 1)
                       for index, item in enumerate(stored)
                       if listen_history.is_pending_scrobble_entry(item)]
            return entries[:max(1, int(limit))]

    class FakePsycopg:
        def connect(self):
            raise AssertionError("sentinel test should use the fake adapter")

    monkeypatch.setattr("music_app.services.listen_history_postgres.psycopg", FakePsycopg())
    monkeypatch.setattr(listen_history, "PostgresListenHistoryAdapter", FakeListenHistoryAdapter)

    appended = append_listen_history_entry(
        config,
        {
            "track_ref": "new-track",
            "recorded_at": "2026-07-02T10:05:00+00:00",
            "scrobble_eligible": True,
            "scrobbled": False,
        },
    )
    updated = update_listen_history_entry(
        config,
        str(appended["id"]),
        {"scrobbled": True},
    )

    assert updated is not None
    assert updated["scrobbled"] is True
    assert [item.entry["track_ref"] for item in load_pending_scrobble_entries(config)] == [
        "existing-track"
    ]
    assert history_path.read_text(encoding="utf-8") == '{"items":[{"id":"stale","track_ref":"old"}]}'


@pytest.mark.parametrize("duration,heard,recorded", [
    (8, 8, True),
    (8, 7.75, True),
    (8, 7.749, False),
    (8, 0, False),
    (10, 10, True),
    (10, 9.8, True),
    (0.08, 0.08, True),
    (0, 8, False),
    (float("nan"), 8, False),
    (14, 14, True),
    (14, 10, False),
    (60, 10, False),
    (60, 10.001, True),
])
def test_track_of_ten_seconds_or_less_is_recorded_once_heard_to_its_end(duration, heard, recorded):
    measured = {
        "measurement_version": "rendered-pcm-v1", "measured_listened_seconds": heard,
        "duration_seconds": duration, "total_listened_seconds": 0, "max_contiguous_seconds": 0,
    }
    legacy = {"duration_seconds": duration, "total_listened_seconds": heard, "max_contiguous_seconds": 0}

    assert listen_history.is_meaningful_listen_session(measured) is recorded
    assert listen_history.is_meaningful_listen_session(legacy) is recorded


def test_heard_to_the_end_uses_measured_time_not_media_distance():
    entry = {
        "measurement_version": "rendered-pcm-v1", "measured_listened_seconds": 1,
        "duration_seconds": 8, "total_listened_seconds": 8, "max_contiguous_seconds": 8,
    }

    assert listen_history.is_meaningful_listen_session(entry) is False
