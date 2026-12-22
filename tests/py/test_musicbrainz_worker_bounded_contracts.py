"""The MusicBrainz enrichment loop: a constant count per artist, no connection across the provider (BI-05, BI-07).

Each artist waits for the provider, so the worker leases a connection for each step of an artist and none
while it waits: one connection held across those waits would hold a pool slot for seconds per artist. The
contract runs one pass of the real worker over a real library whose every artist is queued, at two library
sizes, and records each artist's statements, rows and leases: the same for every artist and both sizes, with
no lease open when the provider is called.
"""
from __future__ import annotations

import asyncio
import json
import time
import warnings
from contextlib import contextmanager
from dataclasses import fields
from datetime import datetime, timezone

from tests.py.bounded_interactions import CountingConnection, LeaseTracker, OperationCounts
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    isolatedPostgres,
    watcher_repair_inventory,
)

OWNER = "py:services/musicbrainz_enrichment_worker.py#MusicBrainzEnrichmentWorker._run"
BATCH = 4


def _snapshot(counts: OperationCounts) -> dict[str, float]:
    # Counts only: a lease's milliseconds differ from artist to artist.
    return {field.name: getattr(counts, field.name) for field in fields(counts)
            if field.name != "by_thread" and not field.name.endswith("_ms")}


def _one_pass(fixture, monkeypatch, artists: int, label: str) -> tuple[OperationCounts, list[dict[str, float]]]:
    from music_app.services import musicbrainz_enrichment_postgres as store
    from music_app.services.musicbrainz_enrichment import MusicBrainzArtistEnrichmentProcessor
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker

    fixture.seed(*(
        {**fixture.entry(f"Artist {label} {index:05d}/Album/01.flac", artist=f"Artist {label} {index:05d}", album="Album"),
         "album_artist": f"Artist {label} {index:05d}"}
        for index in range(artists)
    ))
    observed_at = datetime.now(timezone.utc)
    store.MusicBrainzEnrichmentPostgresRepository(fixture.config).enqueue_eligible_artists(
        reason="contract", observed_at=observed_at)

    counts = OperationCounts()
    leases = LeaseTracker(counts, clock=time.monotonic)

    @contextmanager
    def counted(database_url):
        with leases.lease(), store._connect(database_url) as connection:
            yield CountingConnection(connection, counts)

    def resolve(context, *, client):
        # The provider call: no lease may be open while it waits.
        leases.blocking_io()
        counts.provider_calls += 1
        return {"classification": "not_found", "evidence_summary": "No MusicBrainz artist has this name."}

    processor = MusicBrainzArtistEnrichmentProcessor(
        repository=store.MusicBrainzEnrichmentPostgresRepository(fixture.config, connect=counted),
        client=None, resolve_artist=resolve,
    )
    per_artist = []
    process_next = processor.process_next

    def measured_next(**kwargs):
        before = _snapshot(counts)
        result = process_next(**kwargs)
        after = _snapshot(counts)
        per_artist.append({name: after[name] - before[name] for name in after if after[name] != before[name]})
        return result

    processor.process_next = measured_next
    worker = MusicBrainzEnrichmentWorker(processor=processor, worker_id=f"contract-{label}", batch_size=BATCH)
    summary = asyncio.run(worker.run_once())
    assert summary["processed"] == BATCH, summary
    return counts, per_artist


def test_zz_measure_the_enrichment_pass_per_artist_at_two_library_sizes(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    results = {}
    for label, artists in (("small", 20), ("large", 5000)):
        counts, per_artist = _one_pass(fixture, monkeypatch, artists, label)
        results[label] = (counts, per_artist)
        # The numbers the contract's budgets are set from, shown in the warnings summary until registered.
        warnings.warn(json.dumps({"artists": artists, "pass": _snapshot(counts), "per_artist": per_artist[:2]}))
    for counts, per_artist in results.values():
        assert counts.leases_held_across_io == 0
        assert counts.provider_calls == BATCH
        assert all(artist == per_artist[0] for artist in per_artist), per_artist
    assert results["small"][1][0] == results["large"][1][0], "an artist's work grew with the library"
