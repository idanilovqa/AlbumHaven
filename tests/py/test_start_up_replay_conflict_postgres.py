"""The library changes while start-up replays the journaled albums: the batch being replayed is refused, and the
background owner publishes the journal and finishes start-up's preparation, with no scan, save or restart."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _loose_library,
    isolatedPostgres,
    watcher_repair_inventory,
)
from tests.py.test_root_change_replay_conflict_postgres import _headers, _RaceBeforePatch, _rows


def test_live_a_change_during_start_ups_replay_leaves_nothing_undone(
    watcher_repair_inventory, monkeypatch, caplog,  # noqa: F811
):
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services import state
    from music_app.services.relation_reconciliation import RelationReconciliationOwner

    fixture = watcher_repair_inventory
    _loose_library(fixture, 5, loose=0)  # a started library with published relations and gallery headers
    _rows(fixture, "update library.local_albums set title = title || ' (Renamed)' returning id")
    assert _rows(fixture, "select count(*) as n from library.local_relation_dirty_albums")[0]["n"] == 5
    raced, backfills = [], []
    monkeypatch.setattr(scoped, "REPLAY_BATCH_ALBUMS", 2)
    monkeypatch.setattr(scoped, "run_relation_compatibility_backfill", lambda *_a, **_k: backfills.append(True))
    caplog.set_level(logging.INFO, logger=scoped.__name__)

    def another_writer():
        """It takes no inventory lock, as the lookup of an artist's identity after a scan."""
        raced.append(True)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("set lock_timeout = '5s'")  # a lock wait fails the test instead of hanging it
            connection.execute("""insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)
                select id, 'another artist', 'Another Artist', 'Another Artist', '{}' from library.libraries limit 1""")

    def connect(url):
        return _RaceBeforePatch(isolatedPostgres._connect(url), None if raced else another_writer,
                                before="delete from library.local_relation_album_facts")

    monkeypatch.setattr(relations, "_connect", connect)
    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", lambda _config: SimpleNamespace(
        queue_settings_projection_prewarm=lambda: None))
    app = SimpleNamespace(config=fixture.config, library_state={}, logger=logging.getLogger("music_app"))
    app.relation_reconciliation = owner = RelationReconciliationOwner(
        fixture.config, reconciled=lambda: state.ensure_runtime_relation_projection_ready(app))
    try:
        with pytest.raises(relations.RelationReconciliationRequired):
            state.ensure_runtime_relation_projection_ready(app)
        owner._thread.join(60)
        assert not owner._thread.is_alive()
    finally:
        owner.stop()

    assert raced == [True]
    # Only the journal, in its batches: the five albums and the other writer's own change (album zero).
    assert backfills == []
    assert [record.args for record in caplog.records if record.msg.startswith("Relation journal replay batch")] == [
        (1, 2, 4), (2, 2, 2), (3, 2, 0)]
    assert app.library_state["relation_projection_ready"] is True
    assert not app.library_state.get("last_error")
    assert _rows(fixture, "select count(*) as n from library.local_relation_dirty_albums")[0]["n"] == 0
    assert _rows(fixture, """select count(distinct payload->>'album_title') as n from library.gallery_membership_entries
                             where payload->>'album_title' like '%% (Renamed)'""")[0]["n"] == 5
    generation = _rows(fixture, "select generation from library.gallery_projection_state")[0]["generation"]
    assert set(_headers(fixture).values()) == {generation}
