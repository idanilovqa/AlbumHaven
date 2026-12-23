"""A restored library image carries transaction ids stamped by the server that built it (run 51083253457).

The shard's own server may not have reached them yet: its journal rows would then never drain, so the guard refuses
the image. The restore advances this server past the highest stamped id first; the guard still runs after it.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.py.test_functional_golden_image import image
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip


@pytest.fixture
def stamped_ahead(monkeypatch):
    """A journal table whose one row carries an id this server reaches only after `gap` more transactions."""
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    schema = f"xid_image_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(setup_url, autocommit=True) as connection:
        connection.execute(f'create schema "{schema}"')
        connection.execute(f'create table "{schema}".journal (marked_xid pg_catalog.xid8)')

        def stamp(gap):
            current = int(str(connection.execute("select pg_catalog.pg_current_xact_id()").fetchone()[0]))
            connection.execute(f'insert into "{schema}".journal values (%s::xid8)', (str(current + gap),))
            return current + gap

        try:
            yield connection, stamp
        finally:
            connection.execute(f'drop schema "{schema}" cascade')


def _journal(connection):
    schema = connection.execute("select nspname from pg_catalog.pg_namespace where nspname like 'xid_image_%'").fetchone()[0]
    return f'"{schema}".journal'


def _current(connection):
    return int(str(connection.execute("select pg_catalog.pg_current_xact_id()").fetchone()[0]))


def test_live_the_guard_refuses_an_image_stamped_ahead_of_this_server(stamped_ahead):
    connection, stamp = stamped_ahead
    stamp(3000)
    with pytest.raises(RuntimeError, match="carries transaction ids this server has not reached"):
        image.require_server_past_image_xids(connection, "ready")


def test_live_the_restore_advances_this_server_past_the_image_before_the_guard(stamped_ahead):
    connection, stamp = stamped_ahead
    highest = stamp(3000)
    # An old stamp whose text sorts after the newest one ('9' > '1...'): the highest is the largest id, not the
    # last string.
    connection.execute(f"insert into {_journal(connection)} values ('9'::xid8)")
    advanced = image.advance_server_past_image_xids(connection, "ready")
    assert _current(connection) > highest
    assert 2990 <= advanced["xid_gap"] <= 3000
    assert advanced["xids_used"] >= advanced["xid_gap"]
    assert advanced["advance_ms"] >= 0
    image.require_server_past_image_xids(connection, "ready")
    # A server already past the image uses no ids.
    assert image.advance_server_past_image_xids(connection, "ready") == {"xid_gap": 0, "xids_used": 0, "advance_ms": 0}


def test_live_rows_without_a_stamp_do_not_hide_the_highest_one(stamped_ahead):
    connection, stamp = stamped_ahead
    # Run 51154232605: an empty stamp sorts first in descending order.
    connection.execute(f"insert into {_journal(connection)} values (null)")
    assert image.advance_server_past_image_xids(connection, "ready") == {"xid_gap": 0, "xids_used": 0, "advance_ms": 0}
    highest = stamp(3000)
    assert image.advance_server_past_image_xids(connection, "ready")["xid_gap"] >= 2990
    assert _current(connection) > highest
    image.require_server_past_image_xids(connection, "ready")


def test_live_a_gap_past_the_limit_stops_without_burning_ids(stamped_ahead):
    connection, stamp = stamped_ahead
    stamp(5000)
    before = _current(connection)
    with pytest.raises(RuntimeError, match=r"is \d+ transaction ids past this server; the limit is 1000"):
        image.advance_server_past_image_xids(connection, "ready", limit=1000)
    assert _current(connection) - before < 10
