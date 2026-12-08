"""The performance golden image's cached starting data (P9-CI-032).

A production-calibration performance shard spent most of its preparation loading the fixture into the
job database (load-fixture-profile.py). The loaded state, the image's ``missing`` variant, depends only on
the fixture, the schema every file in migrations/postgres builds, the loader and image scripts, the
PostgreSQL major and the runner image. It binds the fixture's absolute paths, so it also depends on the
root the fixture sits at. ``key`` names that state from all of them, and nothing from music_app: the
variants that run app code are rebuilt by every job (functional-golden-image.py ``build``). The cache
restores only an exact key; there are no near-miss restores.

``dump`` writes every fixture table (binary COPY from one repeatable-read snapshot), its sequences and its
inventory. ``load`` puts a dump into the freshly migrated job database in one transaction, the way pg_restore
orders its sections: it disables the user triggers that are enabled (the rows they derive are already in the
dump) and drops the foreign keys and the indexes no constraint needs, truncates and copies every table,
rebuilds the indexes and adds the keys back from their exact definitions (validating every row), returns each
trigger to its exact prior state, and proves the indexes, keys and inventory (rows, row checksums, trigger
states) equal the schema's and the dump's before it commits. Any failure rolls the whole restore back.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

import psycopg
from psycopg import sql

CACHE_VERSION = 1
SCRIPTS_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = SCRIPTS_ROOT.parents[1]
MIGRATIONS_ROOT = REPOSITORY_ROOT / "migrations" / "postgres"
IMAGE_PATH = SCRIPTS_ROOT / "functional-golden-image.py"
MANIFEST_NAME = "manifest.json"
COPY_CHUNK_BYTES = 1 << 20
# pg_trigger.tgenabled -> the ALTER TABLE clause that restores it; "D" (disabled) is never touched.
ENABLE_CLAUSES = {"O": "enable trigger", "A": "enable always trigger", "R": "enable replica trigger"}


def _load_image() -> Any:
    spec = importlib.util.spec_from_file_location("functional_golden_image", IMAGE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("golden image tool is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


image = _load_image()


def _sha256_files(paths: list[Path], root: Path) -> str:
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).hexdigest().encode("ascii") + b"\n")
    return digest.hexdigest()


def runner_image() -> str:
    """The hosted runner image (GitHub sets ImageOS and ImageVersion); "local" elsewhere."""
    os_name, version = os.environ.get("ImageOS", "").strip(), os.environ.get("ImageVersion", "").strip()
    return f"{os_name}-{version}" if os_name and version else "local"


def cache_key(
    *, fixture_root: Path, bound_root: Path, profile: str, postgres_major: str, synthetic_scale_preset: str = "",
) -> str:
    migrations = sorted(path for path in MIGRATIONS_ROOT.rglob("*") if path.is_file())
    if not migrations:
        raise RuntimeError("no migrations to key the cache on")
    tools = [image.LOADER_PATH, IMAGE_PATH, Path(__file__).resolve()]
    material = {
        "version": CACHE_VERSION,
        "profile": profile,
        "syntheticScalePreset": synthetic_scale_preset,
        "fixtureSha256": image.fixture_sha256(fixture_root, profile),
        "boundRoot": str(Path(os.path.abspath(bound_root))),
        "migrationsSha256": _sha256_files(migrations, MIGRATIONS_ROOT),
        "toolsSha256": _sha256_files(tools, REPOSITORY_ROOT),
        "postgresMajor": str(postgres_major),
        "runnerImage": runner_image(),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


def assert_server_major(connection: Any, postgres_major: str) -> None:
    actual = str(int(connection.execute("show server_version_num").fetchone()[0]) // 10000)
    if actual != str(postgres_major):
        raise RuntimeError(f"the job database runs PostgreSQL {actual}, not the keyed {postgres_major}")


def fixture_tables(connection: Any) -> list[str]:
    """The application tables except those the migrations own (their ledger rows differ per database and
    some refuse writes even to their owner); the fixture loader never resets them either."""
    owned = image.loader.MIGRATION_OWNED_TABLES
    return [f"{schema}.{table}" for schema, table in image.application_tables(connection) if (schema, table) not in owned]


def foreign_keys(connection: Any, tables: list[str]) -> dict[tuple[str, str], str]:
    """The foreign keys of ``tables`` by (table, constraint name), with their exact definitions."""
    included = set(tables)
    return {
        (str(table), str(name)): str(definition) for table, name, definition in connection.execute(
            """
            select n.nspname || '.' || c.relname, k.conname, pg_catalog.pg_get_constraintdef(k.oid)
            from pg_catalog.pg_constraint k
            join pg_catalog.pg_class c on c.oid = k.conrelid
            join pg_catalog.pg_namespace n on n.oid = c.relnamespace
            where k.contype = 'f' and n.nspname = any(%s)
            """,
            (list(image.APPLICATION_SCHEMAS),),
        ).fetchall()
        if table in included
    }


def secondary_indexes(connection: Any, tables: list[str]) -> dict[str, str]:
    """The indexes on ``tables`` that back no constraint, by name, with their exact definitions."""
    included = set(tables)
    return {
        str(name): str(definition) for name, table, definition in connection.execute(
            """
            select n.nspname || '.' || i.relname, tn.nspname || '.' || t.relname, pg_catalog.pg_get_indexdef(i.oid)
            from pg_catalog.pg_index x
            join pg_catalog.pg_class i on i.oid = x.indexrelid
            join pg_catalog.pg_namespace n on n.oid = i.relnamespace
            join pg_catalog.pg_class t on t.oid = x.indrelid
            join pg_catalog.pg_namespace tn on tn.oid = t.relnamespace
            where tn.nspname = any(%s)
              and not exists (select from pg_catalog.pg_constraint c where c.conindid = i.oid)
            """,
            (list(image.APPLICATION_SCHEMAS),),
        ).fetchall()
        if table in included
    }


def _identifier(qualified: str) -> sql.Composable:
    schema, table = qualified.split(".", 1)
    return sql.Identifier(schema, table)


def _sequences(connection: Any, tables: list[str]) -> list[str]:
    """The application sequences, except those a table outside ``tables`` owns."""
    included = set(tables)
    return [
        str(name) for name, owner in connection.execute(
            """
            select sn.nspname || '.' || s.relname, tn.nspname || '.' || t.relname
            from pg_catalog.pg_class s
            join pg_catalog.pg_namespace sn on sn.oid = s.relnamespace
            left join pg_catalog.pg_depend d
              on d.classid = 'pg_catalog.pg_class'::regclass and d.objid = s.oid
             and d.refclassid = 'pg_catalog.pg_class'::regclass and d.deptype in ('a', 'i')
            left join pg_catalog.pg_class t on t.oid = d.refobjid
            left join pg_catalog.pg_namespace tn on tn.oid = t.relnamespace
            where s.relkind = 'S' and sn.nspname = any(%s)
            order by 1
            """,
            (list(image.APPLICATION_SCHEMAS),),
        ).fetchall()
        if owner is None or owner in included
    ]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(COPY_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dump(
    *, database_url: str, directory: Path, key: str, postgres_major: str,
    connect: Callable[..., Any] = psycopg.connect,
) -> dict[str, Any]:
    started = time.perf_counter()
    if directory.exists() and any(directory.iterdir()):
        raise RuntimeError("performance image cache directory is not empty")
    directory.mkdir(parents=True, exist_ok=True)
    with connect(database_url, autocommit=True) as connection:
        # One snapshot for every table, the sequences and the inventory.
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with connection.transaction():
            image.loader.validate_connected_identity(connection, database_url)
            assert_server_major(connection, postgres_major)
            tables = fixture_tables(connection)
            entries = []
            for index, table in enumerate(tables):
                path = directory / f"{index:04d}.copy"
                with path.open("wb") as handle, connection.cursor().copy(
                    sql.SQL("copy {} to stdout (format binary)").format(_identifier(table))
                ) as copy:
                    for chunk in copy:
                        handle.write(chunk)
                entries.append({"table": table, "file": path.name, "sha256": _sha256_file(path)})
            sequences = []
            for name in _sequences(connection, tables):
                value, called = connection.execute(
                    sql.SQL("select last_value, is_called from {}").format(_identifier(name))
                ).fetchone()
                sequences.append({"sequence": name, "value": int(value), "called": bool(called)})
            manifest = {
                "version": CACHE_VERSION, "key": key,
                "tables": entries, "sequences": sequences,
                "inventory": {table: entry for table, entry in image.live_inventory(connection).items() if table in tables},
            }
    # The manifest is written last: a directory without one is an unfinished dump and is never saved or loaded.
    staged = directory / f"{MANIFEST_NAME}.partial"
    staged.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    staged.replace(directory / MANIFEST_NAME)
    return {"performance_image_cache": "dumped", "tables": len(entries),
            "bytes": sum((directory / entry["file"]).stat().st_size for entry in entries),
            "dump_ms": round((time.perf_counter() - started) * 1000)}


def load(
    *, database_url: str, directory: Path, key: str, postgres_major: str,
    connect: Callable[..., Any] = psycopg.connect,
) -> dict[str, Any]:
    started = mark = time.perf_counter()
    phases: dict[str, int] = {}

    def phase(name: str) -> None:
        nonlocal mark
        now = time.perf_counter()
        phases[name] = round((now - mark) * 1000)
        mark = now

    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    if manifest.get("version") != CACHE_VERSION or manifest.get("key") != key:
        raise RuntimeError("performance image cache entry was built for another key")
    for entry in manifest["tables"]:
        if _sha256_file(directory / entry["file"]) != entry["sha256"]:
            raise RuntimeError(f"performance image cache file for {entry['table']} is corrupt")
    files = {entry["table"]: directory / entry["file"] for entry in manifest["tables"]}
    phase("check-files")
    with connect(database_url, autocommit=True) as connection:
        image.loader.validate_connected_identity(connection, database_url)
        assert_server_major(connection, postgres_major)
        with connection.transaction():
            schema_triggers = image.trigger_states(connection)
            tables = fixture_tables(connection)
            if set(tables) != set(files):
                raise RuntimeError("performance image cache tables differ from the job database schema")
            enabled = [
                (table, trigger, state) for table, states in sorted(schema_triggers.items())
                if table in files for trigger, state in sorted(states.items()) if state != "D"
            ]
            keys, indexes = foreign_keys(connection, tables), secondary_indexes(connection, tables)
            for table, trigger, _state in enabled:
                connection.execute(
                    sql.SQL("alter table {} disable trigger {}").format(_identifier(table), sql.Identifier(trigger))
                )
            for table, name in sorted(keys):
                connection.execute(
                    sql.SQL("alter table {} drop constraint {}").format(_identifier(table), sql.Identifier(name))
                )
            for index in sorted(indexes):
                connection.execute(sql.SQL("drop index {}").format(_identifier(index)))
            connection.execute(sql.SQL("truncate {}").format(sql.SQL(", ").join(_identifier(t) for t in tables)))
            phase("disable-and-truncate")
            for table in tables:
                with files[table].open("rb") as handle, connection.cursor().copy(
                    sql.SQL("copy {} from stdin (format binary)").format(_identifier(table))
                ) as copy:
                    for chunk in iter(lambda: handle.read(COPY_CHUNK_BYTES), b""):
                        copy.write(chunk)
            phase("copy")
            for entry in manifest["sequences"]:
                connection.execute(
                    "select pg_catalog.setval(%s::regclass, %s, %s)",
                    (entry["sequence"], entry["value"], entry["called"]),
                )
            connection.execute("set local maintenance_work_mem = '512MB'")
            for index in sorted(indexes):
                connection.execute(indexes[index])
            phase("rebuild-indexes")
            # Adding a key back validates every row in one pass: the restored rows' integrity is proven here.
            for (table, name), definition in sorted(keys.items()):
                connection.execute(
                    sql.SQL("alter table {} add constraint {} {}").format(
                        _identifier(table), sql.Identifier(name), sql.SQL(definition)
                    )
                )
            if secondary_indexes(connection, tables) != indexes or foreign_keys(connection, tables) != keys:
                raise RuntimeError("indexes or foreign keys are not back as the schema created them")
            phase("validate-foreign-keys")
            for table, trigger, state in enabled:
                connection.execute(
                    sql.SQL("alter table {} {} {}").format(
                        _identifier(table), sql.SQL(ENABLE_CLAUSES[state]), sql.Identifier(trigger)
                    )
                )
            if image.trigger_states(connection) != schema_triggers:
                raise RuntimeError("user triggers are not back in the state the schema created them in")
            phase("enable-triggers")
            actual = {table: entry for table, entry in image.live_inventory(connection).items() if table in files}
            if actual != manifest["inventory"]:
                changed = sorted(
                    name for name in set(actual) | set(manifest["inventory"])
                    if actual.get(name) != manifest["inventory"].get(name)
                )
                raise RuntimeError(f"restored data differs from the cached inventory: {', '.join(changed[:20])}")
            phase("verify-inventory")
        phase("commit")
        connection.execute(sql.SQL("analyze {}").format(sql.SQL(", ").join(_identifier(t) for t in tables)))
        phase("analyze")
    return {"performance_image_cache": "loaded", "tables": len(tables), "phase_ms": phases,
            "load_ms": round((time.perf_counter() - started) * 1000)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True, choices=("key", "dump", "load"))
    parser.add_argument("--fixture-root", required=True)
    parser.add_argument("--bound-root", help="where the fixture sits when loaded (default: --fixture-root)")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--postgres-major", required=True)
    parser.add_argument("--database-url")
    parser.add_argument("--directory")
    args = parser.parse_args()
    key = cache_key(
        fixture_root=Path(args.fixture_root), bound_root=Path(args.bound_root or args.fixture_root),
        profile=args.profile, postgres_major=args.postgres_major,
        synthetic_scale_preset=os.environ.get("ALBUM_HAVEN_SYNTHETIC_SCALE_PRESET", "").strip(),
    )
    if args.mode == "key":
        print(key, flush=True)
        return 0
    if not args.database_url or not args.directory:
        parser.error(f"{args.mode} requires --database-url and --directory")
    action = dump if args.mode == "dump" else load
    result = action(
        database_url=args.database_url, directory=Path(args.directory), key=key, postgres_major=args.postgres_major,
    )
    print(json.dumps({**result, "key": key}, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
