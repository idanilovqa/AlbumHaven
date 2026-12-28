"""Which writes mark an album for its copy links (0948), and what a publication does with the marks: it works out the
links of marked albums only, uses up the marks it read in its own transaction, and leaves them when it fails."""
from __future__ import annotations

import json

import psycopg
import pytest

from music_app.services import copy_folder_links as links
from tests.e2e.support import isolatedPostgres
from tests.py import test_bulk_save_statistics_postgres as bulk
from tests.py.test_bulk_save_statistics_postgres import still_library  # noqa: F401 (fixture)
from tests.py.test_copy_link_pairing_postgres import _LIBRARY_SQL
from tests.py.test_copy_links_after_each_change_postgres import _MISSING, _library_of_copies, _state
from tests.py.test_edits_always_save_postgres import library  # noqa: F401 (fixture)
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory)

_MARKED = """select distinct coalesce(albums.title, 'deleted') as title from library.copy_link_marks marks
    left join library.local_albums albums on albums.id = marks.album_id"""
_SOURCE = "(select id from library.local_albums where title = 'Treasures Collection')"
_SONG = f"(select id from library.local_tracks where album_id = {_SOURCE} and track_number = 2)"

# A write, and the albums it marks. Where it marks none, no copy link can change by it.
_WRITES = (
    ("a cover is chosen", f"update library.local_albums set cover_path = 'Z:/Covers/other.jpg', metadata = metadata || '{{\"cover_selection_origin\": \"manual\"}}' where id = {_SOURCE}", set()),
    ("a link is written", f"update library.local_albums set metadata = metadata || '{{\"incomplete_copy_of\": {{\"album_id\": 1}}}}' where id = {_SOURCE}", set()),
    ("a scan sees the same songs", f"update library.local_tracks set last_seen_at = now(), title = title where album_id = {_SOURCE}", set()),
    ("a scan sees the same files", f"update library.local_track_files set last_seen_at = now(), private_path = private_path, file_size_bytes = 5 where track_id = {_SONG}", set()),
    ("a song is renamed", f"update library.local_tracks set title = 'Another Song' where id = {_SONG}", {"Treasures Collection"}),
    ("a song's number changes", f"update library.local_tracks set track_number = 40 where id = {_SONG}", {"Treasures Collection"}),
    ("a song's disc changes", f"update library.local_tracks set disc_number = 2 where id = {_SONG}", {"Treasures Collection"}),
    ("a song's length changes", f"update library.local_tracks set duration_seconds = 999 where id = {_SONG}", {"Treasures Collection"}),
    ("a song moves to another album", f"update library.local_tracks set album_id = (select id from library.local_albums where title = 'Box Set') where id = {_SONG}", {"Treasures Collection", "Box Set"}),
    ("a song is deleted", f"delete from library.local_tracks where id = {_SONG}", {"Treasures Collection"}),
    ("a file goes missing", f"update library.local_track_files files set {_MISSING} where track_id = {_SONG}", {"Treasures Collection"}),
    ("a file moves", f"update library.local_track_files set private_path = 'Z:/Apart/song.flac' where track_id = {_SONG}", {"Treasures Collection"}),
    ("a file is labelled a loose track", f"update library.local_track_files set metadata = jsonb_build_object('scan_cache', jsonb_build_object('file_entry', jsonb_build_object('local_album_membership_problem', '{links.LOOSE_TRACK_LABEL}'))) where track_id = {_SONG}", {"Treasures Collection"}),
    ("a file is deleted", f"delete from library.local_track_files where track_id = {_SONG}", {"Treasures Collection"}),
    ("an album is renamed", f"update library.local_albums set title = 'Other Title' where id = {_SOURCE}", {"Other Title"}),
    ("an album's year changes", f"update library.local_albums set release_year = 1950 where id = {_SOURCE}", {"Treasures Collection"}),
    ("an album's artist changes", f"update library.local_albums set artist_id = (select id from library.local_artists where name = 'Alpha Band') where id = {_SOURCE}", {"Treasures Collection"}),
    ("an album becomes a stray copy", f"update library.local_albums set metadata = metadata || '{{\"stray_duplicate_of\": {{\"album_id\": 1}}}}' where id = {_SOURCE}", {"Treasures Collection"}),
    ("an album is deleted", f"delete from library.local_albums where id = {_SOURCE}", {"deleted"}),
)

# What the marked album was found by before the write: the songs, folders and artists stored of it. None for the others.
_BEFORE = {
    **dict.fromkeys(("a song is renamed", "a song's number changes", "a song's disc changes", "a song's length changes",
                     "a song moves to another album"), (1, 0, 0)),
    "a song is deleted": (1, 1, 0), "a file moves": (0, 1, 0), "a file is deleted": (0, 1, 0),
    "an album's artist changes": (0, 0, 1), "an album is deleted": (4, 1, 1),
}
_STORED = """select count(*) filter (where track_id > 0) as songs, count(*) filter (where library_root_id > 0) as folders,
    count(*) filter (where artist_id > 0) as artists from library.copy_link_before"""


@pytest.fixture
def copies(watcher_repair_inventory):  # noqa: F811
    """The library of copies, published, with no mark left."""
    fixture = watcher_repair_inventory
    _library_of_copies(fixture)
    _finish_live_reconciliation(fixture.config)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute("delete from library.copy_link_marks")
    return fixture


def _marked(connection) -> set[str]:
    return {row["title"] for row in connection.execute(_MARKED).fetchall()}


def _relinked(monkeypatch) -> list[list[int]]:
    """The albums of each copy-link statement sent from now on."""
    sent, execute = [], psycopg.Connection.execute

    def recorded(self, query, params=None, *args, **kwargs):
        if links.COPY_LINK_CTES in str(query):
            sent.append(params["copy_album_ids"])
        return execute(self, query, params, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", recorded)
    return sent


def test_live_only_a_write_that_can_change_a_link_marks_its_albums(copies):
    wrong = []
    with isolatedPostgres._connect(copies.setup_url) as connection:
        for write, statement, expected in _WRITES:
            try:
                with connection.transaction(force_rollback=True):
                    assert connection.execute(statement).rowcount > 0, "it changed no row"
                    if (marked := _marked(connection)) != expected:
                        wrong.append((write, marked, expected))
                    stored = tuple(connection.execute(_STORED).fetchone().values())
                    if stored != _BEFORE.get(write, (0, 0, 0)):
                        wrong.append((write, "stored before", stored))
            except (AssertionError, psycopg.Error) as error:
                wrong.append((write, "not made", type(error).__name__, str(error)))
        with connection.transaction(force_rollback=True):
            # The name of an artist, for the artist's albums that take their album artist from it.
            connection.execute("update library.local_albums set metadata = metadata - 'album_artist' where title = 'Box Set'")
            connection.execute("delete from library.copy_link_marks")
            connection.execute("update library.local_artists set name = 'Score Author' where name = 'Score Writer'")
            assert "Box Set" in _marked(connection)
    assert not wrong, "\n".join(map(str, wrong))


def test_live_a_library_with_albums_songs_and_files_can_be_deleted(copies):
    """Its rows are deleted after its own, so their triggers run without it."""
    with isolatedPostgres._connect(copies.setup_url) as connection:
        with connection.transaction(force_rollback=True):
            connection.execute("""insert into library.libraries (owner_account_id, name, metadata)
                select owner_account_id, 'A library to delete', '{}' from library.libraries limit 1""")
            library = connection.execute("select id from library.libraries where name = 'A library to delete'").fetchone()["id"]
            connection.execute("""with artist as (
                insert into library.local_artists (library_id, artist_key, name) values (%(id)s, 'gone', 'Gone Artist') returning id),
                root as (insert into library.library_roots (library_id, root_path, metadata)
                  values (%(id)s, 'Z:/Gone', '{"root_id": "gone"}') returning id),
                album as (insert into library.local_albums (library_id, artist_id, album_key, title)
                  select %(id)s, id, 'gone', 'Gone Album' from artist returning id),
                song as (insert into library.local_tracks (library_id, album_id, track_key, title, track_number, duration_seconds)
                  select %(id)s, id, 'gone', 'Gone Song', 1, 100 from album returning id)
                insert into library.local_track_files (track_id, library_root_id, private_path, relative_path)
                select song.id, root.id, 'Z:/Gone/song.flac', 'song.flac' from song, root""", {"id": library})
            connection.execute("delete from library.libraries where id = %s", (library,))
            for table in ("copy_link_marks", "copy_link_before"):
                assert connection.execute(f"select count(*) as left from library.{table} where library_id = %s",
                                          (library,)).fetchone()["left"] == 0


def test_live_a_cover_or_a_rating_publishes_without_working_out_a_link(copies, monkeypatch):
    sent = _relinked(monkeypatch)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        before = _state(connection)
        # Every album is journaled, as after a change of its cover or rating.
        connection.execute("update library.local_albums set cover_path = 'Z:/Covers/other.jpg'")
        connection.execute("""select library.mark_relation_albums_dirty(array_agg(library_id), array_agg(id),
            array_agg(album_key)) from library.local_albums""")
    _finish_live_reconciliation(copies.config)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert connection.execute("select count(*) as waiting from library.local_relation_dirty_albums").fetchone()["waiting"] == 0
        assert _state(connection) == before
    assert sent == []


def test_live_a_publication_uses_up_the_marks_it_read_and_a_failed_one_leaves_them(copies, monkeypatch):
    from music_app.services import scoped_relation_projection as scoped

    sent = _relinked(monkeypatch)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        connection.execute(f"update library.local_tracks set title = 'Another Song' where id = {_SONG}")
        source = connection.execute(f"select {_SOURCE} as id").fetchone()["id"]
        # A second save before the replay: the song's first name is still known.
        connection.commit()
        connection.execute("update library.local_tracks set title = 'Third Name' where title = 'Another Song'")
    names = "select title from library.copy_link_before order by title"
    finish = scoped._finish_publication

    def fail(*args, **kwargs):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(scoped, "_finish_publication", fail)
    with pytest.raises(Exception):
        _finish_live_reconciliation(copies.config)
    assert sent and all(albums == [source] for albums in sent)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == {"Treasures Collection"}
        assert [row["title"] for row in connection.execute(names).fetchall()] == ["Another Song", "Harbor Lights"]
        linked = "select metadata ? 'incomplete_copy_of' as linked from library.local_albums where title = 'Suites Only'"
        assert connection.execute(linked).fetchone()["linked"] is True

    monkeypatch.setattr(scoped, "_finish_publication", finish)
    _finish_live_reconciliation(copies.config)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == set() and not connection.execute(names).fetchall()
        assert connection.execute(linked).fetchone()["linked"] is False


def test_live_a_mark_another_writer_makes_while_a_batch_is_worked_out_stays_for_the_next(copies, monkeypatch):
    """Two connections: one write lands after the batch read its marks, one after it worked the links out and before it
    commits. Neither waits for the batch, and neither mark is used up by it."""
    from music_app.services import scoped_relation_projection as scoped

    def write(year):
        with isolatedPostgres._connect(copies.setup_url) as writer:
            writer.execute("set local lock_timeout = '5s'")
            writer.execute(f"update library.local_albums set release_year = {year} where id = {_SOURCE}")
            return writer.execute("select pg_current_xact_id()::text as xid").fetchone()["xid"]

    first = write(1950)
    with isolatedPostgres._connect(copies.setup_url) as batch:
        album = batch.execute(f"select library_id, id from library.local_albums where id = {_SOURCE}").fetchone()
        read = [dict(row) for row in batch.execute(
            "select album_id, marked_xid::text as marked_xid from library.copy_link_marks").fetchall()]
        assert read == [{"album_id": album["id"], "marked_xid": first}]
        during = write(1951)
        scoped._refresh_marked_copy_links(batch, album["library_id"], [album["id"]], read)
        before_commit = write(1952)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        left = {row["xid"] for row in connection.execute("select marked_xid::text as xid from library.copy_link_marks").fetchall()}
    assert left == {during, before_commit}
    sent = _relinked(monkeypatch)
    _finish_live_reconciliation(copies.config)
    assert [album["id"]] in sent
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == set()


def _mark_every_album(connection) -> int:
    connection.execute("delete from library.local_relation_dirty_albums")
    return connection.execute("""insert into library.copy_link_marks (library_id, album_id)
        select library_id, id from library.local_albums""").rowcount


def test_live_marks_no_journaled_album_brings_are_worked_off_in_batches(copies, monkeypatch):
    """A full publication empties the journal without working the links out, for a whole library at worst."""
    from music_app.services import scoped_relation_projection as scoped

    monkeypatch.setattr(scoped, "REPLAY_BATCH_ALBUMS", 2)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        connection.execute(f"update library.local_tracks set title = 'Another Song' where id = {_SONG}")
        connection.execute("delete from library.copy_link_marks")
        albums = _mark_every_album(connection)
    sent, commits, commit = _relinked(monkeypatch), [], psycopg.Connection.commit
    monkeypatch.setattr(psycopg.Connection, "commit", lambda self: (commits.append(len(sent)), commit(self))[1])
    _finish_live_reconciliation(copies.config)
    assert albums > 4 and len(sent) >= albums / 2 and max(map(len, sent)) <= 2
    # Each batch in a transaction of its own, which releases the locks a save waits for.
    assert set(range(1, len(sent) + 1)) <= set(commits)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == set()
        waiting = connection.execute("select count(*) as albums from library.local_relation_dirty_albums").fetchone()
        assert waiting["albums"] == 0, "the albums whose links changed were published too"
        replayed = _state(connection)
        assert not any(row["copy_of"] for row in replayed[0] if row["title"] == "Suites Only")
        links.refresh_all_copy_folders_and_links(connection, connection.execute(_LIBRARY_SQL).fetchone()["id"])
        assert _state(connection) == replayed


def test_live_a_library_wide_replay_marks_its_albums_and_works_them_off_in_batches(copies, monkeypatch):
    """A library-wide marker does not say what changed: every album it brings is worked out, never in one statement."""
    from music_app.services import scoped_relation_projection as scoped

    monkeypatch.setattr(scoped, "REPLAY_BATCH_ALBUMS", 2)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        connection.execute("""select library.mark_relation_albums_dirty(array_agg(library_id), array_agg(id), array_agg(album_key))
            from library.local_albums""")
        connection.execute("select library.mark_relation_album_dirty(id, -1) from library.libraries")
        connection.execute("delete from library.copy_link_marks")
        albums = {row["id"] for row in connection.execute("select id from library.local_albums").fetchall()}
        # Nothing says this link is wrong but the library-wide marker.
        connection.execute("""update library.local_albums set metadata = metadata - 'incomplete_copy_of'
            where title = 'Suites Only'""")
    sent = _relinked(monkeypatch)
    _finish_live_reconciliation(copies.config)
    assert albums <= {album for batch in sent for album in batch} and max(map(len, sent)) <= 2
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == set()
        assert any(row["copy_of"] for row in _state(connection)[0] if row["title"] == "Suites Only")


def test_live_a_first_scan_marks_each_album_once_and_the_one_time_pass_uses_the_marks_up(still_library):
    """However many songs an album has. The pass works every link out, so no replay does it again."""
    fixture = still_library
    bulk._save(fixture, bulk._entries(fixture, 200, tracks=4))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute(_LIBRARY_SQL).fetchone()["id"]
        found = connection.execute("""select (select count(*) from library.copy_link_marks) as marks,
            (select count(*) from library.local_albums) as albums,
            (select count(*) from library.copy_link_before) as before""").fetchone()
        print(f"a first scan of {found['albums']} albums of 4 songs leaves {found['marks']} marks")
        assert found["albums"] > 200 and found["marks"] <= found["albums"]
        assert found["before"] == 0, "new songs were found by nothing before"
        connection.execute("""insert into library.copy_link_marks (library_id, album_id)
            select library_id, id from library.local_albums on conflict do nothing""")
        links.refresh_all_copy_folders_and_links(connection, library_id)
        assert connection.execute("select count(*) as marks from library.copy_link_marks").fetchone()["marks"] == 0


def _named_albums_read(connection, library_id, albums, journaled, with_journal) -> dict[str, int]:
    """The rows the look-up of a save's albums reads from each table, in a library of ``albums`` albums of which
    ``journaled`` wait in the journal. Written in this transaction, so the planner has no statistics of them."""
    from music_app.services.scoped_relation_projection import _NAMED_ALBUMS

    with connection.transaction(force_rollback=True):
        connection.execute("""insert into library.local_albums (library_id, album_key, title)
            select %s, 'many::' || n, 'Many ' || n from generate_series(1, %s) n""", (library_id, albums))
        ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where album_key like 'many::%%' order by id", ()).fetchall()]
        connection.execute("delete from library.local_relation_dirty_albums where album_id <> all(%s)", (ids[:journaled],))
        document = next(iter(connection.execute("explain (analyze, format json) " + _NAMED_ALBUMS, {
            "library_id": library_id, "with_journal": with_journal, "album_ids": [ids[-1]], "album_keys": ["many::1"],
            "paths": []}).fetchone().values()))
    read: dict[str, int] = {}

    def add(node):
        if table := node.get("Relation Name"):
            rows = node["Actual Rows"] + node.get("Rows Removed by Filter", 0) + node.get("Rows Removed by Index Recheck", 0)
            read[table] = read.get(table, 0) + round(rows * node["Actual Loops"])
        for child in node.get("Plans", ()):
            add(child)

    add((json.loads(document) if isinstance(document, str) else document)[0]["Plan"])
    return read


def test_live_a_saves_album_look_up_reads_the_journal_and_its_albums_never_the_library(still_library):
    """A rescan leaves thousands of journaled albums, and nothing is analyzed yet."""
    with isolatedPostgres._connect(still_library.setup_url) as connection:
        library_id = connection.execute(_LIBRARY_SQL).fetchone()["id"]
        small = _named_albums_read(connection, library_id, 4000, 3000, True)
        large = _named_albums_read(connection, library_id, 16000, 3000, True)
        replay = _named_albums_read(connection, library_id, 16000, 3000, False)
    print(f"a save's look-up with 3,000 journaled albums, of 4,000 and 16,000: {small}, {large}; a replay's: {replay}")
    # Each journaled album by its id and by its key, and the save's own.
    assert large["local_albums"] <= 2 * 3000 + 10 and large["local_albums"] <= small["local_albums"] + 10
    assert large["local_relation_dirty_albums"] <= 3000 + 10
    # A replay has read its journal rows itself.
    assert replay.get("local_relation_dirty_albums", 0) == 0 and replay["local_albums"] <= 4
