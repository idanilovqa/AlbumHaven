"""What a seed wrote, table by table, for proofs that two ways of seeding leave the same rows.

A digest is a table's row count and one hash of its rows in a fixed order. Clock and transaction-id columns are
left out: they differ between two runs of the same seed. Everything else is compared, the ids too, so both
runs start from the same sequence positions (`sequence_positions`, `restore_sequences`).
"""
from __future__ import annotations

from psycopg import sql

_CLOCK_AND_TRANSACTION_TYPES = ("timestamptz", "timestamp", "xid", "xid8")


def table_digests(connection) -> dict[str, tuple[int, str]]:
    """{"schema.table": (rows, hash)} for every application table the connection's role can read, as the
    connection's open transaction sees them."""
    tables = connection.execute(
        """select t.table_schema, t.table_name,
                  coalesce(array_agg(c.column_name::text) filter (where c.udt_name::text = any(%s::text[])),
                           array[]::text[]) as left_out
           from information_schema.tables t
           join information_schema.columns c on c.table_schema = t.table_schema and c.table_name = t.table_name
           where t.table_type = 'BASE TABLE'
             and t.table_schema not in ('pg_catalog', 'information_schema')
             and has_table_privilege(format('%%I.%%I', t.table_schema, t.table_name), 'select')
           group by t.table_schema, t.table_name order by t.table_schema, t.table_name""",
        (list(_CLOCK_AND_TRANSACTION_TYPES),),
    ).fetchall()
    digests = {}
    for table in tables:
        row = connection.execute(
            sql.SQL(
                """select count(*) as row_count,
                          md5(coalesce(string_agg(row_text, chr(10) order by row_text collate "C"), '')) as digest
                   from (select (to_jsonb(source) - %s::text[])::text as row_text from {} source) row_texts"""
            ).format(sql.Identifier(table["table_schema"], table["table_name"])),
            (table["left_out"],),
        ).fetchone()
        digests[f"{table['table_schema']}.{table['table_name']}"] = (int(row["row_count"]), row["digest"])
    return digests


def sequence_positions(connection) -> dict[tuple[str, str], tuple[int | None, int]]:
    """Every sequence's last value (None before its first use) and start value."""
    return {
        (row["schemaname"], row["sequencename"]): (row["last_value"], row["start_value"])
        for row in connection.execute(
            """select schemaname, sequencename, last_value, start_value from pg_sequences
               where schemaname not in ('pg_catalog', 'information_schema')""").fetchall()
    }


def restore_sequences(connection, positions) -> None:
    """Moves every sequence that advanced since `positions` back to it: a rolled-back insert keeps the values it
    drew, and the next run of the same seed must draw the same ids."""
    current = sequence_positions(connection)
    for name, (last_value, start_value) in positions.items():
        if current[name][0] == last_value:
            continue
        connection.execute(
            "select setval(%s::regclass, %s::bigint, %s)",
            (sql.Identifier(*name).as_string(connection), last_value if last_value is not None else start_value,
             last_value is not None),
        )
