"""The one-time pass behind "Broken Files" (migration 0954), on a dedicated isolated Postgres."""

from contextlib import contextmanager
import os
from pathlib import Path
import time
from uuid import uuid4

import pytest

pytest.importorskip("psycopg")
from psycopg.types.json import Jsonb

from music_app.services import audio_read_check_backfill as pass_module
from music_app.services.metadata import audio_read_problem_of
from music_app.services.postgres_connections import pooled_connection
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import (
    CountingConnection, LeaseTracker, OperationCounts, _checked_in_entries, measure_scale_pair)

DAMAGED = {"cause": "HeaderNotFoundError", "tags_read": False}
SHORT = {"cause": "UnderOneSecond", "tags_read": True}
FRAMES = (b"\xff\xfb\x90\x00" + bytes(413)) * 50


class _Library:
    def __init__(self, setup_url, runtime_url, folder):
        self.setup_url, self.url, self.folder = setup_url, runtime_url, folder
        self.token = "audio-read-" + uuid4().hex
        with isolatedPostgres._connect(setup_url) as connection:
            self.library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
                join library.libraries libraries on libraries.owner_account_id=owners.account_id
                where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
                  and libraries.library_kind='local'""").fetchone()["id"]
            self.root_id = connection.execute("""insert into library.library_roots
                (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
                (self.library_id, "/" + self.token)).fetchone()["id"]
            connection.execute("delete from library.audio_read_check_backfill where library_id=%s", (self.library_id,))
        self.add_artist()

    def add_artist(self):
        [artist] = self.query("""insert into library.local_artists (library_id,artist_key,name) values(%s,%s,%s)
            on conflict (library_id,artist_key) do update set name=excluded.name returning id""",
            self.library_id, self.token, self.token)
        self.artist_id = artist["id"]

    def add(self, name, content, *, length=None, size=None, on_disk=True, problem="Missing artist and album", **entry):
        """One loose file; returns its id."""
        path = self.folder / name
        path.parent.mkdir(exist_ok=True)
        if on_disk:
            path.write_bytes(content)
        with isolatedPostgres._connect(self.setup_url) as connection:
            key = f"{self.token}::{name}"
            track_id = connection.execute("""insert into library.local_tracks
                (library_id,artist_id,track_key,title,duration_seconds) values(%s,%s,%s,'Track',%s)
                returning id""", (self.library_id, self.artist_id, key, length)).fetchone()["id"]
            return connection.execute("""insert into library.local_track_files
                (track_id,library_root_id,private_path,file_size_bytes,metadata) values(%s,%s,%s,%s,%s) returning id""",
                (track_id, self.root_id, str(path), len(content) if size is None else size,
                 Jsonb({"scan_cache": {"stale": False, "file_entry": {
                     "title": "Track", "local_album_membership_problem": problem, **entry}}}))).fetchone()["id"]

    def query(self, sql, *params):
        with isolatedPostgres._connect(self.setup_url) as connection:
            cursor = connection.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()] if cursor.description else []

    def recorded(self):
        return {row["id"]: row["problem"] for row in self.query(
            """select id, metadata #> '{scan_cache,file_entry,audio_read_problem}' as problem
               from library.local_track_files where library_root_id=%s
                 and jsonb_typeof(metadata #> '{scan_cache,file_entry,audio_read_problem}')='object'""", self.root_id)}

    def state(self):
        [state] = self.query("select * from library.audio_read_check_backfill where library_id=%s", self.library_id)
        return state

    def run(self, read=audio_read_problem_of):
        opened = []

        def counted(path):
            opened.append(path.name)
            return read(path)

        backfill = pass_module.AudioReadCheckBackfill({"ALBUM_HAVEN_APP_DATABASE_URL": self.url}, read=counted)
        return backfill.run(), sorted(opened)

    def add_known(self, songs):
        """Songs whose length is known: the pass walks them and opens none."""
        self.query("""insert into library.local_tracks (library_id,artist_id,track_key,title,duration_seconds)
            select %s,%s,%s::text || n::text,'Track',180 from generate_series(1,%s) n""",
            self.library_id, self.artist_id, f"{self.token}::known-", songs)

    def clear(self):
        """No song, and a pass that has not begun."""
        with isolatedPostgres._connect(self.setup_url) as connection:
            connection.execute("delete from library.local_track_files where library_root_id=%s", (self.root_id,))
            connection.execute("delete from library.local_tracks where track_key like %s", (f"{self.token}::%",))
            connection.execute("delete from library.audio_read_check_backfill where library_id=%s", (self.library_id,))

    def remove(self):
        self.clear()
        with isolatedPostgres._connect(self.setup_url) as connection:
            connection.execute("delete from library.local_artists where id=%s", (self.artist_id,))
            connection.execute("delete from library.library_roots where id=%s", (self.root_id,))


@pytest.fixture
def library(tmp_path):
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    made = _Library(setup_url, runtime_url, tmp_path)
    try:
        yield made
    finally:
        made.remove()


def test_the_pass_reads_only_files_without_a_length_or_of_length_0_and_lists_the_damaged_ones(library):
    damaged = library.add("damaged/zeros.mp3", bytes(60_000))
    tagged = library.add("tagged.mp3", bytes(60_000), problem=None)  # its tags put it into an album
    short = library.add("short.mp3", FRAMES[:5_000], length=0, problem=None)  # under a second, stored as 0
    library.add("plays.mp3", FRAMES)
    library.add("now-plays.mp3", FRAMES, length=0)
    library.add("empty.mp3", b"")
    library.add("known.mp3", bytes(60_000), length=180)
    library.add("changed.mp3", bytes(60_000), size=1)  # changed since it was indexed: the watcher's
    library.query("update library.problematic_loose_groups set marked_xid=null where library_id=%s", library.library_id)

    assert library.run() == (True, ["now-plays.mp3", "plays.mp3", "short.mp3", "tagged.mp3", "zeros.mp3"])
    assert library.recorded() == {damaged: DAMAGED, tagged: DAMAGED, short: SHORT}
    marked = library.query("""select folder from library.problematic_loose_groups
        where root_id=%s and marked_xid is not null""", library.root_id)
    assert [Path(row["folder"].replace("\\", "/")).name for row in marked] == ["damaged"], "only that folder's item"
    state = library.state()
    assert state["completed_at"] is not None and state["damaged"] == 3 and state["checked"] == state["total"]

    library.add("later.mp3", bytes(60_000))
    assert library.run() == (True, []), "a completed pass never reads a file again"


def test_only_the_files_that_could_not_be_reached_are_tried_again(library, monkeypatch):
    monkeypatch.setattr(pass_module, "BATCH_TRACKS", 2)
    first = library.add("zeros.mp3", bytes(60_000))
    library.add("plays.mp3", FRAMES)
    away = library.add("away.mp3", bytes(60_000), on_disk=False)
    still_away = library.add("still-away.mp3", bytes(60_000), on_disk=False)
    library.add("last.mp3", FRAMES)
    assert library.run() == (False, ["last.mp3", "plays.mp3", "zeros.mp3"])
    state = library.state()
    assert state["walked"] is True and state["completed_at"] is None
    assert sorted(state["unreached_file_ids"]) == sorted([away, still_away])

    (library.folder / "away.mp3").write_bytes(bytes(60_000))
    monkeypatch.setattr(pass_module, "_BATCH_SQL", "the songs are never walked a second time")
    assert library.run() == (False, ["away.mp3"])
    assert library.recorded() == {first: DAMAGED, away: DAMAGED}
    assert library.state()["unreached_file_ids"] == [still_away] and library.state()["checked"] == state["checked"]

    for _start in range(pass_module.MAX_RETRIES - 2):
        assert library.run() == (False, [])
    assert library.run() == (True, []), "after the last try the pass ends"
    assert library.state()["retries"] == pass_module.MAX_RETRIES


def test_the_pass_walks_in_batches_and_goes_on_where_it_stopped(library, monkeypatch):
    monkeypatch.setattr(pass_module, "BATCH_TRACKS", 2)
    names = [f"zeros-{index}.mp3" for index in range(5)]
    for name in names:
        library.add(name, bytes(5_000))

    def failing(path):
        if path.name == names[3]:
            raise RuntimeError("stopped here")
        return audio_read_problem_of(path)

    assert library.run(failing)[0] is False
    assert library.state()["checked"] >= 2 and library.state()["completed_at"] is None
    finished, opened = library.run()
    assert finished is True and names[0] not in opened and names[4] in opened
    assert len(library.recorded()) == 5


def test_a_batch_reads_its_own_tracks_by_key_and_no_stored_entry_of_the_others(library):
    for index in range(30):
        library.add(f"known-{index}.mp3", b"x", length=180, on_disk=False)
    library.add("zeros.mp3", bytes(5_000))
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.execute("set enable_seqscan = off")
        plans = []
        for nested in ("on", "off"):  # off: tables joined as sets are read whole
            connection.execute(f"set enable_nestloop = {nested}")
            plans.append("\n".join(row["QUERY PLAN"] for row in connection.execute(
                "explain " + pass_module._BATCH_SQL, {"library_id": library.library_id, "after": 0, "limit": 10})))
        rows = connection.execute(
            pass_module._BATCH_SQL, {"library_id": library.library_id, "after": 0, "limit": 10}).fetchall()
    # Either index on a file's song serves the read.
    for plan in plans:
        assert "Index Cond: (track_id = batch.id)" in plan and "Seq Scan on local_tracks" not in plan \
            and "Seq Scan on local_track_files" not in plan, plan
    assert rows[0]["tracks"] <= 10


def test_audio_read_check_contract_opens_only_the_files_without_a_length_at_production_song_count(library, monkeypatch):
    interaction_id = "py:services/audio_read_check_backfill.py#AudioReadCheckBackfill.run"
    entry = _checked_in_entries()[interaction_id]

    def run(songs):
        library.clear()
        library.add_artist()  # the library retires an artist with its last song
        library.add_known(songs)
        damaged = {library.add(name, bytes(5_000)) for name in ("zeros-1.mp3", "zeros-2.mp3")}
        counts = OperationCounts()
        leases = LeaseTracker(counts, time.perf_counter)

        class CountedPath(type(Path())):
            def stat(self, **options):
                counts.stat_calls += 1
                leases.blocking_io()
                return Path(str(self)).stat(**options)

        def counted_read(path):
            counts.media_parses += 1
            leases.blocking_io()
            return audio_read_problem_of(Path(str(path)))

        @contextmanager
        def counted_connection(url):
            with leases.lease(), pooled_connection(url) as connection:
                yield CountingConnection(connection, counts)

        monkeypatch.setattr(pass_module, "Path", CountedPath)
        assert pass_module.AudioReadCheckBackfill(
            {"ALBUM_HAVEN_APP_DATABASE_URL": library.url}, connect=counted_connection, read=counted_read).run() is True
        assert set(library.recorded()) == damaged and library.state()["checked"] >= songs + 2
        assert counts.stat_calls == counts.media_parses == 2
        return counts

    measure_scale_pair(
        interaction_id=interaction_id, small=entry["cardinalities"]["small"], large=entry["cardinalities"]["production"],
        run=run, budgets=entry["budgets"], growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]))
