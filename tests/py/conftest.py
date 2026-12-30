import ctypes
import gc
from ctypes import wintypes
import ipaddress
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.request
import uuid
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.e2e.support import localPostgresGuard
from tests.py import slow_test_report, xdist_workers

# Before anything reads them: an xdist worker's Postgres targets are its own.
xdist_workers.apply_worker_environment()

# Before any test or app module can connect: a local run reaches only a throwaway cluster it names.
if not localPostgresGuard.is_github_actions():
    if os.environ.get("PGPORT", "").strip() in {"", localPostgresGuard.INSTALLED_SERVER_PORT}:
        os.environ["PGPORT"] = localPostgresGuard.UNSERVED_PORT
    os.environ.pop("PGSERVICE", None)
    localPostgresGuard.install()


_SAFE_PYTEST_ENV = {
    "LASTFM_API_ENABLED": "false",
    "LASTFM_API_KEY": "",
    "LASTFM_API_SECRET": "",
    "LASTFM_API_ROOT": "",
    "LASTFM_SESSION": "",
    "LASTFM_SESSION_KEY": "",
    "LASTFM_USERNAME": "",
    "ALBUM_HAVEN_APP_DATABASE_URL": "",
    # Its background backfill must not race other tests' database resets.
    "ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED": "0",
    # So must the Series tree's background pass (statement counters count every thread).
    "ALBUM_HAVEN_SERIES_TREE_PASS_ENABLED": "0",
    # And the album separation pass (0464): tests that need it drain it on their own thread.
    "ALBUM_HAVEN_ALBUM_SEPARATION_PASS_ENABLED": "0",
    # Its one-time walk of the library roots must not race other tests' database resets either.
    "ALBUM_HAVEN_FOLDER_FILE_COUNT_BACKFILL_ENABLED": "0",
    "ALBUM_HAVEN_EMPTY_ALBUM_RETIREMENT_ENABLED": "0",
    "ALBUM_HAVEN_AUDIO_READ_CHECK_ENABLED": "0",
    "ALBUM_HAVEN_GROUPING_PASSES_ENABLED": "0",
    # No test puts a file in the real Recycle Bin of the computer it runs on.
    "ALBUM_HAVEN_RECYCLE_BIN_ENABLED": "0",
}
_LASTFM_SENSITIVE_ENV_KEYS = tuple(key for key in _SAFE_PYTEST_ENV if key.startswith("LASTFM_"))
_SAFE_RUNTIME_CONFIG = {
    "LASTFM_API_ENABLED": False,
    "LASTFM_API_KEY": "",
    "LASTFM_API_SECRET": "",
    "LASTFM_API_ROOT": "",
    "LASTFM_SESSION": "",
    "LASTFM_SESSION_KEY": "",
    "LASTFM_USERNAME": "",
    "ALBUM_HAVEN_APP_DATABASE_URL": "",
}
_REAL_URLLIB_URLOPEN = urllib.request.urlopen
_ISOLATED_DATABASE_SAFETY_TOKEN = object()
_ISOLATED_DATABASE_NAME_PATTERNS = (
    re.compile(r"^album_haven(?:_[a-z0-9]+)*_e2e$"),
    re.compile(r"^pytest(?:_[a-z0-9]+)+$"),
)
_PYTEST_BASETEMP_PATTERN = re.compile(r"^pytest-(?P<pid>[1-9][0-9]*)-(?P<token>[a-f0-9]{8})$")
_PYTEST_BASETEMP_OWNER_FILE = ".album-haven-pytest-owner.json"
_PYTEST_ROOT_ENV = "ALBUM_HAVEN_PYTEST_ROOT"
_MAX_PYTEST_ROOTS_INSPECTED_PER_SESSION = 64
_MAX_STALE_PYTEST_ROOTS_PER_SESSION = 16
_PYTEST_ROOT_REMOVAL_ATTEMPTS = 4

for key, value in _SAFE_PYTEST_ENV.items():
    os.environ[key] = value


def _refuse_postgres_connections_that_could_reach_a_real_server() -> None:
    from tests.py.postgres_target_guard import install

    install()


_refuse_postgres_connections_that_could_reach_a_real_server()


def _workspace_pytest_temp_root() -> Path:
    configured_root = os.environ.get(_PYTEST_ROOT_ENV, "").strip()
    if configured_root:
        return Path(configured_root).resolve()
    return (Path(__file__).resolve().parents[2] / ".tmp").resolve()


def _same_path(left: Path, right: Path) -> bool:
    def comparable(path: Path) -> str:
        value = os.path.normpath(str(path))
        if os.name == "nt":
            if value[:8].casefold() == "\\\\?\\unc\\":
                value = "\\\\" + value[8:]
            elif value.startswith("\\\\?\\"):
                value = value[4:]
        return os.path.normcase(value)

    return comparable(left) == comparable(right)


def _activate_pytest_app_paths(base_temp: Path) -> Path:
    test_root = (base_temp / "app-env").resolve()
    music_dir = (test_root / "music").resolve()
    data_dir = (test_root / "appdata").resolve()
    for path in (music_dir, data_dir):
        path.mkdir(parents=True, exist_ok=True)

    app_paths = {
        "MUSIC_DIR": music_dir,
        "MUSIC_APP_DATA_DIR": data_dir,
    }
    for key, path in app_paths.items():
        os.environ[key] = str(path.resolve())
    return data_dir


def _process_is_running(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if os.name == "nt":
        process_query_limited_information = 0x1000
        still_active = 259
        error_invalid_parameter = 87
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        )
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        ctypes.set_last_error(0)
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return ctypes.get_last_error() != error_invalid_parameter
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _report_pytest_cleanup(
    stage: str, *, error: OSError | None = None, path: Path | None = None,
) -> None:
    """Opt-in child-process diagnostics without filesystem paths or error messages."""
    if os.environ.get("ALBUM_HAVEN_PYTEST_CLEANUP_DIAGNOSTICS") != "1":
        return
    payload = {"stage": stage, "pid": os.getpid()}
    if path is not None:
        match = _PYTEST_BASETEMP_PATTERN.fullmatch(path.name)
        payload["root_relation"] = (
            "unrecognized" if match is None else
            "self" if int(match.group("pid")) == os.getpid() else "other"
        )
    if error is not None:
        payload.update(error_type=type(error).__name__, errno=error.errno,
                       winerror=getattr(error, "winerror", None))
    print("PYTEST_HARNESS_CLEANUP=" + json.dumps(payload, sort_keys=True), file=sys.stderr)


def _owned_generated_pytest_root(path: Path) -> dict[str, object] | None:
    match = _PYTEST_BASETEMP_PATTERN.fullmatch(path.name)
    if match is None:
        _report_pytest_cleanup("owner-name-rejected", path=path)
        return None
    if path.is_symlink():
        _report_pytest_cleanup("owner-symlink-rejected", path=path)
        return None
    if not _same_path(path.parent.resolve(), _workspace_pytest_temp_root()):
        _report_pytest_cleanup("owner-parent-rejected", path=path)
        return None
    try:
        payload = json.loads((path / _PYTEST_BASETEMP_OWNER_FILE).read_text(encoding="utf-8"))
    except OSError as error:
        _report_pytest_cleanup("owner-read-failed", error=error, path=path)
        return None
    except (ValueError, TypeError):
        _report_pytest_cleanup("owner-invalid-json", path=path)
        return None
    if not isinstance(payload, dict):
        _report_pytest_cleanup("owner-payload-type-rejected", path=path)
        return None
    if payload.get("kind") != "album-haven-pytest-basetemp":
        _report_pytest_cleanup("owner-kind-rejected", path=path)
        return None
    if payload.get("pid") != int(match.group("pid")):
        _report_pytest_cleanup("owner-pid-rejected", path=path)
        return None
    if payload.get("token") != match.group("token"):
        _report_pytest_cleanup("owner-token-rejected", path=path)
        return None
    return payload


def _preserve_pytest_owner_after_partial_removal(
    path: Path,
    owner: dict[str, object],
    directory_identity: tuple[int, int],
) -> bool:
    """Keep a failed deletion recoverable without claiming a replacement root."""
    try:
        stat = path.stat()
        if not stat.st_ino:
            _report_pytest_cleanup("restoration-inode-unavailable", path=path)
            return False
        if path.is_symlink():
            _report_pytest_cleanup("restoration-symlink-rejected", path=path)
            return False
        if (stat.st_dev, stat.st_ino) != directory_identity:
            _report_pytest_cleanup("restoration-identity-rejected", path=path)
            return False
        marker = path / _PYTEST_BASETEMP_OWNER_FILE
        try:
            with marker.open("x", encoding="utf-8") as stream:
                json.dump(owner, stream, sort_keys=True)
        except FileExistsError:
            # Never replace a marker written by another owner.
            return _owned_generated_pytest_root(path) == owner
    except OSError as error:
        _report_pytest_cleanup("owner-restoration-failed", error=error, path=path)
        return False
    return True


def _remove_owned_generated_pytest_root(path: Path, *, expected_owner: tuple[int, str] | None = None) -> bool:
    owner = _owned_generated_pytest_root(path)
    if owner is None:
        return False
    owner_identity = (int(owner["pid"]), str(owner["token"]))
    if expected_owner is not None:
        if owner_identity != expected_owner:
            _report_pytest_cleanup("expected-owner-rejected", path=path)
            return False
    elif _process_is_running(owner_identity[0]):
        _report_pytest_cleanup("stale-owner-live", path=path)
        return False
    try:
        stat = path.stat()
    except OSError as error:
        _report_pytest_cleanup("initial-stat-failed", error=error, path=path)
        return False
    directory_identity = (stat.st_dev, stat.st_ino)
    for attempt in range(_PYTEST_ROOT_REMOVAL_ATTEMPTS):
        try:
            current = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            _report_pytest_cleanup("root-already-absent", path=path)
            return True
        except OSError as error:
            _report_pytest_cleanup("retry-stat-failed", error=error, path=path)
            return False
        if path.is_symlink():
            _report_pytest_cleanup("revalidation-symlink-rejected", path=path)
            return False
        if (current.st_dev, current.st_ino) != directory_identity:
            _report_pytest_cleanup("revalidation-identity-rejected", path=path)
            return False
        if _owned_generated_pytest_root(path) != owner:
            _report_pytest_cleanup("owner-revalidation-rejected", path=path)
            return False
        try:
            shutil.rmtree(path)
        except OSError as error:
            _report_pytest_cleanup("remove-failed", error=error, path=path)
            if not path.exists():
                return True
            # rmtree can remove our marker before an open Windows log blocks the
            # rest. Preserve ownership so final teardown can retry after closure.
            if not _preserve_pytest_owner_after_partial_removal(path, owner, directory_identity):
                _report_pytest_cleanup("owner-restoration-rejected", path=path)
                return False
            if attempt + 1 == _PYTEST_ROOT_REMOVAL_ATTEMPTS:
                _report_pytest_cleanup("remove-attempts-exhausted", path=path)
                return False
        if not path.exists():
            _report_pytest_cleanup("removed", path=path)
            return True
        time.sleep(0.05 * (2**attempt))
    _report_pytest_cleanup("remove-root-survived", path=path)
    return False


def _cleanup_stale_generated_pytest_roots() -> None:
    _report_pytest_cleanup("phase-stale-start")
    workspace_temp = _workspace_pytest_temp_root()
    if not workspace_temp.is_dir():
        _report_pytest_cleanup("stale-workspace-unavailable")
        return
    candidates: list[tuple[float, Path]] = []
    inspected_candidate_count = 0
    for path in workspace_temp.iterdir():
        if _PYTEST_BASETEMP_PATTERN.fullmatch(path.name) is None:
            continue
        inspected_candidate_count += 1
        if inspected_candidate_count > _MAX_PYTEST_ROOTS_INSPECTED_PER_SESSION:
            _report_pytest_cleanup("stale-inspection-limit")
            break
        try:
            if path.is_symlink():
                _report_pytest_cleanup("stale-symlink-rejected", path=path)
                continue
            if not path.is_dir():
                _report_pytest_cleanup("stale-not-directory", path=path)
                continue
            candidates.append((path.stat().st_mtime, path))
        except OSError as error:
            _report_pytest_cleanup("stale-inspection-failed", error=error, path=path)
            continue
    removed_count = 0
    for _modified_at, path in sorted(candidates):
        if _remove_owned_generated_pytest_root(path):
            removed_count += 1
        if removed_count >= _MAX_STALE_PYTEST_ROOTS_PER_SESSION:
            _report_pytest_cleanup("stale-removal-limit")
            break
    _report_pytest_cleanup("phase-stale-end")


def _activate_pytest_session_temp(config: pytest.Config) -> Path:
    base_temp = config._tmp_path_factory.getbasetemp()
    session_temp = (base_temp / "session-temp").resolve()
    session_temp.mkdir(parents=True, exist_ok=True)
    for key in ("TMP", "TEMP", "TMPDIR"):
        os.environ[key] = str(session_temp)
    tempfile.tempdir = str(session_temp)
    config._album_haven_session_temp = session_temp
    return session_temp


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    slow_test_report.begin(item.nodeid)
    try:
        yield
    finally:
        slow_test_report.end()


def pytest_configure(config: pytest.Config) -> None:
    slow_test_report.start(os.dup(sys.stderr.fileno()))
    config.addinivalue_line(
        "markers",
        "lastfm_loopback_transport(provider_fixture): allow the named fixture-owned loopback Last.fm provider only",
    )
    config.addinivalue_line(
        "markers",
        "isolated_app_database(database_fixture): allow the named fixture-owned isolated Postgres database only",
    )
    config.addinivalue_line(
        "markers",
        "real_media_write_reservations: reserve media writes in the configured Postgres, not in this process",
    )
    explicit_basetemp = config.option.basetemp is not None
    generated_token = None
    if not explicit_basetemp:
        generated_token = uuid.uuid4().hex[:8]
        config.option.basetemp = str(
            (_workspace_pytest_temp_root() / f"pytest-{os.getpid()}-{generated_token}").resolve()
        )
    config._album_haven_generated_basetemp = not explicit_basetemp
    config._album_haven_generated_basetemp_token = generated_token
    if not explicit_basetemp:
        # Config cleanup is LIFO: later resource owners close their handles first.
        # Capture our identity now; pytest can remove _tmp_path_factory before
        # this final callback runs. The removal helper still revalidates ownership.
        generated_root = Path(config.option.basetemp).resolve()
        owner_identity = (os.getpid(), generated_token)

        def cleanup_generated_root() -> None:
            _report_pytest_cleanup("phase-config-cleanup-start", path=generated_root)
            _remove_owned_generated_pytest_root(generated_root, expected_owner=owner_identity)
            _report_pytest_cleanup("phase-config-cleanup-end", path=generated_root)

        config.add_cleanup(cleanup_generated_root)
    config._album_haven_test_appdata = _activate_pytest_app_paths(
        Path(config.option.basetemp).resolve()
    )


def pytest_collection_finish(session: pytest.Session) -> None:
    # Each pytest process holds about 525,000 objects after collection (imports and the collected
    # tests), and every full garbage collection rescanned them all. On a three-worker CI shard those
    # passes paused a worker for up to 1.5 s, about 2.9 s within one 3 s window, inside tests with
    # tight time budgets (test_automatic_http_request_uses_remaining_budget failed so in run
    # 49631361673). Freezing them once moves them out of every later collection: on shard 8/8 the
    # longest pause fell to 0.7 s and the time spent paused in tests by about two thirds
    # (run 49664735671). Nothing collected later is frozen, so test data is still collected.
    gc.collect()
    gc.freeze()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    from tests.py import pytest_shards

    selection = os.environ.get(pytest_shards.SHARD_ENV, "").strip()
    if not selection:
        return
    try:
        index, count = pytest_shards.parse_shard(selection)
    except ValueError as error:
        raise pytest.UsageError(str(error)) from None
    weights = pytest_shards.load_weights()
    units = {item: pytest_shards.shard_unit(item.nodeid, weights) for item in items}
    owners = pytest_shards.shard_owners(units.values(), weights, count)
    deselected = [item for item in items if owners[units[item]] != index]
    config.hook.pytest_deselected(items=deselected)
    items[:] = [item for item in items if owners[units[item]] == index]
    workers = int(getattr(config, "workerinput", {}).get("workercount", 1))
    order = pytest_shards.worker_order([units[item] for item in items], weights, workers)
    items[:] = [items[position] for position in order]


@pytest.hookimpl(trylast=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    _cleanup_stale_generated_pytest_roots()
    base_temp = config._tmp_path_factory.getbasetemp()
    if config._album_haven_generated_basetemp:
        token = str(config._album_haven_generated_basetemp_token)
        owner_payload = {
            "kind": "album-haven-pytest-basetemp",
            "pid": os.getpid(),
            "token": token,
        }
        (base_temp / _PYTEST_BASETEMP_OWNER_FILE).write_text(
            json.dumps(owner_payload, sort_keys=True),
            encoding="utf-8",
        )
    _activate_pytest_session_temp(config)


def _cleanup_generated_pytest_root(config: pytest.Config) -> None:
    if not getattr(config, "_album_haven_generated_basetemp", False):
        _report_pytest_cleanup("cleanup-not-generated")
        return
    factory = getattr(config, "_tmp_path_factory", None)
    base_temp = getattr(factory, "_basetemp", None)
    token = getattr(config, "_album_haven_generated_basetemp_token", None)
    if base_temp is None:
        _report_pytest_cleanup("cleanup-basetemp-unavailable")
        return
    if not isinstance(token, str):
        _report_pytest_cleanup("cleanup-token-unavailable", path=base_temp)
        return
    _remove_owned_generated_pytest_root(base_temp, expected_owner=(os.getpid(), token))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    _report_pytest_cleanup("phase-sessionfinish-start")
    xdist_workers.merge_worker_evidence()
    _cleanup_generated_pytest_root(session.config)
    _report_pytest_cleanup("phase-sessionfinish-end")


def pytest_terminal_summary(terminalreporter) -> None:
    terminalreporter.write_line(f"ZZ statements that patched the gallery with both functions: {_NOTED['patches']}; differences: {_NOTED['differences']}")
    """How the shared migrated baseline served this run: resets that only emptied rows, and replays by reason."""
    isolated_postgres = sys.modules.get("tests.e2e.support.isolatedPostgres")
    resets = getattr(isolated_postgres, "BASELINE_RESETS", None)
    if resets:
        terminalreporter.write_line(
            "isolated Postgres baseline resets: " + ", ".join(f"{name} {count}" for name, count in sorted(resets.items()))
        )


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    _report_pytest_cleanup("phase-unconfigure-start")
    _cleanup_generated_pytest_root(config)
    _report_pytest_cleanup("phase-unconfigure-end")


def _request_url(value: object) -> str:
    return str(getattr(value, "full_url", value) or "").strip()


def _fixture_provider_api_root(provider: object) -> str:
    if isinstance(provider, Mapping):
        api_root = provider.get("api_root")
    else:
        api_root = getattr(provider, "api_root", None)
    return str(api_root or "").strip()


def _fixture_value(provider: object, key: str) -> str:
    if isinstance(provider, Mapping):
        value = provider.get(key)
    else:
        value = getattr(provider, key, None)
    return str(value or "").strip()


def _validated_loopback_lastfm_root(provider: object) -> str:
    api_root = _fixture_provider_api_root(provider)
    parsed = urlparse(api_root)
    hostname = str(parsed.hostname or "").strip().lower()
    try:
        is_loopback = ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        is_loopback = hostname == "localhost"
    if parsed.scheme not in {"http", "https"} or not is_loopback or parsed.port is None:
        raise pytest.UsageError(
            "Last.fm transport opt-in requires a fixture-owned http(s) loopback URL with an explicit port."
        )
    return api_root


def _same_lastfm_endpoint(candidate_url: str, allowed_root: str) -> bool:
    candidate = urlparse(candidate_url)
    allowed = urlparse(allowed_root)
    return (
        candidate.scheme == allowed.scheme
        and candidate.hostname == allowed.hostname
        and candidate.port == allowed.port
        and candidate.path.rstrip("/") == allowed.path.rstrip("/")
    )


def _validated_isolated_database_url(database_fixture: object) -> str:
    database_url = _fixture_value(database_fixture, "database_url")
    if isinstance(database_fixture, Mapping):
        safety_token = database_fixture.get("pytest_isolated_database_safety_token")
    else:
        safety_token = getattr(database_fixture, "pytest_isolated_database_safety_token", None)
    if safety_token is not _ISOLATED_DATABASE_SAFETY_TOKEN:
        raise pytest.UsageError(
            "Database opt-in requires the fixture-owned pytest isolated-database safety token."
        )
    parsed = urlparse(database_url)
    hostname = str(parsed.hostname or "").strip().lower()
    try:
        is_loopback = ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        is_loopback = hostname == "localhost"
    database_name = parsed.path.strip("/").lower()
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or not is_loopback
        or not database_name
        or not any(pattern.fullmatch(database_name) for pattern in _ISOLATED_DATABASE_NAME_PATTERNS)
    ):
        raise pytest.UsageError(
            "Database opt-in requires a fixture-owned loopback Postgres URL whose database name matches "
            "a repo-managed isolated identity (album_haven_*_e2e or pytest_*)."
        )
    return database_url


def _set_runtime_config_values(config_carrier: object, values: Mapping[str, object]) -> None:
    if isinstance(config_carrier, dict):
        config_carrier.update(values)
        return
    for key, value in values.items():
        setattr(config_carrier, key, value)


def _entrypoint_runtime_config() -> dict[str, object] | None:
    entrypoint_module = sys.modules.get("app")
    entrypoint_app = getattr(entrypoint_module, "app", None) if entrypoint_module is not None else None
    state = getattr(entrypoint_app, "state", None)
    runtime_config = getattr(state, "config", None)
    return runtime_config if isinstance(runtime_config, dict) else None


def _assert_safe_runtime_config(config_carrier: object) -> None:
    for key, expected in _SAFE_RUNTIME_CONFIG.items():
        actual = config_carrier.get(key) if isinstance(config_carrier, dict) else getattr(config_carrier, key, None)
        if actual != expected:
            raise AssertionError(f"Pytest runtime safety expected {key}={expected!r}, got {actual!r}.")


# Application modules that cannot be imported in a test process, each with its reason. None today.
_APP_MODULES_NOT_IMPORTED_FIRST: dict[str, str] = {}


@pytest.fixture(scope="session", autouse=True)
def _import_every_app_module_first():
    """Imports every music_app module before the first test.

    A module that binds a function by name at import (``from x import name``) keeps what the name held then. If
    its first import happens while a test has that function replaced, it keeps the replacement after monkeypatch
    is undone, and later tests call it (run 51551783736). With every module imported here, no first import
    happens under a patch. A module that fails to import fails the session: add it to the list above with its
    reason, never catch the error here. tests/py/test_app_modules_preimported.py holds this.
    """
    import importlib
    import pkgutil

    import music_app

    for module in pkgutil.walk_packages(music_app.__path__, "music_app."):
        if module.name not in _APP_MODULES_NOT_IMPORTED_FIRST:
            importlib.import_module(module.name)


@pytest.fixture(autouse=True)
def _restore_dropped_isolated_database_after_each_test():
    """A test that dropped the isolated database's schemas (a migration test) leaves its prepared baseline
    behind, so no later test depends on the order tests run in. Defined first, it ends last."""
    yield
    isolated_postgres = sys.modules.get("tests.e2e.support.isolatedPostgres")
    if isolated_postgres is not None:
        isolated_postgres.restore_dropped_baselines()


@pytest.fixture(autouse=True)
def _never_the_real_recycle_bin(monkeypatch: pytest.MonkeyPatch):
    """The one call that puts a file in the Recycle Bin of the computer the tests run on fails in every test."""
    from music_app.services.recycle_bin import WindowsBin

    def refused(_windows, _path):
        raise AssertionError("a test reached the real Recycle Bin")

    monkeypatch.setattr(WindowsBin, "move", refused)


@pytest.fixture(autouse=True)
def _close_asgi_request_loop_after_each_test():
    """A test's ASGI requests share one server-like loop; it ends with the test."""
    yield
    asgi_testing = sys.modules.get("tests.py.asgi_testing")
    if asgi_testing is not None:
        asgi_testing.close_server_loop()


@pytest.fixture(autouse=True)
def _settle_primary_cover_searches_after_each_test(monkeypatch: pytest.MonkeyPatch):
    """A primary cover search returns on the first acceptable answer and leaves the slower providers'
    searches running on the shared executor (cover_refresh_provider._PRIMARY_PROVIDER_EXECUTOR). A test's
    leftover searches end with it, so their file work is never counted in a later test's bounded contract."""
    provider = sys.modules.get("music_app.services.cover_refresh_provider")
    if provider is None:
        yield
        return
    executor = provider._PRIMARY_PROVIDER_EXECUTOR
    submitted = []
    submit = executor.submit

    def tracked_submit(*args, **kwargs):
        future = submit(*args, **kwargs)
        submitted.append(future)
        return future

    monkeypatch.setattr(executor, "submit", tracked_submit)
    yield
    from concurrent.futures import wait

    _done, still_running = wait(submitted, timeout=30)
    if still_running:
        raise AssertionError(f"{len(still_running)} primary cover search(es) outlived their test by 30 s")


@pytest.fixture(autouse=True)
def _close_connection_pools_after_each_test():
    """A test's Postgres pools end with it. A warm pool keeps a minimum of connections, so its worker
    threads would otherwise reconnect during a later test, even one that refuses every connection."""
    yield
    postgres_connections = sys.modules.get("music_app.services.postgres_connections")
    if postgres_connections is not None:
        postgres_connections.close_pools()


_PREWARM_SETTLE_SECONDS = 30


@pytest.fixture(autouse=True)
def _settle_utility_prewarms_around_each_test(monkeypatch: pytest.MonkeyPatch):
    """A request or write queues a utility prewarm (the loose-tracks drain) on one shared worker. A test
    neither inherits an earlier test's prewarm nor leaves its own running: a leftover drain holds
    loose_track_store._PREPARE_LOCK, so a later test's drain skips its work (PR #349, case 2)."""
    from concurrent.futures import TimeoutError as FutureTimeout, wait

    from music_app.services.library_browse_postgres import (
        _UTILITY_PROJECTION_PREWARM_EXECUTOR as executor, _UTILITY_PROJECTION_PREWARM_INFLIGHT as inflight,
    )

    try:
        # One worker runs the queue in order: this no-op ends after every job queued before the test.
        executor.submit(lambda: None).result(timeout=_PREWARM_SETTLE_SECONDS)
    except RuntimeError:
        pass  # Shut down by an earlier test's app: it takes no new work.
    except FutureTimeout:
        raise AssertionError(
            f"A utility prewarm queued before this test ({sorted(kind for _url, kind in inflight)}) still ran "
            f"after {_PREWARM_SETTLE_SECONDS} s"
        ) from None
    submitted = {}
    submit = executor.submit

    def tracked_submit(fn, *args, **kwargs):
        future = submit(fn, *args, **kwargs)
        submitted[future] = f"{getattr(fn, '__name__', fn)}({args[0] if args else ''})"
        return future

    monkeypatch.setattr(executor, "submit", tracked_submit)
    yield
    # A job may queue its own replay before it ends, so wait until no tracked job is left running.
    while still_running := [future for future in submitted if not future.done()]:
        _done, late = wait(still_running, timeout=_PREWARM_SETTLE_SECONDS)
        if late:
            raise AssertionError(
                f"Utility prewarm {sorted(submitted[future] for future in late)} outlived its test by "
                f"{_PREWARM_SETTLE_SECONDS} s"
            )


@pytest.fixture(autouse=True)
def _a_refused_start_fails_its_test(monkeypatch: pytest.MonkeyPatch):
    """The startup gate still refuses. In process it fails that test, with the reason, where
    the real exit would end the whole pytest run; subprocess tests cover the real exit."""
    import music_app

    def refused(_logger, refusal):
        raise AssertionError(f"The app refused to start in process: {refusal}")

    monkeypatch.setattr(music_app, "_exit_refusing", refused)


@pytest.fixture(autouse=True)
def _unpaced_cover_provider_requests(monkeypatch: pytest.MonkeyPatch):
    """Fixture providers answer instantly; the pacing test switches pacing back on."""
    from music_app.services import cover_provider_http

    monkeypatch.setattr(cover_provider_http, "_SERVICE_REQUEST_INTERVAL_SECONDS", {})
    monkeypatch.setattr(cover_provider_http, "_SERVICE_NEXT_ALLOWED_AT", {})


@pytest.fixture(autouse=True)
def _no_worker_library_outlives_its_test(monkeypatch: pytest.MonkeyPatch):
    """A scan or cover job handler starts the worker's cover announcer, a thread that keeps a database connection
    and retries a lost one. Left running, it logs its retries into whichever test runs next (PR Gates
    51556371762, Python 4/8). The worker's library state is this process's too, so it ends with the test.

    ``monkeypatch`` is unused but required: taking it sets it up first, so this teardown runs before its undo.
    Tests patch ``_ANNOUNCER`` to None; an undo that ran first would put None back over a running announcer,
    and nothing would stop it."""
    import sys

    try:
        yield
    finally:
        worker_library = sys.modules.get("music_app.services.worker_library")
        if worker_library is not None:
            with worker_library._LOCK:
                announcer, worker_library._ANNOUNCER, worker_library._STATE = worker_library._ANNOUNCER, None, None
            if announcer is not None:
                announcer.stop()


@pytest.fixture(autouse=True)
def _reset_transient_log_history_between_tests():
    from music_app.services import log_history

    reset = getattr(log_history, "_reset_log_history_for_tests", None)
    if callable(reset):
        reset()
    try:
        yield
    finally:
        if callable(reset):
            reset()


@pytest.fixture(autouse=True)
def _block_owner_runtime_and_lastfm_outbound_by_default(monkeypatch: pytest.MonkeyPatch):
    for key, value in _SAFE_PYTEST_ENV.items():
        monkeypatch.setenv(key, value)

    import config as app_config

    for key, value in _SAFE_RUNTIME_CONFIG.items():
        monkeypatch.setattr(app_config.Config, key, value, raising=False)
    entrypoint_config = _entrypoint_runtime_config()
    if entrypoint_config is not None:
        _set_runtime_config_values(entrypoint_config, _SAFE_RUNTIME_CONFIG)
    _assert_safe_runtime_config(app_config.Config)
    if entrypoint_config is not None:
        _assert_safe_runtime_config(entrypoint_config)

    from music_app.services import lastfm

    real_post_lastfm = lastfm._post_lastfm

    def blocked_urlopen(request_value: object, *_args: object, **_kwargs: object):
        raise AssertionError(
            "Outbound Last.fm HTTP is blocked in pytest by default: "
            f"{_request_url(request_value) or '<unknown URL>'}. "
            "Use the explicit fixture-owned loopback transport opt-in for transport coverage."
        )

    def blocked_post_lastfm(_config: dict[str, object], method: str, _params: dict[str, object]):
        raise AssertionError(
            "Outbound Last.fm production transport is blocked in pytest by default: "
            f"method={method}. Use the explicit fixture-owned loopback transport opt-in."
        )

    def blocked_public_connection(address: object, *_args: object, **_kwargs: object):
        raise AssertionError(f"Outbound HTTP is blocked in pytest: {address}.")

    from music_app.services import kept_connections, public_http

    monkeypatch.setattr(public_http, "_connect", blocked_public_connection)
    monkeypatch.setattr(kept_connections, "_connect", blocked_public_connection)
    monkeypatch.setattr(urllib.request, "urlopen", blocked_urlopen)
    monkeypatch.setattr(lastfm, "urlopen", blocked_urlopen)
    monkeypatch.setattr(lastfm, "_post_lastfm", blocked_post_lastfm)
    return {"real_post_lastfm": real_post_lastfm}


@pytest.fixture
def allow_lastfm_loopback_transport(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    _block_owner_runtime_and_lastfm_outbound_by_default,
) -> str:
    marker = request.node.get_closest_marker("lastfm_loopback_transport")
    provider_fixture_name = str(marker.kwargs.get("provider_fixture") if marker else "").strip()
    if not provider_fixture_name:
        raise pytest.UsageError(
            "allow_lastfm_loopback_transport requires "
            "@pytest.mark.lastfm_loopback_transport(provider_fixture='fixture_name')."
        )
    provider = request.getfixturevalue(provider_fixture_name)
    api_root = _validated_loopback_lastfm_root(provider)
    api_key = _fixture_value(provider, "api_key")
    api_secret = _fixture_value(provider, "api_secret")
    if not api_key or not api_secret:
        raise pytest.UsageError("The fixture-owned Last.fm provider must supply non-empty fake api_key and api_secret values.")

    safe_provider_config = {
        "LASTFM_API_ENABLED": True,
        "LASTFM_API_KEY": api_key,
        "LASTFM_API_SECRET": api_secret,
        "LASTFM_API_ROOT": api_root,
    }
    for key, value in safe_provider_config.items():
        monkeypatch.setenv(key, str(value).lower() if isinstance(value, bool) else str(value))

    import config as app_config

    for key, value in safe_provider_config.items():
        monkeypatch.setattr(app_config.Config, key, value, raising=False)
    entrypoint_config = _entrypoint_runtime_config()
    if entrypoint_config is not None:
        _set_runtime_config_values(entrypoint_config, safe_provider_config)

    from music_app.services import lastfm

    def loopback_only_urlopen(request_value: object, *args: object, **kwargs: object):
        candidate_url = _request_url(request_value)
        if not _same_lastfm_endpoint(candidate_url, api_root):
            raise AssertionError(
                "Last.fm transport opt-in only permits the fixture-owned endpoint "
                f"{api_root}; received {candidate_url or '<unknown URL>'}."
            )
        return _REAL_URLLIB_URLOPEN(request_value, *args, **kwargs)

    monkeypatch.setattr(lastfm, "urlopen", loopback_only_urlopen)
    monkeypatch.setattr(
        lastfm,
        "_post_lastfm",
        _block_owner_runtime_and_lastfm_outbound_by_default["real_post_lastfm"],
    )
    return api_root


@pytest.fixture
def isolated_database_safety_token() -> object:
    return _ISOLATED_DATABASE_SAFETY_TOKEN


@pytest.fixture
def allow_isolated_app_database(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    marker = request.node.get_closest_marker("isolated_app_database")
    database_fixture_name = str(marker.kwargs.get("database_fixture") if marker else "").strip()
    if not database_fixture_name:
        raise pytest.UsageError(
            "allow_isolated_app_database requires "
            "@pytest.mark.isolated_app_database(database_fixture='fixture_name')."
        )
    database_fixture = request.getfixturevalue(database_fixture_name)
    database_url = _validated_isolated_database_url(database_fixture)
    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", database_url)

    import config as app_config

    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", database_url)
    entrypoint_config = _entrypoint_runtime_config()
    if entrypoint_config is not None:
        entrypoint_config["ALBUM_HAVEN_APP_DATABASE_URL"] = database_url
    return database_url


@pytest.fixture
def asgi_app(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from tests.py.asgi_testing import create_test_asgi_app

    app = create_test_asgi_app(tmp_path, monkeypatch)
    if "app" in request.fixturenames:
        legacy_app = request.getfixturevalue("app")
        app.state.config = legacy_app.config
        app.state.library_state = legacy_app.library_state
        app.state.logger = legacy_app.logger
    return app


@pytest.fixture
def asgi_request():
    from tests.py.asgi_testing import run_asgi_request

    return run_asgi_request


@pytest.fixture
def unreachable_postgres_pool(monkeypatch: pytest.MonkeyPatch):
    """Every pool checkout fails at once, as `psycopg.connect` does against a missing database.

    A real pool fails only once the driver's attempt has failed, which takes seconds against a
    closed port on Windows and breaks tests that time their own threads in seconds.
    """
    import psycopg

    from music_app.services import postgres_connections

    class _UnreachableCheckout:
        def __enter__(self):
            raise psycopg.OperationalError("test database is deliberately unreachable")

        def __exit__(self, *_args):
            return False

    class _UnreachablePool:
        min_size = 0

        def __init__(self, **options):
            self.max_size = options.get("max_size")

        def connection(self, timeout=None):
            return _UnreachableCheckout()

        def close(self):
            pass

    postgres_connections.close_pools()
    monkeypatch.setattr(postgres_connections, "ConnectionPool", _UnreachablePool)
    yield
    postgres_connections.close_pools()


@pytest.fixture(autouse=True)
def in_process_media_write_reservations(request, monkeypatch):
    """Media writes reserve in this process unless a test is marked `real_media_write_reservations`: most configs
    name a placeholder database (design 2026-12-08, step 3). Each test gets its own queue."""
    if request.node.get_closest_marker("real_media_write_reservations"):
        return None
    from music_app.services import save_tasks
    from tests.py.media_write_reservation_fakes import InProcessMediaWriteReservations

    reservations = InProcessMediaWriteReservations()
    monkeypatch.setattr(save_tasks, "_media_writes", lambda: reservations)
    return reservations


@pytest.fixture
def whole_alias_maps_bridge(monkeypatch):
    """For unit fakes written before requests read aliases by key (owner, 12-04): such a fake hands a request the
    whole alias maps, through ``_load_relation_alias_maps`` or by answering ``_relation_alias_maps_sql()``. Whole
    maps answer every name a keyed read would. Live tests of the keyed reads do not use this."""
    from music_app.services import library_browse_postgres as browse

    def whole_from_sql(connection, query=""):
        cursor = connection.execute(browse._relation_alias_maps_sql())
        rows = [cursor.fetchone()] if callable(getattr(cursor, "fetchone", None)) else list(cursor.fetchall())
        row = browse._row_mapping(rows[0]) if rows and rows[0] is not None else {}
        return {
            "alias_to_canonical": browse._row_json_mapping(row.get("alias_to_canonical")),
            "canonical_to_aliases": browse._row_json_mapping(row.get("canonical_to_aliases")),
        }

    monkeypatch.setattr(browse, "load_keyed_alias_maps", whole_from_sql)
    original_loader = browse.PostgresLibraryBrowseRepository._load_relation_alias_maps

    def keyed(self, query="", *, connection=None):
        # A fake that patches the repository's loader hands the maps through it; otherwise it answers the alias
        # SQL on the request's own connection.
        patched = "_load_relation_alias_maps" in vars(self) or (
            browse.PostgresLibraryBrowseRepository._load_relation_alias_maps is not original_loader
        )
        if patched or connection is None:
            return self._load_relation_alias_maps(connection=connection)
        return whole_from_sql(connection)

    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "_load_keyed_alias_maps", keyed)


# ---- A check of a throwaway branch, never merged: the app puts a refused publication off, so a difference between the
# two patches (migration 9985) is noted here as well, where no savepoint hides it.
def _note_patches():
    import psycopg

    noted = {"patches": 0, "differences": []}
    make_error, execute = psycopg.errors.error_from_result, psycopg.Cursor.execute

    def error_from_result(*args, **kwargs):
        error = make_error(*args, **kwargs)
        if "ZZ the two patches differ" in str(error):
            noted["differences"].append(str(error)[:1500])
        return error

    def counted(self, query, *args, **kwargs):
        result = execute(self, query, *args, **kwargs)
        noted["patches"] += "patch_gallery_membership(" in str(query)
        return result

    psycopg.errors.error_from_result = error_from_result
    psycopg.Cursor.execute = counted
    return noted


_NOTED = _note_patches()


@pytest.fixture(autouse=True)
def _patches_are_alike():
    yield
    assert not _NOTED["differences"], _NOTED["differences"]
