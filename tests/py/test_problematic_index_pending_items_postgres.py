"""A Problematic Files item says when its album has a change the index has not evaluated yet (FTC-UTIL-PROBLEMS-017).

A read evaluates the albums a save marked only when no other evaluator holds the index lock, and it never
waits for one. While the background pass holds it, the read serves the item as it was before the save. The
item then carries ``pending`` so the client keeps the save's own answer for that album instead of this row.
"""
from __future__ import annotations

from contextlib import contextmanager

import psycopg
import pytest

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture
def index(watcher_repair_inventory, monkeypatch):
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture.seed(*(fixture.entry(f"Owner/Album {name}/01.flac", album=f"Album {name}") for name in "AB"))
    repository = PostgresLibraryBrowseRepository(fixture.config)
    problematic_index.prepare_for_serving(repository)
    with psycopg.connect(fixture.setup_url) as connection:
        rows = connection.execute("select id, library_id, title from library.local_albums order by title").fetchall()
    return {
        "module": problematic_index, "repository": repository, "setup_url": fixture.setup_url,
        "library_id": rows[0][1], "albums": {title: album_id for album_id, _library_id, title in rows},
    }


@contextmanager
def _evaluator_holding_the_lock(index):
    """Another evaluator's transaction, holding the index lock until it ends."""
    with psycopg.connect(index["setup_url"]) as connection:
        connection.execute("select pg_advisory_xact_lock(%s, %s::integer)",
                           (index["module"]._LOCK_NAMESPACE, index["library_id"]))
        yield
        connection.rollback()


def _mark(index, album_id):
    with psycopg.connect(index["setup_url"]) as connection:
        connection.execute("select library.mark_problematic_album_dirty(%s, %s)", (index["library_id"], album_id))


def _pending_by_name(index):
    items = index["module"].read_page(index["repository"], limit=50, after=None)
    assert items, "The index lists no item."
    return {item["name"]: item.get("pending", False) for item in items}


def test_live_an_item_whose_album_waits_for_the_index_is_pending_until_it_is_evaluated(index):
    assert _pending_by_name(index) == {"Album A": False, "Album B": False}

    with _evaluator_holding_the_lock(index):
        _mark(index, index["albums"]["Album A"])
        # The read cannot evaluate the mark while the other evaluator holds the lock: it serves the
        # stored item and says so.
        assert _pending_by_name(index) == {"Album A": True, "Album B": False}

    # The lock is free: the read evaluates the mark and the item is current again.
    assert _pending_by_name(index) == {"Album A": False, "Album B": False}


def test_live_the_index_revision_moves_only_when_an_evaluation_writes(index):
    """FTC-UTIL-PROBLEMS-014: a watcher's new album has no item yet, so no row can say ``pending``. The first page
    names the index revision it was read at and /status the current one; an open list reads again only when they
    differ. A change left waiting (here, while another evaluator holds the lock) does not move it."""
    def page_revision():
        return index["module"].read_first_page(index["repository"], limit=50)[2]

    before = page_revision()
    assert before is not None and index["module"].revision(index["repository"]) == before

    with _evaluator_holding_the_lock(index):
        _mark(index, index["albums"]["Album B"])
        assert page_revision() == before, "a read that evaluated nothing moved the revision"
        assert index["module"].revision(index["repository"]) == before

    # The lock is free: the read evaluates the mark itself, and the revision it was read at is the new one.
    after = page_revision()
    assert after != before, "the evaluation did not move the revision"
    assert index["module"].revision(index["repository"]) == after
    assert page_revision() == after
