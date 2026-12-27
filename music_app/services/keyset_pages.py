"""Read a table's rows in key order, a page per statement, from one ordered read of the table."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence


def pages_by_key(
    connection, table: str, scope: Mapping[str, object], key: Sequence[tuple[str, str]], page_rows: int,
    columns: Sequence[str] = (),
) -> Iterator[list[Mapping[str, object]]]:
    """The rows of ``table`` whose columns equal ``scope``, in pages of at most ``page_rows``: the ``key`` columns,
    given as (name, type), and ``columns``. ``scope`` and ``key`` together lead an index of the table.

    The pages come from a server-side cursor in the caller's transaction, so the table is read once whatever plan it
    gets. As a statement per page that began after the last key, a table without statistics was fetched and sorted
    anew for every page."""
    names = ','.join([*(name for name, _type in key), *columns])
    order = ','.join(name for name, _type in key)
    with connection.cursor(name='pages_by_key') as cursor:
        cursor.execute(f"select {names} from {table} where {' and '.join(f'{name}=%({name})s' for name in scope)}"
                       f" order by {order}", scope)
        while page := cursor.fetchmany(page_rows):
            yield page
            if len(page) < page_rows:
                return
