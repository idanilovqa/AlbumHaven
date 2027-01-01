"""The functional jobs' golden test-data image (P9-CI-032).

The fixture loader (load-fixture-profile.py, PostgreSQL COPY) fills the job database once. ``build``
then freezes it as two template databases next to it:

* ``<database>_img_missing``: the loaded fixture as it is, relation projection not yet built. Cases
  that assert the app's own start-up rebuild (``startupRebuilt``, ``missing_projection``) run on it.
* ``<database>_img_ready``: the same fixture after the deploy-time preparation a production server
  starts with (relationships, gallery scopes, Loose Tracks, the duplicate results deploy step;
  load-fixture-profile.prepare_relation_projection). Cases that assert a first start (its sign-in,
  start-up repairs or rebuilds) and invocations that start the app differently start on it.
* ``<database>_img_started``: ``ready`` after one settled default start of the test app (``freeze``,
  after the runner's settle-only start: harness seeding, sign-in, prewarm, background idle, then one Full
  Rescan through the app's own route and idle again). Every other case starts on it, so its own start
  rewrites nothing a previous start already wrote, and its own scan nothing a previous scan did.

``restore`` replaces the job database with a fresh clone of one image (CREATE DATABASE ... TEMPLATE)
instead of replaying every table. It refuses while any session still uses the job database: state
is never restored behind a live app. ``verify`` proves the final clone matches its image's recorded
inventory. With a guard root, ``build`` also writes each variant's row fingerprints there, outside every
database, and ``writes`` reports the rows an invocation changed and whose they are (functional_write_guard,
P9-CI-033). Only the harness-only cloner role the bootstrap creates (CREATEDB plus the job migrator's
ownership) creates or drops databases; the app and tests never receive it.

``dump-library-image`` and ``restore-library-image`` carry the performance shards' synthetic library from one
image job to every shard (P9-CI-047; see LIBRARY_IMAGE_VERSION) at two levels: the prepared image, and the raw
image a shard prepares itself when only the app changed (``build --from-library-image``).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

import psycopg
from psycopg import sql

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT))
from tests.e2e.support import localPostgresGuard  # noqa: E402
from tests.e2e.support.preloadedFixturePaths import stored_media_root  # noqa: E402

localPostgresGuard.install()
sys.path.insert(0, str(Path(__file__).resolve().parent))
import functional_write_guard as write_guard  # noqa: E402

IMAGE_VERSION = 1
IMAGE_SCHEMA = "ci_golden_image"
VARIANTS = ("missing", "deploy", "ready", "started")
APPLICATION_SCHEMAS = ("app", "integration", "library", "ops")
FUNCTIONAL_PROFILE = "functional-core"
LOADER_PATH = REPOSITORY_ROOT / "scripts" / "ci" / "load-fixture-profile.py"
# The app code whose services prepare the image's projections; a change to it is a new image.
APP_ROOT = REPOSITORY_ROOT / "music_app"


def _load_fixture_loader() -> Any:
    spec = importlib.util.spec_from_file_location("album_haven_fixture_loader", LOADER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("fixture loader is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


loader = _load_fixture_loader()


def database_suffix(database_url: str) -> str:
    loader.validate_database_url(database_url)
    return unquote((urlparse(database_url).path or "").lstrip("/")).removeprefix("album_haven_ci_")


def validate_cloner_url(cloner_url: str, suffix: str) -> str:
    parsed = urlparse(cloner_url)
    if parsed.scheme not in {"postgresql", "postgres"}:
        raise ValueError("cloner URL scheme must be postgresql")
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("cloner URL must use a loopback host")
    if parsed.query or parsed.params or parsed.fragment:
        raise ValueError("cloner URL parameters are forbidden")
    if parsed.password is not None:
        raise ValueError("cloner URL must use pgpass instead of an embedded password")
    if unquote((parsed.path or "").lstrip("/")) != "postgres":
        raise ValueError("cloner URL must name the postgres maintenance database")
    if unquote(parsed.username or "") != f"album_haven_cloner_{suffix}":
        raise ValueError("cloner URL must use the job's suffixed cloner role")
    return cloner_url


def image_database(database_name: str, variant: str) -> str:
    if variant not in VARIANTS:
        raise ValueError(f"unknown golden image variant: {variant}")
    return f"{database_name}_img_{variant}"


def application_tables(connection: Any) -> tuple[tuple[str, str], ...]:
    rows = connection.execute(
        "select schemaname, tablename from pg_catalog.pg_tables "
        "where schemaname = any(%s) order by schemaname, tablename",
        (list(APPLICATION_SCHEMAS),),
    ).fetchall()
    if not rows:
        raise ValueError("golden image requires application tables")
    return tuple((str(row[0]), str(row[1])) for row in rows)


# Row text depends on these session settings; fixing them makes a table's checksum a property of its rows.
CHECKSUM_SETTINGS = (("TimeZone", "UTC"), ("DateStyle", "ISO, YMD"), ("IntervalStyle", "postgres"),
                     ("extra_float_digits", "3"))


def live_inventory(connection: Any) -> dict[str, dict[str, Any]]:
    """Every application table's row count and an order-independent checksum of its rows."""
    for name, value in CHECKSUM_SETTINGS:
        connection.execute("select pg_catalog.set_config(%s, %s, false)", (name, value))
    inventory: dict[str, dict[str, Any]] = {}
    for schema_name, table_name in application_tables(connection):
        row = connection.execute(
            sql.SQL(
                "select count(*), coalesce(sum(pg_catalog.hashtextextended(t::text, 0)), 0)::text from {}.{} as t"
            ).format(sql.Identifier(schema_name), sql.Identifier(table_name))
        ).fetchone()
        inventory[f"{schema_name}.{table_name}"] = {"rows": int(row[0]), "checksum": str(row[1])}
    return inventory


def migration_ledger_sha256(connection: Any) -> str:
    rows = connection.execute(
        "select migration_name, checksum from ops.schema_migrations order by migration_name"
    ).fetchall()
    digest = hashlib.sha256()
    for name, checksum in rows:
        digest.update(f"{name}\0{checksum}\n".encode("utf-8"))
    return digest.hexdigest()


def _app_code_sha256(root: Path) -> str:
    """Every app file's path and bytes, in path order; bytecode caches are left out."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _key(*, fixture_sha256: str, migrations_sha256: str, profile: str, app_code: bool) -> str:
    builder = hashlib.sha256()
    for path in (Path(__file__).resolve(), LOADER_PATH):
        builder.update(path.read_bytes())
    material = {
        "version": IMAGE_VERSION,
        "profile": profile,
        "fixtureSha256": fixture_sha256,
        "migrationsSha256": migrations_sha256,
        "builderSha256": builder.hexdigest(),
        **({"appSha256": _app_code_sha256(APP_ROOT)} if app_code else {}),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


def image_key(*, fixture_sha256: str, migrations_sha256: str, profile: str = FUNCTIONAL_PROFILE) -> str:
    """The job database's image version, the one key every variant is frozen, restored and verified under: its
    fixture, schema, builder and the app code that prepared it. A change to any of them is a new image, also where
    a cache key would not say so."""
    return _key(fixture_sha256=fixture_sha256, migrations_sha256=migrations_sha256, profile=profile, app_code=True)


def library_image_key(kind: str, *, fixture_sha256: str, migrations_sha256: str, profile: str) -> str:
    """The key a dumped library image of one kind is stored and restored under. A prepared image holds what the
    app's code prepared, so its key is image_key. A raw image holds only what loading wrote with SQL, so its key
    leaves the app code out, as its cache key does, and the image outlives an app change. A restore of either kind
    freezes its variants under this checkout's image_key."""
    if kind not in LIBRARY_IMAGE_KINDS:
        raise ValueError(f"unknown library image kind: {kind}")
    return _key(fixture_sha256=fixture_sha256, migrations_sha256=migrations_sha256, profile=profile,
                app_code=kind == "prepared")


def fixture_sha256(fixture_root: Path, profile: str = FUNCTIONAL_PROFILE) -> str:
    manifest = json.loads((fixture_root / "manifest.json").read_text(encoding="utf-8"))
    definition = loader.validate_manifest_profile(manifest, profile)
    value = str(definition.get("sha256") or "")
    if re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("fixture manifest has no profile checksum")
    return value


def record_identity(connection: Any, *, key: str, variant: str) -> dict[str, dict[str, Any]]:
    """Writes the image's identity and inventory into the database it is about to be cloned from."""
    with connection.transaction():
        connection.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(IMAGE_SCHEMA)))
        connection.execute(sql.SQL("create schema {}").format(sql.Identifier(IMAGE_SCHEMA)))
        connection.execute(
            sql.SQL(
                "create table {}.identity (image_key text not null, variant text not null, "
                "inventory jsonb not null)"
            ).format(sql.Identifier(IMAGE_SCHEMA))
        )
        inventory = live_inventory(connection)
        connection.execute(
            sql.SQL("insert into {}.identity values (%s, %s, %s)").format(sql.Identifier(IMAGE_SCHEMA)),
            (key, variant, json.dumps(inventory, sort_keys=True)),
        )
    return inventory


def read_identity(connection: Any) -> tuple[str, str, dict[str, dict[str, Any]]]:
    rows = connection.execute(
        sql.SQL("select image_key, variant, inventory from {}.identity").format(
            sql.Identifier(IMAGE_SCHEMA)
        )
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("golden image identity is missing or ambiguous")
    key, variant, inventory = rows[0]
    if isinstance(inventory, str):
        inventory = json.loads(inventory)
    return str(key), str(variant), {
        str(name): {"rows": int(entry["rows"]), "checksum": str(entry["checksum"])} for name, entry in inventory.items()
    }


SESSION_DRAIN_SECONDS = 10.0
DATABASE_PRIVILEGES = frozenset({"CONNECT", "CREATE", "TEMPORARY"})


def _sessions_on(cloner: Any, database_name: str) -> int:
    """Sessions still on the database once closed ones have had time to exit (a closed client's backend
    leaves pg_stat_activity a moment after it disconnects). A session that stays is a live user.

    Autovacuum workers have no user (usesysid is null, which every role may read) and are not counted:
    CREATE DATABASE ... TEMPLATE and DROP DATABASE stop them themselves, and they follow every bulk write.
    """
    deadline = time.monotonic() + SESSION_DRAIN_SECONDS
    while True:
        row = cloner.execute(
            "select count(*) from pg_catalog.pg_stat_activity "
            "where datname = %s and pid <> pg_backend_pid() and usesysid is not null",
            (database_name,),
        ).fetchone()
        if not int(row[0]) or time.monotonic() >= deadline:
            return int(row[0])
        time.sleep(0.05)


# The isolated app names its connections "album-haven-e2e:isolated-app:<client pid>" (PGAPPNAME).
_E2E_APPLICATION_NAME = re.compile(r"^album-haven-e2e:isolated-app:(\d+)$")


def _client_alive(pid: int) -> bool | None:
    # Imported only when a session names its client: most restores find none.
    from tests.e2e.support.isolatedPostgres import client_process_state

    return {"present": True, "absent": False}.get(client_process_state(pid))


def _describe_sessions(cloner: Any, database_name: str) -> list[dict[str, Any]]:
    """The sessions that keep the database busy, as far as the cloner may see them: another role's
    session shows its role and application name, but not its state or times."""
    rows = cloner.execute(
        "select pid, usename, application_name, backend_type, backend_start, state, "
        "wait_event_type, wait_event, query_start, state_change "
        "from pg_catalog.pg_stat_activity "
        "where datname = %s and pid <> pg_backend_pid() and usesysid is not null order by pid",
        (database_name,),
    ).fetchall()
    sessions = []
    for row in rows:
        session = dict(zip(
            ("pid", "role", "application_name", "backend_type", "backend_start", "state",
             "wait_event_type", "wait_event", "query_start", "state_change"),
            (value.isoformat() if hasattr(value, "isoformat") else value for value in row),
        ))
        client = _E2E_APPLICATION_NAME.match(str(session["application_name"] or ""))
        if client:
            session["client_pid"] = int(client.group(1))
            session["client_alive"] = _client_alive(session["client_pid"])
        sessions.append(session)
    return sessions


def _database_grants_and_settings(cloner: Any, database_name: str) -> tuple[list[sql.Composed], list[sql.Composed]]:
    """The job database's database-level grants and settings, which a template clone does not carry."""
    grant_rows = cloner.execute(
        """
        select acl.privilege_type, grantee.rolname
        from pg_catalog.pg_database database_row
        cross join lateral pg_catalog.aclexplode(database_row.datacl) acl
        join pg_catalog.pg_roles grantee on grantee.oid = acl.grantee
        where database_row.datname = %s and acl.grantee <> database_row.datdba
        order by grantee.rolname, acl.privilege_type
        """,
        (database_name,),
    ).fetchall()
    grants = [
        sql.SQL("grant {} on database {} to {}").format(
            sql.SQL(privilege), sql.Identifier(database_name), sql.Identifier(grantee)
        )
        for privilege, grantee in grant_rows
    ]
    if any(privilege not in DATABASE_PRIVILEGES for privilege, _grantee in grant_rows):
        raise ValueError("job database carries an unexpected database privilege")
    settings = [
        sql.SQL("alter database {} set {} = {}").format(
            sql.Identifier(database_name), sql.Identifier(name), sql.Literal(value)
        )
        for name, value in (
            setting.split("=", 1)
            for (configured,) in cloner.execute(
                """
                select setting.setconfig
                from pg_catalog.pg_db_role_setting setting
                join pg_catalog.pg_database database_row on database_row.oid = setting.setdatabase
                where database_row.datname = %s and setting.setrole = 0
                """,
                (database_name,),
            ).fetchall()
            for setting in configured
        )
    ]
    return grants, settings


def clone_database(cloner: Any, *, source: str, target: str, owner: str) -> None:
    if _sessions_on(cloner, source):
        raise RuntimeError(f"golden image source {source} still has sessions; refusing to clone it")
    cloner.execute(
        sql.SQL("create database {} template {} owner {} strategy file_copy").format(
            sql.Identifier(target), sql.Identifier(source), sql.Identifier(owner)
        )
    )


PREPARATIONS = {"deploy": "prepare_deploy_state", "ready": "prepare_relation_projection"}

# The shared base albums functional cases play on the started image (P9-CI-033 fix f). Their tracks' playback
# caches (MP3 frame maps, waveform peaks at both sizes the player asks for) are built into the started image
# by the app's own playback writers, so a case that plays one reads them and writes nothing. A case that asserts
# a cache built from nothing starts on the ready image, which holds none (functional-first-start-cases.json).
PLAYBACK_CACHE_FOLDERS = (
    "Album Haven Last.fm Fixture/Signed Scrobble Journey",
    "Playback Start Signals/Length And Repetition",
    "Progressive Projects/Morse Family/Neal Morse/Joseph_ Part One - The Dreamer",
    "Various Artists/Featured Signal Collection",
    "Various Artists/Ordinary Numeric Disc Control",
    "Various Artists/Rarity Outtakes Archive",
)
PLAYBACK_CACHE_BINS = (280, 720)


def prepare_playback_caches(database_url: str, folders: tuple[str, ...] = PLAYBACK_CACHE_FOLDERS) -> dict[str, int]:
    """Builds the playback caches of the folders' tracks the way playback does: the files resolved as playback
    resolves them, the frame maps through prepare_mp3_stream_maps, the peaks through the waveform registry with
    the app's cache repository. Runs in a process of its own (prepare_in_child)."""
    import asyncio

    if str(REPOSITORY_ROOT) not in sys.path:
        sys.path.insert(0, str(REPOSITORY_ROOT))
    from music_app.services.library_roots import resolve_configured_media_path
    from music_app.services.mp3_stream_map import configure_stream_map_store, prepare_mp3_stream_maps
    from music_app.services.waveform_peak_cache_postgres import PostgresWaveformPeakCacheRepository
    from music_app.services.waveform_peaks import WaveformPeaksRegistry

    started = time.perf_counter()
    with psycopg.connect(database_url, autocommit=True) as connection:
        loader.validate_connected_identity(connection, database_url)
        rows = connection.execute(
            """select f.private_path, r.root_path, f.relative_path
               from library.local_track_files f
               join library.library_roots r on r.id = f.library_root_id
               where r.is_active is true and f.scan_cache_stale is false
               order by f.private_path""",
        ).fetchall()
    paths: list[Path] = []
    found: set[str] = set()
    for private_path, root_path, relative_path in rows:
        # The loader stores a relative path; a scan leaves it empty, on the root it registers for the media.
        relative_path = (relative_path or os.path.relpath(private_path, root_path)).replace("\\", "/")
        folder = next((folder for folder in folders if relative_path.startswith(f"{folder}/")), None)
        if folder is None:
            continue
        resolved = resolve_configured_media_path({}, private_path, configured_root_paths=[Path(root_path)])
        if resolved is None:
            raise RuntimeError(f"a playback cache track does not resolve: {relative_path}")
        paths.append(Path(resolved))
        found.add(folder)
    if missing := sorted(set(folders) - found):
        raise RuntimeError(f"playback cache folders hold no playable track: {missing}")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": database_url}
    configure_stream_map_store(config)
    prepare_mp3_stream_maps([path for path in paths if path.suffix.lower() == ".mp3"])
    registry = WaveformPeaksRegistry(cache_repository=PostgresWaveformPeakCacheRepository(config))

    async def build_peaks() -> None:
        try:
            for path in paths:
                for bins in PLAYBACK_CACHE_BINS:
                    await registry.run(path, bins=bins)
        finally:
            await registry.shutdown()

    asyncio.run(build_peaks())
    return {"tracks": len(paths), "folders": len(found), "ms": round((time.perf_counter() - started) * 1000)}


_BACKFILLS_SQL = """
    with library as (
      select libraries.id
      from app.bootstrap_owners owners
      join library.libraries libraries
        on libraries.owner_account_id = owners.account_id
       and libraries.name = 'Local Library'
       and libraries.library_kind = 'local'
      where owners.owner_key = 'local-bootstrap-owner'
      limit 1
    )
    select (select state.status from library.file_identity_backfill_state state
            join library on state.library_id = library.id) as file_identity,
           coalesce((select backfills.completed_at is not null from library.local_folder_file_count_backfills backfills
                     join library on backfills.library_id = library.id), false) as folder_file_counts,
           coalesce((select retirement.completed_at is not null from library.empty_album_retirement_backfill retirement
                     join library on retirement.library_id = library.id), false) as empty_album_retirement,
           (select count(*) = cardinality(%(passes)s::text[]) from library.one_time_grouping_passes passes
            join library on passes.library_id = library.id
            where passes.status = 'ready' and passes.pass = any(%(passes)s::text[])) as grouping_passes,
           (select count(*) from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library on tracks.library_id = library.id
            where files.scan_cache_stale) as missing_track_files
"""


def backfills(connection: Any) -> dict[str, Any]:
    """The persisted completion of the app's one-time start-up backfills (the file identity backfill's state row,
    the folder file counts' completion row, the empty album retirement's and the ready rows of every grouping pass the app
    lists) and how many track files are marked missing. A backfill that
    has not started yet has no completion, so it never reads as done."""
    if str(REPOSITORY_ROOT) not in sys.path:
        sys.path.insert(0, str(REPOSITORY_ROOT))
    from music_app.services.one_time_grouping_passes import PASSES

    file_identity, folder_file_counts, empty_album_retirement, grouping_passes, missing = connection.execute(
        _BACKFILLS_SQL, {"passes": list(PASSES)}).fetchone()
    return {
        "golden_image": "backfills",
        "complete": (file_identity == "completed" and bool(folder_file_counts) and bool(empty_album_retirement)
                     and bool(grouping_passes)),
        "file_identity": file_identity,
        "folder_file_counts": bool(folder_file_counts),
        "empty_album_retirement": bool(empty_album_retirement),
        "grouping_passes": bool(grouping_passes),
        "missing_track_files": int(missing),
    }


# Backfills that read the machine's own files (each file's system identity, each folder's file count): a database
# image cannot hold them done, so they are reported beside the passes it must hold, never required of it.
MACHINE_BACKFILLS = ("file_identity", "folder_file_counts")


def one_time_passes(connection: Any, rows: Any) -> dict[str, Any]:
    """The one-time passes still pending in a database that should start settled, by name: the empty-album
    retirement, and each grouping pass the app's own list holds that is not ready at its current version
    (``rows`` answers rows by column name, as the app reads them). A pass the app gains later is pending here
    until the ready preparation runs it."""
    if str(REPOSITORY_ROOT) not in sys.path:
        sys.path.insert(0, str(REPOSITORY_ROOT))
    from music_app.services import one_time_grouping_passes

    report = backfills(connection)
    done = {"file_identity": report["file_identity"] == "completed", "folder_file_counts": report["folder_file_counts"],
            "empty_album_retirement": report["empty_album_retirement"]}
    return {
        "golden_image": "one-time-passes",
        "pending_in_image": [
            *(name for name, complete in done.items() if not complete and name not in MACHINE_BACKFILLS),
            *(f"grouping:{name}" for name in one_time_grouping_passes.pending_passes(rows)),
        ],
        "machine_backfills_pending": [name for name in MACHINE_BACKFILLS if not done[name]],
    }


def stale_playback_caches(connection: Any) -> dict[str, Any]:
    """The image's playback cache rows whose file no longer has the size and modified time they were built
    for. Media restores keep both (restore-functional-media.cjs); a row that went stale would make the next
    play rebuild it, charged to whichever case played it."""
    if str(REPOSITORY_ROOT) not in sys.path:
        sys.path.insert(0, str(REPOSITORY_ROOT))
    from music_app.services.library_roots import resolve_configured_media_path

    rows = connection.execute(
        """select 'mp3_stream_maps', m.media_path, null, m.size_bytes, m.mtime_ns from library.mp3_stream_maps m
           union all
           select 'local_track_waveform_peaks', f.private_path, r.root_path, w.file_size_bytes, w.modified_at_ns
           from library.local_track_waveform_peaks w
           join library.local_track_files f on f.id = w.track_file_id
           join library.library_roots r on r.id = f.library_root_id""",
    ).fetchall()
    stale = []
    for table, stored_path, root_path, size, mtime_ns in rows:
        # A frame map keys its file by the path playback opened; a waveform row names the track file, which
        # playback resolves against its library root.
        media_path = stored_path if root_path is None else resolve_configured_media_path(
            {}, stored_path, configured_root_paths=[Path(root_path)]) or stored_path
        try:
            stat = Path(media_path).stat()
            current = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            current = None
        if current != (int(size), int(mtime_ns)):
            stale.append({"table": table, "file": Path(media_path).name, "row": [int(size), int(mtime_ns)],
                          "file_now": list(current) if current else None})
    return {"golden_image": "playback-caches", "rows": len(rows), "stale_count": len(stale), "stale": stale[:20]}


def prepare_in_child(preparation: str, database_url: str) -> None:
    """Runs a loader preparation in a process of its own. The app code it runs can leave pools, timers or
    threads that reconnect after it returns (a utility projection's delayed rewarm); only the process's exit
    proves none of its sessions still holds the job database the next freeze clones."""
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--mode=prepare", f"--preparation={preparation}",
         f"--database-url={database_url}"],
        cwd=REPOSITORY_ROOT, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"golden image preparation {preparation} failed with exit code {result.returncode}")


# Journal rows an image should not hold: work a start or a case would drain later, charged to whichever
# case happens to trigger the drain (P9-CI-033).
PENDING_JOURNAL_TABLES = ("library.local_relation_dirty_albums", "library.problematic_index_dirty_albums")
# The images that may freeze with pending journal rows, and why. Any other image holding one fails.
PENDING_JOURNAL_REASONS = {
    "missing": "The fixture as shipped: its database carries the marks its writer left, which the app's "
               "first start drains (the cold-start cases).",
    "deploy": "The shipped fixture after the deploy step only; the app's first start drains its marks.",
}


def report_pending_journal(connection: Any, variant: str) -> None:
    """Prints, as one diagnostic line, the pending journal rows (album ids only) the image freezes with, and
    refuses the freeze when the image may hold none (PENDING_JOURNAL_REASONS)."""
    pending = {}
    for table in PENDING_JOURNAL_TABLES:
        schema, name = table.split(".")
        rows = connection.execute(
            sql.SQL("select album_id::text from {}.{} order by album_id limit 20").format(
                sql.Identifier(schema), sql.Identifier(name)),
        ).fetchall()
        if rows:
            pending[table] = [row[0] for row in rows]
    print("[golden-image-pending-journal] " + json.dumps({
        "variant": variant, "pending": pending, "reason": PENDING_JOURNAL_REASONS.get(variant) if pending else None,
    }), flush=True)
    if pending and variant not in PENDING_JOURNAL_REASONS:
        raise RuntimeError(f"the {variant} image would freeze with pending journal rows: {sorted(pending)}")


PLAYBACK_CACHE_TABLES = ("library.mp3_stream_maps", "library.local_track_waveform_peaks")


def refuse_cold_image_caches(connection: Any, variant: str) -> None:
    """Only the started image holds prepared playback caches: the images before it keep the cold path the
    first-start list's cold-cache cases assert (FTC-PLAYER-024, FTC-PLAYER-025)."""
    if variant == "started":
        return
    held = [table for table in PLAYBACK_CACHE_TABLES if connection.execute(
        sql.SQL("select exists (select 1 from {}.{})").format(*map(sql.Identifier, table.split("."))),
    ).fetchone()[0]]
    if held:
        raise RuntimeError(f"the {variant} image would freeze with playback cache rows: {held}")


def freeze_variant(
    *, database_url: str, cloner_url: str, key: str, variant: str, guard_root: Path | None,
    connect: Callable[..., Any] = psycopg.connect,
) -> dict[str, Any] | None:
    """Records the job database's identity as ``variant``, fingerprints it, and clones it as that image."""
    suffix = database_suffix(database_url)
    database_name = f"album_haven_ci_{suffix}"
    fingerprint = None
    with connect(database_url, autocommit=True) as connection:
        record_identity(connection, key=key, variant=variant)
        report_pending_journal(connection, variant)
        refuse_cold_image_caches(connection, variant)
        # A TEMPLATE clone copies the dead rows but not the statistics counters autovacuum reads, so a clone is
        # never vacuumed: freeze each image compact and analyzed (the started one follows a Full Rescan that
        # rewrote every row; P9-CI-033).
        connection.execute(sql.SQL("vacuum (analyze) {}").format(
            sql.SQL(", ").join(sql.Identifier(*table) for table in application_tables(connection))
        ))
        if guard_root is not None:
            # The settled start's probe explains, column by column, what a start changes in these two.
            fingerprint = write_guard.fingerprint(
                connection, guard_root, variant, keep_rows=variant in ("ready", "started"),
            )
    with connect(cloner_url, autocommit=True) as cloner:
        target = image_database(database_name, variant)
        clone_database(cloner, source=database_name, target=target, owner=f"album_haven_migrator_{suffix}")
        cloner.execute(sql.SQL("alter database {} with allow_connections false").format(sql.Identifier(target)))
    return fingerprint


def freeze_started(
    *, database_url: str, cloner_url: str, expected_key: str, guard_root: Path | None,
    connect: Callable[..., Any] = psycopg.connect,
) -> dict[str, Any]:
    """Freezes the job database, a ``ready`` clone after one settled app start, as the ``started`` image."""
    started = time.perf_counter()
    validate_cloner_url(cloner_url, database_suffix(database_url))
    with connect(database_url, autocommit=True) as connection:
        loader.validate_connected_identity(connection, database_url)
        key, variant, _inventory = read_identity(connection)
    if key != expected_key or variant != "ready":
        raise RuntimeError("only a ready clone of the expected golden image may be frozen as started")
    fingerprint = freeze_variant(
        database_url=database_url, cloner_url=cloner_url, key=key, variant="started", guard_root=guard_root,
        connect=connect,
    )
    return {
        "golden_image": "frozen", "variant": "started", "freeze_ms": round((time.perf_counter() - started) * 1000),
        **({"fingerprints": {"started": fingerprint}} if fingerprint is not None else {}),
    }


def build(
    *, database_url: str, cloner_url: str, fixture_root: Path,
    profile: str = FUNCTIONAL_PROFILE,
    with_deploy: bool = False,
    guard_root: Path | None = None,
    connect: Callable[..., Any] = psycopg.connect,
    prepare_relation_projection: Callable[[str], None] | None = None,
    prepare_deploy_state: Callable[[str], None] | None = None,
    from_library_image: bool = False,
) -> dict[str, Any]:
    """Freezes the loaded job database as missing, prepares it and freezes each prepared variant. From a restored
    raw library image the job database already holds the missing image, frozen by the restore."""
    started = time.perf_counter()
    phases: dict[str, int] = {}
    validate_cloner_url(cloner_url, database_suffix(database_url))
    prepare = prepare_relation_projection or partial(prepare_in_child, "ready")
    deploy = prepare_deploy_state or partial(prepare_in_child, "deploy")

    def phase(name: str, since: float) -> float:
        now = time.perf_counter()
        phases[name] = round((now - since) * 1000)
        return now

    with connect(database_url, autocommit=True) as connection:
        loader.validate_connected_identity(connection, database_url)
        key = image_key(
            fixture_sha256=fixture_sha256(fixture_root, profile),
            migrations_sha256=migration_ledger_sha256(connection),
            profile=profile,
        )
        if from_library_image and read_identity(connection)[:2] != (key, "missing"):
            raise RuntimeError("the job database does not hold this checkout's restored raw library image")
    fingerprints: dict[str, Any] = {}

    def freeze(variant: str, since: float) -> float:
        fingerprint = freeze_variant(
            database_url=database_url, cloner_url=cloner_url, key=key, variant=variant, guard_root=guard_root,
            connect=connect,
        )
        if fingerprint is not None:
            fingerprints[variant] = fingerprint
        return phase(f"freeze-{variant}", since)

    mark = phase("restored-missing", started) if from_library_image else freeze("missing", started)
    if with_deploy:
        # The deploy step alone (prepare_duplicate_results); the app's first start builds the rest.
        deploy(database_url)
        mark = freeze("deploy", phase("prepare-deploy-state", mark))
    prepare(database_url)
    freeze("ready", phase("prepare-ready-projections", mark))
    return {
        "golden_image": "built",
        "key": key,
        "working_variant": "ready",
        "build_ms": round((time.perf_counter() - started) * 1000),
        "phase_ms": phases,
        **({"fingerprints": fingerprints} if guard_root is not None else {}),
    }


def _refuse_live_sessions(cloner: Any, database_name: str) -> None:
    """Waits for the sessions a finished target left behind to leave, and refuses while one stays."""
    found = _describe_sessions(cloner, database_name)
    drain_started = time.perf_counter()
    sessions = _sessions_on(cloner, database_name) if found else 0
    if found:
        # Sessions a finished target left behind, and how long they took to leave.
        print(
            "[golden-image-drained-sessions] "
            + json.dumps({
                "database": database_name, "sessions": found, "remaining": sessions,
                "drain_ms": round((time.perf_counter() - drain_started) * 1000),
            }),
            file=sys.stderr,
            flush=True,
        )
    if sessions:
        print(
            "[golden-image-live-sessions] "
            + json.dumps({"database": database_name, "sessions": _describe_sessions(cloner, database_name)}),
            file=sys.stderr,
            flush=True,
        )
        raise RuntimeError(
            f"{sessions} session(s) still use the job database; refusing to restore behind a live app"
        )


def restore(
    *, database_url: str, cloner_url: str, variant: str, expected_key: str,
    connect: Callable[..., Any] = psycopg.connect,
) -> dict[str, Any]:
    started = time.perf_counter()
    suffix = database_suffix(database_url)
    validate_cloner_url(cloner_url, suffix)
    database_name = f"album_haven_ci_{suffix}"
    owner = f"album_haven_migrator_{suffix}"
    source = image_database(database_name, variant)
    with connect(cloner_url, autocommit=True) as cloner:
        _refuse_live_sessions(cloner, database_name)
        grants, settings = _database_grants_and_settings(cloner, database_name)
        cloner.execute(sql.SQL("drop database {}").format(sql.Identifier(database_name)))
        clone_database(cloner, source=source, target=database_name, owner=owner)
        # Database-level grants and settings take effect from the maintenance connection; the cloner's login
        # reaches no other database.
        cloner.execute(sql.SQL("revoke all on database {} from public").format(sql.Identifier(database_name)))
        for statement in (*grants, *settings):
            cloner.execute(statement)
    with connect(database_url, autocommit=True) as connection:
        loader.validate_connected_identity(connection, database_url)
        key, restored_variant, _inventory = read_identity(connection)
    if key != expected_key or restored_variant != variant:
        raise RuntimeError("restored database does not carry the expected golden image identity")
    return {"golden_image": "restored", "variant": variant, "restore_ms": round((time.perf_counter() - started) * 1000)}


def verify(
    *, database_url: str, expected_key: str, connect: Callable[..., Any] = psycopg.connect,
) -> dict[str, Any]:
    with connect(database_url, autocommit=True) as connection:
        loader.validate_connected_identity(connection, database_url)
        key, variant, inventory = read_identity(connection)
        actual = live_inventory(connection)
    if key != expected_key:
        raise RuntimeError("job database does not carry the expected golden image identity")
    if actual != inventory:
        changed = sorted(name for name in set(actual) | set(inventory) if actual.get(name) != inventory.get(name))
        raise RuntimeError(f"job database differs from its golden image inventory: {', '.join(changed[:20])}")
    return {"golden_image": "verified", "variant": variant, "tables": len(actual)}


# The performance shards' shared library image (P9-CI-047, owner question 47). One job per run builds the
# production-calibration synthetic library exactly as a shard's build does and dumps its prepared variants; each
# shard restores the dump into its own job database, proves it against the inventory saved with the dump, and
# freezes it as its per-target images, instead of loading and preparing the library itself. Synthetic fixtures
# only: the dump is a CI build artifact, never a production copy.
LIBRARY_IMAGE_VERSION = 2
LIBRARY_IMAGE_MANIFEST = "library-image.json"
# Each kind's variants, in restore order; the last is the one the job database then holds.
# prepared: database-mutating targets restore ready between targets; the cold-start target restores deploy on every
#   attempt (its fixtureState). No performance target starts on missing.
# raw: the fixture as loaded, before any preparation. Loading runs only SQL (the bootstrap's migrations and the
#   loader's `missing` load), never music_app, so the raw image is cached under the fixture, the migrations and the
#   loader alone and outlives every app change; a shard then runs only the preparation on it.
LIBRARY_IMAGE_KINDS = {"prepared": ("deploy", "ready"), "raw": ("missing",)}
LIBRARY_IMAGE_VARIANTS = LIBRARY_IMAGE_KINDS["prepared"]
PG_TOOL_JOBS = 4
# The bootstrap's own preparation of the library schema and pg_trgm in it (bootstrap-windows-postgres.ps1). The
# restore leaves both entries of the dump out: the extension lives in the schema the dump would create.
PG_TRGM_PREREQUISITE = REPOSITORY_ROOT / "scripts" / "postgres" / "prepare_0083_pg_trgm_schema.sql"
_SKIPPED_DUMP_ENTRY = re.compile(r"^\d+; \d+ \d+ (?:EXTENSION - |COMMENT - EXTENSION |SCHEMA - library(?: |$))")

# Every privilege a migrated job database holds on its own objects, with each object's owner: what
# --no-privileges and --no-owner leave out of a dump. Extension members belong to the extension and are left out.
_OBJECT_PRIVILEGES = """
with namespaces as (
  select oid, nspname, nspowner, nspacl from pg_catalog.pg_namespace
  where nspname not like 'pg\\_%%' and nspname <> 'information_schema' and nspname <> %(image_schema)s
), objects as (
  select 'schema' as kind, quote_ident(n.nspname) as identity, null::text as column_name, n.nspowner as owner,
         coalesce(n.nspacl, pg_catalog.acldefault('n', n.nspowner)) as acl
  from namespaces n
  union all
  select case when c.relkind = 'S' then 'sequence' else 'table' end, c.oid::regclass::text, null, c.relowner,
         coalesce(c.relacl, pg_catalog.acldefault((case when c.relkind = 'S' then 's' else 'r' end)::"char", c.relowner))
  from pg_catalog.pg_class c join namespaces n on n.oid = c.relnamespace
  where c.relkind in ('r', 'p', 'v', 'm', 'f', 'S')
    and not exists (select 1 from pg_catalog.pg_depend d
                    where d.classid = 'pg_catalog.pg_class'::regclass and d.objid = c.oid and d.deptype = 'e')
  union all
  select 'column', c.oid::regclass::text, a.attname::text, c.relowner, a.attacl
  from pg_catalog.pg_attribute a
  join pg_catalog.pg_class c on c.oid = a.attrelid
  join namespaces n on n.oid = c.relnamespace
  where a.attnum > 0 and not a.attisdropped and a.attacl is not null
  union all
  select 'routine', p.oid::regprocedure::text, null, p.proowner, coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))
  from pg_catalog.pg_proc p join namespaces n on n.oid = p.pronamespace
  where not exists (select 1 from pg_catalog.pg_depend d
                    where d.classid = 'pg_catalog.pg_proc'::regclass and d.objid = p.oid and d.deptype = 'e')
  union all
  select 'type', t.oid::regtype::text, null, t.typowner, coalesce(t.typacl, pg_catalog.acldefault('T', t.typowner))
  from pg_catalog.pg_type t join namespaces n on n.oid = t.typnamespace
  where t.typrelid = 0 and t.typcategory <> 'A'
    and not exists (select 1 from pg_catalog.pg_depend d
                    where d.classid = 'pg_catalog.pg_type'::regclass and d.objid = t.oid and d.deptype = 'e')
  union all
  select 'default ' || d.defaclobjtype::text,
         quote_ident(pg_catalog.pg_get_userbyid(d.defaclrole)) || ' in ' || coalesce(quote_ident(n.nspname), '*'),
         null, d.defaclrole, d.defaclacl
  from pg_catalog.pg_default_acl d left join pg_catalog.pg_namespace n on n.oid = d.defaclnamespace
)
select o.kind, o.identity, o.column_name, 'OWNER', pg_catalog.pg_get_userbyid(o.owner), false
from objects o where o.kind in ('schema', 'table', 'sequence', 'routine', 'type')
union all
select o.kind, o.identity, o.column_name, acl.privilege_type,
       case when acl.grantee = 0 then 'PUBLIC' else pg_catalog.pg_get_userbyid(acl.grantee) end, acl.is_grantable
from objects o cross join lateral pg_catalog.aclexplode(o.acl) acl
order by 1, 2, 3 nulls first, 4, 5
"""
_OBJECT_PRIVILEGE_NAMES = frozenset({
    "SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN", "EXECUTE", "USAGE",
    "CREATE",
})
_DEFAULT_PRIVILEGE_OBJECTS = {"r": "tables", "S": "sequences", "f": "functions", "T": "types", "n": "schemas"}

Privilege = tuple[str, str, "str | None", str, str, bool]


def object_privileges(connection: Any) -> frozenset[Privilege]:
    rows = connection.execute(_OBJECT_PRIVILEGES, {"image_schema": IMAGE_SCHEMA}).fetchall()
    return frozenset(
        (str(kind), str(identity), None if column is None else str(column), str(privilege), str(grantee),
         bool(grantable))
        for kind, identity, column, privilege, grantee, grantable in rows
    )


def privilege_statement(action: str, entry: Privilege) -> sql.Composed:
    """The GRANT or REVOKE that adds or removes one privilege entry. Identities come from the catalog already
    quoted (regclass, regprocedure, regtype, quote_ident)."""
    kind, identity, column, privilege, grantee, grantable = entry
    if action not in {"grant", "revoke"} or privilege not in _OBJECT_PRIVILEGE_NAMES:
        raise ValueError(f"cannot {action} {privilege} on {kind} {identity}")
    target = sql.SQL("public") if grantee == "PUBLIC" else sql.Identifier(grantee)
    direction = sql.SQL("to" if action == "grant" else "from")
    option = sql.SQL(" with grant option" if action == "grant" and grantable else "")
    if kind.startswith("default "):
        role, _, schema = identity.partition(" in ")
        objects = _DEFAULT_PRIVILEGE_OBJECTS.get(kind.removeprefix("default "))
        if schema == "*" or objects is None:
            # The migrations set only per-schema defaults; a global one replaces the built-in default and needs
            # its own replay rule.
            raise ValueError(f"cannot replay the default privileges {identity} ({kind})")
        return sql.SQL("alter default privileges for role {} in schema {} {} {} on {} {} {}{}").format(
            sql.SQL(role), sql.SQL(schema), sql.SQL(action), sql.SQL(privilege), sql.SQL(objects), direction, target,
            option)
    if kind == "column":
        return sql.SQL("{} {} ({}) on table {} {} {}{}").format(
            sql.SQL(action), sql.SQL(privilege), sql.Identifier(column), sql.SQL(identity), direction, target, option)
    if kind not in {"schema", "table", "sequence", "routine", "type"}:
        raise ValueError(f"cannot {action} privileges on {kind} {identity}")
    return sql.SQL("{} {} on {} {} {} {}{}").format(
        sql.SQL(action), sql.SQL(privilege), sql.SQL(kind), sql.SQL(identity), direction, target, option)


def replay_privileges(connection: Any, expected: frozenset[Privilege]) -> dict[str, int]:
    """Makes the job database's privileges the migrated database's again: revokes what the restore granted by
    default and grants what the migrations and the bootstrap granted. Ownership is only verified."""
    actual = object_privileges(connection)
    revokes = sorted(entry for entry in actual - expected if entry[3] != "OWNER")
    grants = sorted(entry for entry in expected - actual if entry[3] != "OWNER")
    with connection.transaction():
        for entry in revokes:
            connection.execute(privilege_statement("revoke", entry))
        for entry in grants:
            connection.execute(privilege_statement("grant", entry))
    return {"revoked": len(revokes), "granted": len(grants)}


def installed_extensions(connection: Any) -> tuple[tuple[str, str], ...]:
    rows = connection.execute(
        "select e.extname, n.nspname from pg_catalog.pg_extension e "
        "join pg_catalog.pg_namespace n on n.oid = e.extnamespace order by e.extname"
    ).fetchall()
    return tuple((str(name), str(schema)) for name, schema in rows)


def _differences(expected: Any, actual: Any, limit: int = 20) -> list[str]:
    if isinstance(expected, dict):
        return sorted(name for name in set(expected) | set(actual) if expected.get(name) != actual.get(name))[:limit]
    return sorted(str(entry) for entry in set(expected) ^ set(actual))[:limit]


def _pg_tool(pgbin: Path, name: str) -> str:
    executable = pgbin / (f"{name}.exe" if sys.platform == "win32" else name)
    if not executable.is_file():
        raise FileNotFoundError(f"PostgreSQL tool {name} is missing from PGBIN")
    return str(executable)


def run_pg_tool(arguments: list[str]) -> None:
    """Runs a PostgreSQL client tool on the job's pgpass login. libpq prefers PGPASSWORD to PGPASSFILE and a hosted
    runner sets a global one, so the tool never inherits it. Its output goes to stderr: stdout carries the result."""
    environment = {name: value for name, value in os.environ.items() if name != "PGPASSWORD"}
    if not environment.get("PGPASSFILE"):
        raise RuntimeError("PGPASSFILE must name the job's pgpass file")
    result = subprocess.run(arguments, env=environment, stdout=sys.stderr, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{Path(arguments[0]).stem} failed with exit code {result.returncode}")


def read_library_image_manifest(dump_root: Path, kind: str = "prepared") -> dict[str, Any]:
    manifest = json.loads((dump_root / LIBRARY_IMAGE_MANIFEST).read_text(encoding="utf-8"))
    if manifest.get("version") != LIBRARY_IMAGE_VERSION:
        raise ValueError("library image manifest has another version")
    if manifest.get("kind") != kind:
        raise ValueError(f"library image manifest is not a {kind} image")
    for field in ("key", "migrationsSha256"):
        if re.fullmatch(r"[0-9a-f]{64}", str(manifest.get(field) or "")) is None:
            raise ValueError(f"library image manifest has no {field}")
    variants = manifest.get("variants")
    if not isinstance(variants, dict) or set(variants) != set(LIBRARY_IMAGE_KINDS[kind]):
        raise ValueError(f"library image manifest must hold the variants {sorted(LIBRARY_IMAGE_KINDS[kind])}")
    for variant, entry in variants.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("inventory"), dict) or not entry["inventory"]:
            raise ValueError(f"library image variant {variant} has no inventory")
        if not (dump_root / variant / "toc.dat").is_file():
            raise ValueError(f"library image variant {variant} has no dump")
    return manifest


def dump_library_image(
    *, database_url: str, cloner_url: str, output: Path, pgbin: Path, expected_key: str, fixture_root: Path,
    profile: str, kind: str = "prepared", connect: Callable[..., Any] = psycopg.connect,
    run_tool: Callable[[list[str]], None] = run_pg_tool,
) -> dict[str, Any]:
    """Dumps the built job database's images of one kind, under the kind's library_image_key, with the inventory
    each restore is proved against. Each variant the job database does not hold (it holds ready after build) is
    restored into it from its image, which carries the build's expected_key."""
    started = time.perf_counter()
    validate_cloner_url(cloner_url, database_suffix(database_url))
    if output.exists() and any(output.iterdir()):
        raise RuntimeError("library image output directory is not empty")
    output.mkdir(parents=True, exist_ok=True)
    pg_dump = _pg_tool(pgbin, "pg_dump")
    phases: dict[str, int] = {}
    variants: dict[str, dict[str, Any]] = {}
    ledgers = set()
    for variant in reversed(LIBRARY_IMAGE_KINDS[kind]):
        mark = time.perf_counter()
        with connect(database_url, autocommit=True) as connection:
            loader.validate_connected_identity(connection, database_url)
            held = read_identity(connection)[1]
        if held != variant:
            restore(database_url=database_url, cloner_url=cloner_url, variant=variant, expected_key=expected_key,
                    connect=connect)
        with connect(database_url, autocommit=True) as connection:
            loader.validate_connected_identity(connection, database_url)
            key, held, _inventory = read_identity(connection)
            if key != expected_key or held != variant:
                raise RuntimeError(f"the job database does not hold the expected {variant} image")
            inventory = live_inventory(connection)
            ledgers.add(migration_ledger_sha256(connection))
        run_tool([
            pg_dump, "--format=directory", f"--jobs={PG_TOOL_JOBS}", "--compress=1", "--no-owner", "--no-privileges",
            f"--exclude-schema={IMAGE_SCHEMA}", f"--file={output / variant}", f"--dbname={database_url}",
        ])
        variants[variant] = {"inventory": inventory, "tables": len(inventory),
                             "rows": sum(entry["rows"] for entry in inventory.values())}
        phases[f"dump-{variant}"] = round((time.perf_counter() - mark) * 1000)
    if len(ledgers) != 1:
        raise RuntimeError("the dumped variants carry different migration ledgers")
    migrations = ledgers.pop()
    key = library_image_key(kind, fixture_sha256=fixture_sha256(fixture_root, profile), migrations_sha256=migrations,
                            profile=profile)
    manifest = {"version": LIBRARY_IMAGE_VERSION, "kind": kind, "key": key, "migrationsSha256": migrations,
                "variants": variants}
    (output / LIBRARY_IMAGE_MANIFEST).write_text(json.dumps(manifest, sort_keys=True, indent=1), encoding="utf-8")
    return {
        "golden_image": "dumped", "kind": kind, "key": key,
        "rows": {variant: entry["rows"] for variant, entry in variants.items()},
        "phase_ms": phases, "dump_ms": round((time.perf_counter() - started) * 1000),
    }


# A shard's server reaches the image's stamps after a few thousand transactions; anything near this many means the
# image or the server is not what the restore expects, and burning ids for it would only hide that.
XID_ADVANCE_LIMIT = 200_000


def _image_xid_columns(connection: Any) -> list[tuple[str, str, str]]:
    """Every xid8 column of the restored tables: the journal stamps (marked_xid, first_change_xid,
    last_invalidation_xid and the like) a dump carries from the server that built it."""
    return connection.execute(
        """select n.nspname, c.relname, a.attname from pg_catalog.pg_attribute a
           join pg_catalog.pg_class c on c.oid = a.attrelid join pg_catalog.pg_namespace n on n.oid = c.relnamespace
           where a.atttypid = 'pg_catalog.xid8'::pg_catalog.regtype and a.attnum > 0 and not a.attisdropped
             and c.relkind in ('r', 'p') and n.nspname <> %s order by 1, 2, 3""",
        (IMAGE_SCHEMA,),
    ).fetchall()


def _current_xid(connection: Any) -> int:
    return int(str(connection.execute("select pg_catalog.pg_current_xact_id()").fetchone()[0]))


def advance_server_past_image_xids(connection: Any, variant: str, *, limit: int = XID_ADVANCE_LIMIT) -> dict[str, int]:
    """Moves this server's transaction counter past the highest id stamped in the restored image (run 51083253457).

    The build server stamps journal rows while it prepares the image, after its own migrations, fixture load and
    projection batches; a shard's server restores after only its migrations and bootstrap, so its counter is
    usually behind those stamps by a few thousand. Each id is one committed transaction of a server-side loop on
    this autocommit connection. A gap past `limit` stops the restore without using any id. A stamp may be
    empty, and an empty one sorts above every id."""
    started = time.perf_counter()
    highest = None
    for schema, table, column in _image_xid_columns(connection):
        row = connection.execute(
            sql.SQL("select {column}::text as stamp from {schema}.{table} where {column} is not null "
                    "order by {column} desc limit 1").format(
                column=sql.Identifier(column), schema=sql.Identifier(schema), table=sql.Identifier(table)),
        ).fetchone()
        if row is not None:
            highest = max(highest or 0, int(row[0]))
    current = _current_xid(connection)
    if highest is None or highest < current:
        return {"xid_gap": 0, "xids_used": 0, "advance_ms": 0}
    gap = highest - current + 1
    if gap > limit:
        raise RuntimeError(f"the restored {variant} image is {gap} transaction ids past this server; the limit is "
                           f"{limit}, so the image was not built for a server like this one")
    connection.execute(
        f"do $$ begin for step in 1..{gap} loop perform pg_catalog.pg_current_xact_id(); commit; end loop; end $$")
    return {"xid_gap": gap, "xids_used": _current_xid(connection) - current,
            "advance_ms": round((time.perf_counter() - started) * 1000)}


def require_server_past_image_xids(connection: Any, variant: str) -> None:
    """A dump carries the transaction ids its build server stamped on journal rows (marked_xid, first_change_xid,
    last_invalidation_xid). The drains compare them with this server's snapshots, so a row stamped with an id this
    server has not reached would never drain. Every one must be behind this server's current transaction."""
    columns = _image_xid_columns(connection)
    if not columns:
        return
    current = str(connection.execute("select pg_catalog.pg_current_xact_id()").fetchone()[0])
    ahead = [
        f"{schema}.{table}.{column}" for schema, table, column in columns
        if connection.execute(
            sql.SQL("select exists (select 1 from {}.{} where {} >= %s::xid8)").format(
                sql.Identifier(schema), sql.Identifier(table), sql.Identifier(column)),
            (current,),
        ).fetchone()[0]
    ]
    if ahead:
        raise RuntimeError(f"the restored {variant} image carries transaction ids this server has not reached "
                           f"({current}): {', '.join(ahead)}; its journal rows would never drain")


def require_runner_media_root(
    database_url: str, fixture_root: Path, variant: str, *, connect: Callable[..., Any] = psycopg.connect,
) -> None:
    """A restored image must store this runner's media root, as a freshly built one does. Otherwise every app
    start rewrites every track and cover path (and the gallery projection behind them) before it serves; run
    50980247423 hung there on each target after a cache hit."""
    expected = (fixture_root / "media").resolve(strict=False)
    with connect(database_url, autocommit=True) as connection:
        stored = stored_media_root(connection)
    if stored != expected:
        raise RuntimeError(f"the restored {variant} image stores its media under {stored}, not this runner's "
                           f"{expected}; the fixture must sit at the same fixed path wherever the image is built "
                           "and restored")


def restore_library_image(
    *, database_url: str, cloner_url: str, dump_root: Path, pgbin: Path, fixture_root: Path, profile: str,
    variants: tuple[str, ...], kind: str = "prepared", connect: Callable[..., Any] = psycopg.connect,
    run_tool: Callable[[list[str]], None] = run_pg_tool,
) -> dict[str, Any]:
    """Restores each dumped variant into the job database, proves it, and freezes it as that variant's image.

    The job database the bootstrap migrated is the reference: the dump must carry its migration set and this
    checkout's fixture and preparation code (the image key), and every restore gets back its database grants and
    settings, extensions, object privileges and ownership before its rows are compared with the dump's inventory.
    Any difference fails the shard."""
    started = time.perf_counter()
    suffix = database_suffix(database_url)
    validate_cloner_url(cloner_url, suffix)
    kind_variants = LIBRARY_IMAGE_KINDS[kind]
    if (not variants or len(set(variants)) != len(variants) or variants[-1] != kind_variants[-1]
            or any(variant not in kind_variants for variant in variants)):
        raise ValueError(f"{kind} library image restores take distinct variants of {kind_variants} "
                         f"ending with {kind_variants[-1]}")
    database_name = f"album_haven_ci_{suffix}"
    owner = f"album_haven_migrator_{suffix}"
    manifest = read_library_image_manifest(dump_root, kind)
    pg_restore = _pg_tool(pgbin, "pg_restore")
    with connect(database_url, autocommit=True) as connection:
        loader.validate_connected_identity(connection, database_url)
        migrations = migration_ledger_sha256(connection)
        keys = {"fixture_sha256": fixture_sha256(fixture_root, profile), "migrations_sha256": migrations,
                "profile": profile}
        key = image_key(**keys)
        privileges = object_privileges(connection)
        extensions = installed_extensions(connection)
    if manifest["key"] != library_image_key(kind, **keys) or manifest["migrationsSha256"] != migrations:
        raise RuntimeError("the library image was built from another fixture, migration set or preparation code")
    with connect(cloner_url, autocommit=True) as cloner:
        grants, settings = _database_grants_and_settings(cloner, database_name)
    restored: dict[str, dict[str, Any]] = {}
    for variant in variants:
        phases: dict[str, int] = {}
        mark = time.perf_counter()

        def phase(name: str) -> None:
            nonlocal mark
            now = time.perf_counter()
            phases[name] = round((now - mark) * 1000)
            mark = now

        with connect(cloner_url, autocommit=True) as cloner:
            _refuse_live_sessions(cloner, database_name)
            cloner.execute(sql.SQL("drop database {}").format(sql.Identifier(database_name)))
            cloner.execute(sql.SQL("create database {} owner {} template template0").format(
                sql.Identifier(database_name), sql.Identifier(owner)))
            cloner.execute(sql.SQL("revoke all on database {} from public").format(sql.Identifier(database_name)))
            for statement in (*grants, *settings):
                cloner.execute(statement)
            if _database_grants_and_settings(cloner, database_name) != (grants, settings):
                raise RuntimeError("the recreated job database lacks its database grants or settings")
        phase("recreate-database")
        with connect(database_url, autocommit=True) as connection:
            loader.validate_connected_identity(connection, database_url)
            connection.execute(PG_TRGM_PREREQUISITE.read_text(encoding="utf-8"))
            if installed_extensions(connection) != extensions:
                raise RuntimeError("the recreated job database does not hold the migrated database's extensions")
        phase("prepare-extensions")
        dump = dump_root / variant
        with tempfile.TemporaryDirectory(prefix="album-haven-library-image-") as scratch:
            full_list = Path(scratch) / "full.list"
            restore_list = Path(scratch) / "restore.list"
            run_tool([pg_restore, "--list", f"--file={full_list}", str(dump)])
            lines = full_list.read_text(encoding="utf-8").splitlines()
            kept = [line for line in lines if not _SKIPPED_DUMP_ENTRY.match(line)]
            restore_list.write_text("\n".join(kept) + "\n", encoding="utf-8")
            run_tool([
                pg_restore, "--no-owner", "--no-privileges", "--exit-on-error", f"--jobs={PG_TOOL_JOBS}",
                f"--use-list={restore_list}", f"--dbname={database_url}", str(dump),
            ])
        phase("pg-restore")
        with connect(database_url, autocommit=True) as connection:
            replayed = replay_privileges(connection, privileges)
        phase("reapply-privileges")
        # A dump carries no planner statistics; the loader settles a loaded database the same way.
        loader.settle_database_maintenance(database_url, connect=connect)
        phase("vacuum-analyze")
        with connect(database_url, autocommit=True) as connection:
            restored_privileges = object_privileges(connection)
            restored_migrations = migration_ledger_sha256(connection)
            inventory = live_inventory(connection)
        if restored_privileges != privileges:
            raise RuntimeError("restored privileges or owners differ from the migrated database: "
                               + "; ".join(_differences(privileges, restored_privileges)))
        if restored_migrations != migrations:
            raise RuntimeError("the restored database carries another migration ledger")
        expected_inventory = manifest["variants"][variant]["inventory"]
        if inventory != expected_inventory:
            raise RuntimeError(f"the restored {variant} image differs from its dump inventory: "
                               + ", ".join(_differences(expected_inventory, inventory)))
        require_runner_media_root(database_url, fixture_root, variant, connect=connect)
        with connect(database_url, autocommit=True) as connection:
            advanced = advance_server_past_image_xids(connection, variant)
            require_server_past_image_xids(connection, variant)
        phase("verify")
        freeze_variant(database_url=database_url, cloner_url=cloner_url, key=key, variant=variant, guard_root=None,
                       connect=connect)
        phase("freeze")
        restored[variant] = {"tables": len(inventory), "rows": sum(entry["rows"] for entry in inventory.values()),
                             "skipped_dump_entries": len(lines) - len(kept), **replayed, **advanced, "phase_ms": phases}
    return {
        "golden_image": "restored-library-image", "kind": kind, "key": key, "working_variant": variants[-1],
        "variants": restored,
        "restore_ms": round((time.perf_counter() - started) * 1000),
    }


def touched(*, database_url: str, connect: Callable[..., Any] = psycopg.connect) -> dict[str, Any]:
    """The application tables written since the job database was cloned, and how.

    A clone is a new database, so its table statistics start at zero; once the app has stopped every
    backend has flushed its counters. Cheap enough to run after every invocation.
    """
    with connect(database_url, autocommit=True) as connection:
        loader.validate_connected_identity(connection, database_url)
        rows = connection.execute(
            """
            select schemaname, relname, n_tup_ins, n_tup_upd, n_tup_del
            from pg_catalog.pg_stat_user_tables
            where schemaname = any(%s) and n_tup_ins + n_tup_upd + n_tup_del > 0
            order by schemaname, relname
            """,
            (list(APPLICATION_SCHEMAS),),
        ).fetchall()
    return {
        "golden_image": "touched",
        "tables": {
            f"{schema}.{table}": {"inserted": int(ins), "updated": int(upd), "deleted": int(dele)}
            for schema, table, ins, upd, dele in rows
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True, choices=("build", "freeze", "restore", "verify", "touched", "writes", "prepare",
                                                             "playback-caches", "backfills", "one-time-passes",
                                                             "dump-library-image",
                                                             "restore-library-image"))
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--cloner-url")
    parser.add_argument("--fixture-root")
    parser.add_argument("--variant", choices=VARIANTS)
    parser.add_argument("--profile", default=FUNCTIONAL_PROFILE)
    parser.add_argument("--with-deploy-variant", action="store_true")
    parser.add_argument("--expected-key")
    parser.add_argument("--preparation", choices=sorted([*PREPARATIONS, "playback"]))
    parser.add_argument("--guard-root")
    parser.add_argument("--detail", action="store_true")
    parser.add_argument("--library-image")
    parser.add_argument("--pgbin")
    parser.add_argument("--variants")
    parser.add_argument("--kind", choices=sorted(LIBRARY_IMAGE_KINDS), default="prepared")
    parser.add_argument("--from-library-image", action="store_true")
    args = parser.parse_args()
    if args.mode == "dump-library-image":
        if not (args.cloner_url and args.library_image and args.pgbin and args.expected_key and args.fixture_root):
            parser.error("dump-library-image requires --cloner-url, --library-image, --pgbin, --expected-key and "
                         "--fixture-root")
        result = dump_library_image(
            database_url=args.database_url, cloner_url=args.cloner_url, output=Path(args.library_image),
            pgbin=Path(args.pgbin), expected_key=args.expected_key, fixture_root=Path(args.fixture_root),
            profile=args.profile, kind=args.kind,
        )
    elif args.mode == "restore-library-image":
        if not args.cloner_url or not args.library_image or not args.pgbin or not args.fixture_root or not args.variants:
            parser.error("restore-library-image requires --cloner-url, --library-image, --pgbin, --fixture-root and "
                         "--variants")
        result = restore_library_image(
            database_url=args.database_url, cloner_url=args.cloner_url, dump_root=Path(args.library_image),
            pgbin=Path(args.pgbin), fixture_root=Path(args.fixture_root), profile=args.profile,
            variants=tuple(args.variants.split(",")), kind=args.kind,
        )
    elif args.mode == "build":
        if not args.cloner_url or not args.fixture_root:
            parser.error("build requires --cloner-url and --fixture-root")
        result = build(
            database_url=args.database_url, cloner_url=args.cloner_url, fixture_root=Path(args.fixture_root),
            profile=args.profile, with_deploy=args.with_deploy_variant,
            guard_root=Path(args.guard_root) if args.guard_root else None,
            from_library_image=args.from_library_image,
        )
    elif args.mode == "freeze":
        if not args.cloner_url or not args.expected_key:
            parser.error("freeze requires --cloner-url and --expected-key")
        result = freeze_started(
            database_url=args.database_url, cloner_url=args.cloner_url, expected_key=args.expected_key,
            guard_root=Path(args.guard_root) if args.guard_root else None,
        )
    elif args.mode == "restore":
        if not args.cloner_url or not args.variant or not args.expected_key:
            parser.error("restore requires --cloner-url, --variant and --expected-key")
        result = restore(
            database_url=args.database_url, cloner_url=args.cloner_url,
            variant=args.variant, expected_key=args.expected_key,
        )
    elif args.mode == "prepare":
        if not args.preparation:
            parser.error("prepare requires --preparation")
        prepared = (prepare_playback_caches(args.database_url) if args.preparation == "playback"
                    else getattr(loader, PREPARATIONS[args.preparation])(args.database_url))
        result = {"golden_image": "prepared", "preparation": args.preparation,
                  **(prepared if isinstance(prepared, dict) else {})}
    elif args.mode == "playback-caches":
        with psycopg.connect(args.database_url, autocommit=True) as connection:
            loader.validate_connected_identity(connection, args.database_url)
            result = stale_playback_caches(connection)
        if result["stale_count"] or not result["rows"]:
            print(json.dumps(result), flush=True)
            raise SystemExit("the started image's playback caches are missing or stale for their files")
    elif args.mode == "backfills":
        with psycopg.connect(args.database_url, autocommit=True) as connection:
            loader.validate_connected_identity(connection, args.database_url)
            result = backfills(connection)
    elif args.mode == "one-time-passes":
        from psycopg.rows import dict_row

        with psycopg.connect(args.database_url, autocommit=True) as connection, psycopg.connect(
                args.database_url, autocommit=True, row_factory=dict_row) as rows:
            loader.validate_connected_identity(connection, args.database_url)
            result = one_time_passes(connection, rows)
        if result["pending_in_image"]:
            print(json.dumps(result, sort_keys=True), flush=True)
            raise SystemExit("one-time passes pending in the image: " + ", ".join(result["pending_in_image"]))
    elif args.mode == "touched":
        result = touched(database_url=args.database_url)
    elif args.mode == "writes":
        if not args.guard_root or not args.variant:
            parser.error("writes requires --guard-root and --variant")
        with psycopg.connect(args.database_url, autocommit=True) as connection:
            loader.validate_connected_identity(connection, args.database_url)
            result = write_guard.writes(
                connection, Path(args.guard_root), args.variant, write_guard.media_root_from_env(),
                detail=args.detail,
            )
    else:
        if not args.expected_key:
            parser.error("verify requires --expected-key")
        result = verify(database_url=args.database_url, expected_key=args.expected_key)
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
