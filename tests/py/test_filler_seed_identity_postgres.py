"""The filler seed (tests/py/live_route_scans.py) skips row triggers whose marks repeat each album's own. This
proves on a real database that the rows it leaves are the rows it leaves with every trigger on: the inventory,
the journals the triggers write, and every other table."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.live_route_scans import insert_filler_tracks
from tests.py.table_digests import restore_sequences, sequence_positions, table_digests
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

# 125 filler albums of 16 tracks: every filler row has the same shape, so a larger seed writes more of the same.
TRACKS = 2_005
# The tables the skipped triggers write, and the ones the seed inserts into.
JOURNALS = ("library.local_relation_dirty_albums", "library.problematic_index_dirty_albums",
            "library.non_album_track_marks")
INVENTORY = ("library.local_albums", "library.local_tracks", "library.local_track_files")


def test_live_the_filler_seed_leaves_the_same_rows_without_the_marks_it_skips(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(*(fixture.entry(f"Owner/Album/{number:02d}.flac") for number in range(1, 6)))
    # Nothing but the seed writes between the three runs.
    isolatedPostgres.quiesce_background_executors()

    def seeded(*, skip_repeated_marks):
        """The digests after one seed, which is then rolled back, the sequences with it."""
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            positions = sequence_positions(connection)
            try:
                added = insert_filler_tracks(connection, fixture, TRACKS, skip_repeated_marks=skip_repeated_marks)
                assert added == TRACKS - 5
                return table_digests(connection)
            finally:
                connection.rollback()
                restore_sequences(connection, positions)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = table_digests(connection)
    every_trigger = seeded(skip_repeated_marks=False)
    again = seeded(skip_repeated_marks=False)
    skipping = seeded(skip_repeated_marks=True)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert table_digests(connection) == before, "each seed was rolled back"

    # The comparison sees the seed: its rows and the albums' journal marks are there with every trigger on.
    for table in INVENTORY:
        assert every_trigger[table][0] > before[table][0], table
    assert every_trigger["library.local_relation_dirty_albums"][0] >= (TRACKS - 5) // 16, "each filler album is journaled"
    # Two runs of the same seed digest alike, so a difference below is the skipped triggers' and nothing else's.
    unrepeatable = sorted(table for table in every_trigger if every_trigger[table] != again[table])
    assert not unrepeatable, f"the same seed twice left different rows in {unrepeatable}"
    changed = {table: (every_trigger[table], skipping.get(table)) for table in every_trigger
               if skipping.get(table) != every_trigger[table]}
    assert not changed and set(skipping) == set(every_trigger), (
        f"(rows, hash) with every trigger, then without the repeated marks: {changed}")
    assert set(JOURNALS) | set(INVENTORY) <= set(every_trigger), "the journals and the inventory are compared"
