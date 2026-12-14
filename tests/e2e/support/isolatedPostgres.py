from __future__ import annotations

import ctypes
from ctypes import wintypes
from hashlib import sha256
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from scripts.migration_compat import source_indicator_ledger
from tests.e2e.support import localPostgresGuard
from tests.e2e.support.backgroundWork import quiesce_background_executors

localPostgresGuard.install()

if os.name == "nt":
    import msvcrt
else:
    import fcntl


ROOT = Path(__file__).resolve().parents[3]
_EXACT_NONTRANSACTIONAL_MIGRATION = "0083_add_album_raw_artist_search_index.sql"
_EXACT_NONTRANSACTIONAL_INDEX = (
    "library.local_albums_normalized_raw_artists_trgm_idx"
)
_EXACT_NONTRANSACTIONAL_INDEX_VERIFIER = Path(
    "scripts/postgres/verify_0083_album_raw_artist_index.sql"
)
_EXACT_NONTRANSACTIONAL_PREREQUISITE = Path(
    "scripts/postgres/prepare_0083_pg_trgm_schema.sql"
)
DATABASE_NAME = "album_haven_fake_e2e"
SETUP_DATABASE_ENV = "ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"
RUNTIME_DATABASE_ENV = "ALBUM_HAVEN_FAKE_E2E_DATABASE_URL"
SETUP_ROLE = "album_haven_migrator"
RUNTIME_ROLE = "album_haven_app"
_APPLICATION_SCHEMAS = ("app", "integration", "library", "ops")
_MIGRATION_OWNED_TABLES = frozenset(
    {
        ("app", "client_surface_classes"),
        ("app", "deployment_mode_rules"),
        ("app", "e2e_problematic_file_fixture_seeds"),
        ("app", "generated_preview_storage"),
        # 0189 seeds its singleton; the change-event readers need it.
        ("library", "change_event_watermark"),
        ("ops", "schema_migration_attestation_retirements"),
        ("ops", "schema_migration_attestations"),
        ("ops", "schema_migrations"),
    }
)
_RUNTIME_DELETE_TABLES = (
    ("integration", "pending_scrobbles"),
    ("integration", "scrobble_retry_state"),
    ("integration", "listen_history"),
    ("library", "move_policy_settings"),
    ("library", "library_memberships"),
    ("library", "ignored_versions"),
    ("library", "ignored_repairs"),
    ("library", "manual_versions"),
    ("library", "separate_releases"),
    ("library", "exception_overrides"),
    ("library", "local_album_featured_artists"),
    ("ops", "cover_lookup_tasks"),
)
_REQUIRED_TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
_DENIED_TABLE_PRIVILEGES = ("TRUNCATE", "REFERENCES", "TRIGGER")
_DATABASE_LOCK_PATH = Path(tempfile.gettempdir()) / f"{DATABASE_NAME}.lock"
_DATABASE_LOCK_WAIT_SECONDS = 120.0
_DATABASE_LOCK_POLL_SECONDS = 0.2
_DATABASE_LOCK_INCOMPLETE_GRACE_SECONDS = 5.0
PERFORMANCE_AUTH_USERNAME = "Rendref"
PERFORMANCE_AUTH_EMAIL = "rendref@example.test"
PERFORMANCE_AUTH_PASSWORD = "Phase Seven Performance Passphrase 2026!"
PERFORMANCE_AUTH_HMAC_SECRET = (
    "phase7-performance-hmac-secret-0123456789abcdef0123456789abcdef"
)


def configure_performance_auth_environment(app_port: int) -> None:
    os.environ.update(
        {
            "ALBUM_HAVEN_BOOTSTRAP_USERNAME": PERFORMANCE_AUTH_USERNAME,
            "ALBUM_HAVEN_BOOTSTRAP_EMAIL": PERFORMANCE_AUTH_EMAIL,
            "ALBUM_HAVEN_PUBLIC_BASE_URL": f"https://127.0.0.1:{int(app_port)}",
            "ALBUM_HAVEN_AUTH_HMAC_SECRET": PERFORMANCE_AUTH_HMAC_SECRET,
            "ALBUM_HAVEN_AUTH_HMAC_KEY_VERSION": "1",
            "ALBUM_HAVEN_WELCOME_EMAIL_ENABLED": "false",
            "ALBUM_HAVEN_PASSWORD_RESET_EMAIL_ENABLED": "false",
        }
    )


def provision_performance_auth_owner(runtime_database_url: str, *, seed_expanded_artist_tree: bool = False) -> None:
    from config import build_auth_config
    from music_app.services.auth_bootstrap_postgres import PostgresAuthBootstrapService
    from music_app.services.auth_passwords import hash_password

    config = build_auth_config()
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_database_url
    # reconcile_owner rewrites the owner rows (and their updated_at) even when nothing differs, so an
    # owner an earlier start of this database already reconciled is left as it is (P9-CI-033).
    account_id = _reconciled_owner_account_id(runtime_database_url, config.get("bootstrap_email_normalized"))
    if account_id is None:
        credential = hash_password(
            PERFORMANCE_AUTH_PASSWORD,
            username=PERFORMANCE_AUTH_USERNAME,
            email=PERFORMANCE_AUTH_EMAIL,
            breached_checker=lambda _password: False,
            argon2=config["argon2"],
            policy_version=config["argon2_policy_version"],
        )
        account_id = PostgresAuthBootstrapService(config).reconcile_owner(
            encoded_hash=credential.encoded_hash,
            hash_policy_version=credential.policy_version,
        ).account_id

    if seed_expanded_artist_tree:
        # Fixture setup only, before app startup. Existing rows belong to saved
        # preferences and survive restart unchanged.
        with _connect(runtime_database_url) as connection:
            connection.execute(
                """insert into app.user_client_layout_preferences
                       (account_id, client_profile, preferences)
                   values (%s, 'web_desktop', %s::jsonb)
                   on conflict (account_id, client_profile) do nothing""",
                (account_id, json.dumps({"shellLayoutPreferences": {
                    "contextualPaneWidthPx": 320, "infoDrawerWidthPx": 360,
                    "artistTreeFolded": False,
                }})),
            )


def _reconciled_owner_account_id(runtime_database_url: str, email: object) -> int | None:
    """The bootstrap owner's account when every row reconcile_owner writes already holds what it would
    write (PostgresAuthBootstrapService.reconcile_owner): the identity, the local library's owner and
    membership, and a credential. None when any of them differs."""
    if not str(email or "").strip():
        return None
    with _connect(runtime_database_url) as connection:
        row = connection.execute(
            """select app.accounts.id as account_id
               from app.bootstrap_owners
               join app.accounts on app.accounts.id = app.bootstrap_owners.account_id
               join library.libraries on library.libraries.library_kind = 'local'
                and library.libraries.owner_account_id = app.accounts.id
               join library.library_memberships on library.library_memberships.library_id = library.libraries.id
                and library.library_memberships.account_id = app.accounts.id
                and library.library_memberships.membership_role = 'owner'
               where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                 and app.accounts.display_name = 'Rendref' and app.accounts.account_kind = 'bootstrap_owner'
                 and app.accounts.username_display = 'Rendref' and app.accounts.username_normalized = 'rendref'
                 and app.accounts.contact_email = %(email)s and app.accounts.contact_email_normalized = %(email)s
                 and app.accounts.is_active and app.accounts.disabled_at is null
                 and app.accounts.disabled_reason is null
                 and (select count(*) from library.libraries where library_kind = 'local') = 1
                 and exists (select 1 from app.account_credentials
                             where app.account_credentials.account_id = app.accounts.id)""",
            {"email": str(email).strip()},
        ).fetchone()
    return int(row["account_id"]) if row else None


class _ProcessIdentityState(Enum):
    PRESENT = "present"
    ABSENT = "absent"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class _ProcessIdentityResult:
    state: _ProcessIdentityState
    identity: str | None = None


def _process_identity(process_id: int) -> _ProcessIdentityResult:
    if os.name != "nt":
        try:
            os.kill(process_id, 0)
        except ProcessLookupError:
            return _ProcessIdentityResult(_ProcessIdentityState.ABSENT)
        except (OSError, ValueError):
            return _ProcessIdentityResult(_ProcessIdentityState.UNKNOWN)
        return _ProcessIdentityResult(_ProcessIdentityState.PRESENT, str(process_id))

    process_query_limited_information = 0x1000
    still_active = 259
    error_invalid_parameter = 87
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetLastError.restype = wintypes.DWORD
    handle = kernel32.OpenProcess(process_query_limited_information, False, process_id)
    if not handle:
        state = (
            _ProcessIdentityState.ABSENT
            if kernel32.GetLastError() == error_invalid_parameter
            else _ProcessIdentityState.UNKNOWN
        )
        return _ProcessIdentityResult(state)
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return _ProcessIdentityResult(_ProcessIdentityState.UNKNOWN)
        if exit_code.value != still_active:
            return _ProcessIdentityResult(_ProcessIdentityState.ABSENT)
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return _ProcessIdentityResult(_ProcessIdentityState.UNKNOWN)
        creation_ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        return _ProcessIdentityResult(
            _ProcessIdentityState.PRESENT,
            f"{process_id}:{creation_ticks}",
        )
    finally:
        kernel32.CloseHandle(handle)


class IsolatedDatabaseOwnershipLock:
    def __init__(
        self,
        lock_path: Path | None = None,
        wait_seconds: float = _DATABASE_LOCK_WAIT_SECONDS,
        database_label: str = DATABASE_NAME,
        *,
        database_url: str | None = None,
    ) -> None:
        if database_url is not None:
            if lock_path is not None:
                raise ValueError("Specify a lock database or an explicit lock path, not both.")
            lock_path, database_label = _database_ownership_lock_identity(database_url)
        elif lock_path is None:
            lock_path = _DATABASE_LOCK_PATH
        self.lock_path = lock_path
        self.wait_seconds = wait_seconds
        self.database_label = database_label
        self.owner_path = lock_path / "owner.json"
        self.reaper_lock_path = lock_path.with_name(f"{lock_path.name}.reaper")
        self.owner_token = uuid.uuid4().hex
        self._acquired = False

    def _owner_record(self) -> dict[str, object]:
        process_id = os.getpid()
        process_identity = _process_identity(process_id)
        if (
            process_identity.state is not _ProcessIdentityState.PRESENT
            or process_identity.identity is None
        ):
            raise RuntimeError("Could not determine the isolated E2E lock owner process identity.")
        return {
            "token": self.owner_token,
            "pid": process_id,
            "process_identity": process_identity.identity,
            "created_at": time.time(),
        }

    def _read_owner(self) -> dict[str, object] | None:
        try:
            owner = json.loads(self.owner_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None
        return owner if isinstance(owner, dict) else None

    def _incomplete_lock_is_stale(self) -> bool:
        try:
            age_seconds = time.time() - self.lock_path.stat().st_mtime
        except FileNotFoundError:
            return False
        return age_seconds >= _DATABASE_LOCK_INCOMPLETE_GRACE_SECONDS

    @staticmethod
    def _owner_is_stale(owner: dict[str, object]) -> bool:
        try:
            process_id = int(owner["pid"])
            recorded_identity = str(owner["process_identity"])
        except (KeyError, TypeError, ValueError):
            return True
        current_identity = _process_identity(process_id)
        if current_identity.state is _ProcessIdentityState.ABSENT:
            return True
        if current_identity.state is _ProcessIdentityState.UNKNOWN:
            return False
        return current_identity.identity != recorded_identity

    def _remove_stale_lock(self, expected_token: str | None) -> bool:
        reaper_file = self.reaper_lock_path.open("a+b")
        try:
            reaper_file.seek(0)
            if os.name == "nt":
                try:
                    msvcrt.locking(reaper_file.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return False
            else:
                try:
                    fcntl.flock(reaper_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return False

            owner = self._read_owner()
            if expected_token is not None and str((owner or {}).get("token") or "") != expected_token:
                return False
            if expected_token is None and owner is not None:
                return False
            try:
                self.owner_path.unlink(missing_ok=True)
                self.lock_path.rmdir()
            except OSError:
                return False
            return True
        finally:
            if os.name == "nt":
                try:
                    reaper_file.seek(0)
                    msvcrt.locking(reaper_file.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                try:
                    fcntl.flock(reaper_file.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            reaper_file.close()

    def acquire(self) -> None:
        deadline = time.monotonic() + self.wait_seconds
        last_owner: dict[str, object] | None = None
        while True:
            try:
                self.lock_path.mkdir()
            except FileExistsError:
                last_owner = self._read_owner()
                if last_owner is not None and self._owner_is_stale(last_owner):
                    if self._remove_stale_lock(str(last_owner.get("token") or "")):
                        continue
                if last_owner is None and self._incomplete_lock_is_stale():
                    if self._remove_stale_lock(None):
                        continue
                if time.monotonic() >= deadline:
                    owner_summary = last_owner or {"state": "owner metadata incomplete"}
                    raise TimeoutError(
                        f"Timed out waiting {self.wait_seconds:g}s for isolated E2E database "
                        f"{self.database_label!r}; current owner: {owner_summary!r}."
                    )
                time.sleep(_DATABASE_LOCK_POLL_SECONDS)
                continue

            try:
                owner = self._owner_record()
                with self.owner_path.open("x", encoding="utf-8") as owner_file:
                    json.dump(owner, owner_file, sort_keys=True)
                    owner_file.flush()
                    os.fsync(owner_file.fileno())
                self._acquired = True
                return
            except BaseException:
                self.owner_path.unlink(missing_ok=True)
                try:
                    self.lock_path.rmdir()
                except OSError:
                    pass
                raise

    def release(self) -> None:
        if not self._acquired:
            return
        owner = self._read_owner()
        if str((owner or {}).get("token") or "") != self.owner_token:
            raise RuntimeError(
                "Refusing to release the isolated E2E database lock because its owner token changed."
            )
        try:
            self.owner_path.unlink()
            self.lock_path.rmdir()
        finally:
            self._acquired = False


# The isolated app names its connections with this prefix and its process id (PGAPPNAME).
ISOLATED_APP_SESSION_PREFIX = "album-haven-e2e:isolated-app:"
_EXITED_APP_SESSION_WAIT_SECONDS = 15.0


def client_process_state(process_id: int) -> str:
    """'present', 'absent' or 'unknown' for a local process id."""
    return _process_identity(process_id).state.value


def end_sessions_of_exited_isolated_apps(
    database_urls: tuple[str, ...],
    *,
    wait_seconds: float = _EXITED_APP_SESSION_WAIT_SECONDS,
    connect: Any = None,
    process_state: Any = client_process_state,
    sleep: Any = time.sleep,
    monotonic: Any = time.monotonic,
) -> list[int]:
    """Ends the sessions an isolated app left behind when it was stopped, and waits until they are gone.

    A force-stopped app's backend keeps running its last query until that query finishes, seconds
    after the process has exited, and meanwhile holds the database the next target restores. Only
    sessions of this role whose application name carries an isolated app's process id, and whose
    process is certainly gone, are ended. Returns the ended backend pids.
    """
    connect = connect or _connect
    ended: list[int] = []
    for database_url in database_urls:
        with connect(database_url) as connection:
            connection.autocommit = True
            rows = connection.execute(
                "select pid, application_name from pg_catalog.pg_stat_activity "
                "where datname = current_database() and usename = current_user "
                "and pid <> pg_backend_pid() and application_name like %s",
                (f"{ISOLATED_APP_SESSION_PREFIX}%",),
            ).fetchall()
            orphaned = []
            for row in rows:
                client = str(row["application_name"]).removeprefix(ISOLATED_APP_SESSION_PREFIX)
                if client.isdigit() and process_state(int(client)) == "absent":
                    orphaned.append(int(row["pid"]))
            for backend_pid in orphaned:
                connection.execute("select pg_catalog.pg_terminate_backend(%s)", (backend_pid,))
            deadline = monotonic() + wait_seconds
            while orphaned:
                row = connection.execute(
                    "select count(*) as remaining from pg_catalog.pg_stat_activity where pid = any(%s)",
                    (orphaned,),
                ).fetchone()
                if not int(row["remaining"]):
                    break
                if monotonic() >= deadline:
                    raise RuntimeError(
                        f"{int(row['remaining'])} session(s) of a stopped isolated app did not end "
                        f"within {wait_seconds:g} s."
                    )
                sleep(0.05)
            ended.extend(orphaned)
    return ended


def _database_ownership_lock_identity(database_url: str) -> tuple[Path, str]:
    # Callers retain their own setup/runtime role validation. This shared lock
    # boundary accepts only their existing loopback, fixture-owned databases.
    parsed = urlparse(database_url)
    name = _database_name(database_url)
    try:
        port = 5432 if parsed.port is None else parsed.port
    except ValueError:
        raise ValueError("Invalid isolated lock database port.") from None
    if (parsed.scheme not in {"postgres", "postgresql"}
        or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parsed.password is not None or parsed.query or parsed.params or parsed.fragment
        or parsed.path != f"/{name}" or not 1 <= port <= 65535
        or not (_is_owned_isolated_database_name(name) or name == "album_haven_scan_e2e")):
        raise ValueError("Invalid isolated lock database identity.")
    if name == DATABASE_NAME and port == 5432:
        return _DATABASE_LOCK_PATH, name
    # Loopback aliases and equivalent PostgreSQL URL schemes refer to the same
    # local authority; credentials must never create independent ownership locks.
    digest = sha256(f"{port}/{name}".encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"album-haven-isolated-db-{digest}.lock", name


def _database_identity(database_url: str) -> tuple[str, str, int | None, str]:
    parsed = urlparse(database_url)
    return (
        parsed.scheme.casefold(),
        (parsed.hostname or "").casefold(),
        parsed.port,
        Path(parsed.path or "").name.casefold(),
    )


def _database_name(database_url: str) -> str:
    return Path(urlparse(database_url).path or "").name.casefold()


def _database_role(database_url: str) -> str:
    return unquote(urlparse(database_url).username or "").casefold()


def _is_owned_isolated_database_name(database_name: str) -> bool:
    return database_name == DATABASE_NAME or (
        database_name.startswith("album_haven_ci_")
        and re.fullmatch(
            r"[a-z0-9]+(?:_[a-z0-9]+)*",
            database_name.removeprefix("album_haven_ci_"),
        )
        is not None
    )


def _matches_isolated_role(role_name: str, base_role: str) -> bool:
    return role_name == base_role or (
        role_name.startswith(f"{base_role}_")
        and re.fullmatch(
            r"[a-z0-9]+(?:_[a-z0-9]+)*",
            role_name.removeprefix(f"{base_role}_"),
        )
        is not None
    )


def _required_database_url(env: dict[str, str], env_name: str) -> str:
    database_url = str(env.get(env_name) or "").strip()
    if not database_url:
        raise RuntimeError(f"{env_name} is required for isolated fake-data E2E runs.")
    parsed = urlparse(database_url)
    if parsed.password is not None:
        raise RuntimeError(f"{env_name} must not include a password; use pgpass instead.")
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise RuntimeError(f"{env_name} must use a PostgreSQL URL.")
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(f"{env_name} must use a loopback host.")
    if parsed.query or parsed.params or parsed.fragment:
        raise RuntimeError(f"{env_name} must not include connection parameters.")
    database_name = _database_name(database_url)
    if database_name == "album_haven_core":
        raise RuntimeError(f"{env_name} must not target album_haven_core.")
    if not _is_owned_isolated_database_name(database_name):
        raise RuntimeError(
            f"{env_name} must target {DATABASE_NAME!r} or a strict album_haven_ci_ "
            f"database; got {database_name!r}."
        )
    return database_url


def resolve_isolated_database_urls(
    environ: dict[str, str] | None = None,
) -> tuple[str, str]:
    env = os.environ if environ is None else environ
    setup_url = _required_database_url(env, SETUP_DATABASE_ENV)
    runtime_url = _required_database_url(env, RUNTIME_DATABASE_ENV)
    if _database_identity(setup_url) != _database_identity(runtime_url):
        raise RuntimeError(
            f"{SETUP_DATABASE_ENV} and {RUNTIME_DATABASE_ENV} must identify the same "
            f"{DATABASE_NAME!r} database."
        )
    setup_role = _database_role(setup_url)
    runtime_role = _database_role(runtime_url)
    if not _matches_isolated_role(setup_role, SETUP_ROLE):
        raise RuntimeError(f"{SETUP_DATABASE_ENV} must use role {SETUP_ROLE!r}.")
    if not _matches_isolated_role(runtime_role, RUNTIME_ROLE):
        raise RuntimeError(f"{RUNTIME_DATABASE_ENV} must use role {RUNTIME_ROLE!r}.")
    database_name = _database_name(setup_url)
    if database_name.startswith("album_haven_ci_"):
        suffix = database_name.removeprefix("album_haven_ci_")
        if setup_role != f"{SETUP_ROLE}_{suffix}" or runtime_role != f"{RUNTIME_ROLE}_{suffix}":
            raise RuntimeError(
                "Isolated E2E database and role identities must share one job suffix."
            )
    if setup_role == runtime_role:
        raise RuntimeError("Isolated E2E setup and runtime database roles must differ.")
    return setup_url, runtime_url


def _connect(database_url: str) -> Any:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError("psycopg is required for isolated Postgres E2E runs.") from exc
    return psycopg.connect(database_url, row_factory=dict_row)


def _assert_connected_role(connection: Any, expected_role: str) -> None:
    row = connection.execute(
        "select current_database() as database_name, current_user as role_name"
    ).fetchone()
    database_name = str((row or {}).get("database_name") or "").casefold()
    role_name = str((row or {}).get("role_name") or "").casefold()
    expected_connected_role = expected_role
    if database_name.startswith("album_haven_ci_"):
        expected_connected_role = (
            f"{expected_role}_{database_name.removeprefix('album_haven_ci_')}"
        )
    is_owned_database = (
        _is_owned_isolated_database_name(database_name)
        or database_name == "album_haven_scan_e2e"
    )
    if not is_owned_database or role_name != expected_connected_role:
        raise RuntimeError(
            "Connected Postgres identity does not match the isolated E2E contract: "
            f"database={database_name!r}, role={role_name!r}."
        )


def _concurrent_index_names(migration_sql: str) -> list[str]:
    names: list[str] = []
    pattern = re.compile(
        r"create\s+index\s+concurrently\s+(?:if\s+not\s+exists\s+)?"
        r"(?P<index>[a-z_][a-z0-9_$]*)\s+on\s+"
        r"(?:(?P<schema>[a-z_][a-z0-9_$]*)\.)?[a-z_][a-z0-9_$]*",
        re.IGNORECASE,
    )
    for match in pattern.finditer(migration_sql):
        index_name = match.group("index")
        schema_name = match.group("schema")
        names.append(f"{schema_name}.{index_name}" if schema_name else index_name)
    return names


def _drop_invalid_concurrent_indexes(connection: Any, index_names: list[str]) -> list[str]:
    invalid_names: list[str] = []
    for index_name in index_names:
        state = connection.execute(
            """
            select pg_index.indisvalid, pg_index.indisready
            from pg_catalog.pg_index
            where pg_index.indexrelid = to_regclass(%s)
            """,
            (index_name,),
        ).fetchone()
        if state and state["indisvalid"] and state["indisready"]:
            continue
        connection.execute(f"drop index concurrently if exists {index_name}")
        invalid_names.append(index_name)
    return invalid_names


def _exact_nontransactional_index_state(connection: Any) -> str:
    root = ROOT.resolve()
    verifier_path = (root / _EXACT_NONTRANSACTIONAL_INDEX_VERIFIER).resolve()
    if not verifier_path.is_relative_to(root) or not verifier_path.is_file():
        raise RuntimeError("The 0083 index-definition verifier is missing or unsafe.")
    row = connection.execute(verifier_path.read_text(encoding="utf-8")).fetchone()
    state = str(row["index_state"]) if row else ""
    if state not in {"missing", "ready", "mismatched"}:
        raise RuntimeError("The 0083 index-definition verifier returned an invalid state.")
    return state


def _prepare_exact_nontransactional_migration(connection: Any) -> None:
    root = ROOT.resolve()
    prerequisite_path = (root / _EXACT_NONTRANSACTIONAL_PREREQUISITE).resolve()
    if not prerequisite_path.is_relative_to(root) or not prerequisite_path.is_file():
        raise RuntimeError("The 0083 pg_trgm prerequisite is missing or unsafe.")
    connection.execute(prerequisite_path.read_text(encoding="utf-8"))


def _drop_mismatched_exact_nontransactional_index(connection: Any) -> str:
    state = _exact_nontransactional_index_state(connection)
    if state == "mismatched":
        connection.execute(
            f"drop index concurrently if exists {_EXACT_NONTRANSACTIONAL_INDEX}"
        )
        return "missing"
    return state


def _apply_nontransactional_migration(
    connection: Any,
    migration_sql: str,
    migration_name: str,
) -> None:
    index_names = _concurrent_index_names(migration_sql)
    if not index_names:
        raise RuntimeError("Nontransactional migration has no recognized concurrent index.")

    connection.commit()
    connection.autocommit = True
    try:
        if migration_name == _EXACT_NONTRANSACTIONAL_MIGRATION:
            _prepare_exact_nontransactional_migration(connection)
            _drop_mismatched_exact_nontransactional_index(connection)
            try:
                connection.execute(migration_sql)
                state = _exact_nontransactional_index_state(connection)
                if state != "ready":
                    raise RuntimeError(
                        "Concurrent index migration left a nonconforming index: "
                        f"{_EXACT_NONTRANSACTIONAL_INDEX}"
                    )
            except Exception:
                _drop_mismatched_exact_nontransactional_index(connection)
                raise
            return
        try:
            connection.execute(migration_sql)
        except Exception:
            _drop_invalid_concurrent_indexes(connection, index_names)
            raise
        invalid_names = _drop_invalid_concurrent_indexes(connection, index_names)
        if invalid_names:
            raise RuntimeError(
                f"Concurrent index migration left an invalid index: {invalid_names[0]}"
            )
    finally:
        connection.autocommit = False


def apply_migrations(setup_database_url: str, migration_paths: list[Path]) -> None:
    if not migration_paths:
        return
    with _connect(setup_database_url) as connection:
        _assert_connected_role(connection, SETUP_ROLE)
        ledger = connection.execute(
            "select to_regclass('ops.schema_migrations') as migration_table"
        ).fetchone()
        if not ledger["migration_table"]:
            bootstrap = migration_paths[0]
            connection.execute(bootstrap.read_text(encoding="utf-8"))
            connection.execute(
                "insert into ops.schema_migrations (migration_name, checksum) values (%s, %s)",
                (bootstrap.name, hashlib.sha256(bootstrap.read_bytes()).hexdigest()),
            )
        applied = {
            row["migration_name"]: row["checksum"]
            for row in connection.execute(
                "select migration_name, checksum from ops.schema_migrations"
            ).fetchall()
        }
        checksums = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in migration_paths}
        applied = source_indicator_ledger(applied, checksums)
        if set(applied) - checksums.keys():
            raise RuntimeError('Applied migrations are absent from this source checkout')
        for migration_path in migration_paths:
            checksum = checksums[migration_path.name]
            if migration_path.name in applied:
                if applied[migration_path.name] != checksum:
                    raise RuntimeError(f"Migration checksum mismatch: {migration_path.name}")
                continue
            migration_sql = migration_path.read_text(encoding="utf-8")
            if "create index concurrently" in migration_sql.casefold():
                _apply_nontransactional_migration(
                    connection,
                    migration_sql,
                    migration_path.name,
                )
            else:
                connection.execute(migration_sql)
            connection.execute(
                "insert into ops.schema_migrations (migration_name, checksum) values (%s, %s)",
                (migration_path.name, checksum),
            )


def apply_all_migrations(setup_database_url: str) -> None:
    migrations_root = ROOT / "migrations" / "postgres"
    migration_paths = sorted(path for path in migrations_root.glob("*.sql") if path.is_file())
    if not migration_paths:
        raise RuntimeError(f"No Postgres migrations found under {migrations_root}.")
    apply_migrations(setup_database_url, migration_paths)


def grant_runtime_role_privileges(
    setup_database_url: str,
    runtime_database_url: str,
) -> None:
    from psycopg import sql

    resolved_setup_url, resolved_runtime_url = resolve_isolated_database_urls(
        {
            SETUP_DATABASE_ENV: setup_database_url,
            RUNTIME_DATABASE_ENV: runtime_database_url,
        }
    )
    runtime_role = _database_role(resolved_runtime_url)
    if runtime_role == RUNTIME_ROLE:
        return
    with _connect(resolved_runtime_url) as runtime_connection:
        _assert_connected_role(runtime_connection, RUNTIME_ROLE)
        membership = runtime_connection.execute(
            "select pg_has_role(current_user, 'album_haven_app', 'MEMBER') as inherited"
        ).fetchone()
    if bool((membership or {}).get("inherited")):
        return

    statement = sql.SQL(
        """
        do $copy_app_privileges$
        declare
          privilege record;
        begin
          for privilege in
            select allowed.privilege_type, namespace.nspname as object_name
            from pg_catalog.pg_namespace namespace
            cross join (values ('USAGE'), ('CREATE')) allowed(privilege_type)
            where namespace.nspname not like 'pg\\_%' escape '\\'
              and namespace.nspname <> 'information_schema'
              and has_schema_privilege(
                'album_haven_app', namespace.oid, allowed.privilege_type
              )
          loop
            execute format(
              'grant %s on schema %I to %I',
              privilege.privilege_type,
              privilege.object_name,
              {runtime_role}
            );
          end loop;

          for privilege in
            select allowed.privilege_type, relation.oid::regclass as object_name
            from pg_catalog.pg_class relation
            join pg_catalog.pg_namespace namespace on namespace.oid=relation.relnamespace
            cross join (
              values
                ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
            ) allowed(privilege_type)
            where namespace.nspname not like 'pg\\_%' escape '\\'
              and namespace.nspname <> 'information_schema'
              and relation.relkind in ('r','p','v','m','f')
              and has_table_privilege(
                'album_haven_app', relation.oid, allowed.privilege_type
              )
          loop
            execute format(
              'grant %s on table %s to %I',
              privilege.privilege_type,
              privilege.object_name,
              {runtime_role}
            );
          end loop;

          -- Column-only grants (for example UPDATE (kind) on library.cover_references).
          for privilege in
            select
              allowed.privilege_type,
              relation.oid::regclass as object_name,
              attribute.attname as column_name
            from pg_catalog.pg_class relation
            join pg_catalog.pg_namespace namespace on namespace.oid=relation.relnamespace
            join pg_catalog.pg_attribute attribute on attribute.attrelid=relation.oid
              and attribute.attnum>0 and not attribute.attisdropped and attribute.attacl is not null
            cross join (
              values ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')
            ) allowed(privilege_type)
            where namespace.nspname not like 'pg\\_%' escape '\\'
              and namespace.nspname <> 'information_schema'
              and relation.relkind in ('r','p','v','m','f')
              and not has_table_privilege(
                'album_haven_app', relation.oid, allowed.privilege_type
              )
              and has_column_privilege(
                'album_haven_app', relation.oid, attribute.attnum, allowed.privilege_type
              )
          loop
            execute format(
              'grant %s (%I) on table %s to %I',
              privilege.privilege_type,
              privilege.column_name,
              privilege.object_name,
              {runtime_role}
            );
          end loop;

          for privilege in
            select allowed.privilege_type, relation.oid::regclass as object_name
            from pg_catalog.pg_class relation
            join pg_catalog.pg_namespace namespace on namespace.oid=relation.relnamespace
            cross join (values ('USAGE'), ('SELECT'), ('UPDATE')) allowed(privilege_type)
            where namespace.nspname not like 'pg\\_%' escape '\\'
              and namespace.nspname <> 'information_schema'
              and relation.relkind='S'
              and has_sequence_privilege(
                'album_haven_app', relation.oid, allowed.privilege_type
              )
          loop
            execute format(
              'grant %s on sequence %s to %I',
              privilege.privilege_type,
              privilege.object_name,
              {runtime_role}
            );
          end loop;

          for privilege in
            select allowed.privilege_type, routine.oid::regprocedure as object_name
            from pg_catalog.pg_proc routine
            join pg_catalog.pg_namespace namespace on namespace.oid=routine.pronamespace
            cross join (values ('EXECUTE')) allowed(privilege_type)
            where namespace.nspname not like 'pg\\_%' escape '\\'
              and namespace.nspname <> 'information_schema'
              and has_function_privilege(
                'album_haven_app', routine.oid, allowed.privilege_type
              )
          loop
            execute format(
              'grant %s on function %s to %I',
              privilege.privilege_type,
              privilege.object_name,
              {runtime_role}
            );
          end loop;
        end
        $copy_app_privileges$;
        """
    ).format(runtime_role=sql.Literal(runtime_role))
    with _connect(resolved_setup_url) as connection:
        _assert_connected_role(connection, SETUP_ROLE)
        connection.execute(statement)


def _reset_owned_table_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row
        for row in rows
        if (str(row["schemaname"]), str(row["tablename"]))
        not in _MIGRATION_OWNED_TABLES
    ]


DEPLOY_STEPS = ("complete", "without-loose-tracks")


def prepare_app_to_serve(app: Any, deploy_step: str = "complete") -> None:
    """The deploy step itself, as an operator runs it: an app refuses to start without it.

    ``without-loose-tracks`` is the deploy step skipped or interrupted after its Problematic Files part: the app
    starts on the Loose Tracks store as it finds it, and its start-up owner rebuilds an outdated one while serving."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from scripts import prepare_duplicate_results

    if deploy_step not in DEPLOY_STEPS:
        raise ValueError(f"Unknown deploy step: {deploy_step!r}")
    repository = PostgresLibraryBrowseRepository(app.state.config)
    if deploy_step == "without-loose-tracks":
        from music_app.services import problematic_index

        problematic_index.prepare_for_serving(repository)
        return
    if prepare_duplicate_results.main([], repository_factory=lambda: repository):
        raise RuntimeError("scripts/prepare_duplicate_results.py failed; the E2E app must not serve.")


def _reset_generated_preview_storage(connection: Any) -> None:
    # The migration owns this seed row, but each test owns its mutable state.
    connection.execute(
        """
        update app.generated_preview_storage
        set mode = 'album_folders',
            active_root = null,
            requested_mode = null,
            requested_root = null,
            operation_id = null,
            operation_state = 'idle',
            revision = 0,
            total_count = 0,
            completed_count = 0,
            failed_count = 0,
            total_bytes = 0,
            completed_bytes = 0,
            cancel_requested = false,
            failure_summary = '[]'::jsonb,
            updated_at = now()
        where storage_key = 1
        """
    )


def reset_application_tables(setup_database_url: str) -> None:
    from psycopg import sql

    # A background refresh the test queued still reads these tables; the truncate
    # below would deadlock with it.
    started = time.perf_counter()
    quiesce_background_executors()
    with _connect(setup_database_url) as connection:
        _assert_connected_role(connection, SETUP_ROLE)
        # Against this process's replayed baseline, emptying needs no truncation of every table (below).
        baseline = _VERIFIED_BASELINES.get(setup_database_url)
        if (
            baseline is not None
            and setup_database_url not in _DROPPED_BASELINES
            and _empty_owned_tables_to_baseline(connection, baseline, phase="teardown") is None
        ):
            BASELINE_RESET_SECONDS["reset_application_tables: emptied"] += time.perf_counter() - started
            BASELINE_RESETS["reset_application_tables: emptied"] += 1
            return
        rows = connection.execute(
            """
            select schemaname, tablename
            from pg_catalog.pg_tables
            where schemaname = any(%s)
            order by schemaname, tablename
            """,
            (list(_APPLICATION_SCHEMAS),),
        ).fetchall()
        reset_owned_rows = _reset_owned_table_rows(rows)
        qualified_tables = [
            sql.SQL(".").join(
                (sql.Identifier(row["schemaname"]), sql.Identifier(row["tablename"]))
            )
            for row in reset_owned_rows
        ]
        if qualified_tables:
            connection.execute(
                sql.SQL("truncate table {} restart identity cascade").format(
                    sql.SQL(", ").join(qualified_tables)
                )
            )
        if any(
            str(row["schemaname"]) == "app"
            and str(row["tablename"]) == "generated_preview_storage"
            for row in rows
        ):
            _reset_generated_preview_storage(connection)
    BASELINE_RESET_SECONDS["reset_application_tables: truncated"] += time.perf_counter() - started
    BASELINE_RESETS["reset_application_tables: truncated"] += 1


def seed_bootstrap_owner_and_library(setup_database_url: str) -> None:
    with _connect(setup_database_url) as connection:
        _assert_connected_role(connection, SETUP_ROLE)
        identity_columns_exist = bool(
            connection.execute(
                """
                select count(*) = 4 as present
                from information_schema.columns
                where table_schema = 'app'
                  and table_name = 'accounts'
                  and column_name in (
                    'username_display', 'username_normalized',
                    'contact_email', 'contact_email_normalized'
                  )
                """
            ).fetchone()["present"]
        )
        owner_account_sql = (
            """
              insert into app.accounts (
                display_name, account_kind, username_display,
                username_normalized, contact_email,
                contact_email_normalized, metadata
              )
              values (
                'Isolated E2E Owner',
                'bootstrap_owner',
                'isolated-e2e-owner',
                'isolated-e2e-owner',
                'isolated-e2e-owner@example.test',
                'isolated-e2e-owner@example.test',
                '{"source":"isolated_e2e_launcher"}'::jsonb
              )
              returning id
            """
            if identity_columns_exist
            else """
              insert into app.accounts (display_name, account_kind, metadata)
              values (
                'Isolated E2E Owner',
                'bootstrap_owner',
                '{"source":"isolated_e2e_launcher"}'::jsonb
              )
              returning id
            """
        )
        connection.execute(
            "with owner_account as ("
            + owner_account_sql
            + """
              ),
              bootstrap_owner as (
                insert into app.bootstrap_owners (account_id, owner_key, metadata)
                select id, 'local-bootstrap-owner', '{"source":"isolated_e2e_launcher"}'::jsonb
                from owner_account
                returning account_id
              )
              insert into library.libraries (owner_account_id, name, library_kind, metadata)
              select
                account_id,
                'Local Library',
                'local',
                '{"source":"isolated_e2e_launcher"}'::jsonb
              from bootstrap_owner
            """
        )


def assert_runtime_connection(runtime_database_url: str) -> None:
    with _connect(runtime_database_url) as connection:
        _assert_connected_role(connection, RUNTIME_ROLE)


def assert_runtime_grants(runtime_database_url: str) -> None:
    with _connect(runtime_database_url) as connection:
        _assert_connected_role(connection, RUNTIME_ROLE)
        table_rows = connection.execute(
            """
            select
              required.schema_name,
              required.table_name,
              privilege.privilege_type,
              has_table_privilege(
                current_user,
                format('%%I.%%I', required.schema_name, required.table_name),
                privilege.privilege_type
              ) as granted
            from unnest(%s::text[], %s::text[]) as required(schema_name, table_name)
            cross join unnest(%s::text[]) as privilege(privilege_type)
            order by required.schema_name, required.table_name, privilege.privilege_type
            """,
            (
                [schema_name for schema_name, _ in _RUNTIME_DELETE_TABLES],
                [table_name for _, table_name in _RUNTIME_DELETE_TABLES],
                list(_REQUIRED_TABLE_PRIVILEGES + _DENIED_TABLE_PRIVILEGES),
            ),
        ).fetchall()
        boundary_row = connection.execute(
            """
            select
              has_schema_privilege(current_user, 'integration', 'USAGE') as integration_schema_usage,
              not has_schema_privilege(current_user, 'integration', 'CREATE') as integration_schema_create_denied,
              has_schema_privilege(current_user, 'library', 'USAGE') as library_schema_usage,
              not has_schema_privilege(current_user, 'library', 'CREATE') as library_schema_create_denied,
              has_schema_privilege(current_user, 'ops', 'USAGE') as ops_schema_usage,
              not has_schema_privilege(current_user, 'ops', 'CREATE') as ops_schema_create_denied,
              has_sequence_privilege(current_user, 'ops.cover_lookup_tasks_id_seq', 'USAGE') as sequence_usage,
              has_sequence_privilege(current_user, 'ops.cover_lookup_tasks_id_seq', 'SELECT') as sequence_select,
              not has_sequence_privilege(current_user, 'ops.cover_lookup_tasks_id_seq', 'UPDATE') as sequence_update_denied
            """
        ).fetchone()
    expected_table_checks = {
        (schema_name, table_name, privilege): privilege in _REQUIRED_TABLE_PRIVILEGES
        for schema_name, table_name in _RUNTIME_DELETE_TABLES
        for privilege in _REQUIRED_TABLE_PRIVILEGES + _DENIED_TABLE_PRIVILEGES
    }
    actual_table_checks = {
        (
            str(row.get("schema_name") or ""),
            str(row.get("table_name") or ""),
            str(row.get("privilege_type") or "").upper(),
        ): bool(row.get("granted"))
        for row in table_rows
    }
    failures = []
    for key, expected_granted in expected_table_checks.items():
        actual_granted = actual_table_checks.get(key)
        if actual_granted is not expected_granted:
            schema_name, table_name, privilege = key
            suffix = "" if expected_granted else " denied"
            failures.append(f"{schema_name}.{table_name} {privilege}{suffix}")

    boundary_checks = {
        "integration schema USAGE": "integration_schema_usage",
        "integration schema CREATE denied": "integration_schema_create_denied",
        "library schema USAGE": "library_schema_usage",
        "library schema CREATE denied": "library_schema_create_denied",
        "ops schema USAGE": "ops_schema_usage",
        "ops schema CREATE denied": "ops_schema_create_denied",
        "cover lookup sequence USAGE": "sequence_usage",
        "cover lookup sequence SELECT": "sequence_select",
        "cover lookup sequence UPDATE denied": "sequence_update_denied",
    }
    failures.extend(
        label
        for label, key in boundary_checks.items()
        if not bool((boundary_row or {}).get(key))
    )
    if failures:
        raise RuntimeError(
            f"Runtime Postgres grants are incomplete or overbroad for {RUNTIME_ROLE}: "
            + ", ".join(failures)
            + "."
        )


def prepare_isolated_database(setup_database_url: str, runtime_database_url: str) -> None:
    reset_application_tables(setup_database_url)
    apply_all_migrations(setup_database_url)
    grant_runtime_role_privileges(setup_database_url, runtime_database_url)
    seed_bootstrap_owner_and_library(setup_database_url)
    assert_runtime_connection(runtime_database_url)
    assert_runtime_grants(runtime_database_url)
    _DROPPED_BASELINES.discard(setup_database_url)


# Setup URLs whose application schemas were dropped and not prepared again since: the database may hold no
# schemas, or migrations a test applied outside the ledger.
_DROPPED_BASELINES: set[str] = set()


def drop_application_schemas(setup_database_url: str) -> None:
    """Drop every application schema. Until prepare_isolated_database runs again, the database is owed its
    prepared baseline, which restore_dropped_baselines rebuilds after the test (tests/py/conftest.py)."""
    _DROPPED_BASELINES.add(setup_database_url)
    with _connect(setup_database_url) as connection:
        _assert_connected_role(connection, SETUP_ROLE)
        connection.execute(f"drop schema if exists {', '.join(_APPLICATION_SCHEMAS)} cascade")


def restore_dropped_baselines() -> None:
    """Rebuild, from empty schemas, the prepared baseline of the isolated database a test left dropped or
    partly migrated, so the next test never depends on which test ran before it."""
    if not _DROPPED_BASELINES:
        return
    setup_url, runtime_url = resolve_isolated_database_urls()
    if _DROPPED_BASELINES != {setup_url}:
        raise RuntimeError("A dropped isolated database is not the configured one; it cannot be restored.")
    drop_application_schemas(setup_url)
    prepare_isolated_database(setup_url, runtime_url)
    _record_verified_baseline(setup_url)


# The session's migrated baseline: one full replay per process, then each test empties the owned rows back to it.
#
# Pytest's isolated roles are NOCREATEDB (scripts/ci/bootstrap-windows-postgres.ps1 asserts it), so a
# `CREATE DATABASE ... TEMPLATE` clone is not available; emptying owned rows is. A per-process baseline keyed
# by setup URL also gives each future pytest-xdist worker its own, against the database provisioned for it.


@dataclass
class _VerifiedBaseline:
    fingerprint: str  # everything emptying rows cannot restore (_baseline_fingerprint)
    version: str  # the cheap catalog version that last matched it (_baseline_version)
    sizes: dict[tuple[str, str], int]  # each owned table's total on-disk size right after the replay
    statistics: dict[tuple[str, str], str]  # each owned table's planner statistics right after the replay


# Setup URL -> the baseline this process last built there by a replay.
_VERIFIED_BASELINES: dict[str, _VerifiedBaseline] = {}

# How each reset_to_prepared_baseline ended: "emptied", or the reason it replayed. tests/py/conftest.py reports it.
BASELINE_RESETS: Counter[str] = Counter()
# Seconds spent per reset phase, beside BASELINE_RESETS; tests/py/conftest.py reports both.
BASELINE_RESET_SECONDS: Counter[str] = Counter()

# Everything a test could change in the application schemas that emptying rows would not restore: structure,
# privileges, code, settings and role membership, plus the migration-owned rows. The ledger rows carry the
# migration-set checksum, so a source change also forces a replay.
_BASELINE_CATALOG_FINGERPRINT_SQL = """
with schema_row as (
  select oid, nspname from pg_catalog.pg_namespace where nspname = any(%(schemas)s)
), relation as (
  select c.oid, c.oid::regclass::text as name, c.relkind, c.relacl, c.relrowsecurity, c.relreplident,
         c.reloptions
  from pg_catalog.pg_class c join schema_row s on s.oid = c.relnamespace
)
select md5(concat_ws(E'\\n',
  (select string_agg(concat_ws(':', nspname, nspacl::text), ',' order by nspname)
   from pg_catalog.pg_namespace where nspname = any(%(schemas)s)),
  (select string_agg(concat_ws(':', name, relkind, relacl::text, relrowsecurity, relreplident, reloptions::text),
                     ',' order by name) from relation),
  (select string_agg(concat_ws(':', r.name, a.attnum, a.attname, a.atttypid::regtype::text, a.atttypmod,
                               a.attnotnull, a.attidentity, a.attgenerated, a.attisdropped, a.attacl::text,
                               pg_catalog.pg_get_expr(d.adbin, d.adrelid)), ',' order by r.name, a.attnum)
   from pg_catalog.pg_attribute a join relation r on r.oid = a.attrelid
   left join pg_catalog.pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
   where a.attnum > 0),
  (select string_agg(concat_ws(':', r.name, x.conname, x.convalidated,
                               pg_catalog.pg_get_constraintdef(x.oid)), ',' order by r.name, x.conname)
   from pg_catalog.pg_constraint x join relation r on r.oid = x.conrelid),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', pg_catalog.pg_get_indexdef(i.indexrelid), i.indisvalid, i.indisready) as value
   from pg_catalog.pg_index i join relation r on r.oid = i.indrelid) part),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', t.tgenabled, pg_catalog.pg_get_triggerdef(t.oid)) as value
   from pg_catalog.pg_trigger t join relation r on r.oid = t.tgrelid where not t.tgisinternal) part),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', p.oid::regprocedure::text, md5(p.prosrc), p.proacl::text,
                    p.proconfig::text, p.prosecdef, p.provolatile) as value
   from pg_catalog.pg_proc p join schema_row s on s.oid = p.pronamespace) part),
  (select string_agg(concat_ws(':', r.name, pg_catalog.pg_get_viewdef(r.oid)), ',' order by r.name)
   from relation r where r.relkind in ('v', 'm')),
  (select string_agg(concat_ws(':', r.name, q.seqstart, q.seqincrement, q.seqmin, q.seqmax, q.seqcycle),
                     ',' order by r.name) from pg_catalog.pg_sequence q join relation r on r.oid = q.seqrelid),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', r.name, pol.polname, pol.polcmd, pol.polpermissive,
                    pg_catalog.pg_get_expr(pol.polqual, pol.polrelid),
                    pg_catalog.pg_get_expr(pol.polwithcheck, pol.polrelid)) as value
   from pg_catalog.pg_policy pol join relation r on r.oid = pol.polrelid) part),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', y.oid::regtype::text, y.typtype, e.enumlabel) as value
   from pg_catalog.pg_type y join schema_row s on s.oid = y.typnamespace
   left join pg_catalog.pg_enum e on e.enumtypid = y.oid where y.typtype in ('e', 'd', 'c')) part),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', defaclrole::regrole::text, defaclobjtype, defaclacl::text) as value
   from pg_catalog.pg_default_acl
   where defaclnamespace = 0 or defaclnamespace in (select oid from schema_row)) part),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', setrole, setconfig::text) as value
   from pg_catalog.pg_db_role_setting
   where setdatabase in (0, (select oid from pg_catalog.pg_database where datname = current_database()))) part),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', m.roleid::regrole::text, m.member::regrole::text, m.inherit_option) as value
   from pg_catalog.pg_auth_members m
   where m.roleid::regrole::text like 'album\\_haven\\_%%' or m.member::regrole::text like 'album\\_haven\\_%%') part),
  (select string_agg(value, ',' order by value) from (
   select concat_ws(':', e.extname, e.extversion, e.extnamespace::regnamespace::text) as value
   from pg_catalog.pg_extension e) part)
)) as fingerprint
"""


# Every catalog row a structural, privilege, code or setting change rewrites gets a new xmin, so this cheap
# fingerprint changes whenever the full one could. It also changes for harmless rewrites (a truncation's new
# file), which the full fingerprint then clears.
_BASELINE_CATALOG_VERSION_SQL = """
with schema_row as (
  select oid from pg_catalog.pg_namespace where nspname = any(%(schemas)s)
), relation as (
  select c.oid, c.xmin from pg_catalog.pg_class c join schema_row s on s.oid = c.relnamespace
)
select md5(concat_ws(E'\\n',
  (select string_agg(n.oid || ':' || n.xmin, ',' order by n.oid)
   from pg_catalog.pg_namespace n join schema_row s on s.oid = n.oid),
  (select string_agg(oid || ':' || xmin, ',' order by oid) from relation),
  (select string_agg(a.attrelid || ':' || a.attnum || ':' || a.xmin, ',' order by a.attrelid, a.attnum)
   from pg_catalog.pg_attribute a join relation r on r.oid = a.attrelid),
  (select string_agg(d.oid || ':' || d.xmin, ',' order by d.oid)
   from pg_catalog.pg_attrdef d join relation r on r.oid = d.adrelid),
  (select string_agg(x.oid || ':' || x.xmin, ',' order by x.oid)
   from pg_catalog.pg_constraint x join schema_row s on s.oid = x.connamespace),
  (select string_agg(i.indexrelid || ':' || i.xmin, ',' order by i.indexrelid)
   from pg_catalog.pg_index i join relation r on r.oid = i.indrelid),
  (select string_agg(t.oid || ':' || t.xmin, ',' order by t.oid)
   from pg_catalog.pg_trigger t join relation r on r.oid = t.tgrelid),
  (select string_agg(p.oid || ':' || p.xmin, ',' order by p.oid)
   from pg_catalog.pg_proc p join schema_row s on s.oid = p.pronamespace),
  (select string_agg(w.oid || ':' || w.xmin, ',' order by w.oid)
   from pg_catalog.pg_rewrite w join relation r on r.oid = w.ev_class),
  (select string_agg(pol.oid || ':' || pol.xmin, ',' order by pol.oid)
   from pg_catalog.pg_policy pol join relation r on r.oid = pol.polrelid),
  (select string_agg(y.oid || ':' || y.xmin, ',' order by y.oid)
   from pg_catalog.pg_type y join schema_row s on s.oid = y.typnamespace),
  (select string_agg(e.oid || ':' || e.xmin, ',' order by e.oid) from pg_catalog.pg_enum e
   join pg_catalog.pg_type y on y.oid = e.enumtypid join schema_row s on s.oid = y.typnamespace),
  (select string_agg(oid || ':' || xmin, ',' order by oid) from pg_catalog.pg_default_acl),
  (select string_agg(setdatabase || ':' || setrole || ':' || xmin, ',' order by setdatabase, setrole)
   from pg_catalog.pg_db_role_setting),
  (select string_agg(oid || ':' || xmin, ',' order by oid) from pg_catalog.pg_auth_members),
  (select string_agg(oid || ':' || xmin, ',' order by oid) from pg_catalog.pg_extension)
)) as version
"""


def _migration_owned_rows_fingerprint(connection: Any) -> str:
    from psycopg import sql

    parts = []
    for schema_name, table_name in sorted(_MIGRATION_OWNED_TABLES):
        if not connection.execute(
            "select to_regclass(%s) is not null as present", (f"{schema_name}.{table_name}",)
        ).fetchone()["present"]:
            parts.append(f"{schema_name}.{table_name}:absent")
            continue
        # Reset times change on every reset; every other value of a migration-owned row is the baseline.
        row = connection.execute(
            sql.SQL(
                "select md5(coalesce(string_agg(value::text, ',' order by value::text), '')) as rows"
                " from (select to_jsonb(t) - 'updated_at' - 'applied_at' as value from {} t) owned"
            ).format(sql.Identifier(schema_name, table_name))
        ).fetchone()
        parts.append(f"{schema_name}.{table_name}:{row['rows']}")
    return "\n".join(parts)


def _baseline_fingerprint(connection: Any) -> str:
    catalog = connection.execute(
        _BASELINE_CATALOG_FINGERPRINT_SQL, {"schemas": list(_APPLICATION_SCHEMAS)}
    ).fetchone()["fingerprint"]
    return sha256(f"{catalog}\n{_migration_owned_rows_fingerprint(connection)}".encode("utf-8")).hexdigest()


def _baseline_version(connection: Any) -> str:
    catalog = connection.execute(
        _BASELINE_CATALOG_VERSION_SQL, {"schemas": list(_APPLICATION_SCHEMAS)}
    ).fetchone()["version"]
    return sha256(f"{catalog}\n{_migration_owned_rows_fingerprint(connection)}".encode("utf-8")).hexdigest()


_OWNED_TABLES_SQL = """
select n.nspname as schema_name, c.relname as table_name,
       pg_catalog.pg_total_relation_size(c.oid) as size,
       coalesce(pg_catalog.pg_stat_get_autoanalyze_count(c.oid) + pg_catalog.pg_stat_get_autovacuum_count(c.oid), 0) > 0
         as autovacuumed,
       concat_ws(':', c.reltuples, c.relpages,
         (select md5(string_agg(s::text, ',' order by s.attname, s.inherited))
          from pg_catalog.pg_stats s where s.schemaname = n.nspname and s.tablename = c.relname))
         as statistics,
       coalesce(array_agg(pn.nspname || '.' || p.relname) filter (where p.oid is not null), '{}') as parents
from pg_catalog.pg_class c
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
left join pg_catalog.pg_constraint fk on fk.conrelid = c.oid and fk.contype = 'f' and fk.confrelid <> c.oid
left join pg_catalog.pg_class p on p.oid = fk.confrelid
left join pg_catalog.pg_namespace pn on pn.oid = p.relnamespace
where c.relkind in ('r', 'p') and n.nspname = any(%s)
group by n.nspname, c.relname, c.oid
"""


def _owned_tables(connection: Any) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (str(row["schema_name"]), str(row["table_name"])): row
        for row in connection.execute(_OWNED_TABLES_SQL, (list(_APPLICATION_SCHEMAS),)).fetchall()
        if (str(row["schema_name"]), str(row["table_name"])) not in _MIGRATION_OWNED_TABLES
    }


def _record_verified_baseline(setup_database_url: str) -> None:
    with _connect(setup_database_url) as connection:
        tables = _owned_tables(connection)
        _VERIFIED_BASELINES[setup_database_url] = _VerifiedBaseline(
            fingerprint=_baseline_fingerprint(connection),
            version=_baseline_version(connection),
            sizes={table: int(row["size"]) for table, row in tables.items()},
            statistics={table: str(row["statistics"]) for table, row in tables.items()},
        )


def _matches_verified_baseline(connection: Any, baseline: _VerifiedBaseline) -> bool:
    current_version = _baseline_version(connection)
    if current_version == baseline.version:
        return True
    if _baseline_fingerprint(connection) != baseline.fingerprint:
        return False
    baseline.version = current_version
    return True


# The statistics a replay leaves on a table a migration analyzed while empty (_OWNED_TABLES_SQL's value).
_ANALYZED_EMPTY = "0:0"


def _reanalyze_empty(connection: Any, tables: set[tuple[str, str]]) -> bool:
    """Return truncated tables to how a migration's ANALYZE of them empty left them: no column statistics, no rows,
    no pages. Only a superuser may delete pg_statistic rows on PostgreSQL 17 (18 adds pg_clear_attribute_stats), but
    altering a column to its own type drops its statistics without a rewrite; the full catalog fingerprint then
    confirms the definitions are unchanged. False when the table still differs, so the reset replays."""
    from psycopg import Error, sql

    columns = connection.execute(
        """
        select s.schemaname, s.tablename, s.attname,
               pg_catalog.format_type(a.atttypid, a.atttypmod) as type_name,
               case when a.attcollation <> y.typcollation then a.attcollation::regcollation::text end as collation_name
        from pg_catalog.pg_stats s
        join pg_catalog.pg_attribute a
          on a.attrelid = pg_catalog.format('%%I.%%I', s.schemaname, s.tablename)::regclass and a.attname = s.attname
        join pg_catalog.pg_type y on y.oid = a.atttypid
        where (s.schemaname::text, s.tablename::text) in (select * from unnest(%s::text[], %s::text[]))
        order by 1, 2, 3
        """,
        ([schema for schema, _ in sorted(tables)], [table for _, table in sorted(tables)]),
    ).fetchall()
    try:
        with connection.transaction():
            for row in columns:
                connection.execute(
                    sql.SQL("alter table {} alter column {} type {}{}").format(
                        sql.Identifier(row["schemaname"], row["tablename"]),
                        sql.Identifier(row["attname"]),
                        sql.SQL(row["type_name"]),
                        sql.SQL(f" collate {row['collation_name']}" if row["collation_name"] else ""),
                    )
                )
            connection.execute(
                sql.SQL("analyze {}").format(sql.SQL(", ").join(sql.Identifier(*table) for table in sorted(tables)))
            )
    except Error:
        return False
    restored = _owned_tables(connection)
    return all(restored[table]["statistics"] == _ANALYZED_EMPTY for table in tables)


def _empty_owned_tables_to_baseline(connection: Any, baseline: _VerifiedBaseline, phase: str = "other") -> str | None:
    """Empty every owned table back to the replay's physical state, or name why only a replay can.

    Planner statistics (an ANALYZE, or a vacuum's row count) survive both DELETE and TRUNCATE. A table a migration
    analyzed while empty (0349, whose full gallery seeds analyze again) is returned to that by _reanalyze_empty; any
    other table whose statistics differ from the replay's sends the reset to a replay, since nothing a role that is
    not a superuser can run makes a table never analyzed again; so does a role not
    granted pg_stat_reset_single_table_counters (scripts/ci/bootstrap-windows-postgres.ps1 grants it), since
    without it autovacuum's counters cannot start over as a replay's do. Otherwise rows are
    deleted children before parents, which creates no file; the delete triggers' journal rows all cascade from
    library.libraries, deleted last, and passes repeat until one deletes nothing, so a future journal outside
    that cascade cannot survive either. A table that grew past its replayed size (dead rows a later scan would
    read) or sits in a foreign-key cycle is truncated, so the planner and every buffer count see what a replay
    leaves."""
    from psycopg import sql

    clock = [time.perf_counter()]

    def tick(step: str) -> None:
        now = time.perf_counter()
        BASELINE_RESET_SECONDS[f"{phase} empty: {step}"] += now - clock[0]
        clock[0] = now

    tables = _owned_tables(connection)
    tick("owned tables and statistics query")
    if not connection.execute(
        "select has_function_privilege('pg_catalog.pg_stat_reset_single_table_counters(oid)', 'EXECUTE') as granted"
    ).fetchone()["granted"]:
        return "no grant to reset autovacuum counters"
    changed = {table for table, row in tables.items() if row["statistics"] != baseline.statistics.get(table)}
    reanalyzed = {table for table in changed if baseline.statistics.get(table) == _ANALYZED_EMPTY}
    analyzed = [tables[table] for table in changed - reanalyzed]
    if any(row["autovacuumed"] for row in analyzed):
        return "planner statistics (autovacuum)"
    if analyzed:
        return "planner statistics (analyze)"
    parents = {
        table: {tuple(name.split(".", 1)) for name in row["parents"]} & tables.keys()
        for table, row in tables.items()
    }
    children = {table: {child for child, linked in parents.items() if table in linked} for table in parents}
    ordered: list[tuple[str, str]] = []
    pending = set(parents)
    while ready := sorted(table for table in pending if not (children[table] & pending)):
        ordered.extend(ready)
        pending.difference_update(ready)
    tick("privilege check and ordering")
    BASELINE_RESETS[f"{phase} empty: owned tables (last call)"] = len(tables)
    truncated = pending | reanalyzed | {
        table for table, row in tables.items() if int(row["size"]) > baseline.sizes.get(table, 0)
    }
    deletes = sql.SQL("").join(
        sql.SQL("delete from {}; get diagnostics deleted = row_count; total := total + deleted;\n").format(
            sql.Identifier(*table)
        )
        for table in ordered
    )
    # Emptying a test's rows is not a library change: without this the deletes record live change events whose
    # deferred finalize trigger is still pending at the TRUNCATE below ("pending trigger events"). Transaction-local.
    connection.execute("select set_config('album_haven.suppress_change_events', 'on', true)")
    connection.execute(
        sql.SQL(
            """
            do $empty_owned_tables$
            declare
              deleted bigint;
              total bigint;
            begin
              for pass in 1..10 loop
                total := 0;
                {deletes}
                if total = 0 then
                  return;
                end if;
              end loop;
              raise exception 'Owned tables were still not empty after 10 delete passes.';
            end
            $empty_owned_tables$
            """
        ).format(deletes=deletes)
    )
    tick("delete passes")
    if truncated:
        connection.execute(
            sql.SQL("truncate table {} restart identity cascade").format(
                sql.SQL(", ").join(sql.Identifier(*table) for table in sorted(truncated))
            )
        )
        tick("truncate grown tables")
        BASELINE_RESETS[f"{phase} empty: tables truncated"] += len(truncated)
    connection.execute(
        """
        with owned_sequence as materialized (
          select s.oid, q.seqstart
          from pg_catalog.pg_class s
          join pg_catalog.pg_sequence q on q.seqrelid = s.oid
          join pg_catalog.pg_depend d
            on d.classid = 'pg_catalog.pg_class'::regclass and d.objid = s.oid and d.deptype in ('a', 'i')
          join pg_catalog.pg_class t on t.oid = d.refobjid
          join pg_catalog.pg_namespace n on n.oid = t.relnamespace
          where s.relkind = 'S' and (n.nspname::text, t.relname::text) in (select * from unnest(%s::text[], %s::text[]))
        )
        select pg_catalog.setval(oid, seqstart, false)
        from owned_sequence
        where pg_catalog.pg_sequence_last_value(oid) is not null
        """,
        ([schema for schema, _ in sorted(tables)], [table for _, table in sorted(tables)]),
    )
    tick("restart owned sequences")
    if reanalyzed and not _reanalyze_empty(connection, reanalyzed):
        return "planner statistics (analyze)"
    tick("reanalyze empty")
    _reset_generated_preview_storage(connection)
    tick("preview storage")
    # Autovacuum decides from per-table counters (rows changed since an analyze, dead and inserted rows) that a
    # replay starts at zero. Kept, they make autovacuum analyze a later test's half-written tables at a moment a
    # replayed baseline never would, and a statement then plans for one row (the 15,000-album clone ran for
    # minutes). This session's own deletes are counted at its commit, so they are flushed first, then every
    # owned table's counters, its indexes' and its TOAST relation's start over.
    connection.execute("select pg_catalog.pg_stat_force_next_flush()")
    connection.commit()
    tick("flush and commit")
    connection.execute(
        """
        with owned as materialized (
          select c.oid, c.reltoastrelid
          from pg_catalog.pg_class c
          join pg_catalog.pg_namespace n on n.oid = c.relnamespace
          where (n.nspname::text, c.relname::text) in (select * from unnest(%s::text[], %s::text[]))
        ), counted as materialized (
          select oid from owned
          union select reltoastrelid from owned where reltoastrelid <> 0
          union select i.indexrelid from pg_catalog.pg_index i
                where i.indrelid in (select oid from owned union select reltoastrelid from owned)
        )
        select count(pg_catalog.pg_stat_reset_single_table_counters(oid)) from counted
        """,
        ([schema for schema, _ in sorted(tables)], [table for _, table in sorted(tables)]),
    )
    tick("statistics counter reset")
    return None


def _restart_standalone_sequences(connection: Any) -> None:
    """Emptying restarts the sequences tables own; a standalone one starts over as a replay leaves it. setval,
    unlike `alter sequence ... restart`, rewrites no catalog row, so the baseline's catalog version holds."""
    connection.execute(
        """
        with standalone as materialized (
          select c.oid, q.seqstart
          from pg_catalog.pg_class c
          join pg_catalog.pg_namespace n on n.oid = c.relnamespace
          join pg_catalog.pg_sequence q on q.seqrelid = c.oid
          where c.relkind = 'S' and n.nspname = any(%s)
            and not exists (
              select 1 from pg_catalog.pg_depend d
              where d.classid = 'pg_catalog.pg_class'::regclass and d.objid = c.oid and d.deptype in ('a', 'i')
            )
        )
        select pg_catalog.setval(oid, seqstart, false)
        from standalone
        where pg_catalog.pg_sequence_last_value(oid) is not null
        """,
        (list(_APPLICATION_SCHEMAS),),
    )


def reset_to_prepared_baseline(setup_database_url: str, runtime_database_url: str) -> None:
    """The prepared baseline a test starts from, as a schema drop and full migration replay leave it.

    The first call in a process, and any call after a test left what emptying rows cannot restore (structure,
    privileges, migration-owned rows, planner statistics) or dropped the schemas, replays every migration;
    otherwise the owned rows are emptied back to the replay's state and the bootstrap owner and library seeded
    again. Tests whose subject is migration behavior keep drop_application_schemas and their own replays."""
    baseline = _VERIFIED_BASELINES.get(setup_database_url)
    started = time.perf_counter()
    if baseline is None:
        replay_reason = "first"
    elif setup_database_url in _DROPPED_BASELINES:
        replay_reason = "dropped"
    else:
        # A background refresh the test queued still reads these tables; emptying them under it would deadlock.
        quiesce_background_executors()
        with _connect(setup_database_url) as connection:
            _assert_connected_role(connection, SETUP_ROLE)
            mark = time.perf_counter()
            BASELINE_RESET_SECONDS["setup: quiesce and connect"] += mark - started
            replay_reason = _empty_owned_tables_to_baseline(connection, baseline, phase="setup")
            BASELINE_RESET_SECONDS["setup: empty owned tables"] += time.perf_counter() - mark
            mark = time.perf_counter()
            if replay_reason is None and not _matches_verified_baseline(connection, baseline):
                replay_reason = "catalog or migration-owned rows"
            if replay_reason is None:
                _restart_standalone_sequences(connection)
            BASELINE_RESET_SECONDS["setup: verify baseline"] += time.perf_counter() - mark
        if replay_reason is None:
            mark = time.perf_counter()
            seed_bootstrap_owner_and_library(setup_database_url)
            BASELINE_RESET_SECONDS["setup: seed owner and library"] += time.perf_counter() - mark
            BASELINE_RESETS["emptied"] += 1
            return
    BASELINE_RESETS[f"replayed: {replay_reason}"] += 1
    mark = time.perf_counter()
    drop_application_schemas(setup_database_url)
    prepare_isolated_database(setup_database_url, runtime_database_url)
    _record_verified_baseline(setup_database_url)
    BASELINE_RESET_SECONDS["setup: replay"] += time.perf_counter() - mark
