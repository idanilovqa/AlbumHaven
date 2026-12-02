"""The relation reconciliation owner replays the journal on one connection, a batch at a time (BI-05, BI-07).

Measured 2026-12-01: a replay of a 14,671-album journal ran over 2 h as one transaction. The reconciliation owner's pass now
publishes REPLAY_BATCH_ALBUMS journaled albums per transaction, all on the one connection it opens; a gallery
read inside a batch uses that connection too. The contract journals every album of a library of two sizes and
counts the connections the pass opens (pool_leases): one at either size, never one per batch or album.
"""
from __future__ import annotations

from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    isolatedPostgres,
    watcher_repair_inventory,
)

OWNER = "py:services/relation_reconciliation.py#RelationReconciliationOwner._run"


def test_the_relation_replay_opens_one_connection_whatever_the_journal_size(watcher_repair_inventory, monkeypatch):
    from contextlib import contextmanager

    from music_app.services import library_browse_postgres, relation_projection_postgres
    from music_app.services.relation_reconciliation import RelationReconciliationOwner

    fixture = watcher_repair_inventory
    sizes = iter(("small", "large"))

    def run(albums):
        label = next(sizes)
        fixture.seed(*(
            {**fixture.entry(f"Artist {index % 7}/Album {label} {index:04d}/01.flac", artist=f"Artist {index % 7}",
                             album=f"Album {label} {index:04d}"), "album_artist": f"Artist {index % 7}"}
            for index in range(albums)
        ))
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            # One statement over every file, as a migration or a large missing-file mark: all albums journaled.
            connection.execute("update library.local_track_files set metadata = metadata || '{\"touched\": 1}'::jsonb")
        counts = OperationCounts()
        real_connect, real_pooled = relation_projection_postgres._connect, library_browse_postgres._pooled_connection

        def counted_connect(url, *args, **kwargs):
            counts.pool_leases += 1
            return real_connect(url, *args, **kwargs)

        @contextmanager
        def counted_pooled(*args, **kwargs):
            counts.pool_leases += 1
            with real_pooled(*args, **kwargs) as connection:
                yield connection

        monkeypatch.setattr(relation_projection_postgres, "_connect", counted_connect)
        monkeypatch.setattr(library_browse_postgres, "_pooled_connection", counted_pooled)
        updates = []
        owner = RelationReconciliationOwner(fixture.config, reconciled=lambda: None, progress=updates.append)
        try:
            assert owner.run_once()
        finally:
            owner.stop()
            monkeypatch.setattr(relation_projection_postgres, "_connect", real_connect)
            monkeypatch.setattr(library_browse_postgres, "_pooled_connection", real_pooled)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute("select count(*) as n from library.local_relation_dirty_albums").fetchone()["n"] == 0
        assert updates and updates[-1]["state"] == "completed", "the replay reports its progress to the end"
        print(f"{albums} journaled albums: {counts.pool_leases} connections, {len(updates)} batches")
        return counts

    entry = _checked_in_entries()[OWNER]
    measure_scale_pair(
        interaction_id=OWNER,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
