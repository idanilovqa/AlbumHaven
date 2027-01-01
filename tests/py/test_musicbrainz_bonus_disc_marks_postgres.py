"""Which albums a bonus disc marks for the comparison when its decision changes, on a real isolated Postgres.

0964 replaces 0440's mark_musicbrainz_bonus_disc_group to ask 0465's index: each change is made once with 0440's
function and once with the one in place, and marks the same albums while reading no more rows, with the marks' own
triggers on and with every trigger on. A release saved for an album without a bonus disc reads no more rows than it
does with either part of 0964 left out: the bonus disc marks, and the flag for a missing genre.
"""
from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_scale_postgres import _add_albums
from tests.py.test_musicbrainz_release_identity_postgres import _seed

READS = "select sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0))::bigint as rows from pg_stat_xact_user_tables"
DECISIONS = "library.local_album_musicbrainz_releases"
MARKS = "library.musicbrainz_correction_refresh_marks"
GROUP, OTHER_GROUP = "md5('scale group1')::uuid", "md5('scale group4')::uuid"
BONUS = "disc_position = 2, diagnostic = 'bonus_disc_of_local_album'"
# Albums 1 and 2 are whole editions of one group and album 4 of another; album 3 is the bonus disc where a case has one.
HELD = f"update {DECISIONS} set release_group_mbid = {GROUP}, {BONUS} where album_key = 'scale::3'"
RETURNED = f"insert into {DECISIONS} select * from set_aside"


def _deleted(album):
    return f"delete from {DECISIONS} where album_key = '{album}'"


def _set_aside(album):
    kept = f"create temp table set_aside on commit drop as select * from {DECISIONS} where album_key = '{album}'"
    return [kept, _deleted(album)]


def _old_function():
    sql = (Path(__file__).resolve().parents[2] / "migrations/postgres/0440_add_musicbrainz_bonus_disc_items.sql"
           ).read_text(encoding="utf-8")
    start = sql.index("create or replace function library.mark_musicbrainz_bonus_disc_group(")
    return sql[start:sql.index("$$;", start) + 3]


BONUS_TRIGGERS = ("musicbrainz_correction_bonus_disc_change", "musicbrainz_correction_bonus_disc_update")


# 0964's two parts, each left out of a save.
WITHOUT = {
    "bonus disc marks": f"alter table {DECISIONS} disable trigger musicbrainz_correction_bonus_disc_change",
    "missing genre flag": (
        "create or replace function library.store_genre_missing_flags(selected_library_ids bigint[],"
        " selected_album_keys text[], lack_a_genre boolean[]) returns void language plpgsql security definer"
        " set search_path = pg_catalog as $$ begin end $$"),
}


class _Undo(Exception):
    pass


def _change(connection, before, change, *, old, triggers=BONUS_TRIGGERS, left_out=None):
    """The albums the change marks and the rows it reads, with only ``triggers`` on and after the statement
    ``left_out``; then undone."""
    try:
        with connection.transaction():
            if old:
                connection.execute(_old_function())
            connection.execute(f"alter table {DECISIONS} disable trigger user")
            for statement in before:
                connection.execute(statement)
            for trigger in triggers:
                connection.execute(f"alter table {DECISIONS} enable trigger {trigger}")
            if left_out:
                connection.execute(left_out)
            connection.execute(f"delete from {MARKS}")
            read = connection.execute(READS).fetchone()["rows"]
            connection.execute(change)
            read = int(connection.execute(READS).fetchone()["rows"] - read)
            marked = {row["album_key"] for row in connection.execute(
                f"select albums.album_key from {MARKS} marks"
                " join library.local_albums albums on albums.id = marks.album_id")}
            raise _Undo
    except _Undo:
        return marked, read


CASES = {
    "arrives by a new decision": (
        [HELD, *_set_aside("scale::3")], RETURNED, {1, 2, 3}),
    "arrives by a changed decision": ([], HELD, {1, 2, 3}),
    "leaves, its decision a whole release": (
        [HELD], f"update {DECISIONS} set disc_position = null, diagnostic = null where album_key = 'scale::3'",
        {1, 2, 3}),
    "leaves with its decision": ([HELD], _deleted("scale::3"), {1, 2}),
    "moves to another group": (
        [HELD], f"update {DECISIONS} set release_group_mbid = {OTHER_GROUP} where album_key = 'scale::3'",
        {1, 2, 3, 4}),
    "is in no album of the group": (_set_aside("scale::2"), RETURNED, set()),
}


def test_live_a_bonus_disc_marks_the_same_albums_as_before_and_reads_no_more(monkeypatch, capsys):
    setup_url, *_rest = _seed(monkeypatch)
    _add_albums(setup_url, 1, 400)  # enough decisions that the planner reads them through an index
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"update {DECISIONS} set release_group_mbid = {GROUP} where album_key = 'scale::2'")
    failures = []
    for name, (before, change, expected) in CASES.items():
        with isolatedPostgres._connect(setup_url) as connection:
            marked, reads = zip(*(_change(connection, before, change, old=old) for old in (True, False)))
        with capsys.disabled():
            print(f"\nBD a bonus disc {name}: rows read {reads[0]} before, {reads[1]} now")
        if marked != ({f"scale::{n}" for n in expected},) * 2:
            failures.append(f"{name}: marked {marked[0]} before and {marked[1]} now, not {expected}")
        if reads[1] > reads[0] or (not expected and reads[1] >= reads[0]):
            failures.append(f"{name}: reads {reads[1]} rows, {reads[0]} before")
    before, change, _none = CASES["is in no album of the group"]
    with isolatedPostgres._connect(setup_url) as connection:
        _marked, without = _change(connection, before, change, old=True, triggers=("user",))
        _marked, now = _change(connection, before, change, old=False, triggers=("user",))
    with capsys.disabled():
        print(f"\nBD one saved release, every trigger on: rows read {without} before, {now} now")
    if now > without:
        failures.append(f"one saved release reads {now} rows, {without} before")
    assert not failures, "\n".join(failures)


def test_live_a_release_saved_without_a_bonus_disc_reads_nothing_for_0964(monkeypatch, capsys):
    setup_url, *_rest = _seed(monkeypatch)
    _add_albums(setup_url, 1, 400)  # as above
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"update {DECISIONS} set release_group_mbid = {GROUP} where album_key = 'scale::2'")
        before, change, _none = CASES["is in no album of the group"]
        _change(connection, before, change, old=False, triggers=("user",))  # uncounted: the session's first plans
        marked, now = _change(connection, before, change, old=False, triggers=("user",))
        without = {part: _change(connection, before, change, old=False, triggers=("user",), left_out=statement)
                   for part, statement in WITHOUT.items()}
    with capsys.disabled():
        for part, (_marked, reads) in without.items():
            print(f"\nBD one saved release, every other trigger on: rows read {reads} without the {part}, {now} with it")
    # The save still marks its album, so the triggers did run.
    assert marked == {"scale::2"}
    for part, (marked_without, reads) in without.items():
        assert marked_without == marked, part
        assert now <= reads, f"the {part} cost {now - reads} rows"
