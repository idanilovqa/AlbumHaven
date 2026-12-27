from __future__ import annotations
from tests.py.cover_unit_safety import cover_unit_transports

import time
from types import SimpleNamespace

import pytest

from music_app.services import cover_refresh_jobs


class _CacheStub:
    def __init__(self, entries=None) -> None:
        self.entries = dict(entries or {})
        self.batches: list[list[str]] = []

    def get_many(self, keys):
        keys = list(keys)
        self.batches.append(keys)
        return {key: self.entries[key] for key in keys if key in self.entries}


class _LoggerStub:
    def __init__(self) -> None:
        self.verbose_calls: list[tuple[str, tuple[object, ...]]] = []

    def verbose(self, message: str, *args: object) -> None:
        self.verbose_calls.append((message, args))


def test_select_background_cover_refresh_jobs_queues_missing_and_inadequate_user_owned_covers():
    logger = _LoggerStub()
    calls = []
    cover_cache = _CacheStub()

    jobs = cover_refresh_jobs.select_background_cover_refresh_jobs(
        file_cache={"track-1": {}, "track-2": {}, "track-3": {}},
        user_owned_track_paths={"track-2"},
        cover_cache=cover_cache,
        build_cover_jobs=lambda current_file_cache, **kwargs: calls.append(
            (current_file_cache, kwargs)
        ) or [
            {"folder": "missing", "needs_cover_fetch": True, "cover_selection_origin": None},
            {
                "folder": "user",
                "track_paths": ["track-2"],
                "needs_cover_fetch": True,
                "cover_selection_origin": None,
            },
            {"folder": "automatic", "needs_cover_fetch": False, "cover_selection_origin": "automatic"},
            {"folder": "unowned", "needs_cover_fetch": False, "cover_selection_origin": None},
        ],
        logger=logger,
        scan_generation=12,
    )

    assert jobs == [
        {"folder": "missing", "needs_cover_fetch": True, "cover_selection_origin": None},
        {
            "folder": "user",
            "track_paths": ["track-2"],
            "needs_cover_fetch": True,
            "cover_selection_origin": "user",
        },
    ]
    assert calls == [({"track-1": {}, "track-2": {}, "track-3": {}}, {})]
    assert len(cover_cache.batches) == 1, "remembered answers are read in one query"


def test_select_background_cover_refresh_jobs_skips_adequate_user_owned_covers():
    logger = _LoggerStub()

    jobs = cover_refresh_jobs.select_background_cover_refresh_jobs(
        file_cache={"track-1": {}, "track-2": {}},
        user_owned_track_paths={"track-2"},
        cover_cache=_CacheStub(),
        build_cover_jobs=lambda *_args, **_kwargs: [
            {"folder": "missing", "needs_cover_fetch": True},
            {
                "folder": "user",
                "track_paths": ["track-2"],
                "needs_cover_fetch": False,
            },
        ],
        logger=logger,
        scan_generation=1,
    )

    assert jobs == [{"folder": "missing", "needs_cover_fetch": True}]


def test_background_selection_skips_albums_recently_searched_without_a_match(monkeypatch):
    monkeypatch.setattr(cover_refresh_jobs.time, "time", lambda: 1_000_000.0)
    edge = cover_refresh_jobs.automatic_cover_repair_minimum_edge()
    key = cover_refresh_jobs.cover_query_key
    cache = _CacheStub({
        key("Artist", "Recent miss", None, 2001): {"missing": True, "updated_at": 999_000.0, "minimum_cover_edge": edge},
        key("Artist", "Old miss", None, 2001): {
            "missing": True, "updated_at": 1_000_000.0 - cover_refresh_jobs.miss_ttl_seconds({}) - 1,
            "minimum_cover_edge": edge,
        },
        key("Artist", "Stricter miss", None, 2001): {"missing": True, "updated_at": 999_000.0, "minimum_cover_edge": edge - 1},
    })

    jobs = cover_refresh_jobs.select_background_cover_refresh_jobs(
        file_cache={},
        cover_cache=cache,
        build_cover_jobs=lambda *_args, **_kwargs: [
            {"artist": "Artist", "album": album, "year": 2001, "folder": album, "needs_cover_fetch": True}
            for album in ("Recent miss", "Old miss", "Stricter miss", "Never searched")
        ],
        logger=_LoggerStub(),
        scan_generation=1,
    )

    assert [job["folder"] for job in jobs] == ["Old miss", "Stricter miss", "Never searched"]
    assert len(cache.batches) == 1


def test_select_manual_track_cover_refresh_jobs_filters_requested_paths():
    logger = _LoggerStub()
    file_cache = {"track-1": {}, "track-2": {}}

    jobs = cover_refresh_jobs.select_manual_track_cover_refresh_jobs(
        file_cache=file_cache,
        track_paths={"track-2"},
        build_cover_jobs=lambda current_file_cache, **kwargs: [
            {"artist": "Artist A", "album": "Album A", "folder": "A", "track_paths": ["track-1"]},
            {"artist": "Artist B", "album": "Album B", "folder": "B", "track_paths": ["track-2"]},
        ],
        logger=logger,
    )

    assert jobs == [{"artist": "Artist B", "album": "Album B", "folder": "B", "track_paths": ["track-2"]}]
    assert len(logger.verbose_calls) == 2
    assert logger.verbose_calls[0][0].startswith("Cover refresh manual single skipped")
    assert logger.verbose_calls[1][0].startswith("Cover refresh manual single queued")


def test_log_cover_refresh_completion_uses_manual_single_fields():
    logged = []

    cover_refresh_jobs.log_cover_refresh_completion(
        config={"TESTING": True},
        logger=object(),
        log_app_event=lambda config, logger, message, **kwargs: logged.append((message, kwargs)),
        jobs=[{"folder": "A"}],
        result={
            "processed": 1,
            "downloaded": 1,
            "skipped": 0,
            "failed": 0,
            "downloaded_paths": ["cover.jpg"],
            "job_results": [
                {
                    "artist": "Artist B",
                    "album": "Album B",
                    "year": 2002,
                    "reason": "downloaded_remote_cover",
                    "source": "cover_art_archive",
                }
            ],
        },
        mode="manual-single",
        force_search=True,
    )

    assert logged == [
        (
            "Manual cover fetch completed",
            {
                "level": "info",
                "history": True,
                "album_count": 1,
                "processed": 1,
                "downloaded": 1,
                "skipped": 0,
                "failed": 0,
                "not_touched": 0,
                "not_found": 0,
                "downloaded_paths": ["cover.jpg"],
                "files": ["cover.jpg"],
                "mode": "manual-single",
                "force_search": True,
                "artist": "Artist B",
                "album": "Album B",
                "year": 2002,
                "reason": "downloaded_remote_cover",
                "source": "cover_art_archive",
            },
        )
    ]


def test_log_cover_refresh_completion_uses_background_defaults():
    logged = []

    cover_refresh_jobs.log_cover_refresh_completion(
        config={"TESTING": True},
        logger=object(),
        log_app_event=lambda config, logger, message, **kwargs: logged.append((message, kwargs)),
        jobs=[],
        result={"processed": 0, "downloaded": 0, "skipped": 0, "failed": 0, "downloaded_paths": []},
        mode="background",
    )

    assert logged == [
        (
            "Cover art update completed",
            {
                "level": "info",
                "history": True,
                "album_count": 0,
                "processed": 0,
                "downloaded": 0,
                "skipped": 0,
                "failed": 0,
                "not_touched": 0,
                "not_found": 0,
                "downloaded_paths": [],
                "files": [],
                "mode": "background",
            },
        )
    ]


@pytest.mark.parametrize(("tracks", "searched"), [
    # A custom collection (or other non-album tracks): no album cover to look up.
    ([("Leftoverture", "Custom Collection"), ("ZAZ", "Custom Collection")], False),
    ([("Rarities", "Non-album rarity")], False),
    # Songs from three or more albums in one folder: not one album.
    ([("Leftoverture", None), ("ZAZ", None), ("Актриса Весна", None)], False),
    # Discs named on their own still make one album.
    ([("The Wall (CD 1)", None), ("The Wall [Disc 2]", None), ("The Wall CD3", None)], True),
    # Two album names can be one release; a stray non-album track does not change an album.
    ([("Album", None), ("Album Bonus", None), ("Mix", "Custom Collection")], True),
])
def test_background_selection_passes_over_folders_that_are_not_one_album(tracks, searched):
    file_cache = {
        f"Music/Folder/{index:02d}.mp3": {"album": album, "exception_type": exception}
        for index, (album, exception) in enumerate(tracks, start=1)
    }
    job = {"folder": "Music/Folder", "needs_cover_fetch": True, "artist": "Artist",
           "album": tracks[0][0], "track_paths": list(file_cache)}

    jobs = cover_refresh_jobs.select_background_cover_refresh_jobs(
        file_cache=file_cache,
        cover_cache=None,
        build_cover_jobs=lambda _file_cache: [job],
        logger=SimpleNamespace(verbose=lambda *_args: None),
        scan_generation=1,
    )

    assert (jobs == [job]) is searched


@pytest.mark.parametrize("incomplete, age_hours, searched", [
    (None, 11, False), (None, 13, False), ("timeout", 11, False), ("timeout", 13, True),
    ("failure", 0.9, False), ("failure", 1.1, True),
])
def test_background_selection_believes_an_incomplete_miss_for_a_shorter_time(incomplete, age_hours, searched):
    entry = {"updated_at": time.time() - age_hours * 3600, "missing": True,
             "minimum_cover_edge": cover_refresh_jobs.automatic_cover_repair_minimum_edge()}
    if incomplete:
        entry["incomplete"] = incomplete
    job = {"folder": "Music/Album", "needs_cover_fetch": True, "artist": "Artist", "album": "Album",
           "track_paths": ["Music/Album/01.mp3"]}

    jobs = cover_refresh_jobs.select_background_cover_refresh_jobs(
        file_cache={"Music/Album/01.mp3": {"album": "Album"}},
        cover_cache=SimpleNamespace(get_many=lambda keys: {key: entry for key in keys}),
        build_cover_jobs=lambda _file_cache: [job],
        logger=SimpleNamespace(verbose=lambda *_args: None),
        scan_generation=1,
    )

    assert (jobs == [job]) is searched


class _CountingCacheDatabase:
    """Stands in for Postgres behind the real provider cache: counts every lease and statement and
    answers the keyed select from `rows`."""

    def __init__(self, rows, counts):
        self.rows, self.counts = rows, counts

    def __call__(self, _url):
        self.counts.pool_leases += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=()):
        self.counts.sql_statements += 1
        assert "where cache_key = any(%s)" in sql, sql
        found = [{"cache_key": key, "payload": self.rows[key]} for key in params[0] if key in self.rows]
        self.counts.returned_rows += len(found)
        return SimpleNamespace(fetchall=lambda: found)


def test_background_selection_contract_reads_the_provider_cache_once_per_batch_at_production_album_count(monkeypatch):
    """The planning pass reads every queued album's remembered answer with one keyed select on one
    lease, however many albums the batch holds; no per-album read is left on the planning path."""
    from music_app.services.cover_provider_cache import CoverSearchCache
    from music_app.services.cover_refresh_planning import build_cover_refresh_jobs
    from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair

    interaction_id = "py:services/cover_refresh_jobs.py#select_background_cover_refresh_jobs"
    entry = _checked_in_entries()[interaction_id]
    monkeypatch.setattr(cover_refresh_jobs.time, "time", lambda: 1_000_000.0)
    edge = cover_refresh_jobs.automatic_cover_repair_minimum_edge()

    def run(album_count: int) -> OperationCounts:
        counts = OperationCounts()
        file_cache = {
            f"Music/Artist {index:05d}/Album/01.mp3": {
                "artist": f"Artist {index:05d}", "album_artist": f"Artist {index:05d}", "album": "Album",
            }
            for index in range(album_count)
        }
        # Every other album was searched recently without a match.
        remembered = {
            cover_refresh_jobs.cover_query_key(f"Artist {index:05d}", "Album", None, None): {
                "missing": True, "updated_at": 999_000.0, "minimum_cover_edge": edge,
            }
            for index in range(0, album_count, 2)
        }
        cache = CoverSearchCache("postgresql://contract/cover-cache", connect=_CountingCacheDatabase(remembered, counts))

        jobs = cover_refresh_jobs.select_background_cover_refresh_jobs(
            file_cache=file_cache,
            cover_cache=cache,
            build_cover_jobs=build_cover_refresh_jobs,
            logger=SimpleNamespace(verbose=lambda *_args: None),
            scan_generation=1,
        )

        assert len(jobs) == album_count // 2
        assert counts.returned_rows == len(remembered)
        return counts

    measure_scale_pair(
        interaction_id=interaction_id,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )

