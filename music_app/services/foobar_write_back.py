"""Backward sync: writes plays made in Album Haven into a closed foobar2000's statistics.

Only this module changes foobar2000's files. It writes while foobar2000 is closed, after a backup, in one
transaction that is read back before it is kept. Each listen has its own row, marked before the file changes and
confirmed after, so a crash or a retry writes no play twice. A written play is stored as Album Haven's own, so
reading it back adds nothing."""
from __future__ import annotations

import shutil
import sqlite3
import struct
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from music_app.services.foobar_database import (
    PLAY_TIMES_HEADER, PLAY_TIMES_TABLE, STATISTICS_TABLE, STATISTICS_VALUE, key_of, open_read_only, record_id_of,
)

# foobar2000 counts a play about a minute after it starts; a written play is timed the same way.
COUNTED_AFTER_SECONDS = 60
BACKUP_FOLDER = "album-haven-backups"
BACKUPS_KEPT = 3
BACKUP_EVERY = timedelta(days=1)
_BATCH = 500
_FILETIME_OFFSET = 11_644_473_600
# The statistics foobar2000 itself stores for a song with no play and no rating.
_NEVER_PLAYED = STATISTICS_VALUE.pack(0, 0, 0, 0, 0, -1, 0)


class WriteBackRefused(RuntimeError):
    """foobar2000's database is not what this module knows how to write; nothing was changed."""


def is_running(folder: Path) -> bool:
    """foobar2000 keeps a file named `running` in its folder while it is open."""
    return (folder / "running").exists()


def _filetime(second: int) -> int:
    return (second + _FILETIME_OFFSET) * 10_000_000


def run(context, connection: Any, source: dict[str, Any]) -> None:
    """Queues the account's new listens and writes the waiting ones when foobar2000 is closed."""
    account_id, folder = source["account_id"], Path(source["location"])
    # A listen counts once it is scrobbled, which Last.fm takes for two weeks: only that window is looked at.
    connection.execute(
        """insert into integration.foobar_write_back (account_id, listen_id, track_id, played_at)
           select listens.account_id, listens.id, listens.track_id, listens.played_at
           from integration.listen_history listens
           where listens.account_id = %s and listens.library_id = %s
             and listens.played_at > greatest(%s, now() - interval '15 days')
             and listens.scrobble_status = 'scrobbled' and listens.track_id is not null
           on conflict (account_id, listen_id) do nothing""",
        (account_id, source["library_id"], source["write_back_since"]))
    connection.commit()
    if is_running(folder):
        return
    database = folder / "metadb.sqlite"
    plays = [dict(row, paths=[path for path, subsong in row["files"] or () if not subsong]) for row in connection.execute(
        """select queued.id, extract(epoch from queued.played_at)::bigint + %s as second, records.record_key,
                  coalesce(records.files, (
                    select jsonb_agg(jsonb_build_array(files.private_path, 0))
                    from library.local_track_files files where files.track_id = queued.track_id)) as files
           from integration.foobar_write_back queued
           left join lateral (
             select record_key, files from integration.foobar_records
             where track_id = queued.track_id and account_id = queued.account_id and record_key not like 'names:%%'
             order by (evidence = 'path') desc, id limit 1) records on true
           where queued.account_id = %s and queued.state = 'waiting'
           order by queued.played_at limit %s""", (COUNTED_AFTER_SECONDS, account_id, _BATCH))]
    unread = [play for play in plays if play["record_key"] is None]
    if unread:
        # A song never played in foobar2000 has no record here yet, but foobar2000 has one for its file.
        with closing(open_read_only(database)) as foobar:
            known = _records_of_files(foobar, sorted({path for play in unread for path in play["paths"]}))
        for play in unread:
            play["record_key"], *play["paths"] = next((known[path] for path in play["paths"] if path in known), (None,))
    # A file foobar2000 does not have in its library has nothing of its own to add a play to.
    connection.execute("update integration.foobar_write_back set state = 'skipped' where id = any(%s)",
                       ([play["id"] for play in plays if play["record_key"] is None],))
    plays = [play for play in plays if play["record_key"]]
    if not plays:
        connection.commit()
        return
    ids = [play["id"] for play in plays]
    connection.execute(
        """update integration.foobar_write_back queued
           set state = 'writing', record_key = sent.record_key, written_at_second = sent.second
           from unnest(%s::bigint[], %s::text[], %s::bigint[]) as sent(id, record_key, second)
           where queued.id = sent.id""",
        (ids, [play["record_key"] for play in plays], [play["second"] for play in plays]))
    connection.commit()
    try:
        _back_up(database)
        write_plays(database, [(play["record_key"], play["second"], play["paths"]) for play in plays])
    except Exception as error:
        connection.execute("update integration.foobar_write_back set state = 'waiting' where id = any(%s)", (ids,))
        if isinstance(error, WriteBackRefused):
            # An unknown database is never written: the option turns itself off and says why.
            connection.execute(
                """update integration.foobar_sources set write_back_enabled = false, write_back_error = %s
                   where account_id = %s""", (f"Backward sync was turned off: {error}", account_id))
        connection.commit()
        if not isinstance(error, (WriteBackRefused, sqlite3.Error, OSError)):
            raise
        return
    _confirm(connection, account_id, ids)
    connection.commit()


def _records_of_files(foobar: sqlite3.Connection, paths: list[str]) -> dict[str, tuple[str, str]]:
    """foobar2000's record of each of these library files it knows, and how it writes the file's path: the same
    path, with either kind of slash. A library on another drive or mount than foobar2000's is not found."""
    found = {}
    for start in range(0, len(paths), _BATCH):
        names = {f"0+file://{written}": path for path in paths[start:start + _BATCH]
                 for written in (path, path.replace("\\", "/"), path.replace("/", "\\"))}
        for key, filename in foobar.execute(
                f"SELECT key, filename FROM {STATISTICS_TABLE} WHERE filename IN ({', '.join('?' * len(names))})",
                list(names)):
            found[names[filename]] = (record_id_of(key), filename.removeprefix("0+file://"))
    return found


def _confirm(connection: Any, account_id: int, ids: list[int]) -> None:
    connection.execute("update integration.foobar_write_back set state = 'written' where id = any(%s)", (ids,))
    store_echoes(connection, account_id)


def store_echoes(connection: Any, account_id: int) -> None:
    """Marks each written play as Album Haven's own on foobar2000's record, once that record has been read: a
    song first played here gets its record with the next read (read by the written plays not yet marked)."""
    connection.execute(
        """with due as (
             select queued.id, records.id as record_id, queued.written_at_second as second, queued.listen_id
             from integration.foobar_write_back queued
             join integration.foobar_records records
               on records.account_id = queued.account_id and md5(records.record_key) = md5(queued.record_key)
             where queued.account_id = %(account_id)s and queued.state = 'written' and not queued.echo_stored
           ), stored as (
             insert into integration.foobar_plays
               (record_id, stored_at, account_id, played_at, listen_id, written_back)
             select record_id, second, %(account_id)s, second, listen_id, true from due
             on conflict (record_id, stored_at) do update set written_back = true, listen_id = excluded.listen_id
           )
           update integration.foobar_write_back queued set echo_stored = true from due where queued.id = due.id""",
        {"account_id": account_id})


def settle_interrupted(connection: Any, account_id: int, folder: Path) -> None:
    """A run that stopped between changing foobar2000's file and confirming it: each of its plays is looked up in
    the file, and is confirmed when it is there and waits again when it is not. Done before the file is read, so
    a play Album Haven wrote is never taken for one of foobar2000's own."""
    interrupted = connection.execute(
        """select id, record_key, written_at_second as second from integration.foobar_write_back
           where account_id = %s and state = 'writing'""", (account_id,)).fetchall()
    if not interrupted:
        return
    with closing(open_read_only(folder / "metadb.sqlite")) as foobar:
        written = [play["id"] for play in interrupted if _is_written(foobar, play["record_key"], play["second"])]
    _confirm(connection, account_id, written)
    connection.execute(
        "update integration.foobar_write_back set state = 'waiting' where account_id = %s and state = 'writing'",
        (account_id,))
    connection.commit()


def _is_written(foobar: sqlite3.Connection, record_key: str, second: int) -> bool:
    """Whether the record's last play is at least this one: a play is written with its time as the last play,
    and later plays only move that forward."""
    row = foobar.execute(f"SELECT value FROM {STATISTICS_TABLE}_data WHERE key = ?", (key_of(record_key),)).fetchone()
    return bool(row and row[0] and len(row[0]) == STATISTICS_VALUE.size
                and STATISTICS_VALUE.unpack(row[0])[3] >= _filetime(second))


def _back_up(database: Path) -> None:
    """Copies the closed database beside it before the day's first write, and keeps the newest few copies."""
    folder = database.parent / BACKUP_FOLDER
    folder.mkdir(exist_ok=True)
    copies = sorted(folder.glob("metadb-*.sqlite"))
    newest = datetime.fromtimestamp(copies[-1].stat().st_mtime, timezone.utc) if copies else None
    if newest is None or datetime.now(timezone.utc) - newest >= BACKUP_EVERY:
        target = folder / f"metadb-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.sqlite"
        shutil.copy2(database, target)
        target.touch()
        copies.append(target)
    for old in copies[:-BACKUPS_KEPT]:
        old.unlink()


def write_plays(database: Path, plays: list[tuple[str, int, list[str]]]) -> None:
    """Adds plays to a closed foobar2000's statistics: (record ID, second, the record's file paths) each.

    One transaction: every changed value is read back, and anything unexpected undoes it all."""
    if is_running(database.parent):
        raise sqlite3.OperationalError("foobar2000 is open")
    with closing(sqlite3.connect(database, timeout=2, isolation_level=None)) as foobar:
        try:
            if [str(value) for value, in foobar.execute("SELECT value FROM config WHERE key = 'version'")] != ["1"]:
                raise WriteBackRefused("this foobar2000 database version is not known.")
            has_times = foobar.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?", (f"{PLAY_TIMES_TABLE}_data",)).fetchone() is not None
            foobar.execute("BEGIN IMMEDIATE")
            expected: dict[tuple[str, int], bytes] = {}
            added: dict[int, list[int]] = defaultdict(list)
            for record_key, second, paths in plays:
                key = key_of(record_key)
                value = expected.get((STATISTICS_TABLE, key)) or _one(foobar, STATISTICS_TABLE, key)
                if value is None and foobar.execute(
                        f"SELECT 1 FROM {STATISTICS_TABLE} WHERE key = ?", (key,)).fetchone():
                    # foobar2000 keeps no statistics of a song in its library until it is first played.
                    value = _NEVER_PLAYED
                if value is None or len(value) != STATISTICS_VALUE.size:
                    raise WriteBackRefused("Playback Statistics uses an unknown layout.")
                count, unused, first, last, added_at, rating, tail = STATISTICS_VALUE.unpack(value)
                time = _filetime(second)
                expected[STATISTICS_TABLE, key] = STATISTICS_VALUE.pack(
                    count + 1, unused, first or time, max(last, time), added_at, rating, tail)
                if has_times:
                    files = [f"0+file://{path}" for path in paths]
                    marks = ", ".join("?" * len(files))
                    for times_key, in foobar.execute(
                            f"SELECT DISTINCT key FROM {PLAY_TIMES_TABLE} WHERE filename IN ({marks})", files).fetchall():
                        added[times_key].append(time)
            for times_key, times in added.items():
                value = _one(foobar, PLAY_TIMES_TABLE, times_key) or PLAY_TIMES_HEADER.pack(1, 0, 0, 0)
                version, own, lastfm, tail = PLAY_TIMES_HEADER.unpack_from(value)
                if version != 1 or len(value) != PLAY_TIMES_HEADER.size + 8 * (own + lastfm):
                    raise WriteBackRefused("Enhanced Playback Statistics uses an unknown layout.")
                stored = struct.unpack_from(f"<{own + lastfm}Q", value, PLAY_TIMES_HEADER.size)
                new_own = sorted({*stored[:own], *times})
                expected[PLAY_TIMES_TABLE, times_key] = PLAY_TIMES_HEADER.pack(version, len(new_own), lastfm, tail) + struct.pack(
                    f"<{len(new_own) + lastfm}Q", *new_own, *stored[own:])
            for (table, key), value in expected.items():
                foobar.execute(f"INSERT INTO {table}_data (key, value) VALUES (?, ?) "
                               "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))
            if any(_one(foobar, table, key) != value for (table, key), value in expected.items()):
                raise WriteBackRefused("the written plays did not read back as written.")
            if is_running(database.parent):
                raise sqlite3.OperationalError("foobar2000 was opened")
            foobar.execute("COMMIT")
        except BaseException:
            if foobar.in_transaction:
                foobar.execute("ROLLBACK")
            raise


def _one(foobar: sqlite3.Connection, table: str, key: int) -> bytes | None:
    row = foobar.execute(f"SELECT value FROM {table}_data WHERE key = ?", (key,)).fetchone()
    return row and row[0]
