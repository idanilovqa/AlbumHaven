"""Actual PostgreSQL Save/lock qualification on the real migrated schema.

Runs on the dedicated isolated database every live test uses (ALBUM_HAVEN_E2E setup/runtime URLs, the
repository's full migration tree and deployment roles); the album, track and file rows are seeded by the real
scan-cache adapter. Setup COMMIT is required for production connections; the fixture resets the application
tables afterwards. Not HTTP, UI, provider, crash recovery, or performance qualification. All sources are
generated inside tmp_path. No recording SQL connection or persistence helper is substituted.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import multiprocessing
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from music_app.services.cover_mutation import CoverMutationEffect, cover_source_keys
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401


ALBUM_TITLE = "Ordered Save"
_TIMEOUTS = "-c statement_timeout=15000 -c lock_timeout=10000"


def _open(url, label, *, dictionaries=False):
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(url, connect_timeout=5, application_name=label, options=_TIMEOUTS,
                           **({"row_factory": dict_row} if dictionaries else {}))


def _album_id(setup_url, title):
    with _open(setup_url, "ordered-save-observer") as observer:
        return observer.execute("select id from library.local_albums where title = %s", (title,)).fetchone()[0]


@pytest.fixture
def saved_pg(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    entry = fixture.entry(f"Owner/{ALBUM_TITLE}/track.flac", album=ALBUM_TITLE)
    track = Path(entry["path"])
    root = track.parent
    first, second = root / "front.jpg", root / "back.jpg"
    for path, color in [(first, "red"), (second, "blue")]:
        Image.new("RGB", (12, 12), color).save(path)
    fixture.seed(entry)
    album_id = _album_id(fixture.setup_url, ALBUM_TITLE)
    original = {"selected_covers": [
        {"selection_id": "front", "kind": "local", "path": str(first)},
        {"selection_id": "back", "kind": "local", "path": str(second)}],
        "selected_covers_revision": 3, "unrelated": {"keep": True}}

    def connect(label="ordered-save-observer", *, dictionaries=False):
        return _open(fixture.setup_url, label, dictionaries=dictionaries)

    connect.runtime_url = fixture.runtime_url

    def set_album(cover_path, metadata, *, album=None):
        with connect() as setup:
            setup.execute("update library.local_albums set cover_path = %s, metadata = %s::jsonb where id = %s",
                          (cover_path, json.dumps(metadata), album or album_id))

    set_album(str(first), original)
    config = {**fixture.config, "_library_root_paths_snapshot": (Path(fixture.roots[0]["path"]),),
              "IMAGE_EXTENSIONS": {".jpg", ".png"}}

    def adapter(label="ordered-save-main"):
        def open_database(url):
            assert url == fixture.runtime_url
            return _open(url, label, dictionaries=True)
        return PostgresScanCacheAdapter(dict(config), connect=open_database)

    def save(*, label="ordered-save-main", **overrides):
        return adapter(label).persist_ordered_cover_selection(**{
            "track_paths": {str(track)}, "album_root": root, "expected_album_id": album_id,
            "expected_revision": 3, "mutation_id": "9a7263b5-d83b-4892-8684-9b475f7ded41",
            "references": [{"selection_id": "back"}, {"selection_id": "front"}], **overrides})

    from music_app.services.scan_cache_persistence import _load_cover_mutation_revision_sql

    def cover_mutation_revision():
        with connect() as observer:
            return observer.execute(_load_cover_mutation_revision_sql()).fetchone()[0]

    baseline = cover_mutation_revision()

    def state():
        with connect() as observer:
            return {
                "albums": observer.execute(
                    "select id,cover_path,metadata from library.local_albums order by id").fetchall(),
                "files": observer.execute(
                    "select id,metadata from library.local_track_files order by id").fetchall(),
                # This save's cover mutation revision, counted from the seeded library's.
                "library": [({"cover_mutation_revision": cover_mutation_revision() - baseline},)],
            }

    def seed_other_version(other_track, metadata):
        """A second concrete version of this release with its own track, beside this album's."""
        other = fixture.entry(f"Owner/{ALBUM_TITLE}/{other_track}", album=f"{ALBUM_TITLE} (Version)")
        fixture.seed(entry, other)
        assert _album_id(fixture.setup_url, ALBUM_TITLE) == album_id, "the album's identity changed on reseed"
        set_album(str(first), original)
        other_id = _album_id(fixture.setup_url, f"{ALBUM_TITLE} (Version)")
        set_album(str(first), metadata, album=other_id)
        return Path(other["path"]), other_id

    yield SimpleNamespace(connect=connect, root=root, first=first, second=second, album_id=album_id,
                          library_root=Path(fixture.roots[0]["path"]), track=track, original=original,
                          adapter=adapter, save=save, state=state, set_album=set_album,
                          seed_other_version=seed_other_version)


def _wait_for_blocker(connect, label, blocker_pid):
    deadline = time.monotonic() + 8
    with connect() as observer:
        observer.autocommit = True
        while time.monotonic() < deadline:
            rows = observer.execute("""select a.pid from pg_stat_activity a
                join pg_locks l on l.pid=a.pid and not l.granted
                where a.application_name=%s and a.datname=current_database() and %s=any(pg_blocking_pids(a.pid))""",
                (label, blocker_pid)).fetchall()
            if rows:
                return rows[0][0]
            time.sleep(0.01)
    pytest.fail("Expected actual PostgreSQL lock wait was not observed")


@contextmanager
def _source_blocker(saved, path):
    with saved.connect("ordered-save-source-blocker") as blocker:
        key = next(key for key in cover_source_keys(path) if key.startswith("inode:"))
        blocker.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))", ("album-haven:cover-source:" + key,))
        try:
            yield blocker
        finally:
            blocker.rollback()


def test_actual_save_commits_order_projection_receipt_and_idempotent_replay(saved_pg):
    s = saved_pg
    bytes_before = [p.read_bytes() for p in (s.first, s.second)]
    result = s.save()
    assert result["changed"] is True and result["selected_covers_revision"] == 4
    state = s.state()
    album = state["albums"][0]
    assert album[1] == str(s.second)
    assert [x["selection_id"] for x in album[2]["selected_covers"]] == ["back", "front"]
    assert album[2]["selected_covers_last_request"] == result["selected_covers_last_request"]
    assert album[2]["unrelated"] == {"keep": True}
    assert state["files"][0][1]["scan_cache"]["file_entry"]["cover_path"] == str(s.second)
    assert state["library"][0][0]["cover_mutation_revision"] == 1
    replay = s.save()
    assert replay["replayed"] is True and replay["changed"] is False
    assert s.state() == state
    assert [p.read_bytes() for p in (s.first, s.second)] == bytes_before


def _stored_pictures(s):
    """Synthetic front.png, its re-encoded copy front-copy.jpg and a different back.png, in the album folder's
    stored listing with their picture signatures; the second artbox holds front.png."""
    import base64

    from music_app.services.local_cover_inventory import root_key

    images = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "picture-signature"
                         / "synthetic-covers.json").read_text(encoding="utf-8"))["images"]
    for name, image in images.items():
        (s.root / name).write_bytes(base64.b64decode(image["base64"]))
    listing = [{"path": str(s.root / name), "picture_signature": image["picture_signature"]}
               for name, image in images.items()]
    with s.connect() as setup:
        setup.execute("""insert into library.local_cover_inventories (library_id, root_path, candidates)
                         select library_id, %s, %s::jsonb from library.local_albums where id = %s""",
                      (root_key(s.root), json.dumps(listing), s.album_id))
        setup.execute("""insert into library.local_album_additional_artworks (album_id, slot, source_kind, cover_path)
                         values (%s,1,'local',%s)""", (s.album_id, str(s.root / "front.png")))


def test_actual_save_refuses_a_copy_of_the_second_artboxs_picture_and_keeps_a_different_one(saved_pg):
    """Owner 2026-12-08: the real keyed statement on the save's own connection; nothing is written on refusal."""
    from music_app.services.artbox_same_picture import SamePictureRefused

    s = saved_pg
    _stored_pictures(s)
    before = s.state()
    with pytest.raises(SamePictureRefused, match="^This art is already in the second artbox$"):
        s.save(references=[{"kind": "local", "path": str(s.root / "front-copy.jpg")}])
    assert s.state() == before
    result = s.save(references=[{"kind": "local", "path": str(s.root / "back.png")}])
    assert [item["path"] for item in result["selected_covers"]] == [str(s.root / "back.png")]


def test_actual_second_artbox_check_reads_the_first_artboxs_cover_and_numbered_pictures(saved_pg):
    """The same statement answers the second artbox's save: a copy of the first artbox's picture is refused,
    and the second artbox's own saved shared choice (Holy Wars) stays allowed."""
    from music_app.services.artbox_same_picture import SamePictureRefused, refuse_repeated_picture

    s = saved_pg
    _stored_pictures(s)
    s.set_album(None, {"selected_covers": [{"selection_id": "one", "kind": "local",
                                            "path": str(s.root / "front-copy.jpg")}],
                       "selected_covers_revision": 3})
    with s.connect() as setup:
        setup.execute("delete from library.local_album_additional_artworks where album_id = %s", (s.album_id,))
    with s.connect(dictionaries=True) as connection:
        with pytest.raises(SamePictureRefused, match="^This art is already in the first artbox$"):
            refuse_repeated_picture(connection, album_id=s.album_id, album_root=s.root,
                                    chosen=[str(s.root / "front.png")], into_first=False)
        refuse_repeated_picture(connection, album_id=s.album_id, album_root=s.root,
                                chosen=[str(s.root / "back.png")], into_first=False)
        connection.execute("""insert into library.local_album_additional_artworks (album_id, slot, source_kind, cover_path)
                              values (%s,1,'local',%s)""", (s.album_id, str(s.root / "front.png")))
        refuse_repeated_picture(connection, album_id=s.album_id, album_root=s.root,
                                chosen=[str(s.root / "front.png")], into_first=False)
        connection.execute("update library.local_albums set cover_path = %s, metadata = '{}' where id = %s",
                           (str(s.root / "front-copy.jpg"), s.album_id))
        connection.execute("delete from library.local_album_additional_artworks where album_id = %s", (s.album_id,))
        with pytest.raises(SamePictureRefused, match="^This art is already in the first artbox$"):
            refuse_repeated_picture(connection, album_id=s.album_id, album_root=s.root,
                                    chosen=[str(s.root / "front.png")], into_first=False)
        connection.rollback()


def test_actual_unchanged_save_records_receipt_without_provenance_or_projection(saved_pg):
    s = saved_pg
    before = s.state()
    result = s.save(references=[{"selection_id": "front"}, {"selection_id": "back"}])
    assert result["changed"] is False and result["selected_covers_revision"] == 3
    after = s.state()
    assert after["files"] == before["files"] and after["library"] == before["library"]
    metadata = after["albums"][0][2]
    assert "cover_selection_origin" not in metadata
    assert {k: v for k, v in metadata.items() if k != "selected_covers_last_request"} == s.original


def test_actual_stale_revision_and_reused_uuid_body_never_mutate(saved_pg):
    s = saved_pg
    s.save()
    before = s.state()
    for request in [
        {"expected_revision": 3, "mutation_id": str(uuid4())},
        {"references": [{"selection_id": "front"}]}]:
        with pytest.raises(OrderedCoverSelectionConflict):
            s.save(**request)
        assert s.state() == before


def test_actual_projection_failure_rolls_back_album_receipt_and_revision(saved_pg):
    import psycopg
    s = saved_pg
    before = s.state()
    with s.connect() as setup:
        setup.execute("""create function library.reject_fixture_projection() returns trigger language plpgsql as $$
            begin raise exception 'synthetic projection failure'; end $$;
            create trigger reject_fixture_projection before update on library.local_track_files
            for each row execute function library.reject_fixture_projection()""")
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="synthetic projection failure"):
            s.save()
        assert s.state() == before
    finally:
        with s.connect() as cleanup:
            cleanup.execute("drop trigger reject_fixture_projection on library.local_track_files; drop function library.reject_fixture_projection()")


def test_actual_commit_guard_refusal_rolls_back_all_staged_writes(saved_pg):
    s = saved_pg
    before = s.state()
    def refuse(commit):
        raise PermissionError("synthetic authority revoked")
    with pytest.raises(PermissionError, match="authority revoked"):
        s.save(commit_guard=refuse)
    assert s.state() == before


def test_actual_competing_saves_wait_then_one_cas_winner(saved_pg):
    """The loser is another process: within one process the album folder lock already orders two saves, so only a
    second process reaches Postgres while the winner's transaction is staged."""
    s = saved_pg
    reached_guard, release = threading.Event(), threading.Event()
    def guard(commit):
        reached_guard.set()
        assert release.wait(30), "test did not release staged transaction"
        return commit()
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    loser = context.Process(target=_spawned_save_worker,
        args=(s.connect.runtime_url, str(s.library_root), str(s.root), str(s.track), s.album_id,
              "ordered-save-loser", str(uuid4()), results))
    started = False
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(s.save, label="ordered-save-winner", commit_guard=guard)
            try:
                assert reached_guard.wait(5), "first writer did not reach staged transaction"
                with s.connect() as observer:
                    pid = observer.execute("select pid from pg_stat_activity where application_name='ordered-save-winner' and datname=current_database()").fetchone()[0]
                loser.start()
                started = True
                _wait_for_blocker(s.connect, "ordered-save-loser", pid)
            finally:
                release.set()
            assert first.result(timeout=8)["changed"] is True
        loser.join(timeout=8)
        assert not loser.is_alive() and loser.exitcode == 0
        outcome = results.get(timeout=2)
        assert outcome[0] == "error" and outcome[2] == "OrderedCoverSelectionConflict", outcome
    finally:
        if started and loser.is_alive():
            loser.terminate()
            loser.join(timeout=5)
        results.close()
        results.join_thread()
    state = s.state()
    assert state["albums"][0][2]["selected_covers_revision"] == 4
    assert state["library"][0][0]["cover_mutation_revision"] == 1


def test_actual_alias_rebound_during_source_lock_wait_fails_closed(saved_pg):
    s = saved_pg
    alias = s.root / "alias.jpg"
    alias.symlink_to(s.first)
    before = s.state()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with _source_blocker(s, s.first) as blocker:
            future = pool.submit(s.save, label="ordered-save-alias", references=[{"kind": "local", "path": str(alias)}])
            _wait_for_blocker(s.connect, "ordered-save-alias", blocker.info.backend_pid)
            alias.unlink()
            alias.symlink_to(s.second)
        with pytest.raises(OrderedCoverSelectionConflict, match="source changed"):
            future.result(timeout=8)
    assert s.state() == before


def test_actual_physical_mutation_of_selected_hardlink_never_calls_media(saved_pg):
    s = saved_pg
    alias = s.root / "hardlink.jpg"
    alias.hardlink_to(s.second)
    before = s.state()
    called = []
    def media(scope):
        called.append(True)
        return CoverMutationEffect(value={})
    with pytest.raises(OrderedCoverSelectionConflict, match="selected by an album"):
        s.adapter().run_cover_mutation(track_paths={str(s.track)}, album_root=s.root,
            source_paths=[alias], affected_paths=[alias], mutate=media, allow_ordered_selection=True)
    assert called == [] and s.state() == before
    assert alias.read_bytes() == s.second.read_bytes()


def test_actual_native_uuid_candidate_and_retained_offline_replay(saved_pg):
    s = saved_pg
    generation = uuid4()
    with s.connect() as setup:
        setup.execute("insert into library.local_album_cover_candidate_snapshots(album_id,search_generation,search_kind,status,candidates) values (%s,%s,'manual','completed',%s::jsonb)",
            (s.album_id, generation, json.dumps([{"id": "remote-A", "url": "https://synthetic.invalid/Front.jpg", "art_kind": "cover", "width": 20, "height": 20}])))
    references = [{"kind": "remote", "candidate_id": "remote-A", "candidate_generation": str(generation)}]
    result = s.save(references=references)
    assert result["selected_covers"][0]["candidate_generation"] == str(generation)
    assert s.state()["albums"][0][1] is None
    with s.connect() as setup:
        setup.execute("update library.local_album_cover_candidate_snapshots set search_generation=%s,candidates='[]'", (uuid4(),))
    before = s.state()
    replay = s.save(references=references)
    assert replay["replayed"] is True and s.state() == before
    retained = s.save(expected_revision=4, mutation_id=str(uuid4()), references=[{"selection_id": result["selected_covers"][0]["selection_id"]}])
    assert retained["changed"] is False


def test_actual_concrete_versions_do_not_share_saved_ids_or_revision(saved_pg):
    s = saved_pg
    other = {"selected_covers": [{"selection_id": "version-only", "kind": "local", "path": str(s.first)}],
             "selected_covers_revision": 9}
    other_track, other_id = s.seed_other_version("version-track.flac", other)
    with pytest.raises(OrderedCoverSelectionConflict):
        s.save(references=[{"selection_id": "version-only"}])
    with pytest.raises(OrderedCoverSelectionConflict):
        s.save(track_paths={str(other_track)})
    s.save()
    assert s.state()["albums"][1] == (other_id, str(s.first), other)



def test_actual_album_no_key_update_allows_candidate_fk_publication(saved_pg):
    s = saved_pg
    reached, release = threading.Event(), threading.Event()
    def guard(commit):
        reached.set()
        assert release.wait(10), "candidate publication test did not release writer"
        return commit()
    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(s.save, commit_guard=guard)
        try:
            assert reached.wait(5)
            # Actual FK KEY SHARE must coexist with Save's NO KEY UPDATE lock.
            with s.connect() as publisher:
                publisher.execute("set local lock_timeout='2000ms'")
                publisher.execute("insert into library.local_album_cover_candidate_snapshots(album_id,search_generation,search_kind,status,candidates) values (%s,%s,'manual','completed','[]')", (s.album_id, uuid4()))
        finally:
            release.set()
        assert writer.result(timeout=8)["changed"] is True
    with s.connect() as observer:
        assert observer.execute("select count(*) from library.local_album_cover_candidate_snapshots where album_id=%s",
                                (s.album_id,)).fetchone()[0] == 1


def test_actual_inventory_exclusive_barrier_blocks_save_until_release(saved_pg):
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
    s = saved_pg
    with ThreadPoolExecutor(max_workers=1) as pool:
        with s.connect("ordered-save-inventory-blocker") as blocker:
            blocker.execute(inventory_publication_advisory_lock_sql())
            try:
                writer = pool.submit(s.save, label="ordered-save-inventory-waiter")
                _wait_for_blocker(s.connect, "ordered-save-inventory-waiter", blocker.info.backend_pid)
                assert s.state()["albums"][0][2] == s.original
            finally:
                blocker.rollback()
        assert writer.result(timeout=8)["changed"] is True



def test_actual_save_blocked_past_its_lock_bound_rolls_back_instead_of_waiting(saved_pg, monkeypatch):
    import psycopg
    from music_app.services import scan_cache_persistence
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
    s = saved_pg
    monkeypatch.setattr(scan_cache_persistence, "COVER_MUTATION_LOCK_WAIT_MS", 300)
    with s.connect("ordered-save-endless-blocker") as blocker:
        blocker.execute(inventory_publication_advisory_lock_sql())
        try:
            started = time.monotonic()
            with pytest.raises(psycopg.errors.LockNotAvailable):
                s.save(label="ordered-save-bounded-waiter")
            assert time.monotonic() - started < 5
        finally:
            blocker.rollback()
    assert s.state()["albums"][0][2] == s.original


def _spawned_save_worker(runtime_url, library_root_text, root_text, track_text, album_id, label, mutation_id,
                         result_queue):
    """Spawn entrypoint: constructs its own genuine driver and product adapter."""
    try:
        config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
                  "_library_root_paths_snapshot": (Path(library_root_text),), "IMAGE_EXTENSIONS": {".jpg"}}
        adapter = PostgresScanCacheAdapter(config, connect=lambda url: _open(url, label, dictionaries=True))
        result = adapter.persist_ordered_cover_selection(track_paths={track_text},
            album_root=Path(root_text), expected_album_id=album_id, expected_revision=3,
            mutation_id=mutation_id,
            references=[{"selection_id": "back"}, {"selection_id": "front"}])
        result_queue.put(("ok", os.getpid(), result))
    except BaseException as exc:
        result_queue.put(("error", os.getpid(), type(exc).__name__, str(exc)))


def test_actual_spawned_process_waits_on_source_lock_then_commits(saved_pg):
    s = saved_pg
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    child = context.Process(target=_spawned_save_worker,
        args=(s.connect.runtime_url, str(s.library_root), str(s.root), str(s.track), s.album_id,
              "ordered-save-spawned", str(uuid4()), results))
    started = False
    try:
        with _source_blocker(s, s.second) as blocker:
            child.start()
            started = True
            _wait_for_blocker(s.connect, "ordered-save-spawned", blocker.info.backend_pid)
            assert child.is_alive() and child.pid != os.getpid()
            assert s.state()["albums"][0][2] == s.original
        child.join(timeout=8)
        assert not child.is_alive(), "spawned Save did not finish after advisory lock release"
        assert child.exitcode == 0
        result = results.get(timeout=2)
        assert result[0] == "ok", result
        assert result[1] == child.pid and result[1] != os.getpid()
        assert result[2]["changed"] is True and result[2]["selected_covers_revision"] == 4
        assert s.state()["albums"][0][1] == str(s.second)
        assert s.state()["library"][0][0]["cover_mutation_revision"] == 1
    finally:
        if started and child.is_alive():
            child.terminate()
            child.join(timeout=5)
            assert not child.is_alive(), "spawned worker cleanup failed"
        results.close()
        results.join_thread()



def test_actual_retained_missing_sources_reorder_and_replay_without_recreation(saved_pg):
    s = saved_pg
    s.first.unlink()
    s.second.unlink()
    result = s.save()
    assert result["changed"] is True
    assert [item["path"] for item in result["selected_covers"]] == [str(s.second), str(s.first)]
    committed = s.state()
    replay = s.save()
    assert replay["replayed"] is True and s.state() == committed
    assert not s.first.exists() and not s.second.exists()
    assert list(s.root.iterdir()) == [s.track]


def _legacy_primary_token(saved, *, cover_path, metadata):
    """Model a pre-feature row and derive the selector from actual persisted data."""
    from music_app.services.ordered_cover_selection import current_cover_token
    assert not {"selected_covers", "selected_covers_revision", "selected_covers_last_request"} & metadata.keys()
    saved.set_album(cover_path, metadata)
    with saved.connect() as observer:
        album_id, library_id, persisted_path, persisted_metadata = observer.execute(
            "select id,library_id,cover_path,metadata from library.local_albums where id=%s", (saved.album_id,)
        ).fetchone()
    assert persisted_path == cover_path and persisted_metadata == metadata
    return current_cover_token(album_id=album_id, library_id=library_id,
                               cover_path=persisted_path, metadata=persisted_metadata)


def test_actual_retain_current_missing_legacy_local_then_add_secondary(saved_pg):
    s = saved_pg
    s.first.unlink()
    legacy = {"unrelated": {"keep": True}, "cover_selection_origin": "automatic",
              "cover_selection_provenance": "inherited", "cover_revision": "legacy-revision"}
    token = _legacy_primary_token(s, cover_path=str(s.first), metadata=legacy)
    before = s.state()
    assert before["albums"][0][2] == legacy  # Token reads cannot infer explicit selection.
    source_bytes = s.second.read_bytes()
    references = [{"retain_current": True, "expected_primary": token},
                  {"kind": "local", "path": str(s.second)}]
    result = s.save(expected_revision=0, references=references)
    assert result["changed"] is True and result["selected_covers_revision"] == 1
    assert [item["path"] for item in result["selected_covers"]] == [str(s.first), str(s.second)]
    ids = [item["selection_id"] for item in result["selected_covers"]]
    assert len(set(ids)) == 2 and all(ids)
    persisted = s.state()
    assert persisted["albums"][0][1] == str(s.first)
    assert persisted["albums"][0][2]["unrelated"] == legacy["unrelated"]
    assert persisted["albums"][0][2]["cover_selection_provenance"] == "explicit"
    assert persisted["files"][0][1]["scan_cache"]["file_entry"]["cover_path"] == str(s.first)
    assert persisted["library"][0][0]["cover_mutation_revision"] == 1
    replay = s.save(expected_revision=0, references=references)
    assert replay["replayed"] is True and replay["changed"] is False
    assert [item["selection_id"] for item in replay["selected_covers"]] == ids
    assert s.state() == persisted
    assert not s.first.exists() and s.second.read_bytes() == source_bytes
    assert set(s.root.iterdir()) == {s.second, s.track}


def test_actual_retain_current_legacy_remote_without_candidate_snapshot_or_fetch(saved_pg, monkeypatch):
    import http.client
    import urllib.request
    s = saved_pg
    fetch_attempts = []
    def forbid_fetch(*args, **kwargs):
        fetch_attempts.append(True)
        raise AssertionError("Reference-only retention must not fetch a provider or image")
    monkeypatch.setattr(urllib.request, "urlopen", forbid_fetch)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", forbid_fetch)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", forbid_fetch)
    remote = {"url": "https://retained.invalid/Front.jpg?edition=A",
              "thumbnail_url": "https://retained.invalid/Small.jpg", "source": "spotify",
              "source_label": "Persisted provider", "album_url": "https://retained.invalid/release",
              "width": 600, "height": 700}
    legacy = {"unrelated": {"keep": True}, "cover_selection_origin": "automatic",
              "cover_selection_provenance": "inherited",
              **{"remote_cover_" + key: value for key, value in remote.items()}}
    token = _legacy_primary_token(s, cover_path=None, metadata=legacy)
    assert s.state()["albums"][0][2] == legacy
    with s.connect() as observer:
        assert observer.execute("select count(*) from library.local_album_cover_candidate_snapshots").fetchone()[0] == 0
    source_bytes = {path: path.read_bytes() for path in (s.first, s.second)}
    references = [{"retain_current": True, "expected_primary": token},
                  {"kind": "local", "path": str(s.second)}]
    result = s.save(expected_revision=0, references=references)
    assert result["changed"] is True and result["selected_covers_revision"] == 1
    primary = result["selected_covers"][0]
    assert {key: value for key, value in primary.items() if key != "selection_id"} == {"kind": "remote", **remote}
    assert result["selected_covers"][1]["path"] == str(s.second)
    persisted = s.state()
    assert persisted["albums"][0][1] is None
    assert persisted["albums"][0][2]["unrelated"] == legacy["unrelated"]
    assert persisted["library"][0][0]["cover_mutation_revision"] == 1
    replay = s.save(expected_revision=0, references=references)
    assert replay["replayed"] is True and replay["selected_covers"] == result["selected_covers"]
    assert s.state() == persisted
    with s.connect() as observer:
        assert observer.execute("select count(*) from library.local_album_cover_candidate_snapshots").fetchone()[0] == 0
    assert fetch_attempts == []
    assert {path: path.read_bytes() for path in source_bytes} == source_bytes
    assert set(s.root.iterdir()) == {s.first, s.second, s.track}
