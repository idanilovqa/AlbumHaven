from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from music_app.services import cover_provider_cache
from music_app.services.cover_provider_cache import CoverSearchCache, import_cover_search_cache_file
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip, _drop_application_schemas

_MIGRATION_0340 = (
    Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0340_add_cover_provider_cache_expiry.sql"
)


class _Result:
    def __init__(self, row, rows=()):
        self._row, self._rows = row, list(rows)

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class _Connection:
    """Records every statement; answers `select payload` from `rows` and the import marker from `imported`."""

    def __init__(self, rows=None, *, imported=False, fail=False):
        self.rows, self.imported, self.fail, self.statements = dict(rows or {}), imported, fail, []

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=()):
        if self.fail:
            raise RuntimeError("database unavailable")
        self.statements.append((" ".join(sql.split()), params))
        if "from library.cover_provider_cache_imports" in sql:
            return _Result((1,) if self.imported else None)
        if "where cache_key = any(" in sql:
            return _Result(None, [
                {"cache_key": key, "payload": self.rows[key]} for key in params[0] if key in self.rows
            ])
        if "from library.cover_provider_cache_entries where cache_key" in sql:
            payload = self.rows.get(params[0])
            return _Result(None if payload is None else {"payload": payload})
        return _Result(None)


def _jsonb_object(param) -> dict:
    return getattr(param, "obj", param)


_UNEXPIRED = "and (expires_at is null or expires_at > now())"
_SELECT_ONE = f"select payload from library.cover_provider_cache_entries where cache_key = %s {_UNEXPIRED}"


def _upserted(params) -> dict[str, tuple[dict, float | None]]:
    """The upsert's rows: each key's payload and expiry."""
    keys, payloads, expiries = params
    return {key: (_jsonb_object(payload), expires) for key, payload, expires in zip(keys, payloads, expiries)}


def test_without_a_database_answers_stay_in_this_process_and_nothing_is_written(tmp_path):
    cache = CoverSearchCache()
    nested = {"inner": "original"}
    value = {"url": "https://images.example/cover.jpg", "nested": nested}

    cache.set("artist::album", value)
    value["url"] = "mutated"
    nested["inner"] = "mutated"
    first_hit = cache.get("artist::album")
    assert first_hit == {"url": "https://images.example/cover.jpg", "nested": {"inner": "mutated"}}
    first_hit["url"] = "changed"
    assert cache.get("artist::album") == {"url": "https://images.example/cover.jpg", "nested": {"inner": "mutated"}}
    cache.save()
    assert cache.get("artist::album") is not None
    assert CoverSearchCache().get("artist::album") is None
    assert list(tmp_path.iterdir()) == []


def test_a_lookup_reads_one_row_by_its_key_and_never_the_whole_cache():
    connection = _Connection({"artist::album": {"missing": True}})
    cache = CoverSearchCache("postgresql://cache", connect=connection)

    assert cache.get("artist::album") == {"missing": True}
    assert cache.get("other::album") is None

    assert connection.statements == [(_SELECT_ONE, ("artist::album",)), (_SELECT_ONE, ("other::album",))]


def test_many_lookups_are_one_query_and_staged_answers_need_no_read():
    connection = _Connection({"artist::album": {"missing": True}, "artist::other": {"missing": False}})
    cache = CoverSearchCache("postgresql://cache", connect=connection)
    cache.set("artist::staged", {"missing": True})

    found = cache.get_many(["artist::album", "artist::staged", "artist::absent", "artist::album"])

    assert found == {"artist::album": {"missing": True}, "artist::staged": {"missing": True}}
    assert connection.statements == [(
        f"select cache_key, payload from library.cover_provider_cache_entries where cache_key = any(%s) {_UNEXPIRED}",
        (["artist::album", "artist::absent"],),
    )]
    assert CoverSearchCache("postgresql://cache", connect=_Connection(fail=True)).get_many(["a"]) == {}


def test_construction_reads_nothing():
    connection = _Connection()

    CoverSearchCache("postgresql://cache", connect=connection)

    assert connection.statements == []


def test_save_upserts_only_the_staged_keys_once_and_a_clean_save_writes_nothing():
    connection = _Connection({"stored::album": {"missing": True}})
    cache = CoverSearchCache("postgresql://cache", connect=connection)
    cache.set("artist::album", {"url": "https://images.example/cover.jpg"})
    assert cache.get("artist::album") == {"url": "https://images.example/cover.jpg"}
    assert connection.statements == []

    cache.save()
    cache.save()

    assert len(connection.statements) == 1
    sql, params = connection.statements[0]
    assert sql.startswith("insert into library.cover_provider_cache_entries")
    assert "on conflict (cache_key) do update" in sql
    assert "expires_at = excluded.expires_at" in sql
    assert _upserted(params) == {"artist::album": ({"url": "https://images.example/cover.jpg"}, None)}


def test_a_browse_only_app_reads_answers_but_never_writes_them():
    connection = _Connection({"stored::album": {"missing": True}})
    cache = CoverSearchCache("postgresql://cache", connect=connection, writable=False)

    cache.set("artist::album", {"url": "https://images.example/cover.jpg"})
    cache.save()

    assert cache.get("artist::album") == {"url": "https://images.example/cover.jpg"}
    assert cache.get("stored::album") == {"missing": True}
    assert [sql for sql, _ in connection.statements] == [_SELECT_ONE]


def test_the_process_cache_follows_the_app_database_and_writer_role(monkeypatch):
    monkeypatch.setattr(cover_provider_cache, "_PROCESS_CACHES", {})
    monkeypatch.setattr(cover_provider_cache, "_SHARED_CACHE_CONFIG", {})

    cover_provider_cache.configure_shared_cover_search_cache(
        {"ALBUM_HAVEN_APP_DATABASE_URL": " postgresql://app ", "SHARED_LIBRARY_BROWSE_ONLY": True},
    )
    browse_only = cover_provider_cache._shared_cover_search_cache()
    assert (browse_only.database_url, browse_only.writable) == ("postgresql://app", False)

    writer_config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app"}
    cover_provider_cache.configure_shared_cover_search_cache(writer_config)
    writer = cover_provider_cache._shared_cover_search_cache()
    assert writer.writable is True
    # Provider helpers and cover batches share one cache per database and writer role.
    assert writer is cover_provider_cache.cover_search_cache_for(writer_config)
    assert writer is not browse_only


def test_answers_that_are_never_written_stay_bounded(monkeypatch):
    monkeypatch.setattr(cover_provider_cache, "_STAGED_ENTRY_LIMIT", 2)
    cache = CoverSearchCache(writable=False)
    for key in ("first", "second", "third"):
        cache.set(key, {"missing": True})
    cache.set("second", {"missing": False})

    assert cache.get("first") is None
    assert cache.get("third") == {"missing": True}
    assert cache.get("second") == {"missing": False}


def test_a_failed_write_keeps_the_staged_answer_for_the_next_save(caplog):
    connection = _Connection(fail=True)
    cache = CoverSearchCache("postgresql://cache", connect=connection)
    cache.set("artist::album", {"missing": True})

    with caplog.at_level("WARNING"):
        cache.save()

    assert "Cover provider cache write failed" in caplog.text
    assert cache.get("artist::album") == {"missing": True}
    connection.fail = False
    cache.save()
    assert _upserted(connection.statements[-1][1]) == {"artist::album": ({"missing": True}, 0.0 + 30 * 86_400)}
    cache.save()
    assert len(connection.statements) == 1


def test_a_failed_lookup_is_a_miss_and_is_logged(caplog):
    cache = CoverSearchCache("postgresql://cache", connect=_Connection(fail=True))

    with caplog.at_level("WARNING"):
        assert cache.get("artist::album") is None

    assert "Cover provider cache read failed" in caplog.text


def _old_cache_file(tmp_path, count):
    path = tmp_path / "cover_search_cache.json"
    queries = {f"artist-{index}::album": {"missing": True} for index in range(count)}
    queries["malformed::album"] = ["not", "an", "object"]
    path.write_text(json.dumps({"queries": queries}), encoding="utf-8")
    return path


def test_the_import_runs_once_in_batches_and_leaves_the_old_file_in_place(tmp_path, caplog):
    path = _old_cache_file(tmp_path, 1_201)
    connection = _Connection()
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cache", "COVER_CACHE_PATH": path}

    with caplog.at_level("INFO"):
        result = import_cover_search_cache_file(config, connect=connection)

    assert result == {"status": "imported", "total": 1_201}
    inserts = [params for sql, params in connection.statements if "on conflict (cache_key) do nothing" in sql]
    assert [len(_jsonb_object(params[0])) for params in inserts] == [500, 500, 201]
    assert connection.statements[-1][1] == ("cover_search_cache_json", 1_201)
    assert "Cover provider cache import progress imported=1000 of 1201" in caplog.text
    assert path.is_file()


def test_a_finished_import_reads_only_its_marker_and_never_the_file(tmp_path, monkeypatch):
    path = _old_cache_file(tmp_path, 3)
    connection = _Connection(imported=True)
    monkeypatch.setattr(type(path), "read_text", lambda *_a, **_k: pytest.fail("the old file was read"))

    result = import_cover_search_cache_file(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cache", "COVER_CACHE_PATH": path}, connect=connection,
    )

    assert result == {"status": "done"}
    assert len(connection.statements) == 1


def test_a_stopped_import_records_nothing_finished_so_the_next_startup_resumes(tmp_path):
    path = _old_cache_file(tmp_path, 1_200)
    connection = _Connection()
    stop = threading.Event()
    stop.set()

    result = import_cover_search_cache_file(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cache", "COVER_CACHE_PATH": path},
        connect=connection, stop_requested=stop,
    )

    assert result == {"status": "stopped", "imported": 0, "total": 1_200}
    assert not any("cover_provider_cache_imports (source" in sql for sql, _ in connection.statements)


def test_a_browse_only_sandbox_skips_the_import(tmp_path):
    connection = _Connection()

    result = import_cover_search_cache_file(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cache", "COVER_CACHE_PATH": _old_cache_file(tmp_path, 2),
         "SHARED_LIBRARY_BROWSE_ONLY": True},
        connect=connection,
    )

    assert result == {"status": "skipped"}
    assert connection.statements == []


def test_without_an_old_file_the_import_records_zero_entries(tmp_path):
    connection = _Connection()

    result = import_cover_search_cache_file(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cache", "COVER_CACHE_PATH": tmp_path / "absent.json"},
        connect=connection,
    )

    assert result == {"status": "imported", "total": 0}
    assert connection.statements[-1][1] == ("cover_search_cache_json", 0)


@pytest.fixture
def cover_cache_database_urls(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    _drop_application_schemas(setup_url)
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    try:
        yield setup_url, runtime_url
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


@pytest.fixture
def cover_cache_database(cover_cache_database_urls):
    return cover_cache_database_urls[1]


def _connect(url):
    return isolatedPostgres._connect(url)


def test_postgres_rows_are_read_by_primary_key_and_upserted_per_key(cover_cache_database, tmp_path):
    url = cover_cache_database
    writer = CoverSearchCache(url, connect=_connect)
    writer.set("artist::album", {"missing": True})
    writer.set("musicbrainz-release::artist::album", {"updated_at": 1.0, "releases": [{"id": "release-1"}]})
    writer.save()
    writer.set("artist::album", {"url": "https://images.example/cover.jpg"})
    writer.save()

    restarted = CoverSearchCache(url, connect=_connect)
    assert restarted.get("artist::album") == {"url": "https://images.example/cover.jpg"}
    assert restarted.get("musicbrainz-release::artist::album") == {"updated_at": 1.0, "releases": [{"id": "release-1"}]}
    assert restarted.get("absent::album") is None
    with _connect(url) as connection:
        indexes = [row["indexdef"] for row in connection.execute(
            "select indexdef from pg_indexes where schemaname = 'library' and tablename = 'cover_provider_cache_entries'"
        ).fetchall()]
    assert any(definition.startswith("CREATE UNIQUE INDEX") and definition.endswith("(cache_key)")
               for definition in indexes), indexes

    path = tmp_path / "cover_search_cache.json"
    path.write_text(json.dumps({"queries": {
        "artist::album": {"missing": True},
        "imported::album": {"missing": True},
    }}), encoding="utf-8")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": url, "COVER_CACHE_PATH": path}
    assert import_cover_search_cache_file(config, connect=_connect) == {"status": "imported", "total": 2}
    assert import_cover_search_cache_file(config, connect=_connect) == {"status": "done"}
    # Rows already in Postgres win over the old file.
    assert restarted.get("artist::album") == {"url": "https://images.example/cover.jpg"}
    assert restarted.get("imported::album") == {"missing": True}


def test_cover_query_key_preserves_automatic_refresh_normalization():
    assert (
        cover_provider_cache.cover_query_key("Beyonce & Jay-Z", "Lemonade!", "Deluxe Edition", 2016)
        == "beyonce and jay z::lemonade exclamation mark::deluxe edition::2016"
    )
    assert cover_provider_cache.cover_query_key(" Artist ", " Album ", None, None) == "artist::album::::"


def test_musicbrainz_release_disk_cache_namespace_filters_and_skips_empty(monkeypatch):
    cache = CoverSearchCache()
    monkeypatch.setattr(cover_provider_cache, "_shared_cover_search_cache", lambda: cache)
    monkeypatch.setattr(cover_provider_cache.time, "time", lambda: 1234.0)

    cover_provider_cache._set_musicbrainz_release_disk_cache("artist::album", ["malformed"])

    assert cache.get("musicbrainz-release::artist::album") is None

    cover_provider_cache._set_musicbrainz_release_disk_cache(
        "artist::album",
        [
            {"id": "release-1", "title": "Album"},
            "malformed",
            {"id": "release-2", "title": "Deluxe"},
        ],
    )

    assert cache.get("artist::album") is None
    assert cache.get("musicbrainz-release::artist::album") == {
        "updated_at": 1234.0,
        "releases": [
            {"id": "release-1", "title": "Album"},
            {"id": "release-2", "title": "Deluxe"},
        ],
    }
    assert cover_provider_cache._get_musicbrainz_release_disk_cache("artist::album") == [
        {"id": "release-1", "title": "Album"},
        {"id": "release-2", "title": "Deluxe"},
    ]


def test_caa_results_disk_cache_namespace_filters_ttl_and_skips_empty(monkeypatch):
    cache = CoverSearchCache()
    now = 2_000.0
    monkeypatch.setattr(cover_provider_cache, "_shared_cover_search_cache", lambda: cache)
    monkeypatch.setattr(cover_provider_cache.time, "time", lambda: now)

    cover_provider_cache._set_caa_results_disk_cache("release-1", ["malformed"])

    assert cache.get("caa-results::release-1") is None

    cover_provider_cache._set_caa_results_disk_cache(
        "release-1",
        [
            {"image": "https://images.example/front.jpg"},
            "malformed",
            {"image": "https://images.example/back.jpg"},
        ],
    )

    assert cache.get("release-1") is None
    assert cache.get("caa-results::release-1") == {
        "updated_at": now,
        "ttl_seconds": cover_provider_cache._CAA_RESULTS_CACHE_TTL_SECONDS,
        "candidates": [
            {"image": "https://images.example/front.jpg"},
            {"image": "https://images.example/back.jpg"},
        ],
    }
    assert cover_provider_cache._get_caa_results_disk_cache("release-1") == [
        {"image": "https://images.example/front.jpg"},
        {"image": "https://images.example/back.jpg"},
    ]

    cache.set(
        "caa-results::expired",
        {
            "updated_at": now - cover_provider_cache._CAA_RESULTS_CACHE_TTL_SECONDS - 1,
            "candidates": [{"image": "https://images.example/old.jpg"}],
        },
    )
    cache.set(
        "caa-results::malformed",
        {
            "updated_at": now,
            "candidates": {"image": "https://images.example/not-a-list.jpg"},
        },
    )
    cache.set(
        "caa-results::stored-ttl-is-ignored",
        {
            "updated_at": now - 1,
            "ttl_seconds": 0,
            "candidates": [{"image": "https://images.example/fresh.jpg"}],
        },
    )

    assert cover_provider_cache._get_caa_results_disk_cache("expired") is None
    assert cover_provider_cache._get_caa_results_disk_cache("malformed") is None
    assert cover_provider_cache._get_caa_results_disk_cache("stored-ttl-is-ignored") == [
        {"image": "https://images.example/fresh.jpg"},
    ]


def test_each_answer_is_written_with_the_expiry_its_readers_apply():
    connection = _Connection()
    cache = CoverSearchCache("postgresql://cache", connect=connection)
    caa_ttl = cover_provider_cache._CAA_RESULTS_CACHE_TTL_SECONDS
    negative_ttl = cover_provider_cache._NEGATIVE_CACHE_TTL_SECONDS
    cache.set("caa-results::release-1", {"updated_at": 1_000.0, "candidates": []})
    cache.set("artist::missing", {"updated_at": 1_000.0, "missing": True})
    cache.set("artist::found", {"updated_at": 1_000.0, "missing": False, "url": "https://images.example/a.jpg"})
    cache.set("musicbrainz-release::artist::album", {"updated_at": 1_000.0, "releases": []})
    cache.set("artist::untimed", {"missing": True})

    cache.save()

    expiries = {key: expires for key, (_payload, expires) in _upserted(connection.statements[0][1]).items()}
    assert expiries == {
        "caa-results::release-1": 1_000.0 + caa_ttl,
        "artist::missing": 1_000.0 + negative_ttl,
        # Found covers and release lists are kept until replaced.
        "artist::found": None,
        "musicbrainz-release::artist::album": None,
        # Readers never trust a "not found" without a time, so it expires at once.
        "artist::untimed": 0.0 + negative_ttl,
    }


class _PruneConnection:
    """Answers each prune statement with the next batch's deleted row count."""

    def __init__(self, batches):
        self.batches, self.leases, self.statements = list(batches), 0, []

    def __call__(self, _url):
        self.leases += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=()):
        self.statements.append((" ".join(sql.split()), params))
        result = _Result(None)
        result.rowcount = self.batches.pop(0)
        return result


def test_a_prune_pass_deletes_batches_of_500_one_lease_each_until_a_short_batch():
    connection = _PruneConnection([500, 500, 12, 500])

    deleted = cover_provider_cache.prune_expired_cover_provider_cache_entries("postgresql://cache", connect=connection)

    assert deleted == 1_012
    assert connection.leases == 3
    sql, params = connection.statements[0]
    assert params == (500,)
    assert "where expires_at is not null and expires_at <= now()" in sql
    assert "limit %s for update skip locked" in sql


def test_a_prune_pass_stops_after_its_batches_and_when_asked_to_stop():
    connection = _PruneConnection([500] * 30)

    assert cover_provider_cache.prune_expired_cover_provider_cache_entries(
        "postgresql://cache", connect=connection,
    ) == 20 * 500
    assert connection.leases == 20

    stopped = threading.Event()
    stopped.set()
    assert cover_provider_cache.prune_expired_cover_provider_cache_entries(
        "postgresql://cache", connect=connection, stop_requested=stopped,
    ) == 0
    assert connection.leases == 20


@pytest.mark.parametrize("config", [
    {},
    {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cache", "SHARED_LIBRARY_BROWSE_ONLY": True},
])
def test_an_app_without_a_database_or_in_browse_only_mode_never_prunes(config):
    connection = _PruneConnection([])
    pruner = cover_provider_cache.CoverProviderCachePruner(config, connect=connection, interval_seconds=0)

    pruner.start()
    pruner.stop()

    assert pruner._worker is None
    assert connection.leases == 0


def test_a_writable_app_prunes_on_its_interval_and_stops_with_the_app():
    pruned = threading.Event()

    class Connection(_PruneConnection):
        def execute(self, sql, params=()):
            pruned.set()
            return super().execute(sql, params)

    connection = Connection([3] * 10_000)
    pruner = cover_provider_cache.CoverProviderCachePruner(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cache"}, connect=connection, interval_seconds=0.01,
    )

    pruner.start()
    assert pruned.wait(5)
    pruner.stop(timeout_seconds=5)

    assert not pruner._worker.is_alive()
    assert all(params == (500,) for _sql, params in connection.statements)


def _cache_rows(url) -> dict[str, object]:
    with _connect(url) as connection:
        return {row["cache_key"]: row["expires_at"] for row in connection.execute(
            "select cache_key, expires_at from library.cover_provider_cache_entries"
        ).fetchall()}


def test_postgres_expired_rows_are_never_read_and_the_prune_deletes_only_them(cover_cache_database):
    url = cover_cache_database
    now = time.time()
    writer = CoverSearchCache(url, connect=_connect)
    writer.set("live::missing", {"updated_at": now, "missing": True})
    writer.set("stale::missing", {"updated_at": now - 31 * 86_400, "missing": True})
    writer.set("caa-results::stale", {"updated_at": now - 7 * 3_600, "candidates": []})
    writer.set("live::found", {"updated_at": 1.0, "missing": False})
    writer.save()

    expiries = _cache_rows(url)
    assert expiries["live::found"] is None
    assert expiries["live::missing"].timestamp() == pytest.approx(now + 30 * 86_400, abs=1)
    reader = CoverSearchCache(url, connect=_connect)
    assert reader.get("stale::missing") is None
    assert reader.get("live::missing") == {"updated_at": now, "missing": True}
    assert set(reader.get_many(["live::missing", "stale::missing", "caa-results::stale", "live::found"])) == {
        "live::missing", "live::found",
    }

    # A key answered again takes the new answer's expiry: none for a found cover.
    writer.set("stale::missing", {"updated_at": now, "missing": False})
    writer.save()
    assert _cache_rows(url)["stale::missing"] is None

    assert cover_provider_cache.prune_expired_cover_provider_cache_entries(url, connect=_connect) == 1
    assert set(_cache_rows(url)) == {"live::missing", "live::found", "stale::missing"}


def test_postgres_prune_finds_expired_rows_through_the_partial_index(cover_cache_database_urls):
    setup_url, url = cover_cache_database_urls
    with _connect(url) as connection:
        connection.execute(
            "insert into library.cover_provider_cache_entries (cache_key, payload)"
            " select 'live::' || n, '{}'::jsonb from generate_series(1, 20000) as n"
        )
        connection.execute(
            "insert into library.cover_provider_cache_entries (cache_key, payload, expires_at)"
            " select 'live-negative::' || n, '{\"missing\": true}'::jsonb, now() + interval '1 day'"
            " from generate_series(1, 5000) as n"
        )
        connection.execute(
            "insert into library.cover_provider_cache_entries (cache_key, payload, expires_at)"
            " select 'stale::' || n, '{\"missing\": true}'::jsonb, now() - interval '1 day'"
            " from generate_series(1, 50) as n"
        )
    with _connect(setup_url) as connection:
        connection.execute("analyze library.cover_provider_cache_entries")
    with _connect(url) as connection:
        row = connection.execute(
            "explain (format json) " + cover_provider_cache._PRUNE_EXPIRED_SQL, (500,)
        ).fetchone()
        connection.rollback()
    document = next(iter(row.values())) if isinstance(row, dict) else row[0]
    document = json.loads(document) if isinstance(document, str) else document

    def nodes(node):
        yield node
        for child in node.get("Plans", ()):
            yield from nodes(child)

    table_reads = [
        node for node in nodes(document[0]["Plan"])
        if node.get("Relation Name") == "cover_provider_cache_entries"
    ]
    assert any(node.get("Index Name") == "cover_provider_cache_entries_expires_at_idx" for node in table_reads), table_reads
    assert not any(node["Node Type"] == "Seq Scan" for node in table_reads), table_reads
    assert cover_provider_cache.prune_expired_cover_provider_cache_entries(url, connect=_connect) == 50
    assert len(_cache_rows(url)) == 25_000


def test_postgres_migration_0340_backfills_only_rows_that_can_expire(cover_cache_database_urls):
    setup_url, url = cover_cache_database_urls
    rows = {
        "caa-results::release-1": {"updated_at": 1_000_000.0, "candidates": []},
        "artist::missing": {"updated_at": 1_000_000.0, "missing": True},
        "artist::untimed": {"missing": True, "updated_at": "not-a-time"},
        "artist::huge": {"missing": True, "updated_at": 1e300},
        "artist::kept": {"updated_at": 1_000_000.0, "missing": True},
        "artist::found": {"updated_at": 1_000_000.0, "missing": False},
        "musicbrainz-release::artist::album": {"updated_at": 1_000_000.0, "releases": []},
        **{f"filler::{index:05d}": {"missing": False} for index in range(6_000)},
    }
    with _connect(url) as connection:
        connection.execute(
            "insert into library.cover_provider_cache_entries (cache_key, payload)"
            " select entry.key, entry.value from jsonb_each(%s::jsonb) as entry",
            (json.dumps(rows),),
        )
        connection.execute(
            "update library.cover_provider_cache_entries set expires_at = '2000-01-01Z'"
            " where cache_key = 'artist::kept'"
        )
    with _connect(setup_url) as connection:
        connection.execute(_MIGRATION_0340.read_text(encoding="utf-8"))

    expiries = {key: value and value.timestamp() for key, value in _cache_rows(url).items()}
    assert expiries["caa-results::release-1"] == 1_000_000.0 + 6 * 3_600
    assert expiries["artist::missing"] == 1_000_000.0 + 30 * 86_400
    assert expiries["artist::untimed"] == 30 * 86_400
    assert expiries["artist::huge"] == 32_503_680_000 + 30 * 86_400
    # A row that already has an expiry, or can never expire, is not rewritten.
    assert expiries["artist::kept"] == 946_684_800.0
    assert expiries["artist::found"] is None
    assert expiries["musicbrainz-release::artist::album"] is None
    assert all(expiries[f"filler::{index:05d}"] is None for index in range(6_000))
