"""Measurement branch only, never for main: what the two rows-read probes share."""
import os
import re
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

import pytest
from psycopg.rows import tuple_row

from tests.e2e.support import isolatedPostgres

# A statement that reads whole tables per row may not hold the job: it is cancelled and its case says so.
os.environ["PGOPTIONS"] = (os.environ.get("PGOPTIONS", "") + " -c statement_timeout=900000").strip()

STARTED = time.monotonic()
FOLDER = Path(__file__).resolve().parents[2] / "test-results" / "regression-gates" / "focused"  # the uploaded results


PRIVATE = re.compile(r"(?<=')[A-Za-z]:[\\/][^']*|(?<=\")[A-Za-z]:[\\/][^\"]*|\b[A-Za-z]:[\\/][^'\"\s,)]*|\b\w+://\S+|\b(?:host|hostaddr|port|user|password|dbname)=\S+")
# The trigger groups a case can switch off, to see what they read.
TRIGGERS = {
    "nojournal": {"local_artists": ("local_artists_empty_relation_dirty",), "local_albums": ("local_albums_relation_dirty",),
                  "local_tracks": ("local_tracks_relation_dirty",), "local_track_files": ("local_files_relation_dirty",),
                  "local_album_featured_artists": ("local_featured_relation_dirty",)},
    "neither": {},
    "notrigger": {"local_tracks": ("local_tracks_relation_dirty",)},
    "noattention": {table: tuple(f"{table}_musicbrainz_attention_{event}" for event in ("insert", "update"))
                    for table in ("local_albums", "local_tracks")},
}


for one in ("nojournal", "noattention"):
    for changed_table, trigger_names in TRIGGERS[one].items():
        TRIGGERS["neither"][changed_table] = TRIGGERS["neither"].get(changed_table, ()) + trigger_names

ATTENTION = "library.refresh_musicbrainz_artist_attention(bigint, bigint)"
MARK = "library.mark_relation_album_dirty(bigint, bigint, text)"
# Each condition that a library-wide index can answer instead of the row's own key: `+ 0` leaves only that key.
# `offset 0` keeps the EXISTS a lookup per album; without it the planner may hash every track of the library.
KEYED = {
    ATTENTION: (("artists.library_id = p_library_id", "artists.library_id + 0 = p_library_id", 2),
                ("tracks.library_id = albums.library_id and tracks.album_id = albums.id)",
                 "tracks.library_id + 0 = albums.library_id and tracks.album_id = albums.id offset 0)", 1),
                ("albums.library_id = p_library_id", "albums.library_id + 0 = p_library_id", 1)),
    MARK: (("albums.library_id=selected_library_id", "albums.library_id + 0=selected_library_id", 2),
           ("albums.library_id=libraries.id", "albums.library_id + 0=libraries.id", 1)),
}
# Cure candidates, on the throwaway database only: keyed body, function setting.
CURES = {"base": (False, None), "setting": (False, "plan_cache_mode = force_custom_plan"), "keyed": (True, None),
         "keyed+setting": (True, "plan_cache_mode = force_custom_plan"), "keyed+noseq": (True, "enable_seqscan = off")}
KEYED_FUNCTIONS = {"keyed-attention": (ATTENTION,)}  # a keyed body for these alone
ORIGINALS = {}


def install_cure(setup_url, name):
    keyed, setting = CURES.get(name, (True, None))
    with isolatedPostgres._connect(setup_url) as connection:
        for function in (ATTENTION, MARK):
            if function not in ORIGINALS:
                ORIGINALS[function] = connection.cursor(row_factory=tuple_row).execute(
                    "select pg_get_functiondef(%s::regprocedure)", (function,)).fetchone()[0]
            body = ORIGINALS[function]
            for before, after, count in KEYED[function] if keyed and function in KEYED_FUNCTIONS.get(name, KEYED) else ():
                assert body.count(before) == count, f"{function}: {before} found {body.count(before)} times"
                body = body.replace(before, after)
            connection.cursor().execute(body)
            if setting:
                connection.execute(f"alter function {function} set {setting}")


def private(text):
    """No path or connection detail reaches the log, from a plan or an error text either."""
    return PRIVATE.sub("<private>", text)


def switch_off_triggers(connection, group):
    """Every group on, then this one off: no case keeps an earlier case's setting."""
    for name, tables in sorted(TRIGGERS.items(), key=lambda item: item[0] == group):
        for table, triggers in tables.items():
            for trigger in triggers:
                connection.execute(f"alter table library.{table} {'disable' if name == group else 'enable'} trigger {trigger}")


@contextmanager
def plain_failure():
    """A failure names its error and lines of code only: pytest's own traceback prints fixtures with their addresses."""
    try:
        yield
    except Exception as error:
        lines = " < ".join(f"{Path(step.filename).name}:{step.lineno}" for step in reversed(traceback.extract_tb(error.__traceback__)))
        message = private(f"{type(error).__name__}: {str(error).splitlines()[:1]} at {lines}"[:900])
    else:
        return
    pytest.fail(message, pytrace=False)


class Report:
    """Every line goes to the job's log at once and to a file in the uploaded results."""

    def __init__(self, name, capfd):
        FOLDER.mkdir(parents=True, exist_ok=True)
        self.path, self.capfd = FOLDER / f"{name}.txt", capfd

    def __call__(self, text):
        text = private(text)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")
        with self.capfd.disabled():
            print(text, flush=True)


def uncountable(sql):
    """Statements that open, set up or end a transaction: a counting query beside them would change it. They read no rows."""
    return sql.lstrip().lower().startswith(("set ", "begin", "start transaction", "commit", "rollback"))


def countable(connection):
    """Counters are read also before a transaction's first statement: a backend keeps the counts of its earlier
    transactions for up to a second, and they would be booked to that statement."""
    return not connection.closed and connection.info.transaction_status in (0, 1, 2)


def spent_minutes():
    return (time.monotonic() - STARTED) / 60


def set_autovacuum(connection, enabled):
    """Off: no background analyze changes what the planner believes between two statements. Set in every case,
    because a baseline that is emptied, not replayed, keeps the earlier case's setting."""
    tables = connection.cursor(row_factory=tuple_row).execute(
        """select format('%I.%I', schemaname, tablename) from pg_tables
           where schemaname in ('library', 'app') and pg_has_role(current_user, tableowner, 'usage')""").fetchall()
    for (table,) in tables:
        connection.execute(f"alter table {table} set (autovacuum_enabled = {str(enabled).lower()})")


def believes(setup_url, tables):
    """Per table: the rows the planner assumes (-1: never analyzed), columns with statistics, background analyzes."""
    with isolatedPostgres._connect(setup_url) as connection:
        rows = connection.cursor(row_factory=tuple_row).execute(
            """select c.relname, c.reltuples::bigint,
                      (select count(*) from pg_stats s where s.schemaname = 'library' and s.tablename = c.relname),
                      coalesce(pg_stat_get_autoanalyze_count(c.oid), 0)
               from pg_class c where c.relnamespace = 'library'::regnamespace and c.relname = any(%s) order by 1""",
            ([table.removeprefix("library.") for table in tables],)).fetchall()
        version = connection.info.server_version
    return f"[server {version}] " + ", ".join(
        f"{name} {tuples} ({columns} col stats, {auto} auto)" for name, tuples, columns, auto in rows)
