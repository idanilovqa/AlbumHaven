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

localPostgresGuard.install()
sys.path.insert(0, str(Path(__file__).resolve().parent))
import functional_write_guard as write_guard  # noqa: E402

IMAGE_VERSION = 1
IMAGE_SCHEMA = "ci_golden_image"
VARIANTS = ("missing", "deploy", "ready", "started")
APPLICATION_SCHEMAS = ("app", "integration", "library", "ops")
FUNCTIONAL_PROFILE = "functional-core"
LOADER_PATH = REPOSITORY_ROOT / "scripts" / "ci" / "load-fixture-profile.py"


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


def image_key(*, fixture_sha256: str, migrations_sha256: str, profile: str = FUNCTIONAL_PROFILE) -> str:
    """The image's version: its fixture, schema and builder. A change to any of them is a new image."""
    builder = hashlib.sha256()
    for path in (Path(__file__).resolve(), LOADER_PATH):
        builder.update(path.read_bytes())
    material = {
        "version": IMAGE_VERSION,
        "profile": profile,
        "fixtureSha256": fixture_sha256,
        "migrationsSha256": migrations_sha256,
        "builderSha256": builder.hexdigest(),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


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
           (select count(*) from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library on tracks.library_id = library.id
            where files.scan_cache_stale) as missing_track_files
"""


def backfills(connection: Any) -> dict[str, Any]:
    """The persisted completion of the app's one-time start-up backfills (the file identity backfill's state row
    and the folder file counts' completion row) and how many track files are marked missing. A backfill that
    has not started yet has no completion, so it never reads as done."""
    file_identity, folder_file_counts, missing = connection.execute(_BACKFILLS_SQL).fetchone()
    return {
        "golden_image": "backfills",
        "complete": file_identity == "completed" and bool(folder_file_counts),
        "file_identity": file_identity,
        "folder_file_counts": bool(folder_file_counts),
        "missing_track_files": int(missing),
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
) -> dict[str, Any]:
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
    fingerprints: dict[str, Any] = {}

    def freeze(variant: str, since: float) -> float:
        fingerprint = freeze_variant(
            database_url=database_url, cloner_url=cloner_url, key=key, variant=variant, guard_root=guard_root,
            connect=connect,
        )
        if fingerprint is not None:
            fingerprints[variant] = fingerprint
        return phase(f"freeze-{variant}", since)

    mark = freeze("missing", started)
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
                                                             "playback-caches", "backfills"))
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
    args = parser.parse_args()
    if args.mode == "build":
        if not args.cloner_url or not args.fixture_root:
            parser.error("build requires --cloner-url and --fixture-root")
        result = build(
            database_url=args.database_url, cloner_url=args.cloner_url, fixture_root=Path(args.fixture_root),
            profile=args.profile, with_deploy=args.with_deploy_variant,
            guard_root=Path(args.guard_root) if args.guard_root else None,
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
