"""One Undo for a whole "Write to files" (0976): the run's own Log History entry takes back every write of it. What the
user or a later write changed since stays and is told, a write undone alone before is passed over, and a stop goes on
where it was. Real tagged MP3 files, the real writer, a throwaway database."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.routes import musicbrainz_corrections_writer_asgi as writer_module
from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from music_app.services.musicbrainz_history_undo import HistoryUndo
from music_app.services.musicbrainz_write_runs import MusicBrainzWriteRuns, run_of
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, ARTIST, TITLES, _file_title, _rows, edit_route)
from tests.py.test_edits_queue_writes_its_own_song_postgres import _publish
from tests.py.test_musicbrainz_corrections_postgres import BOX, _credit, _decide, _medium, _store_release
from tests.py.test_musicbrainz_release_identity_postgres import NOW

SECOND_ALBUM = "Row Annex"
SECOND_RELEASE = "00000000-0000-4000-8000-0000000000c9"
FIXED = tuple(f"{title}!" for title in TITLES)


def _retag(path, frame, text):
    from mutagen import id3

    tags = id3.ID3(path)
    tags.setall(frame, [getattr(id3, frame)(encoding=3, text=[text])])
    tags.save(path)


@pytest.fixture
def run(edit_route):  # noqa: F811
    """Two albums, each with its songs' corrected titles still to be written."""
    route = edit_route
    route.app.state.config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = True
    songs = list(route.entries)
    _retag(songs[2], "TALB", SECOND_ALBUM)
    _retag(songs[2], "TRCK", "1")
    _publish(route, *songs)
    keys = {row["title"]: row["album_key"] for row in _rows(route.setup_url, """
        select distinct albums.title, albums.album_key from library.local_tracks tracks
        join library.local_albums albums on albums.id = tracks.album_id""")}
    assert set(keys) == {ALBUM, SECOND_ALBUM}
    with isolatedPostgres._connect(route.setup_url) as connection:
        _store_release(connection, BOX, ALBUM, _credit(ARTIST), [_medium(1, *((title, ARTIST) for title in FIXED[:2]))])
        _store_release(connection, SECOND_RELEASE, SECOND_ALBUM, _credit(ARTIST), [_medium(1, (FIXED[2], ARTIST))])
        _decide(connection, keys[ALBUM], release=BOX)
        _decide(connection, keys[SECOND_ALBUM], release=SECOND_RELEASE)
    repository = MusicBrainzCorrectionsPostgresRepository(route.config)
    repository.refresh(observed_at=NOW)
    [library] = _rows(route.setup_url, "select id, owner_account_id from library.libraries")
    clock = SimpleNamespace(now=NOW)

    def writer():
        return MusicBrainzCorrectionsWriter(route.app, now=lambda: clock.now)

    def due(*albums):
        return [{**row, "album_key": keys[album]} for album in albums
                for row in repository.album_write(album_key=keys[album], picked=True)["rows"] if row["field"] == "title"]

    def write(rows, by=None):
        by = by or writer()
        by.start_run(actor_account_id=library["owner_account_id"], rows=rows, total_rows=len(rows))
        asyncio.run(by.write_requested())
        assert by.progress()["written"] == len(rows)
        return by

    def entries(event=None):
        found = [row["payload"] for row in _rows(
            route.setup_url, "select payload from ops.log_history_events order by revision")]
        return [entry for entry in found if event is None or entry.get("event_type") == event]

    def ask(ref):
        """As the Log History entry's Undo asks, then what the writer's task does."""
        runs.ask_undo(run_of(ref), account_id=library["owner_account_id"], now=clock.now)

    def go_on(by=None):
        by = by or writer()
        by.request_run_undo()
        passes(by)
        return by

    def passes(by):
        """The writer's task, as long as it is woken."""
        while by._wake.is_set():
            by._wake.clear()
            asyncio.run(by.write_requested())

    runs = MusicBrainzWriteRuns(route.config)
    return SimpleNamespace(route=route, repository=repository, songs=songs, keys=keys, clock=clock, writer=writer, due=due,
                           write=write, entries=entries, ask=ask, go_on=go_on, passes=passes, runs=runs, library=library,
                           titles=lambda: [_file_title(song) for song in songs])


def _shown_titles(case):
    """The songs' titles as the app shows them."""
    return [_rows(case.route.setup_url, """select coalesce(tracks.corrected_title, tracks.title) as title
        from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id
        where files.private_path = %s""", (song,))[0]["title"] for song in case.songs]


def test_the_undo_of_a_whole_write_puts_every_file_and_title_back_and_tells_it(run):
    run.write(run.due(ALBUM, SECOND_ALBUM))
    assert tuple(run.titles()) == FIXED

    [entry] = run.entries("musicbrainz_write_run")
    assert (entry["action"], entry["message"], entry["count"]) == (
        "MusicBrainz changes written", "3 changes written to 2 albums.", 3)
    assert run.entries()[-1] == entry, "it follows the entries of its writes"
    number = run_of(entry["undo_ref"])
    assert run.runs.shown(number)["state"] == "ready"

    run.ask(entry["undo_ref"])
    assert run.runs.shown(number) == {"state": "undoing", "done": 0, "total": 3}
    run.go_on()

    assert tuple(run.titles()) == TITLES
    assert tuple(_shown_titles(run)) == TITLES
    [ended] = run.entries("musicbrainz_write_run_undo")
    assert (ended["action"], ended["message"]) == (
        "MusicBrainz changes undone", "3 changes put back. The Edits Queue lists them under the state Undone, where Redo "
                                      "brings them back.")
    assert run.runs.shown(number) == {"state": "undone", "note": ended["message"]}

    # A second press, here or on another device, changes nothing.
    run.ask(entry["undo_ref"])
    run.go_on()
    assert len(run.entries("musicbrainz_write_run_undo")) == 1
    # And no hourly write takes an undone change again.
    asyncio.run(run.writer()._write_album(run.keys[ALBUM], None, None))
    assert tuple(run.titles()) == TITLES


def test_what_was_changed_since_stays_and_is_told_and_a_write_undone_alone_is_passed_over(run):
    by = run.write(run.due(ALBUM, SECOND_ALBUM))
    [entry] = run.entries("musicbrainz_write_run")
    alone = next(entry["undo_ref"] for entry in run.entries("musicbrainz_correction") if entry["album"] == SECOND_ALBUM)
    undone = asyncio.run(HistoryUndo(run.route.config, write_tags=by.put_back_tags).undo(alone, actor_account_id=None))
    assert undone == {"undone": True}
    _retag(run.songs[0], "TIT2", "A Name Of My Own")
    _publish(run.route, run.songs[0])

    run.ask(entry["undo_ref"])
    run.go_on()

    assert run.titles() == ["A Name Of My Own", TITLES[1], TITLES[2]], "no value is put back over a later one"
    [ended] = run.entries("musicbrainz_write_run_undo")
    assert ended["message"] == (
        "1 change put back. The Edits Queue lists it under the state Undone, where Redo brings it back. Not put back: "
        f"{ALBUM}, {Path(run.songs[0]).name}: the title was changed to 'A Name Of My Own' afterwards.")
    assert ended["count"] == 1
    # What stayed keeps its own Undo, which asks about the later change.
    kept = next(entry["undo_ref"] for entry in run.entries("musicbrainz_correction") if entry["album"] == ALBUM)
    assert HistoryUndo(run.route.config).assess(kept)["state"] == "ready"


def test_an_album_whose_every_file_changed_since_stays_written_as_a_whole(run):
    run.write(run.due(ALBUM, SECOND_ALBUM))
    [entry] = run.entries("musicbrainz_write_run")
    _retag(run.songs[2], "TIT2", "Another Name")
    _publish(run.route, run.songs[2])
    run.ask(entry["undo_ref"])
    run.go_on()
    assert run.titles() == [TITLES[0], TITLES[1], "Another Name"]
    [ended] = run.entries("musicbrainz_write_run_undo")
    assert ended["count"] == 2 and ended["message"].endswith(
        f"Not put back: {SECOND_ALBUM}, {Path(run.songs[2]).name}: the title was changed to 'Another Name' afterwards.")


def test_a_run_the_app_was_stopped_in_ends_at_the_next_start_and_its_undo_goes_on_after_one(run, monkeypatch):
    stopped = run.writer()

    async def killed(_run):
        raise asyncio.CancelledError

    monkeypatch.setattr(stopped, "_end_run", killed)
    with pytest.raises(asyncio.CancelledError):
        run.write(run.due(ALBUM, SECOND_ALBUM), by=stopped)
    assert run.entries("musicbrainz_write_run") == [], "no entry, so no Undo, while it is written"

    started = run.writer()
    asyncio.run(started._resume_runs())
    [entry] = run.entries("musicbrainz_write_run")
    assert entry["message"] == "3 changes written to 2 albums." and started._undoing_runs is False

    run.ask(entry["undo_ref"])
    settle, settled = MusicBrainzWriteRuns.settle, []

    def settled_then_killed(self, write, **outcome):
        settle(self, write, **outcome)
        settled.append(write["position"])
        raise asyncio.CancelledError

    monkeypatch.setattr(MusicBrainzWriteRuns, "settle", settled_then_killed)
    with pytest.raises(asyncio.CancelledError):
        run.go_on()
    assert settled == [2], "the newest write goes back first"
    assert run.titles() == [*FIXED[:2], TITLES[2]]
    assert run.runs.shown(run_of(entry["undo_ref"])) == {"state": "undoing", "done": 1, "total": 3}

    monkeypatch.setattr(MusicBrainzWriteRuns, "settle", settle)
    again = run.writer()
    asyncio.run(again._resume_runs())
    assert again._undoing_runs is True, "the Undo goes on by itself after a start"
    asyncio.run(again.write_requested())
    assert tuple(run.titles()) == TITLES
    assert [entry["count"] for entry in run.entries("musicbrainz_write_run_undo")] == [3]


def test_an_undo_makes_way_for_a_write_asked_for_meanwhile_and_goes_on_after_it(run, monkeypatch):
    by = run.write(run.due(ALBUM, SECOND_ALBUM))
    [entry] = run.entries("musicbrainz_write_run")
    settle, write, order = MusicBrainzWriteRuns.settle, by._write, []

    def settled(self, put_back, **outcome):
        settle(self, put_back, **outcome)
        order.append("one write back")
        if len(order) == 1:  # Write to files is pressed while the Undo goes on.
            by.start_run(actor_account_id=run.library["owner_account_id"], rows=[], total_rows=1)
            assert by.undo_waits() == "Files are being written. The Undo goes on by itself after that."

    async def written(*asked):
        order.append("the new write")
        await write(*asked)

    monkeypatch.setattr(MusicBrainzWriteRuns, "settle", settled)
    monkeypatch.setattr(by, "_write", written)
    run.ask(entry["undo_ref"])
    run.go_on(by)
    assert order == ["one write back", "the new write", "one write back"]
    assert by.undo_waits() is None and by.progress()["running"] is False
    assert tuple(run.titles()) == TITLES
    assert [entry["count"] for entry in run.entries("musicbrainz_write_run_undo")] == [3]


def test_the_writers_own_task_never_cleans_up_a_run_it_writes_and_comes_back_to_an_undo_that_made_way(run, monkeypatch):
    """The clean-up cannot tell a run being written, with its first write stored, from one of a single write: only the
    task's order keeps it. Due at every pass here, it still comes between two runs."""
    monkeypatch.setattr(writer_module, "_RUNS_DROPPED_EVERY", timedelta(0))
    by = MusicBrainzCorrectionsWriter(run.route.app, poll_seconds=0.05, now=lambda: run.clock.now)
    write_album, drop, settle, order = by._write_album, MusicBrainzWriteRuns.drop_old, MusicBrainzWriteRuns.settle, []

    async def slowly(*album):
        written = await write_album(*album)
        order.append("album")
        await asyncio.sleep(0.5)  # Many polls long.
        return written

    def dropped(self, **options):
        order.append("clean-up")
        return drop(self, **options)

    def settled(self, write, **outcome):
        settle(self, write, **outcome)
        order.append("back")
        if order.count("back") == 1:  # Write to files is pressed while the Undo goes on.
            assert by.start_run(actor_account_id=run.library["owner_account_id"], rows=[], total_rows=1)

    monkeypatch.setattr(by, "_write_album", slowly)
    monkeypatch.setattr(MusicBrainzWriteRuns, "drop_old", dropped)
    monkeypatch.setattr(MusicBrainzWriteRuns, "settle", settled)

    async def until(met):
        for _ in range(600):
            if met():
                return
            await asyncio.sleep(0.1)
        raise AssertionError(f"still waiting after {order[-20:]}")

    async def use():
        rows = run.due(ALBUM, SECOND_ALBUM)
        by.start()
        try:
            await until(lambda: "clean-up" in order)
            by.start_run(actor_account_id=run.library["owner_account_id"], rows=rows, total_rows=len(rows))
            await until(lambda: not by.progress()["running"])
            [entry] = run.entries("musicbrainz_write_run")
            assert entry["count"] == 3, "the run kept its first write"
            run.ask(entry["undo_ref"])
            by.request_run_undo()  # The one press.
            await until(lambda: run.entries("musicbrainz_write_run_undo"))
        finally:
            await by.stop()

    asyncio.run(use())
    first = order.index("album")
    assert order[first:first + 2] == ["album", "album"], "no clean-up while the run is written"
    first_back = order.index("back")
    assert "clean-up" in order[first_back:len(order) - order[::-1].index("back")], "it made way: another pass came between"
    assert order.count("back") == 2 and tuple(run.titles()) == TITLES
    assert [entry["count"] for entry in run.entries("musicbrainz_write_run_undo")] == [3]


def test_an_undo_stopped_by_writing_turned_off_says_so_and_goes_on_by_itself_once_it_is_on(run, monkeypatch):
    run.write(run.due(ALBUM, SECOND_ALBUM))
    [entry] = run.entries("musicbrainz_write_run")
    config, settle = run.route.app.state.config, MusicBrainzWriteRuns.settle

    def settled_then_off(self, write, **outcome):
        settle(self, write, **outcome)
        config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = False

    monkeypatch.setattr(MusicBrainzWriteRuns, "settle", settled_then_off)
    run.ask(entry["undo_ref"])
    by = run.go_on()
    assert run.runs.shown(run_of(entry["undo_ref"])) == {"state": "undoing", "done": 1, "total": 3}
    assert by.undo_waits() == ("Writing to files is turned off on this server. The Undo goes on by itself once it is on "
                               "again.")
    monkeypatch.setattr(MusicBrainzWriteRuns, "settle", settle)
    asyncio.run(by.write_requested())
    assert run.titles() == [*FIXED[:2], TITLES[2]], "nothing is written while it is off"

    config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = True
    assert by.undo_waits() is None
    asyncio.run(by.write_requested())  # The writer's next pass, with no other press.
    assert tuple(run.titles()) == TITLES
    assert [entry["count"] for entry in run.entries("musicbrainz_write_run_undo")] == [3]


def test_a_run_of_one_write_has_no_entry_of_its_own_and_leaves_with_the_next_clean_up(run):
    by = run.write(run.due(SECOND_ALBUM))
    assert run.entries("musicbrainz_write_run") == []
    asyncio.run(by._drop_old_runs_if_due())
    assert _rows(run.route.setup_url, "select 1 from library.musicbrainz_write_runs") == []
    assert _rows(run.route.setup_url, "select 1 from library.musicbrainz_write_run_writes") == []


def test_runs_leave_in_small_steps_once_their_entry_is_gone_but_never_one_that_is_going_back(run):
    number = _long_run(run, 2500)
    going = _long_run(run, 3)
    with isolatedPostgres._connect(run.route.setup_url) as connection:
        connection.execute("update library.musicbrainz_write_runs set undo_started_at = null where id = %s", (number,))
        connection.commit()
    left = lambda: {row["run_id"]: row["n"] for row in _rows(  # noqa: E731
        run.route.setup_url, "select run_id, count(*) as n from library.musicbrainz_write_run_writes group by run_id")}
    assert run.runs.drop_old(now=NOW + timedelta(days=89)) is False
    assert left() == {number: 2500, going: 3}, "Log History still has the entry"
    past = NOW + timedelta(days=91)
    assert run.runs.drop_old(now=past) is True and left() == {number: 1500, going: 3}
    assert run.runs.drop_old(now=past) is True and run.runs.drop_old(now=past) is False
    assert left() == {going: 3}
    assert [row["id"] for row in _rows(run.route.setup_url, "select id from library.musicbrainz_write_runs")] == [going]
    assert run.runs.shown(number) is None


def test_a_run_of_loose_tracks_goes_back_with_one_undo_also_once_its_changes_left_the_queue(run):
    tracks = [_rows(run.route.setup_url, "select track_id from library.local_track_files where private_path = %s",
                    (song,))[0]["track_id"] for song in run.songs[:2]]
    picked = []
    with isolatedPostgres._connect(run.route.setup_url) as connection:
        for track, old, new in zip(tracks, TITLES, FIXED):
            connection.execute(
                "insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason, compared_title,"
                " compared_artist, compared_album, compared_seconds, matcher_version, observed_at)"
                " values (%s, %s, 'review', 'matched', %s, %s, '', 200, 1, %s)", (run.library["id"], track, old, ARTIST, NOW))
            connection.execute(
                "insert into library.local_track_musicbrainz_corrections (library_id, track_id, field, state,"
                " current_value, proposed_value, sort_title) values (%s, %s, 'title', 'review', %s, %s, %s)",
                (run.library["id"], track, old, new, old.lower()))
            picked.append({"album_key": f"loose-track:{track}", "field": "title", "disc_number": 0, "track_number": 0,
                           "current_value": old, "proposed_value": new})
        connection.commit()
    approved = [{"track_id": track, **{key: row[key] for key in ("field", "current_value", "proposed_value")}}
                for track, row in zip(tracks, picked)]
    assert writer_module._loose_edits(run.route.config).decide(
        decision="approved", from_states=("pending",), picked=approved, actor_account_id=None, now=NOW) == 2
    run.write(picked)
    assert run.titles() == [*FIXED[:2], TITLES[2]]
    [entry] = run.entries("musicbrainz_write_run")
    assert entry["message"] == "2 changes written to 2 loose tracks."

    run.clock.now = NOW + timedelta(days=8)  # Each finished change leaves the queue after seven.
    run.ask(entry["undo_ref"])
    run.go_on()
    assert tuple(run.titles()) == TITLES
    [undone] = run.entries("musicbrainz_write_run_undo")
    assert undone["count"] == 2
    assert "file_count" not in entry and "file_count" not in undone, "an entry of many albums names no files, so it says no \"Files: 0\""


def _long_run(case, writes):
    """A finished run of that many writes, asked to go back."""
    number = 1000 + writes
    with isolatedPostgres._connect(case.route.setup_url) as connection:
        connection.execute(
            "insert into library.musicbrainz_write_runs (id, library_id, origin, started_at, finished_at, changes,"
            " undo_started_at) values (%s, %s, 'request', %s, %s, %s, %s)",
            (number, case.library["id"], NOW, NOW, writes, NOW))
        connection.execute(
            "insert into library.musicbrainz_write_run_writes (run_id, position, undo_ref, album_key, changes)"
            " select %s, position, 'tags:' || position, 'album ' || position, 1 from generate_series(1, %s) position",
            (number, writes))
        connection.commit()
    return number


def test_each_step_of_a_runs_undo_costs_the_same_however_many_writes_the_run_has(run, monkeypatch):
    statements = []

    @contextmanager
    def counted(url):
        with isolatedPostgres._connect(url) as connection:
            yield SimpleNamespace(execute=lambda *args: statements.append(args) or connection.execute(*args))

    monkeypatch.setattr(writer_module, "_write_runs", lambda config: MusicBrainzWriteRuns(config, connect=counted))

    async def put_back(_self, _runs, _write):
        return {"state": "back", "back": 1}

    monkeypatch.setattr(MusicBrainzCorrectionsWriter, "_undo_write", put_back)
    for writes in (1, 1000):
        number = _long_run(run, writes)
        statements.clear()
        run.go_on()
        assert len(statements) == 2 * writes + 4, "a read and a store each, the end's three and the last look"
        assert run.runs.shown(number)["state"] == "undone"
    with isolatedPostgres._connect(run.route.setup_url) as connection:
        connection.execute("analyze library.musicbrainz_write_run_writes")
        plan = "\n".join(next(iter(row.values())) for row in connection.execute(
            "explain select * from library.musicbrainz_write_run_writes where run_id = 2000 and undo_state is null"
            " order by position desc limit 1").fetchall())
    assert "musicbrainz_write_run_writes_to_undo_idx" in plan, plan
