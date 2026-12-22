"""A Problematic Files item says when its album has a change the index has not evaluated yet (FTC-UTIL-PROBLEMS-017).

A read evaluates the albums a save marked only when no other evaluator holds the index lock, and it never
waits for one. While the background pass holds it, the read serves the item as it was before the save. The
item then carries ``pending`` so the client keeps the save's own answer for that album instead of this row.
"""
from __future__ import annotations

import json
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


def test_live_a_change_no_pass_took_reaches_the_open_list_through_the_status_poll(index, monkeypatch):
    """FTC-UTIL-PROBLEMS-014: the watcher's pass found another evaluator holding the lock and ended without
    evaluating, so its change waited with no pass queued and the revision an open list follows never moved."""
    module, repository = index["module"], index["repository"]
    queued = []
    monkeypatch.setattr(module, "queue_maintenance", queued.append)
    before = module.revision(repository)

    with _evaluator_holding_the_lock(index):
        _mark(index, index["albums"]["Album B"])
        module._maintain(repository)
    assert queued == [], "the pass that found the lock held queued another"

    with module.library_scan(repository):
        assert module.revision(repository) == before
        assert queued == [], "a poll during a scan leaves the marks to the scan's end"
    assert queued == [repository]
    queued.clear()

    assert module.revision(repository) == before
    assert queued == [repository], "the poll did not hand the waiting change to the background pass"
    module._maintain(queued.pop())
    assert module.revision(repository) != before
    assert queued == [], "nothing waits any more"


def test_live_the_status_poll_reads_a_few_rows_whatever_the_planner_believes_is_marked(index):
    """Every open page polls it. Statistics taken while every loose group was marked outlive the pass that
    evaluated them; the read must not walk the evaluated groups then."""
    def scanned(node):
        own = 0
        if node.get("Relation Name"):
            own = (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
        return own + sum(scanned(child) for child in node.get("Plans", []))

    with psycopg.connect(index["setup_url"], autocommit=True) as connection:
        connection.execute(
            """insert into library.problematic_loose_groups (library_id, item_key, root_id, folder, marked_xid)
               select library_id, 'group ' || n, id, 'folder ' || n, pg_current_xact_id()
               from (select library_id, id from library.library_roots limit 1) root, generate_series(1, 5000) n""")
        connection.execute("analyze library.problematic_loose_groups")
        connection.execute("update library.problematic_loose_groups set marked_xid = null")
        [[plan]] = connection.execute(
            "explain (analyze, format json) " + index["module"]._REVISION_SQL).fetchone()
    assert scanned(plan["Plan"]) <= 6


def test_live_a_pass_that_evaluated_changes_logs_one_line_with_its_time_and_one_without_any_none(index, caplog):
    caplog.set_level("INFO")

    def lines():
        return [json.loads(record.args[0]) for record in caplog.records
                if record.getMessage().startswith("Problematic Files changes evaluated")]

    for album_id in index["albums"].values():
        _mark(index, album_id)
    index["module"]._maintain(index["repository"])
    [line] = lines()
    assert (line["changes"], line["waiting"]) == (2, 0)
    assert line["elapsed_ms"] >= 0 and line["cpu_ms"] >= 0
    index["module"]._maintain(index["repository"])
    assert len(lines()) == 1
