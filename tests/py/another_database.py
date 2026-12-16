"""A second database on the server of a test's own database, for checks that a read stays inside its database.

Locks, pg_locks and the snapshot horizon are server-wide; production keeps one Album Haven database per server,
but a test server holds several. The second database is the job's pristine contract database: the session opened
here only takes an advisory lock or a transaction id and writes nothing.
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

import psycopg
import pytest

CONTRACT_URL_ENV = "ALBUM_HAVEN_POSTGRES_CONTRACT_DATABASE_URL"


def connect_to_another_database(own_url: str) -> psycopg.Connection:
    """A connection to another database on ``own_url``'s server; the caller closes it."""
    url = os.environ.get(CONTRACT_URL_ENV, "").strip()
    if not url:
        pytest.skip(f"A second database on the same server needs {CONTRACT_URL_ENV}.")
    own, other = urlparse(own_url), urlparse(url)
    assert (other.hostname, other.port) == (own.hostname, own.port), "the second database must share the server"
    assert other.path != own.path, "the second database must not be the test's own"
    return psycopg.connect(url)
