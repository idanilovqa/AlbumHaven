"""Live contracts for migration 0189 and the change-event repository.

CI supplies its isolated, fully migrated contract database as
ALBUM_HAVEN_POSTGRES_CONTRACT_DATABASE_URL (app role) and DATABASE_MIGRATOR_URL. Every test
creates its own accounts and libraries and removes only those; change rows cascade with them.
"""
from __future__ import annotations

import asyncio
import os
import re
import select
import uuid
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from music_app.services.library_change_broker import stream_library_changes
from music_app.services.library_change_events_postgres import LibraryChangeEventRepository


@pytest.fixture
def pg():
    import psycopg
    from psycopg.rows import dict_row

    url = os.environ.get("ALBUM_HAVEN_POSTGRES_CONTRACT_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("Live change-event contract requires the CI isolated Postgres contract URL.")
    parsed = urlparse(url)
    assert parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    assert re.fullmatch(r"(?:album_haven_ci_|pytest_|album_haven_fake_e2e)[a-z0-9_]*", parsed.path.lstrip("/"))
    setup_url = os.environ.get("DATABASE_MIGRATOR_URL", "").strip()
    assert setup_url, "CI provisioning must supply DATABASE_MIGRATOR_URL for uniquely owned fixture cleanup"
    assert urlparse(setup_url).path == parsed.path

    def connect(*, autocommit=False, setup=False):
        return psycopg.connect(setup_url if setup else url, row_factory=dict_row, autocommit=autocommit)

    token = uuid.uuid4().hex
    accounts, libraries = [], []
    try:
        with connect(setup=True) as connection:
            for index in range(2):
                name = f"live-events-{token}-{index}"
                accounts.append(connection.execute(
                    "insert into app.accounts(display_name,username_display,username_normalized,contact_email,"
                    "contact_email_normalized) values (%s,%s,%s,%s,%s) returning id",
                    (name, name, name, f"{name}@example.test", f"{name}@example.test"),
                ).fetchone()["id"])
            for index in range(2):
                libraries.append(connection.execute(
                    "insert into library.libraries(owner_account_id,name,metadata) values (%s,%s,%s::jsonb) returning id",
                    (accounts[0], f"live-events-{token}-{index}", '{"inventory_mutation_revision": 3}'),
                ).fetchone()["id"])
        yield SimpleNamespace(
            connect=connect,
            accounts=accounts,
            libraries=libraries,
            repository=LibraryChangeEventRepository({"ALBUM_HAVEN_APP_DATABASE_URL": url}),
        )
    finally:
        with connect(setup=True) as connection:
            for library in libraries:
                connection.execute("delete from library.libraries where id = %s", (library,))
            for account in accounts:
                connection.execute("delete from app.accounts where id = %s", (account,))


def _events(pg, connection):
    return connection.execute(
        "select revision, library_id, account_id, kinds, refs from library.change_events "
        "where library_id = any(%s) or account_id = any(%s) order by revision",
        (pg.libraries, pg.accounts),
    ).fetchall()


def _bump_inventory(connection, library_id):
    connection.execute(
        "update library.libraries set metadata = jsonb_set(metadata, '{inventory_mutation_revision}', "
        "to_jsonb(coalesce((metadata ->> 'inventory_mutation_revision')::bigint, 0) + 1)) where id = %s",
        (library_id,),
    )


def _save_preference(connection, account_id, library_id, track_key):
    connection.execute(
        "insert into app.track_preferences(account_id, library_id, track_key, love_tier) values (%s,%s,%s,'loved')",
        (account_id, library_id, track_key),
    )


def test_inventory_revision_bump_records_one_library_event_at_commit_and_notifies(pg):
    library = pg.libraries[0]
    with pg.connect(autocommit=True) as listener:
        listener.execute("listen album_haven_library_changes")
        with pg.connect() as writer:
            _bump_inventory(writer, library)
            _bump_inventory(writer, library)
            assert _events(pg, writer) == []  # recorded only when the transaction commits
        select.select([listener.pgconn.socket], [], [], 5)
        payloads = [notice.payload for notice in listener.notifies(timeout=1)]
    with pg.connect() as reader:
        events = _events(pg, reader)
    assert [(e["library_id"], e["account_id"], e["kinds"], e["refs"]) for e in events] == [
        # Each bump names the revision it wrote, so a page keeps details fetched at or after it.
        (library, None, ["inventory"], {"inventory_revisions": ["4", "5"]}),
    ]
    assert str(events[0]["revision"]) in payloads


def test_rolled_back_write_records_nothing(pg):
    with pg.connect() as writer:
        _bump_inventory(writer, pg.libraries[0])
        writer.rollback()
    with pg.connect(setup=True) as reader:
        assert _events(pg, reader) == []
        assert reader.execute("select count(*) as n from library.change_event_pending").fetchone()["n"] == 0


def test_one_transaction_merges_kinds_and_identities_into_one_event_per_audience(pg):
    library, account = pg.libraries[0], pg.accounts[0]
    with pg.connect() as writer:
        _bump_inventory(writer, library)
        writer.execute(
            "update library.libraries set metadata = metadata || '{\"cover_mutation_revision\": 2}' where id = %s",
            (library,),
        )
        _save_preference(writer, account, library, "track-b")
        _save_preference(writer, account, library, "track-a")
    with pg.connect() as reader:
        events = {(e["library_id"], e["account_id"]): e for e in _events(pg, reader)}
    assert set(events) == {(library, None), (library, account)}
    assert events[(library, None)]["kinds"] == ["inventory", "covers"]
    assert events[(library, None)]["refs"] == {"inventory_revisions": ["4"]}
    assert events[(library, account)]["kinds"] == ["track_preferences"]
    assert events[(library, account)]["refs"] == {"track_refs": ["track-a", "track-b"]}


def test_a_cover_save_counted_in_its_own_table_records_a_covers_event(pg):
    # FTC-COVERS-018 (CI 47661614163): cover saves count in library.cover_mutation_revisions (0119), so an automatic
    # cover applied while Album Details was open reached no open page.
    library = pg.libraries[0]
    with pg.connect() as writer:
        for _ in range(2):
            writer.execute(
                """insert into library.cover_mutation_revisions as revisions (library_id, cover_mutation_revision)
                   values (%s, 1) on conflict (library_id)
                   do update set cover_mutation_revision = revisions.cover_mutation_revision + 1""",
                (library,),
            )
    with pg.connect() as reader:
        events = _events(pg, reader)
    assert [(e["library_id"], e["account_id"], e["kinds"], e["refs"]) for e in events] == [
        (library, None, ["covers"], {}),
    ]


def test_a_re_keyed_row_names_its_old_and_new_identity(pg):
    # A tag save that renames an album moves its ratings to the new key; readers refresh both albums only.
    library, account = pg.libraries[0], pg.accounts[0]
    with pg.connect() as writer:
        _save_preference(writer, account, library, "old-key")
    since = pg.repository.head()
    with pg.connect() as writer:
        writer.execute(
            "update app.track_preferences set track_key = 'new-key' where account_id = %s and track_key = 'old-key'",
            (account,),
        )
    page = pg.repository.read_since(library_id=library, account_id=account, since=since)
    assert [(event.kinds, event.refs) for event in page.events] == [
        (("track_preferences",), {"track_refs": ["new-key", "old-key"]}),
    ]


def test_more_than_two_hundred_identities_become_a_bulk_change(pg):
    library, account = pg.libraries[0], pg.accounts[0]
    with pg.connect() as writer:
        writer.execute(
            "insert into app.track_preferences(account_id, library_id, track_key) "
            "select %s, %s, 'track-' || n from generate_series(1, 201) n",
            (account, library),
        )
    with pg.connect() as reader:
        (event,) = _events(pg, reader)
    assert (event["kinds"], event["refs"]) == (["track_preferences"], {"bulk": ["track_preferences"]})


def test_statements_touching_no_rows_record_nothing(pg):
    with pg.connect() as writer:
        writer.execute("update app.track_preferences set love_tier = 'loved' where account_id = %s", (pg.accounts[1],))
    # The app role has no DELETE on saved loops (0001 grants select, insert, update); the owner's delete fires
    # the same statement trigger.
    with pg.connect(setup=True) as owner:
        owner.execute("delete from app.saved_loops where account_id = %s", (pg.accounts[1],))
    with pg.connect() as reader:
        assert _events(pg, reader) == []


def test_reader_sees_its_library_and_own_account_events_in_revision_order(pg):
    (library, other_library), (account, other_account) = pg.libraries, pg.accounts
    since = pg.repository.head()
    with pg.connect() as writer:
        _bump_inventory(writer, library)
    with pg.connect() as writer:
        _bump_inventory(writer, other_library)
    with pg.connect() as writer:
        _save_preference(writer, other_account, library, "theirs")
    with pg.connect() as writer:
        _save_preference(writer, account, library, "mine")

    page = pg.repository.read_since(library_id=library, account_id=account, since=since)

    assert page.resync is False
    assert [(event.kinds, event.refs) for event in page.events] == [
        (("inventory",), {"inventory_revisions": ["4"]}),
        (("track_preferences",), {"track_refs": ["mine"]}),
    ]
    assert page.events[0].revision < page.events[1].revision
    assert page.head == pg.repository.head() == page.events[-1].revision


def test_reader_must_resync_when_its_cursor_cannot_be_replayed(pg):
    library, account = pg.libraries[0], pg.accounts[0]
    since = pg.repository.head()
    for _ in range(3):
        with pg.connect() as writer:
            _bump_inventory(writer, library)
    head = pg.repository.head()

    assert pg.repository.read_since(library_id=library, account_id=account, since=since, limit=2).resync is True
    assert pg.repository.read_since(library_id=library, account_id=account, since=head + 5).resync is True

    with pg.connect(setup=True) as connection:
        connection.execute(
            "update library.change_events set created_at = now() - interval '25 hours' "
            "where library_id = %s and revision < %s",
            (library, head),
        )
    assert pg.repository.prune() >= 2
    assert pg.repository.read_since(library_id=library, account_id=account, since=since).resync is True
    page = pg.repository.read_since(library_id=library, account_id=account, since=head - 1)
    assert (page.resync, [event.revision for event in page.events]) == (False, [head])


def test_a_library_quiet_past_the_retention_keeps_its_head_and_reloads_no_page(pg):
    # CI 52122619089: every event of the restored library was older than a day, so the start pruned them all and the
    # head fell to 0, below what was pruned. Each page then read a resync, on opening and again at every keepalive,
    # and loaded its whole view again although nothing had changed.
    library, account = pg.libraries[0], pg.accounts[0]
    with pg.connect() as writer:
        _bump_inventory(writer, library)
    head = pg.repository.head()

    with pg.connect(setup=True) as connection:
        @contextmanager
        def same_transaction(*_args, **_kwargs):
            yield connection

        # Every event of the database is aged in this one transaction, which is rolled back at the end.
        repository = LibraryChangeEventRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "one"}, connect=same_transaction)
        connection.execute("update library.change_events set created_at = now() - interval '25 hours'")
        assert repository.prune() >= 1
        assert connection.execute("select count(*) as n from library.change_events").fetchone()["n"] == 0

        assert repository.head() == head
        missed = repository.read_since(library_id=library, account_id=account, since=head - 1)
        assert (missed.resync, missed.head) == (True, head)

        for since in (head, None):  # a page that knows the head, and one drawn before the server knew it
            assert _frames_of_a_quiet_stream(repository, library, account, since, keepalives=5) == []
        connection.rollback()


def _frames_of_a_quiet_stream(repository, library, account, since, *, keepalives):
    """What an open page is sent, besides keepalives, while nothing changes."""
    waits = []

    async def scenario():
        async def read_page(cursor):
            return repository.read_since(library_id=library, account_id=account, since=cursor)

        async def wait_for_change(_timeout):
            waits.append(1)
            return False

        async def left():
            return len(waits) >= keepalives

        async def allowed():
            return True

        return [frame async for frame in stream_library_changes(
            since=since, read_page=read_page, wait_for_change=wait_for_change, authorized=allowed, is_disconnected=left,
        )]

    frames = asyncio.run(scenario())
    assert len(waits) == keepalives
    return [frame for frame in frames if "event:" in frame]


def test_a_transaction_that_suppresses_change_events_records_none(pg):
    with pg.connect() as writer:
        writer.execute("select set_config('album_haven.suppress_change_events', 'on', true)")
        _bump_inventory(writer, pg.libraries[0])
        _save_preference(writer, pg.accounts[0], pg.libraries[0], "restored")
    with pg.connect(setup=True) as reader:
        assert _events(pg, reader) == []
        assert reader.execute("select count(*) as n from library.change_event_pending").fetchone()["n"] == 0


def test_deleting_a_library_commits_and_leaves_no_event_naming_it(pg):
    with pg.connect(setup=True) as connection:
        doomed = connection.execute(
            "insert into library.libraries(owner_account_id,name,metadata) values (%s,%s,'{}'::jsonb) returning id",
            (pg.accounts[0], f"live-events-doomed-{uuid.uuid4().hex}"),
        ).fetchone()["id"]
    with pg.connect(setup=True) as connection:
        _bump_inventory(connection, doomed)
        connection.execute("delete from library.libraries where id = %s", (doomed,))
    with pg.connect() as connection:
        assert connection.execute(
            "select count(*) as n from library.change_events where library_id = %s", (doomed,),
        ).fetchone()["n"] == 0


def _pending_reads(connection):
    row = connection.execute(
        "select coalesce(idx_scan, 0) + coalesce(seq_scan, 0) as reads from pg_catalog.pg_stat_xact_user_tables "
        "where schemaname = 'library' and relname = 'change_event_pending'"
    ).fetchone()
    return int(row["reads"]) if row else 0


def test_only_a_transactions_first_change_writes_its_pending_row(pg):
    # 0382: each later write statement no longer reads the pending row back through its conflict check
    # (one row per loop write in the bounded-interaction counts).
    library = pg.libraries[0]
    with pg.connect() as writer:
        _bump_inventory(writer, library)
        after_first = _pending_reads(writer)
        _bump_inventory(writer, library)
        _bump_inventory(writer, library)
        assert _pending_reads(writer) == after_first
    with pg.connect() as reader:
        events = _events(pg, reader)
    assert [(e["library_id"], e["kinds"], e["refs"]) for e in events] == [
        (library, ["inventory"], {"inventory_revisions": ["4", "5", "6"]}),
    ]


def test_a_change_rolled_back_to_a_savepoint_leaves_the_next_change_its_event(pg):
    library = pg.libraries[0]
    with pg.connect() as writer:
        with writer.transaction():
            writer.execute("savepoint attempt")
            _bump_inventory(writer, library)
            writer.execute("rollback to savepoint attempt")
            _bump_inventory(writer, library)
    with pg.connect(setup=True) as reader:
        events = _events(pg, reader)
        assert reader.execute("select count(*) as n from library.change_event_pending").fetchone()["n"] == 0
    assert [(e["library_id"], e["kinds"], e["refs"]) for e in events] == [
        (library, ["inventory"], {"inventory_revisions": ["4"]}),
    ]
