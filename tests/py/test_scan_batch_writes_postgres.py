"""What a scan's batch sends while it holds the publication lock, on real PostgreSQL: a tag save waits that long."""
from __future__ import annotations

import re

import psycopg
import pytest

from music_app.services import scan_cache_persistence as persistence
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)

SONGS = 10


class _Recorded:
    """The app's connection, with every statement's SQL and parameters and the number of pipelines."""

    def __init__(self, url):
        self.connection = isolatedPostgres._connect(url)
        self.statements, self.pipelines = [], 0
        recorded = self

        class Cursor(psycopg.Cursor):
            def execute(self, query, params=None, **options):
                recorded.statements.append((query if isinstance(query, str) else "", params))
                return super().execute(query, params, **options)

        self.connection.cursor_factory = Cursor
        opened = self.connection.pipeline

        def pipeline():
            self.pipelines += 1
            return opened()

        self.connection.pipeline = pipeline

    def __call__(self, *_arguments, **_options):
        return self.connection

    def sent(self, table):
        rows = []
        for query, params in self.statements:
            if re.search(rf"insert into library\.{table}\b", query) and isinstance(params, dict) and "rows" in params:
                rows += params["rows"].obj
        return rows


def _entries(fixture, albums):
    songs = [
        fixture.entry(f"Artist {album // 10:02d}/Album {album:03d}/{number:02d}.flac", album=f"Album {album:03d}")
        for album in range(albums) for number in range(1, SONGS + 1)]
    for song in songs:
        album = int(song["album"].split()[1])
        song.update(artist=f"Artist {album // 10:02d}", album_artist=f"Artist {album // 10:02d}",
                    track_number=int(song["title"]), title=f"Song {song['title']}")
    return {song["path"]: song for song in songs}


def _batch(fixture, entries, albums):
    """The first `albums` albums with one changed song each, as a scan brings them: every song of their folders."""
    brought = {path: dict(entry) for path, entry in entries.items() if int(entry["album"].split()[1]) < albums}
    changed = [path for path, entry in brought.items() if entry["track_number"] == 1]
    for path in changed:
        brought[path].update(title="Changed", mtime=brought[path]["mtime"] + 10)
    session = _Recorded(fixture.runtime_url)
    result = PostgresScanCacheAdapter(fixture.config, connect=session).persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest: brought, caller="scan_batch")
    assert len(result["affected_album_keys"]) >= albums
    return changed, session


def _stored(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["private_path"]: row for row in connection.execute(
            "select files.private_path, tracks.title, files.track_id, files.modified_at, files.metadata,"
            " files.scan_cache_stale as stale"
            " from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id").fetchall()}


@pytest.mark.parametrize("albums", [6, 40])
def test_live_a_batch_sends_only_the_songs_that_differ(watcher_repair_inventory, albums):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 40)
    fixture.seed(*entries.values())
    before = _stored(fixture)

    changed, session = _batch(fixture, entries, albums)

    assert sorted(row["private_path"] for row in session.sent("local_track_files")) == sorted(changed)
    after = _stored(fixture)
    assert {path for path in after if after[path]["title"] == "Changed"} == set(changed)
    assert {path: row for path, row in after.items() if path not in changed} == {
        path: row for path, row in before.items() if path not in changed}


def test_live_a_song_marked_missing_comes_back_with_its_batch(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 8)
    fixture.seed(*entries.values())
    missing = next(path for path, entry in entries.items() if entry["track_number"] == 2)
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={}, deleted_paths=(missing,))
    assert _stored(fixture)[missing]["stale"]

    changed, session = _batch(fixture, entries, 8)

    assert missing in {row["private_path"] for row in session.sent("local_track_files")}
    assert not _stored(fixture)[missing]["stale"]
    assert missing not in changed


STORED_DIFFERENCES = {
    "the missing mark": """update library.local_track_files
        set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true') where private_path = %s""",
    "the song it belongs to": """update library.local_track_files set track_id = (
        select tracks.id from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id
        where albums.title = 'Album 020' order by tracks.id limit 1) where private_path = %s""",
    "its time": "update library.local_track_files set modified_at = modified_at - interval '1 hour' where private_path = %s",
}


@pytest.mark.parametrize("what", sorted(STORED_DIFFERENCES))
def test_live_a_song_is_sent_when_only_its_stored_row_differs(watcher_repair_inventory, what):  # noqa: F811
    """Its tags read the same, but the row under the lock doesn't say what the batch would write."""
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 30)
    fixture.seed(*entries.values())
    song = next(path for path, entry in entries.items() if entry["track_number"] == 2)
    before = _stored(fixture)[song]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(STORED_DIFFERENCES[what], (song,)).rowcount == 1
        connection.commit()

    changed, session = _batch(fixture, entries, 8)

    assert sorted(row["private_path"] for row in session.sent("local_track_files")) == sorted([*changed, song])
    assert _stored(fixture)[song] == before


def test_live_a_song_left_out_still_gets_its_title_and_its_album_is_published(watcher_repair_inventory):  # noqa: F811
    """Its file row is equal, its song row isn't: the song is written, and the album's journal mark is settled."""
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 8)
    fixture.seed(*entries.values())
    song = next(path for path, entry in entries.items() if entry["track_number"] == 2)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'Another title' where id ="
                           " (select track_id from library.local_track_files where private_path = %s)", (song,))
        connection.commit()

    _changed, session = _batch(fixture, entries, 8)
    _finish_live_reconciliation(fixture.config)

    assert song not in {row["private_path"] for row in session.sent("local_track_files")}
    assert _stored(fixture)[song]["title"] == entries[song]["title"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_relation_dirty_albums").fetchone()["n"] == 0


def test_live_the_comparison_runs_under_the_lock(watcher_repair_inventory):  # noqa: F811
    """A tag save takes the same lock, so none can land between the comparison and the write."""
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 8)
    fixture.seed(*entries.values())

    _changed, session = _batch(fixture, entries, 8)

    queries = [query for query, _params in session.statements]
    lock = next(at for at, query in enumerate(queries) if "album-haven:local-inventory-publication" in query)
    comparisons = [at for at, query in enumerate(queries) if "local_track_file_root_resolution" in query]
    assert comparisons and min(comparisons) > lock


def test_live_the_number_of_pipelines_does_not_grow_with_the_albums(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 40)
    fixture.seed(*entries.values())

    pipelines = {albums: _batch(fixture, entries, albums)[1].pipelines for albums in (6, 40)}

    assert pipelines[40] == pipelines[6], pipelines


def test_live_a_few_songs_are_sent_without_a_comparison(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 2)
    fixture.seed(*entries.values())

    _changed, session = _batch(fixture, entries, 1)

    assert len(session.sent("local_track_files")) == SONGS
    assert not any("local_track_file_root_resolution" in query for query, _params in session.statements)


def test_the_comparison_looks_at_every_column_the_write_sets():
    """A column written but not compared would lose a change without a word. Read from the two statements themselves, so
    a column added to the write later fails here until the comparison knows it."""
    write = persistence._upsert_local_track_file_sql()
    written = set(re.findall(r"^\s+(?:set )?(\w+) = ", write.split("on conflict", 1)[1].split("where (", 1)[0], re.M))
    assert {"track_id", "metadata", "modified_at", "file_object_id"} <= written, "the columns must be found at all"
    compared = set(re.findall(
        r"library\.local_track_files\.(\w+)", persistence._unchanged_local_track_file_rows_sql().split("where root_resolution", 1)[1]))

    # When the file was last seen or looked at: the write's own guard doesn't count these as a difference either.
    assert written - compared == {"last_seen_at", "file_identity_checked_at"}
    assert not re.search(r"local_track_files\.(last_seen_at|file_identity_checked_at)", write.split("where (", 1)[1])


@pytest.mark.parametrize("column, value", [
    ("relative_path", "another/place.flac"), ("file_size_bytes", 7), ("file_object_id", 7),
])
def test_live_a_song_is_sent_when_a_plain_column_differs(watcher_repair_inventory, column, value):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 8)
    for number, entry in enumerate(entries.values(), 1):
        entry.update(file_volume_id=1, file_object_id=1000 + number)
    fixture.seed(*entries.values())
    song = next(path for path, entry in entries.items() if entry["track_number"] == 2)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(f"update library.local_track_files set {column} = %s where private_path = %s", (value, song))
        connection.commit()

    changed, session = _batch(fixture, entries, 8)

    assert sorted(row["private_path"] for row in session.sent("local_track_files")) == sorted([*changed, song])
