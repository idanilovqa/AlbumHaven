"""How many files a rescan takes in one piece before it lets the server's requests go first.

In one process a rescan shares the interpreter with every request, and a request needs it many times for one
answer: while the stored files were turned into objects 5,000 at a time, a small read waited 0.4 to 0.8 s. The
limits here are counted in files, not in time.
"""
from __future__ import annotations

from contextlib import nullcontext

import pytest

from music_app.services import foreground_requests, scan_cache_persistence
from music_app.services.library import build_albums_from_file_cache

STEP = 250  # pause_every's own interval


class _Stretches:
    """The files looked at between two pauses, as sets; the last one is still open."""

    def __init__(self, monkeypatch):
        self.seen = [set()]
        monkeypatch.setattr(foreground_requests, "step_aside", self._pause)

    def _pause(self, *_args, **_kwargs):
        self.seen.append(set())
        return 0.0

    def longest(self) -> int:
        return max(map(len, self.seen))


def _entry(album: int, track: int, folder: str = "") -> dict[str, object]:
    path = f"/music/Artist {album % 50}/Album {album}{folder}/{track}.mp3"
    return {"path": path, "filename": f"{track}.mp3", "title": f"Track {track}", "track_number": track,
            "artist": f"Artist {album % 50}", "album_artist": f"Artist {album % 50}", "album": f"Album {album}",
            "year": 2000}


def _stored_files(monkeypatch, files, on_fetch):
    """An adapter over `files` stored files, their paths, and the page statements it runs."""
    paths = [f"/music/{index:06d}.mp3" for index in range(files)]
    statements = []

    class Page:
        """The driver's cursor: the statement's whole answer is here, a row becomes an object when it is fetched."""

        def __init__(self, rows):
            self._rows = rows

        def fetchmany(self, size):
            taken, self._rows = self._rows[:size], self._rows[size:]
            on_fetch(taken)
            return [{"private_path": path, "walked_path": path, "file_entry": {"path": path}} for path in taken]

        def fetchall(self):
            return self.fetchmany(len(self._rows))

        def fetchone(self):
            return {"scan_cache": {"library_root_identity": "root", "last_scan": 5.0}}

    class Connection:
        def execute(self, sql, params=None):
            if "private_path > %(after)s" not in str(sql):
                return Page([])
            statements.append(params["after"])
            return Page([path for path in paths if path > params["after"]][:params["limit"]])

    adapter = scan_cache_persistence.PostgresScanCacheAdapter({})
    monkeypatch.setattr(adapter, "_connect_to_database", lambda: nullcontext(Connection()))
    monkeypatch.setattr(scan_cache_persistence, "_ensure_bootstrap_context", lambda _connection: None)
    return adapter, paths, statements


@pytest.mark.parametrize("files", [6_000, 12_000])
def test_the_stored_file_list_is_turned_into_entries_a_few_files_at_a_time(monkeypatch, files):
    stretches = _Stretches(monkeypatch)
    adapter, paths, statements = _stored_files(monkeypatch, files, lambda taken: stretches.seen[-1].update(taken))

    assert list(adapter.load_snapshot_strict("root")[0]) == paths
    assert stretches.longest() <= 100
    assert len(statements) == files // scan_cache_persistence._SNAPSHOT_PAGE_ROWS + 1, "no statement is added"


def test_requests_without_a_gap_at_most_double_the_read_of_the_stored_file_list(monkeypatch):
    """The read holds its transaction open: a request always in flight must not keep it from ending."""
    now, waited = [0.0], []

    def work(taken):
        now[0] += 0.003 * bool(taken)

    def never_idle(max_wait_seconds):
        now[0] += max_wait_seconds
        waited.append(max_wait_seconds)
        return max_wait_seconds

    monkeypatch.setattr(scan_cache_persistence, "perf_counter", lambda: now[0])
    monkeypatch.setattr(foreground_requests, "step_aside", never_idle)
    adapter, paths, _statements = _stored_files(monkeypatch, 40_000, work)

    assert len(adapter.load_snapshot_strict("root")[0]) == len(paths)
    worked = now[0] - sum(waited)
    assert waited[0] == 0.05, "a request in flight at the start is waited for"
    assert sum(waited) <= worked + 0.25 + 1e-6, f"worked {worked:.2f} s, waited {sum(waited):.2f} s"


@pytest.mark.parametrize("albums", [600, 1_200])
def test_grouping_the_loaded_files_never_looks_at_many_files_between_two_pauses(monkeypatch, albums):
    stretches = _Stretches(monkeypatch)

    class Entry(dict):
        def get(self, key, default=None):
            stretches.seen[-1].add(self["path"])
            return super().get(key, default)

    # Every tenth album has a second, partial copy, so the search for copies has work to do.
    entries = [Entry(_entry(album, track, folder)) for album in range(albums)
               for folder in (("", " copy") if album % 10 == 0 else ("",)) for track in range(10 if not folder else 5)]

    built = build_albums_from_file_cache({entry["path"]: entry for entry in entries})

    assert len(built) == albums
    # A loop's last, unfinished step and the next loop's first may meet, and an album is never split.
    assert stretches.longest() <= 2 * STEP + 20, sorted(map(len, stretches.seen))[-12:]


def test_a_loop_over_whole_albums_pauses_every_few_albums(monkeypatch):
    """250 albums between two pauses were a quarter of a second of work in one piece."""
    from music_app.services import album_local_cover_integrity, library

    since_pause = dict.fromkeys(("cover", "copies", "cards"), 0)
    longest = dict(since_pause)

    def pause(*_args, **_kwargs):
        since_pause.update(dict.fromkeys(since_pause, 0))
        return 0.0

    def counted(loop, owner, name):
        work = getattr(owner, name)

        def count(*args, **kwargs):
            since_pause[loop] += 1
            longest[loop] = max(longest[loop], since_pause[loop])
            return work(*args, **kwargs)

        monkeypatch.setattr(owner, name, count)

    monkeypatch.setattr(foreground_requests, "step_aside", pause)
    counted("cover", album_local_cover_integrity, "apply_scoped_local_cover")
    counted("copies", library, "_duplicate_album_identity")
    counted("cards", library, "_duplicate_card_album_identity")

    entries = [_entry(album, track) for album in range(400) for track in range(4)]
    assert len(build_albums_from_file_cache({entry["path"]: entry for entry in entries})) == 400

    assert all(0 < albums <= 10 for albums in longest.values()), longest
