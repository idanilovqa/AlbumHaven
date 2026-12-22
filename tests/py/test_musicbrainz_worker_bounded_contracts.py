"""The MusicBrainz enrichment loop: a constant count per artist, no connection across the provider (BI-05, BI-07).

Each artist waits for the provider, so the worker leases a connection for each step of an artist and none
while it waits: one connection held across those waits would hold a pool slot for seconds per artist. The
contract runs one pass of the real worker over a real library whose every artist is queued, at two library
sizes, and records each artist's statements, rows and leases: the same for every artist and both sizes, with
no lease open when the provider is called.
"""
from __future__ import annotations

import asyncio
import time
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


TEMPLATE = "mbseed"
SEEDED = 20
# The rows an artist's eligibility and context read, parents first, with the parent each row points at.
_COPIED = (
    ("local_artists", {}),
    ("local_albums", {"artist_id": "artist"}),
    ("local_tracks", {"artist_id": "artist", "album_id": "album"}),
    ("local_track_files", {"track_id": "track"}),
)
_KINDS = {"local_artists": "artist", "local_albums": "album", "local_tracks": "track", "local_track_files": "file"}


def _copy_template_artist(fixture, copies: int) -> None:
    """Adds `copies` artists like the template, one set-based insert per table (seeding 5,000 artists one by one
    through the publication took most of this contract's four minutes on CI). Each copy's own ids come from the
    tables' sequences; its text and JSON values name `mbseed<n>` where the template's name `mbseed`."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        template = connection.execute(
            """select artists.id as artist, albums.id as album, tracks.id as track, files.id as file
               from library.local_artists artists
               join library.local_albums albums on albums.artist_id = artists.id
               join library.local_tracks tracks on tracks.album_id = albums.id
               join library.local_track_files files on files.track_id = tracks.id
               where artists.name = %s""", (TEMPLATE,)).fetchone()
        connection.execute(
            "create temp table copied_ids as select n"
            + "".join(f", nextval(pg_get_serial_sequence('library.{table}', 'id')) as {kind}"
                      for table, kind in _KINDS.items())
            + " from generate_series(1, %s) n", (copies,))
        for table, parents in _COPIED:
            columns = connection.execute(
                """select attname as name, format_type(atttypid, atttypmod) as type
                   from pg_attribute where attrelid = %s::regclass and attnum > 0 and not attisdropped
                     and attgenerated = '' order by attnum""", (f"library.{table}",)).fetchall()
            values = []
            for column in columns:
                name, kind = column["name"], column["type"]
                if name == "id":
                    values.append(f"copied_ids.{_KINDS[table]}")
                elif name in parents:
                    values.append(f"copied_ids.{parents[name]}")
                elif kind.startswith(("text", "character varying", "json")):
                    values.append(f"replace(template.{name}::text, '{TEMPLATE}', '{TEMPLATE}' || copied_ids.n)::{kind}")
                elif kind == "uuid":
                    values.append("gen_random_uuid()")
                else:
                    values.append(f"template.{name}")
            connection.execute(
                f"insert into library.{table} ({', '.join(column['name'] for column in columns)}) overriding system value"
                f" select {', '.join(values)} from library.{table} template cross join copied_ids"
                f" where template.id = %s", (template[_KINDS[table]],))
        connection.execute("drop table copied_ids")
        connection.commit()


def _one_pass(fixture, monkeypatch, artists: int, label: str) -> tuple[OperationCounts, list[dict[str, float]]]:
    from music_app.services import musicbrainz_enrichment_postgres as store
    from music_app.services.musicbrainz_enrichment import MusicBrainzArtistEnrichmentProcessor
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker

    # Twenty artists through the real publication, one of them the template the rest of a larger library copies.
    names = [TEMPLATE, *(f"Artist {label} {index:05d}" for index in range(1, min(artists, SEEDED)))]
    fixture.seed(*(
        {**fixture.entry(f"{name}/Album/01.flac", artist=name, album="Album"), "album_artist": name}
        for name in names
    ))
    if artists > SEEDED:
        _copy_template_artist(fixture, artists - SEEDED)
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


def test_musicbrainz_worker_contract_enriches_a_batch_alike_at_20_and_5000_artists(
    watcher_repair_inventory, monkeypatch,
):
    from tests.py.bounded_interactions import _checked_in_entries, measure_scale_pair

    fixture = watcher_repair_inventory
    entry = _checked_in_entries()[OWNER]
    per_artist = {}

    def run(artists):
        counts, per_artist[artists] = _one_pass(fixture, monkeypatch, artists, "small" if artists == SEEDED else "large")
        return counts

    small, large = measure_scale_pair(
        interaction_id=OWNER, small=entry["cardinalities"]["small"], large=entry["cardinalities"]["production"],
        run=run, budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
    for counts in (small, large):
        assert counts.leases_held_across_io == 0
        assert counts.provider_calls == BATCH
    for artists in per_artist.values():
        assert all(artist == artists[0] for artist in artists), artists
    assert per_artist[SEEDED][0] == per_artist[5000][0], "an artist's work grew with the library"
