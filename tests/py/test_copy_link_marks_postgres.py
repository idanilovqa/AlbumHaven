"""Which writes mark an album for its copy links (0948), and what a publication does with the marks: it works out the
links of marked albums only, uses up the marks it read in its own transaction, and leaves them when it fails."""
from __future__ import annotations

import psycopg
import pytest

from music_app.services import copy_folder_links as links
from tests.e2e.support import isolatedPostgres
from tests.py.test_copy_links_after_each_change_postgres import _library_of_copies, _state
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
    ("a file goes missing", f"update library.local_track_files set scan_cache_stale = true where track_id = {_SONG}", {"Treasures Collection"}),
    ("a file moves", f"update library.local_track_files set private_path = 'Z:/Apart/song.flac' where track_id = {_SONG}", {"Treasures Collection"}),
    ("a file is labelled a loose track", f"update library.local_track_files set metadata = jsonb_build_object('scan_cache', jsonb_build_object('file_entry', jsonb_build_object('local_album_membership_problem', '{links.LOOSE_TRACK_LABEL}'))) where track_id = {_SONG}", {"Treasures Collection"}),
    ("a file is deleted", f"delete from library.local_track_files where track_id = {_SONG}", {"Treasures Collection"}),
    ("an album is renamed", f"update library.local_albums set title = 'Other Title' where id = {_SOURCE}", {"Other Title"}),
    ("an album's year changes", f"update library.local_albums set release_year = 1950 where id = {_SOURCE}", {"Treasures Collection"}),
    ("an album's artist changes", f"update library.local_albums set artist_id = (select id from library.local_artists where name = 'Alpha Band') where id = {_SOURCE}", {"Treasures Collection"}),
    ("an album becomes a stray copy", f"update library.local_albums set metadata = metadata || '{{\"stray_duplicate_of\": {{\"album_id\": 1}}}}' where id = {_SOURCE}", {"Treasures Collection"}),
    ("an album is deleted", f"delete from library.local_albums where id = {_SOURCE}", {"deleted"}),
)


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
            with connection.transaction(force_rollback=True):
                assert connection.execute(statement).rowcount > 0, write
                if (marked := _marked(connection)) != expected:
                    wrong.append((write, marked, expected))
        with connection.transaction(force_rollback=True):
            # The name of an artist, for the artist's albums that take their album artist from it.
            connection.execute("update library.local_albums set metadata = metadata - 'album_artist' where title = 'Box Set'")
            connection.execute("delete from library.copy_link_marks")
            connection.execute("update library.local_artists set name = 'Score Author' where name = 'Score Writer'")
            assert "Box Set" in _marked(connection)
    assert not wrong, "\n".join(map(str, wrong))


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
    finish = scoped._finish_publication

    def fail(*args, **kwargs):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(scoped, "_finish_publication", fail)
    with pytest.raises(Exception):
        _finish_live_reconciliation(copies.config)
    assert sent and all(albums == [source] for albums in sent)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == {"Treasures Collection"}
        linked = "select metadata ? 'incomplete_copy_of' as linked from library.local_albums where title = 'Suites Only'"
        assert connection.execute(linked).fetchone()["linked"] is True

    monkeypatch.setattr(scoped, "_finish_publication", finish)
    _finish_live_reconciliation(copies.config)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == set()
        assert connection.execute(linked).fetchone()["linked"] is False


def test_live_a_mark_made_after_the_read_stays(copies):
    from music_app.services import scoped_relation_projection as scoped

    with isolatedPostgres._connect(copies.setup_url) as connection:
        library = connection.execute(f"select library_id, id from library.local_albums where id = {_SOURCE}").fetchone()
        connection.execute(f"update library.local_albums set release_year = 1950 where id = {_SOURCE}")
        connection.commit()
        read = connection.execute("select album_id, marked_xid::text as marked_xid from library.copy_link_marks").fetchall()
        with isolatedPostgres._connect(copies.setup_url) as other:
            other.execute(f"update library.local_albums set release_year = 1951 where id = {_SOURCE}")
        scoped._refresh_marked_copy_links(connection, library["library_id"], [library["id"]], [dict(row) for row in read])
        left = connection.execute("select marked_xid::text as marked_xid from library.copy_link_marks").fetchall()
    assert len(read) == 1 and len(left) == 1 and left[0]["marked_xid"] != read[0]["marked_xid"]


def test_live_marks_without_a_journal_row_are_taken_by_the_next_replay(copies, monkeypatch):
    """A full publication empties the journal without working the links out: its albums' marks stay for a replay."""
    with isolatedPostgres._connect(copies.setup_url) as connection:
        connection.execute(f"update library.local_tracks set title = 'Another Song' where id = {_SONG}")
        connection.execute("delete from library.local_relation_dirty_albums")
        connection.execute("update library.local_albums set cover_path = 'Z:/Covers/other.jpg' where title = 'Box Set'")
        connection.execute("""select library.mark_relation_albums_dirty(array[library_id], array[id], array[album_key])
            from library.local_albums where title = 'Box Set'""")
    _finish_live_reconciliation(copies.config)
    with isolatedPostgres._connect(copies.setup_url) as connection:
        assert _marked(connection) == set()
        assert not any(row["copy_of"] for row in _state(connection)[0] if row["title"] == "Suites Only")
