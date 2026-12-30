"""The tries of a started Edits Queue write on real isolated PostgreSQL: kept when the write starts, due after each
pause, and gone once nothing is left to write. Names invented."""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _edits, _picked, _seed

BUSY = "Its file is in use."


def _tries(fixture):
    from music_app.services.musicbrainz_write_tries import WriteTries

    return WriteTries(fixture.config, connect=isolatedPostgres._connect)


def _due(tries, now, done=None):
    return tries.due(now=now, limit=50, done=done or {})


def _run(fixture, sql, params=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params)
        rows = cursor.fetchall() if cursor.description else []
        connection.commit()
    return rows


def _owner(fixture):
    return int(_run(fixture, "select owner_account_id from library.libraries")[0]["owner_account_id"])


def _change(track):
    return {name: value for name, value in _picked(track).items() if name != "track_id"}


def _approve(fixture, *tracks):
    return _edits(fixture).decide(decision="approved", from_states=("pending",), actor_account_id=None, now=NOW,
                                  picked=[_picked(track) for track in tracks])


def _album(fixture):
    return _run(fixture, "select id, album_key, library_id from library.local_albums order by id")[0]


def _row(proposed, track=1):
    return {"field": "title", "disc_number": 1, "track_number": track, "current_value": "Harbuor", "proposed_value": proposed}


def test_live_a_started_write_keeps_what_was_approved_alone(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    approved, waiting = _seed(fixture, "review", "review")
    _approve(fixture, approved)
    tries, owner = _tries(fixture), _owner(fixture)
    assert _due(tries, NOW) == [], "approved, and not started"

    assert tries.start_all(account_id=owner, anew=True, now=NOW, limit=50) == ([], frozenset())

    [item] = _due(tries, NOW)
    assert (item["item"], item["track_id"], item["rows"], item["attempts"], item["owned"], item["account_id"]) == (
        f"track:{approved}", approved, [_change(approved)], 0, True, owner)
    assert item["path"].endswith("01.flac")
    tries.done({item["item"]: item["rows"]})
    assert _due(tries, NOW) == []


def test_live_every_album_the_queue_writes_is_kept_when_all_is_written(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _seed(fixture, "review")
    album = _album(fixture)
    _run(fixture, "insert into library.local_album_musicbrainz_correction_groups (library_id, album_key, section,"
                  " grouping, sort_title, row_count, leaves_at, album_count) values (%s, %s, 'write', 'chosen', 'x', 1,"
                  " 'infinity', 1)", (album["library_id"], album["album_key"]))
    tries = _tries(fixture)
    page, before = tries.start_all(account_id=_owner(fixture), anew=True, now=NOW, limit=50)
    assert ([(row["album_key"], row["sort_title"]) for row in page], before) == ([(album["album_key"], "x")], frozenset())
    [item] = _due(tries, NOW)
    assert (item["album_id"], item["album_key"], item["rows"], item["attempts"]) == (album["id"], album["album_key"], None, 0)


def test_live_each_failure_waits_longer_and_the_last_one_waits_for_the_next_write(watcher_repair_inventory):
    from music_app.services.musicbrainz_write_tries import GIVEN_UP, PAUSES, TRIES

    fixture = watcher_repair_inventory
    _seed(fixture, "review")
    album, tries, owner = _album(fixture), _tries(fixture), _owner(fixture)
    now, told = NOW, []

    def fail(reason=BUSY, rows=(_row("Harbour"),)):
        return tries.failed(library_id=album["library_id"], album_id=album["id"], account_id=owner, rows=list(rows),
                            tried=list(rows), reason=reason, now=now)

    for number in range(TRIES):
        told.append(fail())
        if number < len(PAUSES):
            assert _due(tries, now + PAUSES[number] - timedelta(seconds=1)) == []
            now += PAUSES[number]
            [item] = _due(tries, now)
            assert (item["attempts"], item["rows"], item["album_key"]) == (number + 1, [_row("Harbour")], album["album_key"])
    assert told == [BUSY, None, None, None, None, f"{BUSY} {GIVEN_UP}"]
    assert _due(tries, now + timedelta(days=400)) == []

    # The hourly run meets it as one tried before; a write started by hand counts anew.
    picked = [{"album_key": album["album_key"], **_row("Harbour")}]
    assert tries.start_all(account_id=owner, anew=False, now=now, limit=50) == ([], {f"album:{album['id']}"})
    assert fail() is None and fail("Its file is read-only.") == "Its file is read-only."
    tries.start(account_id=owner, albums=picked, loose=[], now=now)
    assert _due(tries, now)[0]["attempts"] == 0
    assert fail() == BUSY
    assert fail(rows=[_row("Harbour"), _row("Lantern", 2)]) == BUSY, "a change not tried before counts from the start"


def test_live_a_write_of_other_changes_leaves_the_ones_that_failed_before(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _seed(fixture, "review")
    album, tries, owner = _album(fixture), _tries(fixture), _owner(fixture)
    item, first, second = f"album:{album['id']}", _row("Harbour"), _row("Lantern", 2)
    tries.failed(library_id=album["library_id"], album_id=album["id"], account_id=owner, rows=[first], tried=[first],
                 reason=BUSY, now=NOW)

    tries.start(account_id=owner, albums=[{"album_key": album["album_key"], **second}], loose=[], now=NOW)
    assert _due(tries, NOW)[0]["rows"] == [first, second]
    assert _due(tries, NOW, {item: [second]}) == [], "what was written goes with the look for due ones"
    assert _due(tries, NOW)[0]["rows"] == [first]
    tries.done({item: None})
    assert _due(tries, NOW) == []


def test_live_a_put_off_try_counts_none_and_one_of_another_account_says_so(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    (track,) = _seed(fixture, "review")
    _approve(fixture, track)
    tries, owner = _tries(fixture), _owner(fixture)
    tries.start(account_id=owner + 1, albums=[], loose=[_picked(track)], now=NOW)
    [item] = _due(tries, NOW)
    assert (item["owned"], item["rows"]) == (False, [_change(track)])

    tries.wait([item["item"]], until=NOW + timedelta(minutes=5))
    assert _due(tries, NOW) == []
    assert _due(tries, NOW + timedelta(minutes=5))[0]["attempts"] == 0
    tries.wait([item["item"]], until=None)
    assert _due(tries, NOW + timedelta(days=400)) == []


def test_live_a_track_that_leaves_the_library_takes_its_try_with_it(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    (track,) = _seed(fixture, "review")
    tries = _tries(fixture)
    tries.start(account_id=_owner(fixture), albums=[], loose=[_picked(track)], now=NOW)
    _run(fixture, "delete from library.local_tracks where id = %s", (track,))
    assert _run(fixture, "select item from library.musicbrainz_write_tries") == []


def test_live_the_due_tries_are_read_by_their_index(watcher_repair_inventory):
    from music_app.services import musicbrainz_write_tries as module

    fixture = watcher_repair_inventory
    _seed(fixture, "review")
    album, owner = _album(fixture), _owner(fixture)
    _run(fixture, "insert into library.local_albums (library_id, album_key, title)"
                  " select %s, 'try ' || number, 'Try ' || number from generate_series(1, 4000) number", (album["library_id"],))
    _run(fixture, "insert into library.musicbrainz_write_tries (library_id, album_id, account_id, started_at, next_at)"
                  " select library_id, id, %s, %s, 'infinity' from library.local_albums", (owner, NOW))
    _run(fixture, "analyze library.musicbrainz_write_tries")
    for done in ({}, {f"album:{album['id']}": None}, {f"album:{number}": [_row("Harbour")] for number in range(1, 51)}):
        plan = "\n".join(next(iter(row.values())) for row in _run(
            fixture, "explain " + module._DUE_SQL, {"now": NOW, "limit": 50, **module._done(done)}))
        assert "musicbrainz_write_tries_due_idx" in plan and "Seq Scan on musicbrainz_write_tries" not in plan, plan


def test_live_the_time_of_keeping_a_started_write_is_printed(watcher_repair_inventory, capsys):
    """What reading the first page takes alone and with the rows a start keeps, and the minute's look alone and with
    the written ones taken off, for one album and for 1,000; it asserts their effect only."""
    import time

    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    fixture = watcher_repair_inventory
    _seed(fixture, "review")
    library, owner, tries = _album(fixture)["library_id"], _owner(fixture), _tries(fixture)
    repository = MusicBrainzCorrectionsPostgresRepository(fixture.config, connect=isolatedPostgres._connect)
    _run(fixture, "insert into library.local_albums (library_id, album_key, title)"
                  " select %s, 'write ' || number, 'Write ' || number from generate_series(1, 1000) number", (library,))
    lines = []
    for count in (1, 1000):
        _run(fixture, "insert into library.local_album_musicbrainz_correction_groups (library_id, album_key, section,"
                      " grouping, sort_title, row_count, leaves_at, album_count) select %s, 'write ' || number, 'write',"
                      " 'chosen', 'write ' || number, 1, 'infinity', 1 from generate_series(1, %s) number"
                      " on conflict do nothing", (library, count))
        taken = {"page": [], "start and page": [], "look": [], "look and take off": []}

        def timed(name, call):
            started = time.perf_counter()
            result = call()
            taken[name].append((time.perf_counter() - started) * 1000)
            return result

        for _round in range(15):
            page = timed("page", lambda: repository.write_albums(after=None, limit=50))
            started_page, _before = timed("start and page", lambda: tries.start_all(
                account_id=owner, anew=True, now=NOW, limit=50))
            assert [row["album_key"] for row in started_page] == [row["album_key"] for row in page]
            due = timed("look", lambda: _due(tries, NOW))
            assert len(due) == min(count, 50)
            left = timed("look and take off", lambda: _due(tries, NOW, {item["item"]: None for item in due}))
            assert len(left) == min(count - len(due), 50)
            _run(fixture, "delete from library.musicbrainz_write_tries")
        lines.append(f"{count} albums: " + "; ".join(
            f"{name} median {sorted(times)[7]:.2f} ms, slowest {max(times):.2f} ms" for name, times in taken.items()))
    with capsys.disabled():
        print("\n[write-tries] " + "\n[write-tries] ".join(lines), flush=True)


@pytest.mark.parametrize("ways", ["written", "undone"])
def test_live_a_loose_track_says_why_it_was_not_written_until_it_is_decided_or_written(watcher_repair_inventory, ways):
    fixture = watcher_repair_inventory
    (track,) = _seed(fixture, "review")
    _approve(fixture, track)
    edits = _edits(fixture)
    [due] = edits.due(limit=5)

    def reasons():
        return [change["reason"] for section in ("review", "applied")
                for row in edits.page(section=section, after=None, limit=5, now=NOW)[0] for change in row["changes"]]

    assert reasons() == [None]
    edits.failed(due, now=NOW, reason=BUSY)
    assert reasons() == [BUSY]
    if ways == "written":
        edits.written(due, now=NOW)
    else:
        edits.decide(decision="undone", from_states=("approved",), actor_account_id=None, now=NOW, picked=[_picked(track)])
    assert reasons() == [None]
