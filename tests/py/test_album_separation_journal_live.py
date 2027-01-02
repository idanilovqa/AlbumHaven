"""The stored separation parts (0422) follow the change journal on real isolated PostgreSQL: a watcher change that
gives an album a second folder whose positions hold other songs stores its two parts in the keyed batch, and the
change that takes that folder away drops them. Nothing outside the changed album is read or written."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def _songs(fixture, folder, prefix, count, seconds):
    # Lengths of their own: songs of one length at one position are one song under other titles.
    entries = []
    for number in range(1, count + 1):
        entry = fixture.entry(f"Library/{folder}/{number:02}.flac", album="Solenium")
        entry.update(title=f"{prefix} song {number}", track_number=number, duration_seconds=seconds + 10 * number)
        entries.append(entry)
    return entries


def _parts(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        # A Windows folder key is case-folded, a POSIX one keeps its case.
        return sorted((row["folder"].rsplit("/", 1)[-1].casefold(), row["part_index"], row["part_count"], row["decided_by"])
                      for row in connection.execute(
                          "select folder, part_index, part_count, decided_by from library.album_separation_parts"))


def test_live_a_watcher_change_stores_and_drops_an_albums_separation_parts(watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    fixture = watcher_repair_inventory
    tampa = _songs(fixture, "Solenium (Tampa)", "Tampa", 3, 100)
    fixture.seed(*tampa)
    assert _parts(fixture) == []

    polish = _songs(fixture, "Solenium (Polish)", "Polish", 4, 200)
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={entry["path"]: entry for entry in polish})
    drain_journaled_relations(fixture.config)
    assert _parts(fixture) == [("solenium (polish)", 0, 2, "folder_rule"), ("solenium (tampa)", 1, 2, "folder_rule")]

    # The second folder's songs become the first folder's songs: one album (with a duplicate copy), no parts.
    same = [{**entry, "title": f"Tampa song {entry['track_number']}", "mtime": entry["mtime"] + 1} for entry in polish]
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={entry["path"]: entry for entry in same})
    drain_journaled_relations(fixture.config)
    assert _parts(fixture) == []
