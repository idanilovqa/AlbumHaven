"""Native automatic cover entrypoints through the cover run's shared connection, without external IO.

The automatic writer and recovery commit through `persist_cover_selection_in_shared_transaction`
(one shared connection per cover run). Their commit order, rollback and currentness are covered in
test_state.py; the ordered-selection refusal in test_ordered_cover_media_preflight.py.
"""
import pytest

from music_app.services import cover_refresh_execution as refresh
from tests.py.cover_unit_safety import cover_unit_transports  # noqa: F401
from tests.py.test_ordered_cover_media_preflight import (
    DATABASE_CONFIG, SharedCoverConnection, forbidden, shared_cover_connection,
)


def test_automatic_job_cannot_write_after_the_inventory_changed_since_queueing(monkeypatch, tmp_path, cover_unit_transports):
    """A job queued before its album changed is refused before its cover file or selection is written."""
    connection = SharedCoverConnection(ordered=False, inventory_revision=8)
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"current cover")
    paths = {str(tmp_path / "track.flac")}
    monkeypatch.setattr(refresh, "begin_external_cover_write_promotion", forbidden)
    def provider(**kwargs):
        def write():
            forbidden()
        write.provisional_cover_revision = "new"
        return kwargs["automatic_write_guard"](write, cover_selection_origin="automatic")
    monkeypatch.setattr(refresh.cover_refresh_provider, "ensure_best_cover_for_folder", provider)
    with shared_cover_connection(monkeypatch, connection):
        result, downloaded, detail = refresh.execute_cover_job(
            config=DATABASE_CONFIG, job={"folder": tmp_path, "album_id": 72, "artist": "Fixture", "album": "Version",
                                         "track_paths": paths, "cover_selection_origin": "automatic"},
            image_extensions={".jpg"}, user_agent="IsolatedTests/1.0", cover_cache=None,
            force_search=False, allow_apple_web_fallback=False,
            allow_apple_web_fallback_when_has_cover=False, negative_cache_ttl_seconds=None,
            expected_inventory_mutation_revision=7,
        )
    assert downloaded is False
    assert detail["reason"] == "exception_during_cover_fetch"
    assert not connection.wrote_selection()
    assert connection.commits == 0 and connection.rollbacks == 1
    assert cover.read_bytes() == b"current cover"
    assert result == cover
