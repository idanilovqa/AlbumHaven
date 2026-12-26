"""The search statement on a test's own connection double, and a look at the plan a search keeps."""
from __future__ import annotations

from psycopg import Connection, sql as composed
from psycopg._queries import PostgresQuery
from psycopg.adapt import Transformer

from music_app.services.postgres_connections import execute_on_one_plan


def search_statement_on_a_double(connection, query, params):
    """A double answers the search statement alone: the planner setting around it means nothing there."""
    if isinstance(getattr(connection, "_connection", connection), Connection):
        return execute_on_one_plan(connection, query, params)
    return connection.execute(query, params)


def explain_kept_plan(connection, query, params) -> dict:
    """EXPLAIN (ANALYZE, BUFFERS) of the plan `execute_on_one_plan` runs: made without the values, then run on them."""
    converted = PostgresQuery(Transformer(connection))
    converted.convert(query, params)
    connection.execute("set local plan_cache_mode = force_generic_plan")
    connection.execute(b"prepare explained_search as " + converted.query, prepare=False)
    try:
        values = composed.SQL(", ").join(composed.Literal(params[name]) for name in converted._order)
        return connection.execute(composed.SQL(
            "explain (analyze, buffers, format json) execute explained_search({})").format(values),
            prepare=False).fetchone()["QUERY PLAN"][0]
    finally:
        connection.execute("deallocate explained_search", prepare=False)
        connection.execute("set local plan_cache_mode to default")
