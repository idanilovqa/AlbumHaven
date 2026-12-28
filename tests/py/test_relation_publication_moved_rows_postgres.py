"""A full relation publication reads the stored rows' ids by page and writes and deletes at those ids afterwards.
A row that another connection moves in between ends up right all the same, and the publication locks keep every
other publication waiting from the first page on."""
from __future__ import annotations

import psycopg
import pytest

from music_app.services import relation_projection_postgres as relations
from music_app.services import scoped_relation_projection as publication
from tests.e2e.support import isolatedPostgres
from tests.py.test_full_rescan_relation_publication_diff import isolated_library  # noqa: F401 - fixture

_TABLES = {
    "facts": ("library.local_relation_album_facts", publication._FACT_COLUMNS, publication._FACT_KEY,
              publication._write_facts_diff),
    "entries": ("library.local_relation_projection_entries", publication._ENTRY_COLUMNS, publication._ENTRY_KEY,
                publication._write_entries_diff),
}


@pytest.fixture(params=sorted(_TABLES))
def stored(request, isolated_library):  # noqa: F811
    """One published table of a library of 30 albums: its records, and the connection that writes them again."""
    setup_url, build = isolated_library
    library = build(11)
    for _ in range(30):
        library.add_album()
    library.full_rescan()
    table, columns, key, write = _TABLES[request.param]
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute(
            "select id from library.libraries where library_kind = 'local'").fetchone()["id"]
        yield _Stored(setup_url, connection, library_id, table, columns, key, write)
        connection.rollback()


class _Stored:
    def __init__(self, setup_url, connection, library_id, table, columns, key, write):
        self.setup_url, self.connection, self.library_id = setup_url, connection, library_id
        self.table, self.columns, self.write = table, columns, write
        self.names = [name for name, _type in columns]
        self.key = [name for name, _type in key]
        self.key_columns = key

    def records(self):
        return [dict(row) for row in self.connection.execute(
            f"select {','.join(self.names)} from {self.table} where library_id = %s order by {','.join(self.key)}",
            (self.library_id,)).fetchall()]

    def row_ids(self):
        return {self.key_of(row): row["ctid"] for row in self.connection.execute(
            f"select ctid::text as ctid, {','.join(self.key)} from {self.table} where library_id = %s",
            (self.library_id,)).fetchall()}

    def key_of(self, record):
        return tuple(record[name] for name in self.key)

    def moved_by_another_connection(self, record):
        """The row gets another value, and so another row id, in a transaction of its own."""
        with isolatedPostgres._connect(self.setup_url) as other:
            moved = other.execute(
                f"update {self.table} set low_value_keys = array['changed meanwhile'] where library_id = %(library_id)s and "
                + " and ".join(f"{name} = %({name})s" for name in self.key),
                {"library_id": self.library_id, **{name: record[name] for name in self.key}}).rowcount
            other.commit()
        assert moved == 1

    def write_with(self, monkeypatch, records, *, after_the_pages=lambda: None, row_id=lambda _key, own: own):
        """Write ``records``; ``after_the_pages`` runs between the read of the row ids and the first write."""
        pages = publication.pages_by_key

        def read(*arguments, **options):
            for page in list(pages(*arguments, **options)):
                yield [{**row, "ctid": row_id(self.key_of(row), row["ctid"])} for row in page]
            after_the_pages()

        with monkeypatch.context() as patched:
            patched.setattr(publication, "pages_by_key", read)
            self.write(self.connection, self.library_id, records)


def test_a_wanted_row_changed_between_the_page_and_the_write_is_written(stored, monkeypatch):
    records = stored.records()
    before = stored.row_ids()

    stored.write_with(monkeypatch, records, after_the_pages=lambda: stored.moved_by_another_connection(records[9]))

    assert stored.records() == records
    changed = {key for key, row_id in stored.row_ids().items() if before[key] != row_id}
    assert changed == {stored.key_of(records[9])}, "no other row is written"


def test_an_unwanted_row_changed_between_the_page_and_the_delete_is_deleted(stored, monkeypatch):
    records = stored.records()
    wanted = records[:4] + records[6:]

    stored.write_with(monkeypatch, wanted, after_the_pages=lambda: stored.moved_by_another_connection(records[4]))

    assert stored.records() == wanted


def test_a_row_id_that_another_row_has_taken_deletes_nothing_of_that_row(stored, monkeypatch):
    """The unwanted row's id as its page gave it now belongs to a wanted row."""
    records = stored.records()
    gone, taken_by = stored.key_of(records[4]), stored.row_ids()[stored.key_of(records[7])]
    wanted = records[:4] + records[5:]

    stored.write_with(monkeypatch, wanted, row_id=lambda key, own: taken_by if key == gone else own)

    assert stored.records() == wanted


def test_a_row_id_that_another_row_has_taken_is_not_taken_for_equal(stored):
    """Two rows with the same values under two keys: the record whose row is gone is written, not skipped."""
    records = stored.records()
    missing, twin = records[2], records[3]
    record = {**twin, **{name: missing[name] for name in stored.key}}
    stored.connection.execute(
        f"delete from {stored.table} where library_id = %(library_id)s and "
        + " and ".join(f"{name} = %({name})s" for name in stored.key),
        {"library_id": stored.library_id, **{name: missing[name] for name in stored.key}})

    page = next(publication._json_pages([{**record, "stored_at": stored.row_ids()[stored.key_of(twin)]}]))
    stored.connection.execute(publication._write_changed_rows_sql(stored.table, stored.columns, stored.key_columns),
                              {"library_id": stored.library_id, "rows": page})

    assert stored.records() == [*records[:2], record, *records[3:]]


def test_another_publication_waits_from_the_first_page_on(isolated_library, monkeypatch):  # noqa: F811
    """What a second publication asks for first, asked while a rescan is between its pages and its writes."""
    setup_url, build = isolated_library
    library = build(11)
    for _ in range(10):
        library.add_album()
    library.full_rescan()
    pages, outcomes = publication.pages_by_key, {}

    def read(connection, table, *arguments, **options):
        yield from pages(connection, table, *arguments, **options)
        with isolatedPostgres._connect(setup_url) as other:
            other.execute("set lock_timeout = '200ms'")
            try:
                other.execute(relations.relation_projection_advisory_lock_sql())
                outcomes[table] = "went ahead"
            except psycopg.errors.LockNotAvailable:
                outcomes[table] = "waited"
            other.rollback()

    monkeypatch.setattr(publication, "pages_by_key", read)
    library.edit()
    library.full_rescan()

    assert {"library.local_relation_album_facts", "library.local_relation_projection_entries"} <= set(outcomes)
    assert set(outcomes.values()) == {"waited"}, outcomes


def test_a_stored_row_is_read_at_its_row_id_when_the_statistics_are_older_than_the_rows(isolated_library):  # noqa: F811
    setup_url, build = isolated_library
    library = build(11)
    library.add_album()
    library.full_rescan()
    table, columns, key, _write = _TABLES["facts"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"analyze {table}")
    for _ in range(300):
        library.add_album()
    library.full_rescan()

    with isolatedPostgres._connect(setup_url) as connection:
        plan = [row["QUERY PLAN"] for row in connection.execute(
            "explain " + publication._write_changed_rows_sql(table, columns, key),
            {"library_id": 1, "rows": "[]"}).fetchall()]
        connection.rollback()

    reads = [line.strip() for line in plan if " Scan " in line and "local_relation_album_facts" in line]
    assert len(reads) == 1 and "Tid Scan on local_relation_album_facts" in reads[0], "\n".join(plan)
