"""The "Damaged audio file" record and its one-time pass (migration 0954), on a dedicated isolated Postgres."""

import os
from uuid import uuid4

import pytest

pytest.importorskip("psycopg")
from psycopg.types.json import Jsonb

from music_app.services import audio_read_check_backfill as pass_module
from music_app.services.metadata import audio_read_problem_of
from tests.e2e.support import isolatedPostgres

DAMAGED = {"cause": "HeaderNotFoundError", "tags_read": False}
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
            self.artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
                values(%s,%s,%s) returning id""", (self.library_id, self.token, self.token)).fetchone()["id"]
            connection.execute("delete from library.audio_read_check_backfill where library_id=%s", (self.library_id,))

    def add(self, name, content, *, length=None, size=None, on_disk=True, **entry):
        """One album with one file; returns the file's id."""
        path = self.folder / name
        if on_disk:
            path.write_bytes(content)
        with isolatedPostgres._connect(self.setup_url) as connection:
            key = f"{self.token}::{name}"
            album_id = connection.execute("""insert into library.local_albums
                (library_id,artist_id,album_key,title,metadata) values(%s,%s,%s,%s,'{}') returning id""",
                (self.library_id, self.artist_id, key, name)).fetchone()["id"]
            track_id = connection.execute("""insert into library.local_tracks
                (library_id,album_id,artist_id,track_key,title,duration_seconds) values(%s,%s,%s,%s,'Track',%s)
                returning id""", (self.library_id, album_id, self.artist_id, key, length)).fetchone()["id"]
            return connection.execute("""insert into library.local_track_files
                (track_id,library_root_id,private_path,file_size_bytes,metadata) values(%s,%s,%s,%s,%s) returning id""",
                (track_id, self.root_id, str(path), len(content) if size is None else size,
                 Jsonb({"scan_cache": {"stale": False, "file_entry": {"title": "Track", **entry}}}))).fetchone()["id"]

    def query(self, sql, *params):
        with isolatedPostgres._connect(self.setup_url) as connection:
            cursor = connection.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()] if cursor.description else []

    def recorded(self):
        return {row["track_file_id"]: row["audio_read_problem"] for row in self.query(
            """select problems.* from library.local_track_file_read_problems problems
               join library.local_track_files files on files.id=problems.track_file_id
               where files.library_root_id=%s""", self.root_id)}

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

    def remove(self):
        with isolatedPostgres._connect(self.setup_url) as connection:
            connection.execute("delete from library.local_track_files where library_root_id=%s", (self.root_id,))
            connection.execute("delete from library.local_tracks where track_key like %s", (f"{self.token}::%",))
            connection.execute("delete from library.local_albums where album_key like %s", (f"{self.token}::%",))
            connection.execute("delete from library.local_artists where id=%s", (self.artist_id,))
            connection.execute("delete from library.library_roots where id=%s", (self.root_id,))
            connection.execute("delete from library.audio_read_check_backfill where library_id=%s", (self.library_id,))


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


def test_the_record_follows_every_write_of_the_files_entry(library):
    file_id = library.add("song.mp3", b"x", audio_read_problem=DAMAGED)
    clean = library.add("clean.mp3", b"x", audio_read_problem=None)
    assert library.recorded() == {file_id: DAMAGED}
    write = """update library.local_track_files set metadata=jsonb_set(metadata,
               '{scan_cache,file_entry,audio_read_problem}',%s) where id=%s"""
    library.query(write, Jsonb(None), file_id)
    library.query(write, Jsonb(DAMAGED), clean)
    assert library.recorded() == {clean: DAMAGED}


def test_the_pass_reads_only_files_without_a_length_and_lists_the_damaged_ones(library):
    damaged = library.add("zeros.mp3", bytes(60_000))
    library.add("plays.mp3", FRAMES)
    library.add("empty.mp3", b"")
    library.add("known.mp3", bytes(60_000), length=180)
    library.add("changed.mp3", bytes(60_000), size=1)  # changed since it was indexed: the watcher's
    library.query("delete from library.problematic_index_dirty_albums where library_id=%s", library.library_id)

    assert library.run() == (True, ["plays.mp3", "zeros.mp3"])
    assert library.recorded() == {damaged: DAMAGED}
    marked = library.query("""select albums.title from library.problematic_index_dirty_albums dirty
        join library.local_albums albums on albums.id=dirty.album_id where dirty.library_id=%s""", library.library_id)
    assert marked == [{"title": "zeros.mp3"}], "Problematic Files writes that album's item again"
    state = library.state()
    assert state["completed_at"] is not None and state["damaged"] == 1

    library.add("later.mp3", bytes(60_000))
    assert library.run() == (True, []), "a completed pass never reads a file again"


def test_a_file_that_cannot_be_reached_is_tried_again_at_the_next_start(library):
    away = library.add("away.mp3", bytes(60_000), on_disk=False)
    first = library.add("zeros.mp3", bytes(60_000))
    assert library.run() == (False, ["zeros.mp3"])
    assert library.recorded() == {first: DAMAGED} and library.state()["completed_at"] is None

    (library.folder / "away.mp3").write_bytes(bytes(60_000))
    assert library.run() == (True, ["away.mp3"]), "a file already recorded is not read again"
    assert library.recorded() == {first: DAMAGED, away: DAMAGED}


def test_the_pass_walks_in_batches_and_goes_on_where_it_stopped(library, monkeypatch):
    monkeypatch.setattr(pass_module, "BATCH_SIZE", 2)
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


def test_the_files_without_a_length_are_found_through_their_index(library):
    library.add("zeros.mp3", bytes(5_000))
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.execute("set enable_seqscan = off")
        plan = "\n".join(row["QUERY PLAN"] for row in connection.execute(
            "explain " + pass_module._BATCH_SQL, {"library_id": library.library_id, "after": 0, "limit": 50}))
    assert "local_tracks_without_length_idx" in plan and "Seq Scan" not in plan, plan
