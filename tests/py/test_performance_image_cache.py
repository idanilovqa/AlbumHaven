from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_PATH = REPO_ROOT / "scripts" / "ci" / "performance-image-cache.py"


def _load_cache():
    spec = importlib.util.spec_from_file_location("performance_image_cache", CACHE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cache = _load_cache()


@pytest.fixture
def keyed(tmp_path, monkeypatch):
    """cache_key over a throwaway migrations folder, with the fixture checksum fixed."""
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "0001_a.sql").write_text("create table a ();", encoding="utf-8")
    monkeypatch.setattr(cache, "MIGRATIONS_ROOT", migrations)
    monkeypatch.setattr(cache.image, "fixture_sha256", lambda root, profile: "f" * 64)
    monkeypatch.delenv("ImageOS", raising=False)
    monkeypatch.delenv("ImageVersion", raising=False)

    def key(**overrides):
        arguments = {
            "fixture_root": tmp_path, "bound_root": tmp_path / "bound", "profile": "synthetic-large-library",
            "postgres_major": "17", **overrides,
        }
        return cache.cache_key(**arguments)

    return key, migrations


def test_every_input_of_the_loaded_state_changes_the_cache_key(keyed, tmp_path, monkeypatch):
    key, migrations = keyed
    base = key()
    assert key() == base
    assert key(bound_root=tmp_path / "elsewhere") != base
    assert key(postgres_major="18") != base
    assert key(profile="utility-problematic-files") != base
    assert key(synthetic_scale_preset="production") != base
    (migrations / "0001_a.sql").write_text("create table a (id int);", encoding="utf-8")
    edited = key()
    assert edited != base
    (migrations / "0002_b.sql").write_text("select 1;", encoding="utf-8")
    assert key() != edited
    monkeypatch.setenv("ImageOS", "win25")
    monkeypatch.setenv("ImageVersion", "20261201.1")
    assert key() not in {base, edited}
    monkeypatch.setattr(cache.image, "fixture_sha256", lambda root, profile: "e" * 64)
    assert len({key(), base}) == 2


def test_load_refuses_a_dump_of_another_key_or_with_a_corrupt_file(tmp_path):
    directory = tmp_path / "dump"
    directory.mkdir()
    (directory / "0000.copy").write_bytes(b"rows")
    manifest = {
        "version": cache.CACHE_VERSION, "key": "a" * 64, "sequences": [], "inventory": {},
        "tables": [{"table": "library.local_albums", "file": "0000.copy", "sha256": "0" * 64}],
    }
    (directory / cache.MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")

    def refuse_connect(*_args, **_kwargs):
        raise AssertionError("a refused dump never reaches the database")

    with pytest.raises(RuntimeError, match="another key"):
        cache.load(database_url="unused", directory=directory, key="b" * 64, postgres_major="17",
                   connect=refuse_connect)
    with pytest.raises(RuntimeError, match="library.local_albums is corrupt"):
        cache.load(database_url="unused", directory=directory, key="a" * 64, postgres_major="17",
                   connect=refuse_connect)


def test_dump_refuses_a_directory_that_already_holds_files(tmp_path):
    (tmp_path / "stale.copy").write_bytes(b"old")
    with pytest.raises(RuntimeError, match="not empty"):
        cache.dump(database_url="unused", directory=tmp_path, key="a" * 64, postgres_major="17")


def _isolated_setup_url() -> str:
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("Dedicated isolated Postgres URLs are not configured.")
        pytest.skip("Dedicated isolated Postgres URLs are not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    return setup_url


def _schema_state(connection) -> tuple:
    tables = cache.fixture_tables(connection)
    return (
        cache.image.live_inventory(connection),
        cache.foreign_keys(connection, tables),
        cache.secondary_indexes(connection, tables),
    )


def test_a_dump_loads_back_into_the_migrated_schema_exactly_and_a_failed_load_changes_nothing(tmp_path):
    psycopg = pytest.importorskip("psycopg")
    setup_url = _isolated_setup_url()
    with psycopg.connect(setup_url, autocommit=True) as connection:
        major = str(int(connection.execute("show server_version_num").fetchone()[0]) // 10000)
        before = _schema_state(connection)
    directory = tmp_path / "dump"
    dumped = cache.dump(database_url=setup_url, directory=directory, key="a" * 64, postgres_major=major)
    assert dumped["tables"] == len(before[0]) - len(cache.image.loader.MIGRATION_OWNED_TABLES)

    with psycopg.connect(setup_url, autocommit=True) as connection:
        connection.execute("insert into integration.listen_history (played_at) values (now())")
        assert _schema_state(connection)[0] != before[0]
    loaded = cache.load(database_url=setup_url, directory=directory, key="a" * 64, postgres_major=major)
    assert loaded["performance_image_cache"] == "loaded"
    with psycopg.connect(setup_url, autocommit=True) as connection:
        assert _schema_state(connection) == before

    # A load whose rows do not match the recorded inventory rolls back whole: data, triggers, keys, indexes.
    manifest_path = directory / cache.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    table = next(iter(manifest["inventory"]))
    manifest["inventory"][table]["checksum"] = "tampered"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with psycopg.connect(setup_url, autocommit=True) as connection:
        connection.execute("insert into integration.listen_history (played_at) values (now())")
        changed = _schema_state(connection)
    with pytest.raises(RuntimeError, match=f"differs from the cached inventory: .*{table}"):
        cache.load(database_url=setup_url, directory=directory, key="a" * 64, postgres_major=major)
    with psycopg.connect(setup_url, autocommit=True) as connection:
        assert _schema_state(connection) == changed
