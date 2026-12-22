"""Asset versions hash once per process and then only the files that changed."""
import os
import sys
import threading
from functools import partial

import pytest

from music_app.services import runtime_asset_versions as versions
from music_app.services.runtime_asset_versions import RuntimeAssetVersionCache


class Watcher:
    """Scripted change feed: a list of (kind, path) batches, None for an overflow."""

    def __init__(self):
        self.pending = []
        self.fail = False
        self.closed = 0

    def changes(self):
        if self.fail:
            raise OSError("notification unavailable")
        pending, self.pending = self.pending, []
        if any(batch is None for batch in pending):
            return None
        return [change for batch in pending for change in batch]

    def close(self):
        self.closed += 1


def _tree(root, files):
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def hashed(monkeypatch):
    calls = []
    original = versions._file_digest

    def counting(root, relative):
        calls.append(relative)
        return original(root, relative)

    monkeypatch.setattr(versions, "_file_digest", counting)
    return calls


def _wait_for_rebuild(cache):
    thread = cache._rebuild_thread
    if thread is not None:
        thread.join(5)
        assert not thread.is_alive()


def test_unchanged_requests_never_hash_after_the_first_build(tmp_path, hashed):
    _tree(tmp_path, {"app.js": "a", **{f"js/m{i}.js": str(i) for i in range(50)}, "css/s.css": "c"})
    watcher = Watcher()
    cache = RuntimeAssetVersionCache(lambda _root: watcher)
    first = cache.get(tmp_path)
    assert len(hashed) == 52
    hashed.clear()
    for _ in range(100):
        assert cache.get(tmp_path) == first
    assert hashed == []
    cache.close()
    assert watcher.closed == 1


def test_a_change_rehashes_only_the_named_file(tmp_path, hashed):
    _tree(tmp_path, {"app.js": "a", **{f"js/m{i}.js": str(i) for i in range(50)}})
    watcher = Watcher()
    cache = RuntimeAssetVersionCache(lambda _root: watcher)
    first = cache.get(tmp_path)
    hashed.clear()
    (tmp_path / "js/m7.js").write_text("X", encoding="utf-8")  # same size
    watcher.pending.append([("modified", "js/m7.js")])
    second = cache.get(tmp_path)
    assert second != first
    assert hashed == ["js/m7.js"]
    (tmp_path / "js/m7.js").write_text("7", encoding="utf-8")
    watcher.pending.append([("modified", "js/m7.js")])
    assert cache.get(tmp_path) == first
    cache.close()


def test_untracked_and_directory_modifications_hash_nothing(tmp_path, hashed):
    _tree(tmp_path, {"app.js": "a", "js/m.js": "m", "images/x.png": "p"})
    watcher = Watcher()
    cache = RuntimeAssetVersionCache(lambda _root: watcher)
    first = cache.get(tmp_path)
    hashed.clear()
    watcher.pending.append([("modified", "images/x.png"), ("modified", "js"), ("added", "js/notes.txt")])
    assert cache.get(tmp_path) == first
    assert hashed == []
    cache.close()


def test_directory_add_rename_and_remove_touch_only_that_subtree(tmp_path, hashed):
    _tree(tmp_path, {"app.js": "a", "js/m.js": "m"})
    watcher = Watcher()
    cache = RuntimeAssetVersionCache(lambda _root: watcher)
    first = cache.get(tmp_path)
    hashed.clear()
    _tree(tmp_path, {"js/nested/a.js": "1", "js/nested/b.js": "2"})
    watcher.pending.append([("added", "js/nested")])
    added = cache.get(tmp_path)
    assert added != first
    assert sorted(hashed) == ["js/nested/a.js", "js/nested/b.js"]
    hashed.clear()
    (tmp_path / "js/nested").rename(tmp_path / "js/moved")
    watcher.pending.append([("removed", "js/nested"), ("added", "js/moved")])
    moved = cache.get(tmp_path)
    assert moved not in {first, added}
    assert sorted(hashed) == ["js/moved/a.js", "js/moved/b.js"]
    hashed.clear()
    for path in (tmp_path / "js/moved").iterdir():
        path.unlink()
    (tmp_path / "js/moved").rmdir()
    watcher.pending.append([("removed", "js/moved")])
    assert cache.get(tmp_path) == first
    assert hashed == []
    cache.close()


def test_missing_app_script_is_reported_and_recovers(tmp_path):
    _tree(tmp_path, {"js/m.js": "m"})
    watcher = Watcher()
    cache = RuntimeAssetVersionCache(lambda _root: watcher)
    assert cache.get(tmp_path) == "missing"
    _tree(tmp_path, {"app.js": "a"})
    watcher.pending.append([("added", "app.js")])
    assert cache.get(tmp_path) not in {"missing", ""}
    cache.close()


@pytest.mark.parametrize("failure", ["overflow", "poll"])
def test_lost_notifications_rebuild_off_the_request_path(tmp_path, monkeypatch, hashed, failure):
    _tree(tmp_path, {"app.js": "a", "js/m.js": "m"})
    watchers = []

    def factory(_root):
        watchers.append(Watcher())
        return watchers[-1]

    cache = RuntimeAssetVersionCache(factory)
    first = cache.get(tmp_path)
    release = threading.Event()
    original_scan = versions._scan

    def held_scan(root, relative=""):
        assert release.wait(5)
        return original_scan(root, relative)

    monkeypatch.setattr(versions, "_scan", held_scan)
    try:
        (tmp_path / "js/m.js").write_text("n", encoding="utf-8")
        if failure == "overflow":
            watchers[-1].pending.append(None)
        else:
            watchers[-1].fail = True
        hashed.clear()
        interim = cache.get(tmp_path)
        # The request never waits for the rebuild, and never serves the old digest.
        assert interim not in {first, "missing"}
        assert cache.get(tmp_path) == interim
        assert hashed == []
    finally:
        release.set()
    _wait_for_rebuild(cache)
    rebuilt = cache.get(tmp_path)
    assert rebuilt not in {first, interim}
    if failure == "poll":
        assert watchers[0].closed == 1
    cache.close()
    assert all(watcher.closed == 1 for watcher in watchers)


def test_close_drops_a_rebuild_that_finishes_late(tmp_path, monkeypatch):
    _tree(tmp_path, {"app.js": "a"})
    watchers = []

    def factory(_root):
        watchers.append(Watcher())
        return watchers[-1]

    cache = RuntimeAssetVersionCache(factory)
    cache.get(tmp_path)
    release = threading.Event()
    original_scan = versions._scan
    monkeypatch.setattr(versions, "_scan", lambda root, relative="": (release.wait(5), original_scan(root, relative))[1])
    try:
        watchers[-1].pending.append(None)
        cache.get(tmp_path)
        thread = cache._rebuild_thread
        cache.close()
    finally:
        release.set()
    thread.join(5)
    assert cache._digests is None
    assert all(watcher.closed == 1 for watcher in watchers)


def test_switching_roots_closes_the_old_watcher(tmp_path):
    for name in ("one", "two"):
        _tree(tmp_path / name, {"app.js": name})
    watchers = []

    def factory(_root):
        watchers.append(Watcher())
        return watchers[-1]

    cache = RuntimeAssetVersionCache(factory)
    one = cache.get(tmp_path / "one")
    assert cache.get(tmp_path / "two") != one
    assert watchers[0].closed == 1
    cache.close()
    cache.close()
    assert watchers[1].closed == 1


def test_stat_fallback_reports_rewritten_files(tmp_path):
    _tree(tmp_path, {"app.js": "a", "js/m.js": "m"})
    watcher = versions._StatChanges(tmp_path)
    assert watcher.changes() == []
    (tmp_path / "js/m.js").write_text("longer", encoding="utf-8")
    _tree(tmp_path, {"css/s.css": "c"})
    (tmp_path / "app.js").unlink()
    assert sorted(watcher.changes()) == [
        ("added", "css/s.css"), ("modified", "js/m.js"), ("removed", "app.js"),
    ]
    assert watcher.changes() == []


@pytest.mark.skipif(os.name != "nt", reason="Windows native change-notification contract")
def test_native_watcher_names_same_size_restored_timestamp_edits(tmp_path, hashed):
    _tree(tmp_path, {"app.js": "a", **{f"js/m{i}.js": "version1" for i in range(20)}})
    cache = RuntimeAssetVersionCache()
    try:
        first = cache.get(tmp_path)
        assert cache.get(tmp_path) == first
        hashed.clear()
        asset = tmp_path / "js/m3.js"
        original = asset.stat()
        asset.write_bytes(b"version2")
        os.utime(asset, ns=(original.st_atime_ns, original.st_mtime_ns))
        changed = cache.get(tmp_path)
        assert changed != first
        assert set(hashed) == {"js/m3.js"}
        nested = tmp_path / "js/nested"
        nested.mkdir()
        (nested / "added.js").write_text("added")
        added = cache.get(tmp_path)
        assert added != changed
        nested.rename(tmp_path / "js/renamed")
        renamed = cache.get(tmp_path)
        assert renamed not in {changed, added}
        (tmp_path / "js/renamed/added.js").unlink()
        assert cache.get(tmp_path) == changed
    finally:
        cache.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows native change-notification contract")
def test_replacing_the_watched_root_never_reuses_the_old_digest(tmp_path):
    root = tmp_path / "static"
    _tree(root, {"app.js": "old"})
    cache = RuntimeAssetVersionCache()
    try:
        old = cache.get(root)
        root.rename(tmp_path / "old-static")
        _tree(root, {"app.js": "new"})
        assert cache.get(root) != old
        _wait_for_rebuild(cache)
        rebuilt = cache.get(root)
        reference = RuntimeAssetVersionCache()
        try:
            assert rebuilt == reference.get(root)
        finally:
            reference.close()
    finally:
        cache.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows native change-notification contract")
def test_a_change_is_visible_to_any_request_thread_while_another_is_still_running(tmp_path, hashed, request):
    # Request threads poll the watcher in turn and keep running other work afterwards; pool
    # threads also retire. Under a completion-port concurrency limit a thread that dequeued
    # earlier and is still running counts as active, and another thread's zero-timeout poll
    # then misses a queued change (the one-off failure seen 2026-12-15). Hold a thread that
    # has polled in a running (busy, unblocked) state and poll from fresh threads meanwhile.
    # The busy thread gives the interpreter up only when asked, 5 ms after each request by default: about
    # 0.13 s of waiting a round. A shorter interval leaves it as busy and only shortens those waits.
    request.addfinalizer(partial(sys.setswitchinterval, sys.getswitchinterval()))
    sys.setswitchinterval(0.0002)
    _tree(tmp_path, {"app.js": "a", "js/m.js": "one"})
    cache = RuntimeAssetVersionCache()
    stop = threading.Event()
    try:
        first = cache.get(tmp_path)

        def busy_after_polling():
            cache.get(tmp_path)
            while not stop.is_set():
                pass  # Running, never blocked: active for the port's concurrency count.

        busy = threading.Thread(target=busy_after_polling)
        busy.start()
        second = None
        for round_number in range(100):
            (tmp_path / "js/m.js").write_text("two" if round_number % 2 == 0 else "one", encoding="utf-8")
            results = []
            poller = threading.Thread(target=lambda: results.append(cache.get(tmp_path)))
            poller.start()
            poller.join(5)
            second = second or results[0]
            assert second != first
            assert results == [first if round_number % 2 else second], round_number
        assert cache._rebuild_thread is None
    finally:
        stop.set()
        cache.close()


def test_a_rebuild_that_dies_is_started_again(tmp_path, monkeypatch):
    _tree(tmp_path, {"app.js": "a"})
    watchers = []

    def factory(_root):
        if watchers and not hasattr(factory, "failed"):
            factory.failed = True
            raise RuntimeError("watcher could not open")
        watchers.append(Watcher())
        return watchers[-1]

    cache = RuntimeAssetVersionCache(factory)
    first = cache.get(tmp_path)
    watchers[-1].pending.append(None)
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)
    assert cache.get(tmp_path) != first
    _wait_for_rebuild(cache)
    assert cache.get(tmp_path) not in {first, "missing"}  # Restarted, still off the request path.
    _wait_for_rebuild(cache)
    assert cache.get(tmp_path) == first
    cache.close()


def test_the_full_scan_walks_only_the_tracked_folders(tmp_path, monkeypatch):
    _tree(tmp_path, {"app.js": "a", "js/m.js": "m", "css/s.css": "s", "images/deep/x.png": "p", "vendor/v.js": "v"})
    walked = []
    original_walk = os.walk

    def recording_walk(top, *args, **kwargs):
        for directory, subdirectories, files in original_walk(top, *args, **kwargs):
            walked.append(os.path.relpath(directory, tmp_path))
            yield directory, subdirectories, files

    monkeypatch.setattr(versions.os, "walk", recording_walk)
    assert sorted(versions._scan(tmp_path)) == ["app.js", "css/s.css", "js/m.js"]
    # The named images' folder lists its own files only; images/deep is never walked.
    assert sorted(walked) == [".", "css", "images", "js"]


def test_the_sign_in_logo_is_versioned_without_walking_the_image_folder(tmp_path, monkeypatch, hashed):
    logo = "images/album-haven-cloud-vinyl.png"
    _tree(tmp_path, {"app.js": "a", "js/m.js": "m", logo: "logo", "images/other.png": "o", "images/deep/x.png": "p"})
    walked = []
    original_walk = os.walk

    def recording_walk(top, *args, **kwargs):
        for directory, subdirectories, files in original_walk(top, *args, **kwargs):
            walked.append(os.path.relpath(directory, tmp_path))
            yield directory, subdirectories, files

    monkeypatch.setattr(versions.os, "walk", recording_walk)
    assert sorted(versions._scan(tmp_path)) == ["app.js", logo, "js/m.js"]
    assert sorted(walked) == [".", "images", "js"]

    watcher = Watcher()
    cache = RuntimeAssetVersionCache(lambda _root: watcher)
    first = cache.get(tmp_path)
    hashed.clear()
    walked.clear()
    (tmp_path / "images/other.png").write_text("O", encoding="utf-8")
    watcher.pending.append([("modified", "images/other.png"), ("added", "images/deep/new.png")])
    assert cache.get(tmp_path) == first
    assert hashed == [] and walked == []

    (tmp_path / logo).write_text("LOGO", encoding="utf-8")
    watcher.pending.append([("modified", logo)])
    changed = cache.get(tmp_path)
    assert changed != first
    assert hashed == [logo]

    hashed.clear()
    watcher.pending.append([("removed", "images"), ("added", "images")])
    assert cache.get(tmp_path) == changed
    assert hashed == [logo] and walked == ["images"]
    cache.close()
