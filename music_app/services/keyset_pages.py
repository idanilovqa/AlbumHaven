"""Read a table's rows in key order, a page per statement, through the index of the key."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence


def pages_by_key(
    connection, table: str, scope: Mapping[str, object], key: Sequence[tuple[str, str]], page_rows: int,
    columns: Sequence[str] = (),
) -> Iterator[list[Mapping[str, object]]]:
    """The rows of ``table`` whose columns equal ``scope``, in pages of at most ``page_rows``: the ``key`` columns,
    given as (name, type), and ``columns``. ``scope`` and ``key`` together lead an index of the table."""
    names = [name for name, _type in key]
    matching = ' and '.join(f'{name}=%({name})s' for name in scope)
    after = f" and ({','.join(names)}) > ({','.join(f'%({name})s::{kind}' for name, kind in key)})"
    select = f"select {','.join([*names, *columns])} from {table} where {matching}"
    order = f" order by {','.join(names)} limit %(page_rows)s"
    params = {**scope, 'page_rows': page_rows}
    page = connection.execute(select + order, params).fetchall()
    while page:
        last = {name: page[-1][name] for name in names}
        yield page
        if len(page) < page_rows:
            return
        page = connection.execute(select + after + order, {**params, **last}).fetchall()
