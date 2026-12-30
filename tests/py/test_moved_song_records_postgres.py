"""When a new path is a known song that moved, and when it is not: nothing is guessed and nothing is merged.

The full proof by way and kind is test_moved_song_keeps_its_users_data_postgres.py; here are the limits of the match
(moved_track_files) and what a save of files the library already holds costs."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from music_app.services import scan_cache_persistence, storage_devices
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import scanned_table_rows
from tests.py.test_file_alias_prevention_postgres import _publish, _with_identity
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture(autouse=True)
def _persistent_test_volume(monkeypatch):
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)


def _song(fixture, relative, **overrides):
    return _with_identity(fixture.entry(relative, **overrides))


def _moved(entry, name):
    target = Path(entry["path"]).with_name(name)
    os.replace(entry["path"], target)
    return {**entry, "path": str(target)}


def _records(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["private_path"]: row for row in connection.execute(
            """select f.private_path, f.id as file, t.id as song, t.track_key, f.scan_cache_stale as missing
               from library.local_track_files f join library.local_tracks t on t.id = f.track_id""").fetchall()}


def _rule_keys(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["repair_key"] for row in connection.execute(
            "select repair_key from library.ignored_repairs").fetchall()}


def _publish_targeted(fixture, *entries, deleted=()):
    return fixture.adapter.persist_targeted_inventory_mutation(
        root_id=fixture.roots[0]["id"], active_file_entries={entry["path"]: entry for entry in entries},
        deleted_paths=tuple(deleted), caller="reconciliation")


@pytest.mark.parametrize("publication", ("targeted", "snapshot"))
def test_live_a_moved_song_keeps_its_record_its_exception_and_its_ignored_problem(
    watcher_repair_inventory, publication,  # noqa: F811
):
    from music_app.services.rule_state_postgres import RuleStatePostgresAdapter

    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    before = _records(fixture)[song["path"]]
    rules = RuleStatePostgresAdapter(fixture.config)
    assert rules.upsert_exception_overrides({song["path"]: "Interview"}) == "applied"
    assert rules.upsert_ignored_repair_keys({f"{song['path']}::missing_year"}) == "applied"

    renamed = _moved(song, "renamed.flac")
    if publication == "targeted":
        result = _publish_targeted(fixture, renamed, deleted=(song["path"],))
        assert result["new_track_paths"] == [], "a moved song is not a new song"
    else:
        _publish(fixture, renamed)

    records = _records(fixture)
    assert set(records) == {renamed["path"]}
    after = records[renamed["path"]]
    assert (after["file"], after["song"], after["missing"]) == (before["file"], before["song"], False)
    assert after["track_key"] == renamed["path"]
    assert _rule_keys(fixture) == {f"{renamed['path']}::missing_year"}
    entry = fixture.adapter.load_file_entries([renamed["path"]])[renamed["path"]]
    assert entry["exception_type"] == "Interview"


def test_live_a_song_whose_deletion_was_published_first_still_keeps_its_record(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    before = _records(fixture)[song["path"]]
    renamed = _moved(song, "renamed.flac")
    _publish_targeted(fixture, deleted=(song["path"],))
    assert _records(fixture)[song["path"]]["missing"] is True

    _publish_targeted(fixture, renamed)

    records = _records(fixture)
    assert set(records) == {renamed["path"]}
    assert (records[renamed["path"]]["song"], records[renamed["path"]]["missing"]) == (before["song"], False)


def _copy(fixture, song):
    copy = Path(song["path"]).with_name("copy.flac")
    copy.write_bytes(Path(song["path"]).read_bytes())
    Path(song["path"]).unlink()
    return _with_identity({**song, "path": str(copy)})


def _new_length(fixture, song):
    return {**_moved(song, "renamed.flac"), "duration_seconds": 61}


def _no_file_number(fixture, song):
    return {**_moved(song, "renamed.flac"), "file_volume_id": None, "file_object_id": None}


@pytest.mark.parametrize("changed", (_copy, _new_length, _no_file_number))
def test_live_an_uncertain_file_is_a_new_song(watcher_repair_inventory, changed):  # noqa: F811
    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    _rate(fixture, song["path"], 4)
    before = _records(fixture)[song["path"]]

    new = changed(fixture, song)
    _publish_targeted(fixture, new, deleted=(song["path"],))

    records = _records(fixture)
    assert (records[song["path"]]["song"], records[song["path"]]["missing"]) == (before["song"], True)
    assert records[new["path"]]["song"] != before["song"]
    # A copy to another drive with the old file deleted looks the same: the rating stays stored with the old record.
    assert _ratings(fixture) == {song["path"]: (before["song"], 4)}


def _reported_rename(fixture, song, renamed):
    return fixture.adapter.persist_targeted_inventory_mutation(
        root_id=fixture.roots[0]["id"], active_file_entries={renamed["path"]: renamed}, caller="reconciliation",
        moves=({"source_path": song["path"], "destination_path": renamed["path"],
                "source_root_id": fixture.roots[0]["id"], "destination_root_id": fixture.roots[0]["id"]},))


def _rate(fixture, path, rating):
    from music_app.services.track_preferences_postgres import PostgresTrackPreferencesStore

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute(
            """select b.account_id, l.id as library_id from app.bootstrap_owners b
               join library.libraries l on l.owner_account_id = b.account_id
               where b.owner_key = 'local-bootstrap-owner'""").fetchone()
        connection.execute(
            "insert into library.library_memberships (library_id, account_id, membership_role)"
            " values (%s, %s, 'owner') on conflict (library_id, account_id) do nothing",
            (owner["library_id"], owner["account_id"]))
    PostgresTrackPreferencesStore(fixture.config).save_track_preference(
        path, {"rating": rating, "love_tier": "off"}, account_id=owner["account_id"], library_id=owner["library_id"])


def _ratings(fixture):
    """Each rated path with the song the rating belongs to: the one it names, else the one at its path."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["track_key"]: (row["track_id"], row["rating"]) for row in connection.execute(
            """select rated.track_key, coalesce(rated.track_id, tracks.id) as track_id, rated.rating
               from app.track_preferences rated
               left join library.local_tracks tracks on tracks.track_key = rated.track_key""").fetchall()}


def _published_twice(fixture, *, old_rating, new_rating):
    """The new path got a record of its own first (no file number tied it to the old one), then the watcher
    reports the rename."""
    song = {**fixture.entry("Owner/Album/first.flac")}
    fixture.seed(song)
    if old_rating:
        _rate(fixture, song["path"], old_rating)
    renamed = _moved(song, "renamed.flac")
    _publish_targeted(fixture, renamed)
    if new_rating:
        _rate(fixture, renamed["path"], new_rating)
    before = _records(fixture)
    assert set(before) == {song["path"], renamed["path"]}
    _reported_rename(fixture, song, renamed)
    return song["path"], renamed["path"], before


def test_live_an_empty_record_at_the_new_path_gives_way_to_the_old_one(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    old, new, before = _published_twice(fixture, old_rating=4, new_rating=None)

    records = _records(fixture)
    assert set(records) == {new}
    assert (records[new]["song"], records[new]["file"]) == (before[old]["song"], before[old]["file"])
    assert _ratings(fixture) == {new: (before[old]["song"], 4)}


def test_live_two_records_with_user_data_are_not_joined_and_one_line_says_so(
    watcher_repair_inventory, caplog,  # noqa: F811
):
    fixture = watcher_repair_inventory
    old, new, before = _published_twice(fixture, old_rating=4, new_rating=2)

    records = _records(fixture)
    assert {path: row["song"] for path, row in records.items()} == {path: row["song"] for path, row in before.items()}
    assert (records[old]["missing"], records[new]["missing"]) == (True, False)
    assert {path: rating for path, (_track, rating) in _ratings(fixture).items()} == {old: 4, new: 2}
    lines = [record.getMessage() for record in caplog.records if "not joined" in record.getMessage()]
    assert lines == ["1 moved song(s) not joined: the old and the new record both carry user data."]


@pytest.mark.skipif(os.name != "nt", reason="a rename of letter case alone keeps the path's key only on Windows")
def test_live_a_rename_of_letter_case_alone_keeps_the_record(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    before = _records(fixture)[song["path"]]

    renamed = _moved(song, "First.flac")
    _publish_targeted(fixture, renamed)

    records = _records(fixture)
    assert set(records) == {renamed["path"]} and records[renamed["path"]]["song"] == before["song"]


def test_live_a_folder_of_2000_songs_moves_by_key_and_a_save_waits_only_for_it(
    watcher_repair_inventory, capsys,  # noqa: F811
):
    """Work per moved file: no more rows are read whole for 2,000 songs than their own, and the time a save has to
    wait for the publication is measured."""
    fixture = watcher_repair_inventory
    count = 2000
    songs = [{**fixture.entry(f"Owner/Album {number // 10:03d}/{number % 10}.flac", album=f"Album {number // 10:03d}"),
              "track_number": number % 10 + 1} for number in range(count)]
    other = fixture.entry("Another/Other/1.flac", artist="Another", album="Other")
    fixture.seed(*songs, other)
    for number in range(0, count, 100):
        _rate(fixture, songs[number]["path"], 5)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """insert into integration.listen_history (account_id, library_id, track_key, played_at)
               select account_id, library_id, 'other/' || n, now() from app.track_preferences
               cross join generate_series(1, 100000) n where track_key = %s""", (songs[0]["path"],))
        connection.execute("analyze integration.listen_history")
    before = _records(fixture)
    source = Path(fixture.roots[0]["path"]) / "Owner"
    target = source.with_name("Owner Renamed")
    os.replace(source, target)
    moved = {str(target / Path(song["path"]).relative_to(source)): song for song in songs}

    done, waits = threading.Event(), []

    def save_beside():
        while not done.is_set():
            started = time.perf_counter()
            fixture.adapter.persist_targeted_inventory_mutation(
                root_id=fixture.roots[0]["id"], active_file_entries={other["path"]: other}, caller="tag_edit")
            waits.append(time.perf_counter() - started)
            done.wait(0.05)

    saver = threading.Thread(target=save_beside)
    saver.start()
    adopting = []
    adopt = scan_cache_persistence.adopt_moved_files

    def timed_adopt(*args, **kwargs):
        started = time.perf_counter()
        try:
            return adopt(*args, **kwargs)
        finally:
            adopting.append(time.perf_counter() - started)

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(scan_cache_persistence, "adopt_moved_files", timed_adopt)
            started = time.perf_counter()
            fixture.adapter.persist_targeted_inventory_mutation(
                root_id=fixture.roots[0]["id"], caller="reconciliation",
                active_file_entries={path: {**song, "path": path} for path, song in moved.items()},
                moves=({"source_path": str(source), "destination_path": str(target), "is_directory": True,
                        "source_root_id": fixture.roots[0]["id"], "destination_root_id": fixture.roots[0]["id"]},))
            publication = time.perf_counter() - started
    finally:
        done.set()
        saver.join()

    after = _records(fixture)
    assert {path: after[path]["song"] for path in moved} == {path: before[song["path"]]["song"]
                                                             for path, song in moved.items()}
    assert set(after) == {*moved, other["path"]}
    assert sorted(rating for _track, rating in _ratings(fixture).values()) == [5] * (count // 100)
    assert set(_ratings(fixture)) <= set(moved)
    with capsys.disabled():
        print(f"\n{count} songs renamed at once: keeping their records {max(adopting):.2f} s of a publication of "
              f"{publication:.2f} s; the longest save beside it {max(waits):.2f} s")


def test_live_a_file_still_at_its_old_path_did_not_move(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    link = Path(song["path"]).with_name("link.flac")
    os.link(song["path"], link)

    _publish_targeted(fixture, song, {**song, "path": str(link)})

    assert set(_records(fixture)) == {song["path"]}


def test_a_save_of_files_the_library_holds_asks_nothing(watcher_repair_inventory, monkeypatch):  # noqa: F811
    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    asked = []
    monkeypatch.setattr(scan_cache_persistence, "adopt_moved_files", lambda *args, **_: asked.append(args))

    _publish_targeted(fixture, {**song, "title": "New Title"})

    assert asked == []


_OTHER_ROWS = 3000
_FILL_SQL = (
    """insert into app.track_preferences (account_id, library_id, track_key, rating)
       select %(account)s, %(library)s, 'other/' || n, 3 from generate_series(1, %(rows)s) n""",
    """insert into integration.lastfm_loved_tracks (account_id, library_id, track_key)
       select %(account)s, %(library)s, 'other/' || n from generate_series(1, %(rows)s) n""",
    """insert into integration.listen_history (account_id, library_id, track_key, played_at)
       select %(account)s, %(library)s, 'other/' || n, now() from generate_series(1, %(rows)s) n""",
    """insert into integration.pending_scrobbles (account_id, library_id, track_key, played_at)
       select %(account)s, %(library)s, 'other/' || n, now() from generate_series(1, %(rows)s) n""",
    """insert into library.exception_overrides (library_id, track_key)
       select %(library)s, 'other/' || n from generate_series(1, %(rows)s) n""",
    # Finished tag saves stay in their table; hardly any is ever unfinished.
    """insert into library.tag_edit_intents (id, library_root_identity, status, changes)
       select gen_random_uuid(), 'root', 'completed', jsonb_build_array(jsonb_build_object('path', 'other/' || n))
       from generate_series(1, %(rows)s) n""",
)


@pytest.mark.parametrize("statistics", (False, True), ids=("no-statistics", "analyzed"))
def test_live_carrying_a_songs_data_reads_only_that_songs_rows(
        watcher_repair_inventory, statistics, capsys):  # noqa: F811
    """However much the user rated and played, one moved song reads its own rows by key."""
    from music_app.services import moved_track_files

    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    tables = [table for table in moved_track_files.SONG_PATH_COLUMNS if table != "library.ignored_repairs"]
    tables.append("library.tag_edit_intents")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for table in tables:  # this disposable database only: no ANALYZE may run behind the test
            connection.execute(f"alter table {table} set (autovacuum_enabled = false)")
        owner = connection.execute(
            """select b.account_id as account, l.id as library from app.bootstrap_owners b
               join library.libraries l on l.owner_account_id = b.account_id
               where b.owner_key = 'local-bootstrap-owner'""").fetchone()
        for statement in _FILL_SQL:
            connection.execute(statement, {**owner, "rows": _OTHER_ROWS})
        if statistics:
            connection.execute("analyze " + ", ".join(tables))
    _rate(fixture, song["path"], 4)
    record = _records(fixture)[song["path"]]["song"]
    params = moved_track_files._carry_params([{
        "track_id": record, "library_id": owner["library"], "old_path": song["path"], "new_path": "new/first.flac"}])

    read = {}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for number, (statement, values) in enumerate((
            *((statement, params) for statement in moved_track_files._CARRY_SQL),
            (moved_track_files._WITH_USER_DATA_SQL, {"track_ids": [record]}),
        )):
            with connection.transaction(force_rollback=True):
                plan = next(iter(connection.execute(
                    "explain (analyze, format json) " + statement, values).fetchone().values()))
                read[number] = scanned_table_rows(plan[0]["Plan"])
        with_data = connection.execute(moved_track_files._WITH_USER_DATA_SQL, {"track_ids": [record]}).fetchall()
        # The time an album of 12 songs takes, when no save of it was stopped.
        saves = next(statement for statement in moved_track_files._CARRY_SQL if "library.tag_edit_intents" in statement)
        album = moved_track_files._carry_params([{
            "track_id": record, "library_id": owner["library"], "old_path": f"old/{number}", "new_path": f"new/{number}",
        } for number in range(12)])
        plan = next(iter(connection.execute("explain (analyze, format json) " + saves, album).fetchone().values()))[0]
    with capsys.disabled():
        print(f"\nunfinished tag saves of 12 moved songs, among {_OTHER_ROWS} finished: planned in "
              f"{plan['Planning Time']:.2f} ms, run in {plan['Execution Time']:.2f} ms")
    assert scanned_table_rows(plan["Plan"]) <= 20
    assert [row["track_id"] for row in with_data] == [record]
    assert {number: rows for number, rows in read.items() if rows > 20} == {}, read


@pytest.mark.parametrize("statistics", (False, True), ids=("no-statistics", "analyzed"))
def test_live_the_later_saves_of_a_stopped_save_are_read_by_path(
        watcher_repair_inventory, statistics, capsys):  # noqa: F811
    """A stopped save of 12 songs, each saved again since, among many finished saves."""
    from music_app.services.tag_edit_intents_postgres import _files_saved_since_sql

    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        connection.execute("alter table library.tag_edit_intents set (autovacuum_enabled = false)")
        connection.execute(_FILL_SQL[-1], {"rows": _OTHER_ROWS})
        stopped = str(connection.execute(
            """insert into library.tag_edit_intents (id, library_root_identity, status, changes, created_at)
               select gen_random_uuid(), 'root', 'recovery_failed',
                      jsonb_agg(jsonb_build_object('path', 'other/' || n)), now() - interval '1 day'
               from generate_series(1, 12) n returning id""").fetchone()["id"])
        # What the autovacuum does with rows just written.
        connection.execute("select gin_clean_pending_list('library.tag_edit_intents_changes_path_idx'::regclass)")
        if statistics:
            connection.execute("analyze library.tag_edit_intents")
        statement, values = _files_saved_since_sql(), {"intent_id": stopped}
        rows = connection.execute(statement, values).fetchall()
        explained = connection.execute("explain (analyze, format json) " + statement, values).fetchone()
        plan = next(iter(explained.values()))[0]
    with capsys.disabled():
        print(f"\nlater saves of 12 songs, among {_OTHER_ROWS} finished: planned in {plan['Planning Time']:.2f} ms, "
              f"run in {plan['Execution Time']:.2f} ms, {scanned_table_rows(plan['Plan'])} rows read")
    assert {row["path"]: row["written_whole"] for row in rows} == {f"other/{number}": True for number in range(1, 13)}
    assert "tag_edit_intents_changes_path_idx" in str(plan), plan
    # The record, and by each of its paths the later save and the record itself.
    assert scanned_table_rows(plan["Plan"]) == 1 + 12 * 2


def _album(fixture, count=3):
    """Songs 1..count, each with its number as its rating and a length of its own."""
    songs = []
    for number in range(1, count + 1):
        song = fixture.entry(f"Owner/Album/{number:02d}.flac")
        Path(song["path"]).write_bytes(b"song" * number)
        songs.append({**_with_identity(song), "track_number": number, "title": f"Song {number}",
                      "duration_seconds": 60 + number})
    fixture.seed(*songs)
    for number, song in enumerate(songs, 1):
        _rate(fixture, song["path"], number)
    return songs


def _rename_all(songs, names):
    """Renames the files at once, as a renumbering does, and returns their entries under the new names."""
    waiting = [(song, Path(song["path"]).with_name(f"waiting-{index}"), Path(song["path"]).with_name(name))
               for index, (song, name) in enumerate(zip(songs, names))]
    for song, between, _target in waiting:
        os.replace(song["path"], between)
    for _song_entry, between, target in waiting:
        os.replace(between, target)
    return [{**song, "path": str(target)} for song, _between, target in waiting]


@pytest.mark.parametrize("names", (
    ("02.flac", "03.flac", "04.flac"), ("02.flac", "01.flac", "03.flac"), ("02.flac", "03.flac", "01.flac"),
), ids=("renumbered", "exchanged", "in-a-circle"))
@pytest.mark.parametrize("batches", ("at-once", "first-song-first", "last-song-first", "full-scan"))
def test_live_renumbered_songs_each_keep_their_own_record_and_rating(
    watcher_repair_inventory, names, batches,  # noqa: F811
):
    fixture = watcher_repair_inventory
    songs = _album(fixture)
    before = _records(fixture)
    renamed = _rename_all(songs, names)

    if batches == "full-scan":
        _publish(fixture, *renamed)
    elif batches == "at-once":
        _publish_targeted(fixture, *renamed, deleted=[
            song["path"] for song in songs if song["path"] not in {entry["path"] for entry in renamed}])
    else:
        for entry in renamed if batches == "first-song-first" else reversed(renamed):
            _publish_targeted(fixture, entry)

    records = _records(fixture)
    assert {entry["path"]: records.get(entry["path"], {}).get("song") for entry in renamed} == {
        entry["path"]: before[song["path"]]["song"] for song, entry in zip(songs, renamed)}
    assert not any(records[entry["path"]]["missing"] for entry in renamed)
    assert _ratings(fixture) == {
        entry["path"]: (before[song["path"]]["song"], number)
        for number, (song, entry) in enumerate(zip(songs, renamed), 1)}
    assert set(records) == {entry["path"] for entry in renamed}


def test_live_a_new_song_put_first_leaves_the_others_their_ratings(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    songs = _album(fixture)
    before = _records(fixture)
    renamed = _rename_all(songs, ("02.flac", "03.flac", "04.flac"))
    first = fixture.entry("Owner/Album/01.flac")
    Path(first["path"]).write_bytes(b"a new song")
    first = {**_with_identity(first), "title": "New", "track_number": 1, "duration_seconds": 99}

    _publish_targeted(fixture, first, *renamed)

    assert _ratings(fixture) == {
        entry["path"]: (before[song["path"]]["song"], number)
        for number, (song, entry) in enumerate(zip(songs, renamed), 1)}
    assert _records(fixture)[first["path"]]["song"] not in {row["song"] for row in before.values()}


def test_live_a_song_moved_over_another_keeps_its_rating_and_the_others_stays_stored(
    watcher_repair_inventory,  # noqa: F811
):
    fixture = watcher_repair_inventory
    first, second = _album(fixture, 2)
    before = _records(fixture)
    renamed = _moved(first, "02.flac")

    _publish_targeted(fixture, renamed, deleted=(first["path"],))

    ratings = {track: (path, rating) for path, (track, rating) in _ratings(fixture).items()}
    assert ratings[before[first["path"]]["song"]] == (second["path"], 1)
    aside, rating = ratings[before[second["path"]]["song"]]
    assert rating == 2 and aside.startswith(second["path"] + ".superseded-")
    assert _records(fixture)[aside]["missing"] is True


@pytest.mark.parametrize("found_by", ("watcher", "full-scan"))
@pytest.mark.parametrize("new_rating", (None, 2), ids=("empty-new-record", "both-rated"))
def test_live_two_records_of_one_file_are_joined_when_the_old_path_is_found_deleted(
    watcher_repair_inventory, found_by, new_rating,  # noqa: F811
):
    """The new path was published first and not joined then; the deletion, reported by itself, joins them."""
    from music_app.services import deferred_missing_marks
    from music_app.services.moved_track_files import AdoptedMoves

    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    _rate(fixture, song["path"], 4)
    renamed = _moved(song, "renamed.flac")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scan_cache_persistence, "adopt_moved_files", lambda *_args, **_kwargs: AdoptedMoves())
        _publish_targeted(fixture, renamed)
    if new_rating:
        _rate(fixture, renamed["path"], new_rating)
    before = _records(fixture)
    assert set(before) == {song["path"], renamed["path"]}

    if found_by == "watcher":
        _publish_targeted(fixture, deleted=(song["path"],))
    else:
        _publish(fixture, renamed)
        deferred_missing_marks._EXECUTOR.submit(lambda: None).result(timeout=60)

    records = _records(fixture)
    if new_rating:
        assert set(records) == {song["path"], renamed["path"]}
        assert {rating for _track, rating in _ratings(fixture).values()} == {4, 2}
    else:
        assert set(records) == {renamed["path"]}
        assert _ratings(fixture) == {renamed["path"]: (before[song["path"]]["song"], 4)}
        assert records[renamed["path"]]["missing"] is False


def test_live_a_new_record_with_only_a_loop_order_is_not_empty(watcher_repair_inventory):  # noqa: F811
    from music_app.services import moved_track_files

    fixture = watcher_repair_inventory
    song = _song(fixture, "Owner/Album/first.flac")
    fixture.seed(song)
    record = _records(fixture)[song["path"]]["song"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert moved_track_files._with_user_data(connection, [record]) == set()
        connection.execute(
            """insert into app.saved_loop_orders (account_id, library_id, track_id)
               select l.owner_account_id, l.id, t.id from library.local_tracks t
               join library.libraries l on l.id = t.library_id where t.id = %s""", (record,))
        assert moved_track_files._with_user_data(connection, [record]) == {record}


def test_live_a_new_record_with_a_kept_tag_or_an_answered_correction_is_not_empty(
    watcher_repair_inventory,  # noqa: F811
):
    """What matching stores by itself for a loose track leaves its record empty: only the user's answer counts."""
    from music_app.services import moved_track_files

    fixture = watcher_repair_inventory
    kept, matched = _song(fixture, "Owner/Album/first.flac"), _song(fixture, "Owner/Other/second.flac")
    fixture.seed(kept, matched)
    records = _records(fixture)
    kept, matched = records[kept["path"]]["song"], records[matched["path"]]["song"]
    ids = {"kept": kept, "matched": matched, "group": str(uuid4()), "release": str(uuid4())}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for statement in (
            """insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)
               values (%(group)s, 'Album', now())""",
            """insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)
               values (%(release)s, %(group)s, 'Album', now())""",
            """insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason, compared_title,
                 compared_artist, compared_album, compared_seconds, matcher_version, observed_at)
               select library_id, id, 'review', 'matched', 'Stray', '', '', 200, 1, now()
               from library.local_tracks where id = %(matched)s""",
            """insert into library.local_track_musicbrainz_corrections (library_id, track_id, field, state,
                 current_value, proposed_value, sort_title)
               select library_id, id, 'title', 'review', 'Stray', 'Strays', 'stray'
               from library.local_tracks where id = %(matched)s""",
        ):
            connection.execute(statement, ids)
        assert moved_track_files._with_user_data(connection, [kept, matched]) == set()
        connection.execute(
            """insert into library.local_album_tag_exceptions (library_id, album_key, field, local_track_id, user_value,
                 musicbrainz_value, release_mbid, origin, created_at)
               select t.library_id, a.album_key, 'title', t.id, 'Mine', 'Theirs', %(release)s, 'confirmed_edit', now()
               from library.local_tracks t join library.local_albums a on a.id = t.album_id where t.id = %(kept)s""", ids)
        assert moved_track_files._with_user_data(connection, [kept, matched]) == {kept}
        connection.execute("""update library.local_track_musicbrainz_corrections set decision = 'approved'
                              where track_id = %(matched)s""", ids)
        assert moved_track_files._with_user_data(connection, [kept, matched]) == {kept, matched}
