"""Static inventory of backend interaction entrypoints and reachable hazards.

Discovery proves coverage, not boundedness. Entrypoints are routes, background
owners found by name, and every thread or executor target. Direct filesystem
enumeration in an interactive entrypoint is rejected outright; filesystem/media
work reached through helpers is reported so the registry can demand a runtime
contract; any interactive path that reaches a registered library-scale
operation, or walks or copies a registered library-state collection, is
rejected at any depth, as is work a registry entry forbids
itself (`forbiddenWork`: named operations a scoped save must not reach, or
`library-state-scan`, any walk or copy of the whole library state); an
`async def` route, websocket or
middleware whose event-loop call chain reaches blocking I/O is rejected
(BI-08); a database connection opened per loop item is rejected in an
interactive path and needs a contract elsewhere (BI-05); a new database
connection opened anywhere a route, middleware, poller, scheduler or watcher
reaches, instead of a lease from the shared pool, is rejected (BI-15); a load of the whole relation
alias map (every alias of the library) anywhere a route or middleware reaches is rejected (BI-18): a
request reads the aliases of the names it shows by key; and filesystem, media
or database work done per item of a loop over the whole library state
(`library-state-scan-io`, BI-04) is reported at the loop, which the validator
rejects in any background entry narrower than background-batch. One rule is not
about reachability: a structured file store (a JSON, YAML, TOML, CSV, pickle,
shelve, dbm, marshal or SQLite file the app keeps its data in) is rejected in
every runtime module, module level included (`STRUCTURED_FILE_STORE_RULE`). So is a planner fence
around a set that is then joined: an `offset 0` subquery joined to another relation by anything but a
lateral (`FENCED_SET_JOIN_RULE`).

Background work out of the server process (design slice 1, owner 2026-12-09): the background runner's own
threads in `music_app/worker` are `worker:lane` entrypoints, and every handler registered with `JobKind(...)`
is a `worker:job` entrypoint. A route or middleware only enqueues a job; one that reaches a job handler is
rejected (`JOB_HANDLER_RULE`).

Calls are followed through local function aliases, sibling closures, lambdas
and functions a callee runs through its parameter, and a local guard
lambda (`run_guard or (lambda action: action())`). Library-state evidence
reaches closures and `**kwargs` forwarding, and a collection parameter counts
only where the followed call passes a collection for it.

The traversal is exhaustive: every (function, looped) pair reachable from an
entrypoint is analyzed once, so no call chain is left unexamined and no depth
limit is needed.
"""

from __future__ import annotations

import argparse
import ast
import json
import logging
import re
import sys
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

SCAN_ROOT = "music_app"
# The background runner's package: its threads are lanes, and `JobKind(kind, lane, handler)` registers a job.
WORKER_PACKAGE = "music_app/worker/"
JOB_KIND_CONSTRUCTOR = "JobKind"
JOB_HANDLER_RULE = "BI-19"
ENTRYPOINT_ROOTS = ("music_app/routes", "music_app/services")
# The app factory installs middleware and routes as closures.
DECORATED_ENTRYPOINT_ROOTS = (*ENTRYPOINT_ROOTS, "music_app/__init__.py")
ROUTE_METHODS = {"get", "post", "put", "patch", "delete"}
BACKGROUND_TERMS = (
    ("watch", "watcher"),
    ("poll", "poller"),
    ("schedule", "scheduler"),
    ("reconcil", "reconciler"),
    ("refresh", "refresh"),
    ("publish", "publisher"),
)
ENUMERATION_CALLS = {
    ("os", "walk"): "os.walk",
    ("os", "scandir"): "os.scandir",
    ("os", "listdir"): "os.listdir",
    ("glob", "glob"): "glob.glob",
    ("glob", "iglob"): "glob.iglob",
}
ENUMERATION_METHODS = {"rglob": "Path.rglob", "glob": "Path.glob", "iterdir": "Path.iterdir"}
PROBE_METHODS = {
    "stat": "Path.stat",
    "lstat": "Path.stat",
    "read_bytes": "Path.read_bytes",
    "read_text": "Path.read_text",
    "exists": "Path.exists",
    "is_dir": "Path.is_dir",
    "is_file": "Path.is_file",
    "open": "Path.open",
}
# `os.path` functions that ask the filesystem (`realpath` follows links).
OS_PATH_PROBES = frozenset({
    "exists", "lexists", "isfile", "isdir", "islink", "getmtime", "getctime", "getatime", "getsize",
    "realpath", "samefile",
})
# `resolve` is a common app method name, so it counts as `Path.resolve` only
# on a receiver that is evidently a path: a path constructor or a path-valued
# expression, or with the path-only `strict` keyword.
PATH_CONSTRUCTORS = frozenset({"Path", "PurePath", "PosixPath", "WindowsPath"})
PATH_VALUED_METHODS = frozenset({"joinpath", "with_name", "with_suffix", "with_stem", "expanduser", "absolute"})
MEDIA_CALLS = {"MutagenFile": "mutagen.File"}
# Blocking families on the ASGI event loop (BI-08), by import-qualified name.
DATABASE_CONNECTS = frozenset({
    "psycopg.connect", "psycopg.Connection.connect", "psycopg2.connect", "psycopg_pool.ConnectionPool",
})
BLOCKING_CALLS = {
    **{name: "database" for name in DATABASE_CONNECTS},
    **{f"subprocess.{name}": "subprocess" for name in ("run", "Popen", "call", "check_call", "check_output")},
    "time.sleep": "sleep",
    "urllib.request.urlopen": "http",
    "music_app.services.public_http.open_public_url": "http",
    "music_app.services.kept_connections.open_url": "http",
    **{f"{client}.{verb}": "http" for client in ("requests", "httpx") for verb in ("get", "post", "put", "patch", "delete", "head", "request", "stream")},
    "httpx.Client": "http",
    "PIL.Image.open": "image",
    # Waiting for executor futures blocks until another thread finishes.
    "concurrent.futures.wait": "wait",
    "concurrent.futures.as_completed": "wait",
}
# Formatting a traceback reads each frame's source file (`linecache`): on a
# cold first read that is disk work on the calling thread (run 51058187926: a
# route's `exc_info=True` warning blocked the loop for 256 ms on 16 ms of CPU).
TRACEBACK_FORMATTERS = frozenset(
    f"traceback.{name}" for name in (
        "format_exc", "format_exception", "print_exc", "print_exception", "format_tb", "print_tb",
        "extract_tb", "format_stack", "print_stack", "extract_stack", "print_last",
        "TracebackException", "TracebackException.from_exception", "StackSummary.extract",
    )
)
# Logger methods that format the caught traceback when given `exc_info` (or the
# stack with `stack_info`); `exception(message)` sets `exc_info` itself.
LOGGING_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "critical", "exception", "log"})
# DB-API calls on a connection, cursor or pool. They count where there is
# evidence the receiver is one: the module imports a database driver or the
# app's pooled-connection module, the receiver was bound by
# `with <connection factory>(...) as name`, or the call reads the result of an
# `execute` (`connection.execute(...).fetchone()`).
DATABASE_METHODS = frozenset({"execute", "executemany", "fetchone", "fetchall", "fetchmany", "getconn", "connection"})
DATABASE_DRIVERS = ("psycopg", "psycopg2", "psycopg_pool")
POOLED_CONNECTION_MODULE = "music_app.services.postgres_connections"
# Entries that run per request or per tick: a new connection there costs a TCP
# and TLS handshake and authentication every time (hundreds of milliseconds),
# so they lease from the shared pool. Background workers may hold their own.
POOLED_ENTRY_KINDS = frozenset({"route", "middleware", "poller", "scheduler", "watcher"})
# BI-18 (owner, 2026-12-04, "alias by key"): the calls that load the library's whole relation alias map. A
# request reads aliases by key (library_browse_postgres.load_keyed_alias_maps); only background builders load it.
WHOLE_ALIAS_MAP_LOADERS = frozenset({"_load_relation_alias_maps", "_read_relation_alias_maps"})
WHOLE_ALIAS_MAP_SQL = "_relation_alias_maps_sql"
POOL_LEASES = frozenset(
    f"{POOLED_CONNECTION_MODULE}.{name}" for name in ("pooled_connection", "leased_connection", "session_connection")
)
SESSION_LEASE = f"{POOLED_CONNECTION_MODULE}.session_connection"
# SQL whose effect outlives its transaction and stays with the server session. On a shared lease it
# would reach the next borrower: the pool restores the connection object's settings, never these.
SESSION_STATE_SQL = {
    "advisory-lock": re.compile(r"\bpg_(try_)?advisory_lock(_shared)?\b", re.I),
    "listen": re.compile(r"(^|;)\s*listen\s+[\w\"]+\s*(;|$)", re.I),
    "set": re.compile(r"(^|;)\s*set\s+((session|role)\b|(?!local\b|transaction\b|constraints\b)[\w.]+\s*(=|\bto\b))", re.I),
    "set-config": re.compile(r"\bset_config\s*\([^;]*,\s*false\s*\)", re.I),
    "temp-table": re.compile(r"\bcreate\s+(local\s+)?temp(orary)?\s+table\b(?![^;]*\bon\s+commit\s+drop\b)", re.I),
}
# Methods that open, lease or wrap a connection: `with store._connect(url) as
# connection`, `with pool.connection() as connection`, `with connection.cursor() as cursor`.
CONNECTION_FACTORY_METHODS = frozenset({"connection", "_connect", "_connect_to_database", "getconn", "cursor"})
FETCH_METHODS = frozenset({"fetchone", "fetchall", "fetchmany"})
# Filesystem changes, by import-qualified name and as `pathlib` methods.
FILESYSTEM_MUTATORS = frozenset({
    *(f"os.{name}" for name in ("remove", "unlink", "rename", "renames", "replace", "makedirs", "mkdir", "rmdir", "removedirs")),
    *(f"shutil.{name}" for name in ("copy", "copy2", "copyfile", "copytree", "copymode", "copystat", "move", "rmtree")),
})
FILESYSTEM_WRITE_METHODS = {
    name: f"Path.{name}" for name in ("write_text", "write_bytes", "unlink", "mkdir", "touch", "rmdir")
}
# `rename` and `replace` are string methods too: they count only on a receiver evidently a path.
PATH_ONLY_WRITE_METHODS = {"rename": "Path.rename", "replace": "Path.replace"}
# Waits that block the calling thread, by the import-qualified constructor of
# their receiver: `asyncio` primitives of the same names are awaited instead.
# A receiver built by `executor.submit(...)` or
# `asyncio.run_coroutine_threadsafe(...)` is a `concurrent.futures.Future`.
FUTURE = "concurrent.futures.Future"
BLOCKING_WAITS = {
    "threading.Event": {"wait"},
    "threading.Condition": {"wait", "wait_for", "acquire"},
    # A thread lock waits for whichever thread holds it, which may be doing
    # network or database work (`with _RETRY_LOCK:` around Last.fm calls).
    **{f"threading.{kind}": {"acquire"} for kind in ("Lock", "RLock", "Semaphore", "BoundedSemaphore")},
    "threading.Barrier": {"wait"},
    "threading.Thread": {"join"},
    "threading.Timer": {"join"},
    **{f"queue.{kind}": {"get", "join"} for kind in ("Queue", "LifoQueue", "PriorityQueue", "SimpleQueue")},
    FUTURE: {"result", "exception"},
}
WAIT_METHODS = frozenset(name for names in BLOCKING_WAITS.values() for name in names)
# Calls whose callable runs on another thread: the event loop is free while it
# runs. `executor.submit(fn).result()` waits for it and is not a hand-off.
TASK_LAUNCHERS = frozenset({"create_task", "ensure_future"})
OFFLOADING_CALLS = frozenset({"run_in_threadpool", "to_thread", "run_sync", "run_in_executor", "submit"})
# Dispatchers whose callable runs before the caller continues: the callable is
# the first argument, or the second for `loop.run_in_executor(executor, fn)`.
SYNCHRONOUS_DISPATCH = {"run_in_threadpool": 0, "to_thread": 0, "run_in_executor": 1}
# Method names of builtin containers, strings, paths, files, loggers, DB-API
# connections and cursors, threads, futures, and locks. Such a call on a
# receiver of unknown type is far more likely a library call than one of
# several app classes, so it is followed only when one app class defines it.
PROTOCOL_METHODS = frozenset({
    *(name for kind in (dict, list, set, str, bytes, Path, logging.Logger) for name in dir(kind) if not name.startswith("_")),
    "acquire", "cancel", "close", "commit", "cursor", "done", "execute", "executemany", "fetchall", "fetchmany",
    "fetchone", "flush", "is_set", "open", "put", "read", "readline", "release", "result", "rollback", "run",
    "send", "start", "submit", "wait", "write",
})
# Builtin container and string methods: on a receiver of unknown type such a
# call (`rows.append(row)`) is the builtin, so it is followed only when the
# receiver resolves to an app class: a constructor call (`Adapter(config).append`),
# a class, or a local or parameter typed by one (`x = Adapter(config)`,
# `x: Adapter`).
CONTAINER_METHODS = frozenset(name for kind in (dict, list, set, str, bytes) for name in dir(kind) if not name.startswith("_"))


@dataclass
class Definition:
    path: str
    qualname: str
    node: ast.AST
    module: str
    class_name: str = ""

    @property
    def key(self) -> str:
        return f"py:{self.path}#{self.qualname}"


@dataclass
class Module:
    path: str
    name: str
    functions: dict[str, Definition] = field(default_factory=dict)
    methods: dict[str, dict[str, Definition]] = field(default_factory=dict)
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    # `self.<attribute> = <function> or <function>` bindings, per class: the
    # names a method call through that attribute may run.
    bound_callables: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # Every value assigned to `self.<attribute>`, per class.
    attribute_values: dict[str, dict[str, list[ast.AST]]] = field(default_factory=dict)
    class_bases: dict[str, list[str]] = field(default_factory=dict)
    # Every value assigned to a module-level name: aliases (`_ALIAS = run`),
    # dispatch tables (`_HANDLERS = {"a": run}`), and shared instances.
    assignments: dict[str, list[ast.AST]] = field(default_factory=dict)
    # The annotation of each module-level name declared with one
    # (`_WAKE: threading.Event | None = None`).
    annotations: dict[str, ast.AST] = field(default_factory=dict)


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _module_name(relative: str) -> str:
    return relative[: -len(".py")].replace("/", ".").removesuffix(".__init__")


def _iter_python_files(root: Path, base: str):
    directory = root / base
    if not directory.exists():
        return
    for path in sorted(directory.rglob("*.py")):
        relative = _relative(path, root)
        if "/tests/" in f"/{relative}" or "__pycache__" in relative:
            continue
        yield path, relative


def _iter_statements(statements: list[ast.stmt]):
    stack = list(statements)
    while stack:
        node = stack.pop()
        yield node
        for field_name in ("body", "orelse", "finalbody", "handlers"):
            stack.extend(getattr(node, field_name, ()) or ())


def _load_module(path: Path, relative: str, overrides: dict[str, str]) -> Module:
    source = overrides.get(relative)
    if source is None:
        source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=relative)
    module = Module(path=relative, name=_module_name(relative))
    package = module.name.rsplit(".", 1)[0] if "." in module.name else module.name
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            module.functions[node.name] = Definition(relative, node.name, node, module.name)
        elif isinstance(node, ast.ClassDef):
            methods = module.methods.setdefault(node.name, {})
            module.class_bases[node.name] = [base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "") for base in node.bases]
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods[item.name] = Definition(relative, f"{node.name}.{item.name}", item, module.name, node.name)
                    for statement in ast.walk(item):
                        if isinstance(statement, ast.Assign):
                            for target in statement.targets:
                                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                                    names = [value.id for value in ast.walk(statement.value) if isinstance(value, ast.Name)]
                                    module.bound_callables.setdefault(node.name, {}).setdefault(target.attr, []).extend(names)
                                    module.attribute_values.setdefault(node.name, {}).setdefault(target.attr, []).append(statement.value)
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in _binding_targets(node):
                if isinstance(target, ast.Name):
                    module.assignments.setdefault(target.id, []).append(node.value)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            module.annotations[node.target.id] = node.annotation
    _record_imports(module, tree, package)
    return module


def _record_imports(module: Module, tree: ast.Module, package: str) -> None:
    # Function-local imports are merged into module scope: resolution only needs
    # to know which module a name came from, and local imports never shadow it.
    for node in _iter_statements(tree.body):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    module.imports[alias.asname] = (alias.name, None)
                else:
                    head = alias.name.split(".")[0]
                    module.imports.setdefault(head, (head, None))
        elif isinstance(node, ast.ImportFrom):
            source_module = node.module or ""
            if node.level:
                parts = package.split(".")[: len(package.split(".")) - node.level + 1]
                source_module = ".".join([*parts, source_module] if source_module else parts)
            for alias in node.names:
                module.imports[alias.asname or alias.name] = (source_module, alias.name)


def _binding_targets(node: ast.AST) -> list[ast.AST]:
    """The targets a statement or comprehension binds names to."""
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.For, ast.AsyncFor, ast.NamedExpr, ast.comprehension)):
        return [node.target]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [item.optional_vars for item in node.items if item.optional_vars is not None]
    return []


class Index:
    def __init__(self, modules: list[Module]):
        self.modules = {module.name: module for module in modules}
        self._local_types: dict[tuple[int, str], tuple[str, str] | None] = {}
        self.methods_by_name: dict[str, list[Definition]] = {}
        for module in modules:
            for methods in module.methods.values():
                for name, definition in methods.items():
                    if not name.startswith("__"):
                        self.methods_by_name.setdefault(name, []).append(definition)

    def module_function(self, module_name: str, name: str, depth: int = 0) -> Definition | None:
        """A function a module defines, imports, or aliases (`_ALIAS = run`)."""
        module = self.modules.get(module_name)
        if module is None or depth > 8:
            return None
        if name in module.functions:
            return module.functions[name]
        imported = module.imports.get(name)
        if imported and imported[1] and imported[0] != module_name:
            return self.module_function(imported[0], imported[1], depth + 1)
        alias = module.assignments.get(name, [])
        if len(alias) == 1 and isinstance(alias[0], ast.Name):
            return self.module_function(module_name, alias[0].id, depth + 1)
        return None

    def constructor(self, class_ref: tuple[str, str] | None) -> list[Definition]:
        """The `__init__` a call of an app class runs."""
        found = self.class_method(class_ref, "__init__") if class_ref is not None else None
        return [found] if found is not None else []

    def class_ref(self, module_name: str, name: str, depth: int = 0) -> tuple[str, str] | None:
        """The (module, class) an app class name refers to in a module."""
        module = self.modules.get(module_name)
        if module is None or depth > 8:
            return None
        if name in module.methods:
            return module_name, name
        imported = module.imports.get(name)
        if imported and imported[1] and imported[0] != module_name:
            return self.class_ref(imported[0], imported[1], depth + 1)
        return None

    def class_method(self, class_ref: tuple[str, str], name: str, depth: int = 0) -> Definition | None:
        """A method of an app class or of the app classes it inherits from."""
        module_name, class_name = class_ref
        module = self.modules[module_name]
        method = module.methods[class_name].get(name)
        if method is not None or depth > 8:
            return method
        for base in module.class_bases.get(class_name, []):
            base_ref = self.class_ref(module_name, base)
            if base_ref is not None and (found := self.class_method(base_ref, name, depth + 1)):
                return found
        return None

    def _type_ref(self, node: ast.AST | None, module_name: str) -> tuple[str, str] | None:
        """The app class a type annotation or a class expression names."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return self.class_ref(module_name, node.value)
        if isinstance(node, ast.Name):
            return self.class_ref(module_name, node.id)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            imported = self.modules[module_name].imports.get(node.value.id)
            if imported and imported[1] is None:
                return self.class_ref(imported[0], node.attr)
        return None

    def _call_class(self, call: ast.Call, owner: Definition) -> tuple[str, str] | None:
        """The app class a call returns an instance of: a constructor call, or a
        call of a factory whose return annotation names one class or whose every
        `return` is a constructor call of one class."""
        found = self._type_ref(call.func, owner.module)
        if found is not None or not isinstance(call.func, ast.Name):
            return found
        targets = self.resolve(call.func, owner)
        if len(targets) != 1:
            return None
        factory = targets[0]
        if (annotated := self._type_ref(getattr(factory.node, "returns", None), factory.module)) is not None:
            return annotated
        returned = {
            self._type_ref(node.value.func, factory.module) if isinstance(node.value, ast.Call) else None
            for node in _own_nodes(factory)
            if isinstance(node, ast.Return)
        }
        return next(iter(returned)) if len(returned) == 1 else None

    def receiver_class(self, value: ast.AST, owner: Definition) -> tuple[str, str] | None:
        """The app class a method call's receiver is an instance of (or is):
        a constructor or factory call, a class, or a local or parameter whose
        every binding in the owner is such a call of, or an annotation naming,
        one class."""
        if isinstance(value, ast.Call):
            return self._call_class(value, owner)
        if not isinstance(value, ast.Name) or value.id in {"self", "cls"}:
            return None
        key = (id(owner.node), value.id)
        if key not in self._local_types:
            self._local_types[key] = self._local_type(value, owner)
        return self._local_types[key]

    def _local_type(self, value: ast.Name, owner: Definition) -> tuple[str, str] | None:
        name = value.id
        local_types = set()
        arguments = getattr(owner.node, "args", None)
        for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs] if arguments else []:
            if argument.arg == name:
                local_types.add(self._type_ref(argument.annotation, owner.module))
        for node in _walk_bindings(owner, name):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                    and isinstance(node.value, ast.Call):
                local_types.add(self._call_class(node.value, owner))
            elif isinstance(node, ast.AnnAssign):
                local_types.add(self._type_ref(node.annotation, owner.module))
            else:
                local_types.add(None)
        if local_types:
            return next(iter(local_types)) if len(local_types) == 1 else None
        return self._type_ref(value, owner.module)

    def _external_import(self, module: Module, name: str, depth: int = 0) -> bool:
        """Whether a name a module imports comes from a third-party package,
        through app re-exports (`from music_app.services.covers import Image`)."""
        imported = module.imports.get(name)
        if imported is None or depth > 8:
            return False
        source, attribute = imported
        if source.split(".")[0] != "music_app":
            return bool(source)
        origin = self.modules.get(source)
        if origin is None or attribute is None or attribute in origin.functions or attribute in origin.methods:
            return False
        return self._external_import(origin, attribute, depth + 1)

    def built_by_library(self, value: ast.AST, module: Module, owner: Definition) -> bool:
        """A local receiver every binding of which is a call into a third-party
        import (`img = Image.open(...)`): its methods are that library's
        (`img.load()`), never an app method that happens to share the name."""
        if not isinstance(value, ast.Name):
            return False
        bound = _simple_assignments(owner, value.id)
        if not bound:
            return False
        for item in bound:
            func = item.func if isinstance(item, ast.Call) else None
            while isinstance(func, ast.Attribute):
                func = func.value
            if not isinstance(func, ast.Name) or not self._external_import(module, func.id):
                return False
        return True

    def resolve(self, call_target: ast.AST, owner: Definition, call: ast.Call | None = None) -> list[Definition]:
        """Definitions a call may run. A call of an app class runs its
        `__init__`; a module-level alias runs the function it names, and an
        entry of a module-level dispatch table (`_HANDLERS[key](...)`) any of
        its functions. A method call on a receiver that resolves to an app
        class runs that class's method. On an unknown receiver it may run any
        app method of that name; all candidates are followed, except that a
        builtin container name (CONTAINER_METHODS) or an ambiguous builtin
        protocol name (PROTOCOL_METHODS) is not."""
        module = self.modules[owner.module]
        if isinstance(call_target, ast.Name):
            found = self.module_function(module.name, call_target.id)
            return [found] if found else self.constructor(self.class_ref(module.name, call_target.id))
        if isinstance(call_target, ast.Subscript) and isinstance(call_target.value, ast.Name):
            # A dispatch table the function builds (`handlers = {"go": run}`)
            # or a module-level one.
            tables = _simple_assignments(owner, call_target.value.id) or module.assignments.get(call_target.value.id, [])
            if len(tables) == 1 and isinstance(tables[0], ast.Dict):
                return [found for value in tables[0].values for found in self.resolve(_callable_target(value), owner)]
            return []
        if isinstance(call_target, ast.Attribute):
            value = call_target.value
            attr = call_target.attr
            if isinstance(value, ast.Name):
                if value.id in {"self", "cls"} and owner.class_name:
                    method = module.methods.get(owner.class_name, {}).get(attr)
                    if method:
                        return [method]
                    bound = module.bound_callables.get(owner.class_name, {}).get(attr, [])
                    found = [item for name in bound if (item := self.module_function(module.name, name))]
                    if found:
                        return found
                imported = module.imports.get(value.id)
                if imported:
                    target_module = imported[0] if imported[1] is None else f"{imported[0]}.{imported[1]}"
                    found = self.module_function(target_module, attr)
                    if found:
                        return [found]
                    if constructed := self.constructor(self.class_ref(target_module, attr)):
                        return constructed
            receiver = self.receiver_class(value, owner)
            if receiver is not None and (method := self.class_method(receiver, attr)):
                return [method]
            if attr in CONTAINER_METHODS or self.built_by_library(value, module, owner) or _library_constructed(value, module, owner):
                return []
            # A DB-API call on a connection or cursor is database work, not
            # an app method that happens to share the name.
            if attr in DATABASE_METHODS and (_imports_database_access(module) or _connection_receiver(value, module, owner)):
                return []
            candidates = self.methods_by_name.get(attr, [])
            if len(candidates) > 1 and attr in PROTOCOL_METHODS:
                return []
            # A method the call's arguments cannot bind (`event.set()` against
            # `Cache.set(self, key, value)`) is not what it runs.
            return [candidate for candidate in candidates if call is None or _accepts_call(candidate, call)]
        return []


NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
LOOP_NODES = (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
# Callables that run a lambda argument before returning; per-item consumers run
# it once per element. Any other lambda argument may be deferred (executors,
# queues, threads) and is not followed.
ITERATING_LAMBDA_CONSUMERS = {"sorted", "sort", "min", "max", "map", "filter", "any", "all", "sum"}


def _is_constant_literal(node: ast.AST) -> bool:
    """A tuple, list or set display without unpacking (a fixed number of
    items), or ``range`` over constants."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "range":
        return bool(node.args) and not node.keywords and all(isinstance(arg, ast.Constant) for arg in node.args)
    return isinstance(node, (ast.Tuple, ast.List, ast.Set)) and not any(isinstance(item, ast.Starred) for item in node.elts)


def _loop_source(node: ast.AST) -> ast.AST | None:
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return node.iter
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        return node.generators[0].iter
    return None


def _iterates_literal(node: ast.AST) -> bool:
    """A loop over a literal of constants, such as ``for ext in (".png", ".jpg")``,
    runs a fixed number of times: work inside it is not repeated per item."""
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return _is_constant_literal(node.iter)
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        return all(_is_constant_literal(generator.iter) for generator in node.generators)
    return False


@dataclass
class BodyFacts:
    calls: list[tuple[ast.Call, bool]]
    nested: dict[str, Definition]
    has_while: bool


_FACTS: dict[int, BodyFacts] = {}
# Every loaded module by name, for evidence that lives in another module.
_MODULES: dict[str, "Module"] = {}
# Parameters each definition calls, directly or through the helpers it passes them to.
_CALLED_PARAMETERS: dict[int, set[str]] = {}
# Keys of each definition's mapping parameters (`**options` included) whose values get called.
_CALLED_OPTIONS: dict[int, dict[str, set[str]]] = {}
# Thread locks some code holds across blocking work, with that work as witness.
_LOCKS_HELD_ACROSS_IO: dict[tuple[str, ...], str] = {}


def _module_scope(module: "Module") -> "Definition":
    """A definition with no body of its own, for module-level lookups."""
    return Definition(module.path, "", ast.Module(body=[], type_ignores=[]), module.name)
# The definition each nested function is defined in.
_PARENTS: dict[int, Definition] = {}


def _facts(definition: Definition) -> BodyFacts:
    """Calls that execute when the definition runs, each marked when it runs in a loop.

    Nested defs and deferred lambdas run only when something calls them. A
    block that ends the loop (`break`) runs at most once per enclosing loop, and
    one that leaves the function (`return`, `raise`) at most once per call.
    """
    cached = _FACTS.get(id(definition.node))
    if cached is not None:
        return cached
    calls: list[tuple[ast.Call, bool]] = []
    nested: dict[str, Definition] = {}
    has_while = False
    lambda_loops: dict[int, bool] = {}
    # Each node carries the number of repeating loops around it in this body.
    stack = [(child, 0) for child in ast.iter_child_nodes(definition.node)]
    evaluated_once: dict[int, int] = {}
    while stack:
        node, depth = stack.pop()
        depth = evaluated_once.pop(id(node), depth)
        if isinstance(node, ast.Lambda):
            if id(node) not in lambda_loops:
                continue
            depth += int(lambda_loops[id(node)])
        if isinstance(node, ast.Call):
            calls.append((node, depth > 0))
            consumer = _call_name(node)[1]
            awaited_submit = _awaited_submit(node)
            synchronous = [node] if consumer in ITERATING_LAMBDA_CONSUMERS or consumer in SYNCHRONOUS_DISPATCH else []
            for call in [*synchronous, *([awaited_submit] if awaited_submit else [])]:
                for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
                    if isinstance(argument, ast.Lambda):
                        lambda_loops[id(argument)] = consumer in ITERATING_LAMBDA_CONSUMERS
        elif isinstance(node, ast.While):
            has_while = True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            nested[node.name] = Definition(
                definition.path,
                f"{definition.qualname}.<locals>.{node.name}",
                node,
                definition.module,
                definition.class_name,
            )
            _PARENTS[id(node)] = definition
        if isinstance(node, NESTED_SCOPES):
            continue
        if isinstance(node, (ast.Return, ast.Raise)):
            child_depth = 0
        else:
            child_depth = depth + int(isinstance(node, LOOP_NODES) and not _iterates_literal(node))
        # The iterable of a `for` (or of a comprehension's first `for`) is
        # evaluated once, before the loop repeats anything.
        source = _loop_source(node)
        if source is not None:
            evaluated_once[id(source)] = depth
        for name in node._fields:
            value = getattr(node, name, None)
            if isinstance(value, list):
                block_depth = child_depth
                if value and isinstance(value[-1], ast.Break):
                    block_depth = max(child_depth - 1, 0)
                elif value and isinstance(value[-1], (ast.Return, ast.Raise)):
                    block_depth = 0
                stack.extend((item, block_depth) for item in value if isinstance(item, ast.AST))
            elif isinstance(value, ast.AST):
                stack.append((value, child_depth))
    calls.sort(key=lambda item: (item[0].lineno, item[0].col_offset))
    facts = BodyFacts(calls, nested, has_while)
    _FACTS[id(definition.node)] = facts
    return facts


def _call_name(node: ast.Call) -> tuple[str, str]:
    func = node.func
    if isinstance(func, ast.Name):
        return "", func.id
    if isinstance(func, ast.Attribute):
        base = func.value.id if isinstance(func.value, ast.Name) else ""
        return base, func.attr
    return "", ""


def _awaited_submit(node: ast.Call) -> ast.Call | None:
    """`pool.submit(fn, ...)` when it is immediately waited on with `.result()`."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "result" and isinstance(func.value, ast.Call):
        if _call_name(func.value)[1] == "submit":
            return func.value
    return None


def _launched_callable(node: ast.Call) -> tuple[str, ast.AST] | None:
    """The callable a thread or executor runs in the background, with its trigger."""
    _, name = _call_name(node)
    if name in {"Thread", "Timer"}:
        for keyword in node.keywords:
            if keyword.arg in {"target", "function"}:
                return "thread", keyword.value
        # Thread(group, target) and Timer(interval, function).
        return ("thread", node.args[1]) if len(node.args) > 1 else None
    if name == "submit" and node.args:
        return "executor", _context_run_target(node.args, 0)
    if name == "run_in_executor" and len(node.args) > 1:
        return "executor", _context_run_target(node.args, 1)
    # `asyncio.create_task(coroutine())`, a loop's or task group's `create_task`,
    # and `ensure_future`: the coroutine function runs as a task on the loop.
    if name in TASK_LAUNCHERS and node.args and isinstance(node.args[0], ast.Call):
        return "task", node.args[0].func
    return None


def _context_run_target(args: list[ast.AST], position: int) -> ast.AST:
    """The callable at `position`, or, when that is `copy_context().run`
    (`submit(contextvars.copy_context().run, job, ...)`), the callable it runs."""
    target = args[position]
    if (
        isinstance(target, ast.Attribute) and target.attr == "run"
        and isinstance(target.value, ast.Call) and _call_name(target.value)[1] == "copy_context"
        and len(args) > position + 1
    ):
        return args[position + 1]
    return target


def _callable_target(node: ast.AST) -> ast.AST | None:
    """Unwraps `functools.partial(fn, ...)` and `lambda: fn(...)` to `fn`."""
    if isinstance(node, ast.Call) and _call_name(node)[1] == "partial" and node.args:
        return _callable_target(node.args[0])
    if isinstance(node, ast.Lambda):
        return node.body.func if isinstance(node.body, ast.Call) else None
    return node


ENUMERATIONS = frozenset({*ENUMERATION_CALLS.values(), *ENUMERATION_METHODS.values()})


def _qualified_name(node: ast.AST, module: Module) -> str:
    """The dotted name a call target refers to, with its leading name resolved
    through the module's imports (`from psycopg import connect` -> `psycopg.connect`)."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    imported = module.imports.get(node.id)
    head = node.id
    if imported:
        head = imported[0] if imported[1] is None else f"{imported[0]}.{imported[1]}"
    return ".".join([head, *reversed(parts)])


def _imports_database_driver(module: Module) -> bool:
    return any(source.split(".")[0] in DATABASE_DRIVERS for source, _ in module.imports.values())


def _imports_database_access(module: Module) -> bool:
    """A database driver or the app's pooled-connection module is imported."""
    return _imports_database_driver(module) or any(
        source == POOLED_CONNECTION_MODULE or source.startswith(f"{POOLED_CONNECTION_MODULE}.")
        for source, _ in module.imports.values()
    )


def _opens_connection(call: ast.AST, module: Module) -> bool:
    if not isinstance(call, ast.Call):
        return False
    name = _qualified_name(call.func, module)
    if name in DATABASE_CONNECTS or name.startswith(f"{POOLED_CONNECTION_MODULE}."):
        return True
    return isinstance(call.func, ast.Attribute) and call.func.attr in CONNECTION_FACTORY_METHODS


def _connection_receiver(value: ast.AST, module: Module, owner: Definition) -> bool:
    """A name the definition bound with `with <connection factory>(...) as name`."""
    if not isinstance(value, ast.Name):
        return False
    return any(
        isinstance(item.optional_vars, ast.Name) and item.optional_vars.id == value.id
        and _opens_connection(item.context_expr, module)
        for node in _own_nodes(owner) if isinstance(node, (ast.With, ast.AsyncWith))
        for item in node.items
    )


def _database_call(node: ast.Call, module: Module, owner: Definition) -> bool:
    """A DB-API call on evidence that its receiver is a connection or cursor."""
    if not isinstance(node.func, ast.Attribute) or node.func.attr not in DATABASE_METHODS:
        return False
    receiver = node.func.value
    executed = (
        node.func.attr in FETCH_METHODS and isinstance(receiver, ast.Call)
        and isinstance(receiver.func, ast.Attribute) and receiver.func.attr == "execute"
    )
    return executed or _imports_database_access(module) or _connection_receiver(receiver, module, owner)


def _lock_key(value: ast.AST, module: Module, owner: Definition) -> tuple[str, ...] | None:
    """Which thread lock an expression names: a module-level lock (followed
    through app imports) or a `self` attribute of the owner's class."""
    if isinstance(value, ast.Name):
        imported = module.imports.get(value.id)
        if imported and imported[1] and imported[0] in _MODULES and value.id not in module.assignments:
            return (imported[0], imported[1])
        return (module.name, value.id)
    if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == "self" and owner.class_name:
        return (module.name, owner.class_name, value.attr)
    return None


def _thread_lock(value: ast.AST, module: Module, owner: Definition) -> tuple[str, tuple[str, ...] | None]:
    """(lock kind, lock key) when `value` is evidently a thread lock, else ("", None)."""
    kind = _receiver_constructor(value, module, owner)
    if kind.startswith("threading.") and "acquire" in BLOCKING_WAITS.get(kind, ()):
        return kind, _lock_key(value, module, owner)
    return "", None


def _lock_blocks(definition: Definition, module: Module):
    """`with lock:` statements on a thread lock: (statement, kind, key)."""
    for node in _own_nodes(definition):
        if isinstance(node, ast.With):
            for item in node.items:
                kind, key = _thread_lock(item.context_expr, module, definition)
                if kind:
                    yield node, kind, key


def _lock_waits(definition: Definition, module: Module) -> list[tuple[str, int]]:
    """`with lock:` blocks in the definition on a thread lock that some holder
    keeps across blocking work (`_LOCKS_HELD_ACROSS_IO`), as (operation, line).
    A lock held only around in-memory bookkeeping is released at once."""
    found = [
        (f"{kind.rsplit('.', 1)[1]}.acquire", node.lineno)
        for node, kind, key in _lock_blocks(definition, module)
        if key in _LOCKS_HELD_ACROSS_IO
    ]
    return sorted(found, key=lambda item: item[1])


def _database_connect(node: ast.Call, module: Module) -> str | None:
    """A new database connection or pool: the psycopg call that opens it."""
    name = _qualified_name(node.func, module)
    return name if name in DATABASE_CONNECTS else None


def _pool_lease(node: ast.Call, module: Module) -> str | None:
    """A connection leased from the shared pool."""
    name = _qualified_name(node.func, module)
    return name if name in POOL_LEASES else None


def _session_state(nodes) -> tuple[str, int] | None:
    """The first SQL text among `nodes` that leaves state on the server session. An f-string is one
    text, each placeholder standing as an identifier: `update {table} set x = 1` sets no session
    state and `set {name} = 0` does, though neither fragment says so alone."""
    nodes = list(nodes)
    fragments = {id(part) for node in nodes if isinstance(node, ast.JoinedStr) for part in node.values}
    for node in nodes:
        if isinstance(node, ast.JoinedStr):
            text = "".join(part.value if isinstance(part, ast.Constant) else "placeholder" for part in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in fragments:
            text = node.value
        else:
            continue
        for kind, pattern in SESSION_STATE_SQL.items():
            if pattern.search(text):
                return kind, node.lineno
    return None


def _default_name(node: ast.AST) -> str:
    """The name a value binds by default: `connect or session_connection` binds the latter."""
    if isinstance(node, ast.BoolOp):
        node = node.values[-1]
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _session_sources(module: Module, definitions: list[Definition]) -> set[str]:
    """Names in `module` that yield a connection nobody borrows afterwards: a session lease, a
    connection of its own, or a function or attribute whose default is one of those."""
    sources = {alias for alias, (source, symbol) in module.imports.items() if f"{source}.{symbol}" == SESSION_LEASE}
    for definition in definitions:
        if any(_database_connect(call, module) for call, _ in _facts(definition).calls):
            sources.add(definition.node.name)
    while True:
        found = {
            attribute
            for attributes in module.attribute_values.values()
            for attribute, values in attributes.items()
            if values and all(_default_name(value) in sources for value in values)
        }
        for definition in definitions:
            returned = [node.value for node in _own_nodes(definition) if isinstance(node, ast.Return) and node.value]
            if returned and all(isinstance(value, ast.Call) and _default_name(value.func) in sources for value in returned):
                found.add(definition.node.name)
        if found <= sources:
            return sources
        sources |= found


def _session_state_hazards(modules: list[Module]) -> list[dict[str, object]]:
    """BI-15: session state is set up only in a function that takes its connection from a session
    source, whatever reaches it. A helper or constant used on some caller's connection cannot prove
    that, so it is rejected."""
    definitions_by_module: dict[str, list[Definition]] = {}
    for definition in _all_definitions(modules):
        if isinstance(definition.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definitions_by_module.setdefault(definition.module, []).append(definition)
    hazards = []
    for module in modules:
        definitions = definitions_by_module.get(module.name, [])
        found = [
            (name, state, None)
            for name, values in module.assignments.items()
            for value in values
            if (state := _session_state(ast.walk(value)))
        ]
        found += [
            (definition.qualname, state, definition)
            for definition in definitions
            if (state := _session_state(_own_nodes(definition)))
        ]
        if not found:
            continue
        sources = _session_sources(module, definitions)
        for function, (kind, line), definition in found:
            if definition is not None and any(
                _database_connect(call, module) or _default_name(call.func) in sources
                for call, _ in _facts(definition).calls
            ):
                continue
            hazards.append({
                "rule": "BI-15",
                "operation": f"session-state-on-shared-connection:{kind}",
                "path": module.path,
                "function": function,
                "line": line,
                "entrypoint": f"py:{module.path}#{function}",
                "depth": "direct",
                "via": [],
                "reject": True,
            })
    return hazards


def _blocking_operation(node: ast.Call, module: Module, owner: Definition) -> tuple[str, str] | None:
    """(family, operation) for a call that blocks its thread until I/O or
    another thread completes."""
    if _opens_url(node, module, owner):
        return "http", URL_OPENER_CALL
    name = _qualified_name(node.func, module)
    if name in BLOCKING_CALLS:
        return BLOCKING_CALLS[name], name
    if name in FILESYSTEM_MUTATORS:
        return "filesystem", name
    if name in TRACEBACK_FORMATTERS:
        return "traceback", name
    operation = _filesystem_operation(node)
    if operation is not None:
        return ("media" if operation == "mutagen.File" else "filesystem"), operation
    if isinstance(node.func, ast.Attribute):
        attr, receiver = node.func.attr, node.func.value
        if attr in FILESYSTEM_WRITE_METHODS:
            return "filesystem", FILESYSTEM_WRITE_METHODS[attr]
        if attr in PATH_ONLY_WRITE_METHODS and (
            _path_valued(receiver) or _receiver_constructor(receiver, module, owner).startswith("pathlib.")
        ):
            return "filesystem", PATH_ONLY_WRITE_METHODS[attr]
        if _database_call(node, module, owner):
            return "database", f"db.{attr}"
        if attr in WAIT_METHODS and not _non_blocking_get(node):
            kind = _receiver_constructor(receiver, module, owner)
            lock_acquire = attr == "acquire" and kind.startswith("threading.")
            if attr in BLOCKING_WAITS.get(kind, ()) and (
                not lock_acquire or _lock_key(receiver, module, owner) in _LOCKS_HELD_ACROSS_IO
            ):
                return "wait", f"{kind.rsplit('.', 1)[1]}.{attr}"
    logged = _logged_traceback(node)
    if logged is not None:
        return "traceback", logged
    return None


def _logged_traceback(node: ast.Call) -> str | None:
    """`logging.exc_info`, `logging.stack_info` or `logging.exception` for a
    logger call that formats a traceback: `exc_info` or `stack_info` given a
    value other than a literal False or None, or `exception(message)` without
    `exc_info=False`. Checked after the waits, so a known future's `exception(timeout)` stays a wait."""
    if not isinstance(node.func, ast.Attribute) or node.func.attr not in LOGGING_METHODS:
        return None
    flags = {
        keyword.arg: not (isinstance(keyword.value, ast.Constant) and keyword.value.value in (False, None))
        for keyword in node.keywords if keyword.arg in ("exc_info", "stack_info")
    }
    if flags.get("exc_info"):
        return "logging.exc_info"
    if flags.get("stack_info"):
        return "logging.stack_info"
    if node.func.attr == "exception" and node.args and "exc_info" not in flags:
        return "logging.exception"
    return None


def _non_blocking_get(node: ast.Call) -> bool:
    """`queue.get(False)`, `queue.get(block=False)` and `lock.acquire(False)`
    (or `blocking=False`) return at once."""
    keyword_name = {"get": "block", "acquire": "blocking"}.get(node.func.attr)
    if keyword_name is None:
        return False
    block = next((keyword.value for keyword in node.keywords if keyword.arg == keyword_name), node.args[0] if node.args else None)
    return isinstance(block, ast.Constant) and block.value is False


def _receiver_constructor(value: ast.AST, module: Module, owner: Definition, _seen: frozenset[str] = frozenset()) -> str:
    """The import-qualified constructor that built a receiver, or "": a call,
    or a local, module-level name, or `self` attribute every assignment of
    which is a call of that one constructor. `submit(...)` and
    `asyncio.run_coroutine_threadsafe(...)` build a `concurrent.futures.Future`."""
    if isinstance(value, ast.Call):
        name = _qualified_name(value.func, module)
        if name == "asyncio.run_coroutine_threadsafe" or _call_name(value)[1] == "submit":
            return FUTURE
        return name
    if isinstance(value, ast.Name):
        bound = _binding_values(owner, value.id) or module.assignments.get(value.id, [])
        imported = module.imports.get(value.id)
        source = _MODULES.get(imported[0]) if not bound and imported and imported[1] else None
        if source is not None and source is not module:
            # A module-level instance another app module defines
            # (`from music_app.services.lastfm_retry import _RETRY_LOCK`).
            return _receiver_constructor(ast.Name(id=imported[1]), source, _module_scope(source))
    elif isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == "self":
        bound = module.attribute_values.get(owner.class_name, {}).get(value.attr, [])
    else:
        return ""
    # `None` placeholders say nothing about what the name holds once set.
    # A local bound from another local (`event = threading.Event(); _WAKE = event`) is followed.
    seen = _seen | ({value.id} if isinstance(value, ast.Name) else set())
    kinds = {
        _receiver_constructor(item, module, owner) if isinstance(item, ast.Call)
        else _receiver_constructor(item, module, owner, seen) if isinstance(item, ast.Name) and item.id not in seen
        else ""
        for item in bound if not (isinstance(item, ast.Constant) and item.value is None)
    }
    if len(kinds) == 1 and "" not in kinds:
        return next(iter(kinds))
    annotated = _annotated_kind(module.annotations.get(value.id), module) if isinstance(value, ast.Name) else ""
    if annotated and not kinds - {annotated}:
        return annotated
    return next(iter(kinds)) if len(kinds) == 1 else ""


def _annotated_kind(annotation: ast.AST | None, module: Module) -> str:
    """The one import-qualified type an annotation names, through `X | None`
    and `Optional[X]`, or ""."""
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        sides = [side for side in (annotation.left, annotation.right) if not (isinstance(side, ast.Constant) and side.value is None)]
        return _annotated_kind(sides[0], module) if len(sides) == 1 else ""
    if isinstance(annotation, ast.Subscript) and _qualified_name(annotation.value, module) in {"typing.Optional", "Optional"}:
        return _annotated_kind(annotation.slice, module)
    if isinstance(annotation, (ast.Name, ast.Attribute)):
        return _qualified_name(annotation, module)
    return ""


def _library_constructed(value: ast.AST, module: Module, owner: Definition) -> bool:
    """A receiver evidently built by a stdlib or third-party constructor
    (`threading.Event()`, `queue.Queue()`): its methods are that library's."""
    kind = _receiver_constructor(value, module, owner)
    return "." in kind and kind.split(".")[0] != "music_app"


def _is_os_path(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute) and node.attr == "path"
        and isinstance(node.value, ast.Name) and node.value.id == "os"
    )


def _path_valued(node: ast.AST) -> bool:
    """Whether an expression evidently evaluates to a `pathlib` path."""
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name):
            return func.id in PATH_CONSTRUCTORS
        if isinstance(func, ast.Attribute):
            return func.attr in PATH_CONSTRUCTORS or (func.attr in PATH_VALUED_METHODS and _path_valued(func.value))
        return False
    if isinstance(node, ast.Attribute) and node.attr in {"parent", "parents"}:
        return _path_valued(node.value)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _path_valued(node.left)
    return False


# In-memory streams: `Image.open(io.BytesIO(raw))` decodes bytes already read.
MEMORY_STREAMS = frozenset({"BytesIO", "StringIO"})


def _filesystem_operation(node: ast.Call) -> str | None:
    base, name = _call_name(node)
    attribute = isinstance(node.func, ast.Attribute)
    if name == "open" and node.args and isinstance(node.args[0], ast.Call) and _call_name(node.args[0])[1] in MEMORY_STREAMS:
        return None
    if (base, name) in ENUMERATION_CALLS:
        return ENUMERATION_CALLS[(base, name)]
    if attribute and name in ENUMERATION_METHODS and base not in {"glob", "fnmatch", "re"}:
        return ENUMERATION_METHODS[name]
    if (base, name) == ("os", "stat"):
        return "os.stat"
    if attribute and name in OS_PATH_PROBES and _is_os_path(node.func.value):
        return f"os.path.{name}"
    if attribute and name == "resolve" and (
        _path_valued(node.func.value) or any(keyword.arg == "strict" for keyword in node.keywords)
    ):
        return "Path.resolve"
    if attribute and name == "open" and any(keyword.arg == "timeout" for keyword in node.keywords):
        return None  # A network opener: `Path.open` takes no timeout.
    if attribute and name in PROBE_METHODS and base != "os":
        return PROBE_METHODS[name]
    if isinstance(node.func, ast.Name) and name == "open":
        return "open"
    if (base, name) == ("mutagen", "File") or name in MEDIA_CALLS:
        return "mutagen.File"
    return None


URL_OPENER_CALL = "urllib.request.OpenerDirector.open"


def _opens_url(node: ast.Call, module: Module, owner: Definition) -> bool:
    """`build_opener(...).open(request)`: a network read, not `Path.open`. The receiver must be that call, or a local
    name nothing else binds: not a parameter, and no other assignment, loop or `with`. Any other `.open` stays a file."""
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "open":
        return False
    receiver = node.func.value
    if isinstance(receiver, ast.Name):
        values, arguments = _binding_values(owner, receiver.id), getattr(owner.node, "args", None)
        if not values or len(_walk_bindings(owner, receiver.id)) != len(values) or arguments is not None and any(
            isinstance(argument, ast.arg) and argument.arg == receiver.id for argument in ast.walk(arguments)
        ):
            return False
    elif not isinstance(receiver, ast.Call):
        return False
    return _receiver_constructor(receiver, module, owner) == "urllib.request.build_opener"


def _whole_alias_map_load(node: ast.Call) -> str | None:
    """BI-18: a call that loads the whole relation alias map. The alias-map SQL only counts with its sections:
    ``include_sections=False`` reads the projection's status alone."""
    name = _call_name(node)[1]
    if name in WHOLE_ALIAS_MAP_LOADERS:
        return name
    if name == WHOLE_ALIAS_MAP_SQL and not any(
        keyword.arg == "include_sections" and isinstance(keyword.value, ast.Constant) and keyword.value.value is False
        for keyword in node.keywords
    ):
        return name
    return None


def _direct_hazards(definition: Definition, looped: bool, module: Module | None = None) -> list[dict[str, object]]:
    """Directory enumeration always counts. A single stat/open/media parse of a
    selected file is bounded; the same probe repeated per item is not. A new
    database connection opened or leased per item (BI-05) is an N+1 round-trip
    storm, and one opened once is a per-request handshake outside the shared
    pool (BI-15)."""
    hazards = []
    pooled = module is not None and module.name == POOLED_CONNECTION_MODULE
    for node, in_loop in _facts(definition).calls:
        per_item = in_loop or looped
        whole_alias_map = _whole_alias_map_load(node)
        if whole_alias_map is not None:
            hazards.append({
                "rule": "BI-18",
                "operation": f"whole-alias-map:{whole_alias_map}",
                "path": definition.path,
                "function": definition.qualname,
                "line": node.lineno,
                "enumeration": False,
                "whole_alias_map": True,
            })
            continue
        connect = _database_connect(node, module) if module is not None and not pooled else None
        if connect is None and per_item and module is not None:
            connect = _pool_lease(node, module)
        if connect is not None:
            hazards.append({
                "rule": "BI-05" if per_item else "BI-15",
                "operation": f"database-connect-per-{'item' if per_item else 'request'}:{connect}",
                "path": definition.path,
                "function": definition.qualname,
                "line": node.lineno,
                "enumeration": False,
                "per_item_connect" if per_item else "fresh_connect": True,
            })
            continue
        operation = _filesystem_operation(node)
        if operation is None or module is not None and _opens_url(node, module, definition):
            continue
        enumeration = operation in ENUMERATIONS
        if not (enumeration or in_loop or looped):
            continue
        hazards.append({
            "rule": "BI-06",
            "operation": operation,
            "path": definition.path,
            "function": definition.qualname,
            "line": node.lineno,
            "enumeration": enumeration,
        })
    return hazards


# Library SQL (BI-20, audit 2026-12-09). Discovery cannot know how many rows a statement reads: a query that
# aggregates every album into one row looks as cheap as a keyed one. So every SQL text that names a registered
# library table (`librarySqlTables`) and that a route or middleware reaches is reported, and the validator demands
# a contract for that route whose budgets cap `scanned_rows`, the table rows Postgres read to answer it, measured
# on a real database at the small and production cardinalities. A whole-library read then fails its budget.
_SQL_TABLE_REFERENCE = re.compile(
    r'\b(?:from|join)\s+(?:only\s+)?(?:"?[a-z_]+"?\.)?"?(?P<table>[a-z_][a-z0-9_]*)"?'
    r'|,\s*"?[a-z_]+"?\."?(?P<listed>[a-z_][a-z0-9_]*)"?\s*(?:(?:as\s+)?(?!(?:where|join|group|order|on)\b)\w+\s*)?'
    r'(?:,|\b(?:where|join|group|order|on)\b|\)|$)',
    re.IGNORECASE,
)


def _sql_text(node: ast.AST | None, module: Module, modules: Mapping[str, Module], depth: int = 0) -> str:
    """The SQL a string expression spells: literals, f-strings (an interpolation reads as `x`), `+`
    concatenations, and module-level constants named here or imported from another module."""
    if node is None or depth > 4:
        return ""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else ""
    if isinstance(node, ast.JoinedStr):
        return "".join(_sql_text(part, module, modules, depth) if isinstance(part, ast.Constant) else "x" for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _sql_text(node.left, module, modules, depth + 1) + _sql_text(node.right, module, modules, depth + 1)
    if isinstance(node, ast.Name):
        if node.id in module.assignments:
            return " ".join(_sql_text(value, module, modules, depth + 1) for value in module.assignments[node.id])
        imported = module.imports.get(node.id)
        if imported and imported[1] and imported[0] in modules:
            source = modules[imported[0]]
            return " ".join(_sql_text(value, source, modules, depth + 1) for value in source.assignments.get(imported[1], ()))
        return ""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        imported = module.imports.get(node.value.id)
        # `import a.b as m` or `from a import b`: the attribute's module is `a.b`.
        source = modules.get(imported[0] if imported[1] is None else f"{imported[0]}.{imported[1]}") if imported else None
        if source is not None:
            return " ".join(_sql_text(value, source, modules, depth + 1) for value in source.assignments.get(node.attr, ()))
    return ""


def _docstring_ids(definition: Definition) -> set[int]:
    body = getattr(definition.node, "body", None) or []
    first = body[0] if body else None
    return {id(first.value)} if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) else set()


def _library_sql_hazards(
    definition: Definition, module: Module, modules: Mapping[str, Module], tables: frozenset[str],
) -> list[dict[str, object]]:
    """SQL text in the function itself, or in a string constant it names, here or imported (`_READ_PAGE_SQL`)."""
    if not tables:
        return []
    docstrings = _docstring_ids(definition)
    nested = set()
    found: dict[str, int] = {}
    for node in _own_nodes(definition):
        if isinstance(node, (ast.JoinedStr, ast.BinOp)):
            nested.update(id(child) for child in ast.walk(node) if child is not node)
    for node in _own_nodes(definition):
        if id(node) in docstrings or id(node) in nested:
            continue
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.Attribute)) or (
            isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        ):
            text = _sql_text(node, module, modules)
        else:
            continue
        for match in _SQL_TABLE_REFERENCE.finditer(text):
            table = (match.group("table") or match.group("listed")).casefold()
            if table in tables:
                found.setdefault(table, node.lineno)
    return [{
        "rule": "BI-20",
        "operation": f"library-sql:{table}",
        "path": definition.path,
        "function": definition.qualname,
        "line": line,
        "enumeration": False,
        "library_sql": True,
    } for table, line in sorted(found.items())]


# SQL text one module holds and another runs (a CTE constant built into a second module's statement). A hazard belongs
# to the file that runs a statement, so a change to its text alone reached no contract. The text is followed through
# module-level constants and the functions that return it, over any number of modules; SQL kept in a class attribute
# or returned by a method is not.
_SQL_STATEMENT = re.compile(
    r"\bselect\b.*\bfrom\b|\binsert\s+into\b|\bdelete\s+from\b|\bupdate\b.*\bset\b"
    r"|\b(?:from|join)\s+[a-z_]+\.[a-z_]+|\bwhere\s+[\w.(]+\s*(?:=|<|>|(?:in|is|not|like)\b)",
    re.IGNORECASE | re.DOTALL,
)
_TEXT_METHODS = frozenset({"format", "join", "replace", "strip", "lstrip", "rstrip", "dedent"})


class SqlTextSources:
    """Which modules' SQL text a name stands for."""

    def __init__(self, index: Index):
        self.index = index
        self._found: dict[tuple[str, str], frozenset[str]] = {}
        # Names put into a statement: SQL text whatever they spell (`regexp_replace(...)`, a column list).
        self._fragments: set[tuple[str, str]] = set()
        for module in index.modules.values():
            for values in module.assignments.values():
                for value in values:
                    self._collect_fragments(value, module, None)
        for definition in _all_definitions(list(index.modules.values())):
            for node in _own_nodes(definition):
                self._collect_fragments(node, index.modules[definition.module], definition)

    def _collect_fragments(self, node: ast.AST, module: Module, owner: Definition | None) -> None:
        if not isinstance(node, (ast.JoinedStr, ast.BinOp, ast.Call)):
            return
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Attribute) and node.func.attr in _TEXT_METHODS):
            return
        literals = [part.value for part in ast.walk(node) if isinstance(part, ast.Constant) and isinstance(part.value, str)]
        if not _SQL_STATEMENT.search(" ".join(literals)):
            return
        pending = [(node, module, owner)]
        followed: set[int] = set()
        while pending:
            value, module, owner = pending.pop()
            if id(value) in followed:
                continue
            followed.add(id(value))
            for part in ast.walk(value):
                bound = _binding_values(owner, part.id) if owner is not None and isinstance(part, ast.Name) else []
                if bound:
                    pending.extend((item, module, owner) for item in bound)
                    continue
                key = self._definer(part, module)
                if key is None or key in self._fragments:
                    continue
                self._fragments.add(key)
                pending.extend((item, self.index.modules[key[0]], within) for item, within in self._values(*key))

    def _definer(self, node: ast.AST, module: Module) -> tuple[str, str] | None:
        """The module and name of the constant or function an expression names, through its imports."""
        if isinstance(node, ast.Name):
            key = (module.name, node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in module.imports:
            source, member = module.imports[node.value.id]
            key = (source if member is None else f"{source}.{member}", node.attr)
        else:
            return None
        for _ in range(8):
            source = self.index.modules.get(key[0])
            if source is None:
                return None
            if key[1] in source.functions or key[1] in source.assignments:
                return key
            imported = source.imports.get(key[1])
            if not imported or not imported[1]:
                return None
            key = (imported[0], imported[1])
        return None

    def _values(self, module_name: str, name: str) -> list[tuple[ast.AST | None, Definition | None]]:
        """What a module-level constant is assigned, or what a function returns."""
        module = self.index.modules[module_name]
        if name in module.functions:
            definition = module.functions[name]
            return [(node.value, definition) for node in _own_nodes(definition) if isinstance(node, ast.Return) and node.value]
        return [(value, None) for value in module.assignments[name]]

    def symbol(self, module_name: str, name: str, seen: frozenset[tuple[str, str]] = frozenset()) -> frozenset[str]:
        """The modules holding the SQL text of a module-level constant or of what a function returns."""
        key = (module_name, name)
        module = self.index.modules.get(module_name)
        if key in self._found or module is None or key in seen:
            return self._found.get(key, frozenset())
        within = seen | {key}
        if name in module.functions or name in module.assignments:
            own = {module.path} if key in self._fragments else set()
            found = frozenset(own).union(*(
                self._expression(value, module, owner, within) for value, owner in self._values(module_name, name)
            ))
        else:
            imported = module.imports.get(name)
            found = self.symbol(imported[0], imported[1], within) if imported and imported[1] else frozenset()
        # A result found inside a cycle may be partial: only a lookup that started here is final.
        if not seen:
            self._found[key] = found
        return found

    def _expression(self, value: ast.AST, module: Module, owner: Definition | None, seen, bound=frozenset()) -> frozenset[str]:
        found: set[str] = set()
        text: list[str] = []
        pending = [value]
        while pending:
            node = pending.pop()
            if isinstance(node, ast.Constant):
                text.append(node.value if isinstance(node.value, str) else "")
            elif isinstance(node, ast.Call):
                # Only a call that hands text on: a query's rows are not its text.
                pending.append(node.func)
                if isinstance(node.func, ast.Attribute) and node.func.attr in _TEXT_METHODS or self.named(node.func, module, seen):
                    pending.extend([*node.args, *(keyword.value for keyword in node.keywords)])
            elif isinstance(node, ast.Name) and owner is not None and _binding_values(owner, node.id):
                if node.id not in bound:
                    for assigned in _binding_values(owner, node.id):
                        found |= self._expression(assigned, module, owner, seen, bound | {node.id})
            elif named := self.named(node, module, seen):
                found |= named
            else:
                pending.extend(ast.iter_child_nodes(node))
        return frozenset(found | {module.path}) if _SQL_STATEMENT.search(" ".join(reversed(text))) else frozenset(found)

    def named(self, node: ast.AST, module: Module, seen=frozenset()) -> frozenset[str]:
        if isinstance(node, ast.Name):
            return self.symbol(module.name, node.id, seen)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in module.imports:
            source, member = module.imports[node.value.id]
            return self.symbol(source if member is None else f"{source}.{member}", node.attr, seen)
        return frozenset()

    def run_by(self, definition: Definition) -> frozenset[str]:
        """The other modules whose SQL text a definition names."""
        module = self.index.modules[definition.module]
        local = set(_parameter_names(definition))
        found: set[str] = set()
        for node in _own_nodes(definition):
            if isinstance(node, ast.Name) and (node.id in local or _binding_values(definition, node.id)):
                continue
            if isinstance(getattr(node, "ctx", None), ast.Load):
                found |= self.named(node, module)
        return frozenset(found - {definition.path})


def _mentioned(definition: Definition, index: Index) -> tuple[list[Definition], list[Definition]]:
    """The functions a definition hands to a constructor, and every function it names at all.

    A service built from callbacks (`CombineService(publish=lambda **values: persist_moved(...))`) runs them later
    as `self._publish(...)`, which names nothing. Work handed to a thread or executor is an entrypoint of its own.
    """
    resolve = _resolver(definition, index)
    calls = [node for node in _own_nodes(definition) if isinstance(node, ast.Call)]
    launched = {id(part) for call in calls if (work := _launched_callable(call)) for part in ast.walk(work[1])}

    def named(nodes) -> list[Definition]:
        return [
            target for node in nodes
            if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load) and id(node) not in launched
            for target in resolve(node)
        ]

    handed = [
        part for call in calls if index._call_class(call, definition)
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)] for part in ast.walk(argument)
    ]
    return named(handed), named(_own_nodes(definition))


def _change_reach(modules, index, roots, callee_cache) -> tuple[dict[str, dict[str, list[str]]], dict[str, list[str]]]:
    """What a changed file touches beyond the hazards it hosts.

    First, per module whose SQL text others run: those modules, and the entrypoints that reach them; a change to that
    text selects their contracts. Second, per entrypoint every file it may reach: each function that a reached body
    calls or only names, and the files whose SQL text those bodies use. That is most of the services for many routes,
    so it selects nothing: it names what a run leaves out.
    """
    sources = SqlTextSources(index)
    callers: dict[int, list[int]] = {}
    users: dict[str, list[Definition]] = {}
    edges: dict[int, list[int]] = {}
    files: dict[int, set[str]] = {}
    for definition in _all_definitions(modules):
        node = id(definition.node)
        if node not in callee_cache:
            callee_cache[node] = _callees(definition, index)
        handed, mentioned = _mentioned(definition, index)
        # A returned inner function is called where the call graph cannot see it: what holds it reaches it.
        run = [*(callee for callee, *_ in callee_cache[node]), *_facts(definition).nested.values(), *handed]
        for target in run:
            callers.setdefault(id(target.node), []).append(node)
        edges[node] = [id(target.node) for target in [*run, *mentioned]]
        text = sources.run_by(definition)
        files[node] = {definition.path, *text}
        for path in text:
            users.setdefault(path, []).append(definition)
    found = {}
    for path, definitions in sorted(users.items()):
        reached = {id(definition.node) for definition in definitions}
        pending = list(reached)
        while pending:
            for caller in callers.get(pending.pop(), ()):
                if caller not in reached:
                    reached.add(caller)
                    pending.append(caller)
        # A function that only builds the text on is not what runs it.
        runners = {item.path for item in definitions if not sources.symbol(item.module, item.qualname)}
        found[path] = {
            "runners": sorted(runners),
            "entrypoints": sorted({str(entry["key"]) for entry, root in roots if id(root.node) in reached}),
        }
    reach: dict[str, set[str]] = {}
    for entry, root in roots:
        reached = {id(root.node)}
        pending = [id(root.node)]
        while pending:
            for target in edges.get(pending.pop(), ()):
                if target not in reached:
                    reached.add(target)
                    pending.append(target)
        reach.setdefault(str(entry["key"]), {root.path}).update(*(files.get(node, ()) for node in reached))
    return found, {key: sorted(paths) for key, paths in reach.items()}


# Library-state scans. The in-memory library state holds the whole library in
# registered collections (`library_state["albums"]`); a loop, comprehension, or
# copy over one of them is library-sized work. A receiver is library state by
# evidence through the call graph, whatever it is named (see
# LibraryStateEvidence). One local alias (`albums = st.get("albums", [])`) is
# followed.
COPYING_CALLS = {"list", "sorted", "tuple", "set", "dict", "frozenset", "enumerate", "reversed"}
VIEW_METHODS = {"values", "items", "keys", "copy"}


def _library_collection(node: ast.AST, is_state, aliases: dict[str, str], collections: set[str]) -> str | None:
    """The registered collection an expression reads, through copies and views."""
    while True:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in COPYING_CALLS and node.args:
            node = node.args[0]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in VIEW_METHODS and not node.args:
            node = node.func.value
        elif isinstance(node, (ast.BoolOp, ast.IfExp)):
            values = node.values if isinstance(node, ast.BoolOp) else [node.body, node.orelse]
            found = [_library_collection(value, is_state, aliases, collections) for value in values]
            return next((item for item in found if item), None)
        else:
            break
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    key = None
    if isinstance(node, ast.Subscript) and is_state(node.value):
        key = node.slice
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
        if is_state(node.func.value):
            key = node.args[0]
    if isinstance(key, ast.Constant) and key.value in collections:
        return str(key.value)
    return None


_OWN_NODES: dict[int, list[ast.AST]] = {}


def _own_nodes(definition: Definition) -> list[ast.AST]:
    """The definition's nodes outside nested functions and classes."""
    if id(definition.node) in _OWN_NODES:
        return _OWN_NODES[id(definition.node)]
    pending = list(ast.iter_child_nodes(definition.node))
    found = []
    while pending:
        node = pending.pop()
        found.append(node)
        if not isinstance(node, NESTED_SCOPES):
            pending.extend(ast.iter_child_nodes(node))
    _OWN_NODES[id(definition.node)] = found
    return found


# Per-definition name indexes, built once so a lookup by name does not walk the
# body again for every call or receiver it resolves.
_SIMPLE_ASSIGNMENTS: dict[int, dict[str, list[ast.AST]]] = {}
_BINDING_VALUES: dict[int, dict[str, list[ast.AST]]] = {}
_WALK_BINDINGS: dict[int, dict[str, list[ast.AST]]] = {}
_WALK_ASSIGNMENTS: dict[int, list[ast.Assign]] = {}


def _simple_assignments(definition: Definition, name: str) -> list[ast.AST]:
    """Values of the definition's own `name = value` statements, in `_own_nodes` order."""
    index = _SIMPLE_ASSIGNMENTS.get(id(definition.node))
    if index is None:
        index = {}
        for node in _own_nodes(definition):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                index.setdefault(node.targets[0].id, []).append(node.value)
        _SIMPLE_ASSIGNMENTS[id(definition.node)] = index
    return index.get(name, [])


def _binding_values(definition: Definition, name: str) -> list[ast.AST]:
    """Values of the definition's own assignments (annotated ones included)
    with `name` among their direct targets, in `_own_nodes` order."""
    index = _BINDING_VALUES.get(id(definition.node))
    if index is None:
        index = {}
        for node in _own_nodes(definition):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                for bound in dict.fromkeys(target.id for target in _binding_targets(node) if isinstance(target, ast.Name)):
                    index.setdefault(bound, []).append(node.value)
        _BINDING_VALUES[id(definition.node)] = index
    return index.get(name, [])


def _walk_bindings(definition: Definition, name: str) -> list[ast.AST]:
    """Nodes anywhere under the definition (nested scopes included) that bind
    `name` in one of their targets, in `ast.walk` order."""
    index = _WALK_BINDINGS.get(id(definition.node))
    if index is None:
        index = {}
        for item in ast.walk(definition.node):
            for bound in dict.fromkeys(
                inner.id for target in _binding_targets(item) for inner in ast.walk(target) if isinstance(inner, ast.Name)
            ):
                index.setdefault(bound, []).append(item)
        _WALK_BINDINGS[id(definition.node)] = index
    return index.get(name, [])


def _walk_assignments(definition: Definition) -> list[ast.Assign]:
    """Every `name = value` under the definition (nested scopes included), in `ast.walk` order."""
    found = _WALK_ASSIGNMENTS.get(id(definition.node))
    if found is None:
        found = [
            node for node in ast.walk(definition.node)
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
        ]
        _WALK_ASSIGNMENTS[id(definition.node)] = found
    return found


class LibraryStateEvidence:
    """Which values are the app's library state, proven through the call graph.

    Evidence is a `.library_state` attribute (`request.app.state.library_state`);
    a call of a getter that returns library state (`_library_state(request)`,
    found by its returns); a parameter or local bound from such a value
    (`st = get_state()`); a getter parameter whose call sites pass a getter or a
    lambda returning library state (`get_state=lambda: _library_state(request)`);
    and a parameter whose call sites pass library state or one of its registered
    collections (`updated_file_cache=st["file_cache"]`). The facts are solved to
    a fixpoint over every call site.
    """

    def __init__(self, modules: list[Module], index: Index, collections: set[str]):
        self.index = index
        self.collections = collections
        self.getters: set[int] = set()
        self.state_params: dict[int, set[str]] = {}
        self.getter_params: dict[int, set[str]] = {}
        self.collection_params: dict[int, dict[str, str]] = {}
        self._caller_views: dict[tuple[int, frozenset[str] | None], tuple[object, dict[str, str]]] = {}
        definitions = list(_all_definitions(modules)) if collections else []
        # A nested function reads its enclosing function's parameters and locals.
        self.parents: dict[int, Definition] = {
            id(nested.node): item for item in definitions for nested in _facts(item).nested.values()
        }
        returns = {id(item.node): [node.value for node in _own_nodes(item) if isinstance(node, ast.Return) and node.value is not None] for item in definitions}
        changed = True
        while changed:
            changed = False
            for definition in definitions:
                is_state = self._state_predicate(definition)
                if id(definition.node) not in self.getters and any(is_state(value) for value in returns[id(definition.node)]):
                    self.getters.add(id(definition.node))
                    changed = True
                resolve = _resolver(definition, index)
                aliases = self.aliases(definition, is_state)
                for node, _ in _facts(definition).calls:
                    for target in resolve(node.func, call=node):
                        for parameter, argument in _bound_arguments(node, target):
                            if is_state(argument):
                                changed |= self._add(self.state_params, target, parameter)
                            elif self._is_getter(argument, definition, is_state):
                                changed |= self._add(self.getter_params, target, parameter)
                            elif collection := _library_collection(argument, is_state, aliases, collections):
                                known = self.collection_params.setdefault(id(target.node), {})
                                if parameter not in known:
                                    known[parameter] = collection
                                    changed = True
                        changed |= self._forward_keywords(node, definition, target)

    def _forward_keywords(self, node: ast.Call, definition: Definition, target: Definition) -> bool:
        """`target(**kwargs)` inside a definition that collected `**kwargs`
        passes on what its callers put there (`get_state=lambda: ...` given to
        a queueing helper reaches the finalizer it calls)."""
        kwarg = definition.node.args.kwarg
        if kwarg is None or not any(item.arg is None and isinstance(item.value, ast.Name) and item.value.id == kwarg.arg for item in node.keywords):
            return False
        names = set(_parameter_names(target))
        explicit = {item.arg for item in node.keywords if item.arg is not None}
        changed = False
        for facts in (self.state_params, self.getter_params):
            for name in list(facts.get(id(definition.node), ())):
                key = name.removeprefix("**")
                if name.startswith("**") and key not in explicit:
                    parameter = key if key in names else f"**{key}" if target.node.args.kwarg else None
                    if parameter is not None:
                        changed |= self._add(facts, target, parameter)
        for name, collection in list(self.collection_params.get(id(definition.node), {}).items()):
            key = name.removeprefix("**")
            if name.startswith("**") and key not in explicit:
                parameter = key if key in names else f"**{key}" if target.node.args.kwarg else None
                known = self.collection_params.setdefault(id(target.node), {})
                if parameter is not None and parameter not in known:
                    known[parameter] = collection
                    changed = True
        return changed

    def _enclosing(self, definition: Definition):
        """The functions a nested definition closes over, innermost first."""
        parent = self.parents.get(id(definition.node))
        while parent is not None:
            yield parent
            parent = self.parents.get(id(parent.node))

    def _closure_facts(self, facts: dict[int, set[str]], definition: Definition) -> set[str]:
        """The names a definition sees with a fact: its own parameters, and
        those of the functions it closes over that it does not shadow."""
        own = set(_parameter_names(definition))
        found = set(facts.get(id(definition.node), set()))
        for parent in self._enclosing(definition):
            found |= {name for name in facts.get(id(parent.node), set()) if name not in own}
            own |= set(_parameter_names(parent))
        return found

    @staticmethod
    def _add(facts: dict[int, set[str]], target: Definition, parameter: str) -> bool:
        known = facts.setdefault(id(target.node), set())
        if parameter in known:
            return False
        known.add(parameter)
        return True

    def _calls_getter(self, node: ast.Call, definition: Definition) -> bool:
        func = node.func
        if isinstance(func, ast.Name) and func.id in self._closure_facts(self.getter_params, definition):
            return True
        return any(id(target.node) in self.getters for target in _resolver(definition, self.index)(func))

    def _state_predicate(self, definition: Definition):
        """`is_state(expr)` for expressions inside `definition`."""
        # A `library_state` parameter or local keeps counting as evidence
        # where its callers cannot be resolved.
        names = self._closure_facts(self.state_params, definition) | ({"library_state"} & set(_parameter_names(definition)))

        def is_state(node: ast.AST) -> bool:
            if isinstance(node, ast.Name):
                return node.id in names
            if isinstance(node, ast.Attribute):
                return node.attr == "library_state"
            return isinstance(node, ast.Call) and (_call_name(node)[1] == "_library_state" or self._calls_getter(node, definition))

        # Assignments in nested functions count too: closures read them.
        assignments = sorted(_walk_assignments(definition), key=lambda node: node.lineno)
        for assignment in assignments:
            if is_state(assignment.value) or assignment.targets[0].id == "library_state":
                names.add(assignment.targets[0].id)
        return is_state

    def _is_getter(self, node: ast.AST, definition: Definition, is_state) -> bool:
        if isinstance(node, ast.Lambda):
            return is_state(node.body)
        if isinstance(node, ast.Name) and node.id in self._closure_facts(self.getter_params, definition):
            return True
        return isinstance(node, (ast.Name, ast.Attribute)) and any(
            id(target.node) in self.getters for target in _resolver(definition, self.index)(node)
        )

    def aliases(self, definition: Definition, is_state, bound: frozenset[str] | None = None) -> dict[str, str]:
        """Names that hold a library-state collection. `bound`, when known, is
        the parameters the call being followed passed a collection for: another
        caller passing the whole file cache to the same parameter does not make
        this call's argument one."""
        own = set(_parameter_names(definition))
        aliases = {}
        for parent in reversed(list(self._enclosing(definition))):
            aliases.update({name: collection for name, collection in self.collection_params.get(id(parent.node), {}).items() if name not in own})
        aliases.update({
            name: collection for name, collection in self.collection_params.get(id(definition.node), {}).items()
            if bound is None or name in bound
        })
        for node in _walk_assignments(definition):
            collection = _library_collection(node.value, is_state, {}, self.collections)
            if collection:
                aliases[node.targets[0].id] = collection
        return aliases

    def scans(self, definition: Definition, bound: frozenset[str] | None = None) -> list[dict[str, object]]:
        if not self.collections:
            return []
        is_state = self._state_predicate(definition)
        aliases = self.aliases(definition, is_state, bound)
        hazards = []
        seen = set()
        for item in ast.walk(definition.node):
            sources = []
            if isinstance(item, (ast.For, ast.AsyncFor)):
                sources = [item.iter]
            elif isinstance(item, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                sources = [generator.iter for generator in item.generators]
            elif isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id in COPYING_CALLS and item.args:
                sources = [item.args[0]]
            for source in sources:
                collection = _library_collection(source, is_state, aliases, self.collections)
                if collection and (source.lineno, collection) not in seen:
                    seen.add((source.lineno, collection))
                    hazards.append({
                        "rule": "BI-04",
                        "operation": f"library-state-scan:{collection}",
                        "path": definition.path,
                        "function": definition.qualname,
                        "line": source.lineno,
                        "enumeration": False,
                    })
        return hazards

    def bound_collections(self, caller: Definition, caller_bound: frozenset[str] | None, call: ast.Call, callee: Definition) -> frozenset[str] | None:
        """The callee parameters this call passes a library-state collection
        for, or None when the call does not bind the callee's parameters
        directly (a dispatch, a lambda or a callable argument)."""
        if not self.collections or not any(target.node is callee.node for target in _resolver(caller, self.index)(call.func)):
            return None
        key = (id(caller.node), caller_bound)
        if key not in self._caller_views:
            is_state = self._state_predicate(caller)
            self._caller_views[key] = (is_state, self.aliases(caller, is_state, caller_bound))
        is_state, aliases = self._caller_views[key]
        return frozenset(
            parameter for parameter, argument in _bound_arguments(call, callee)
            if _library_collection(argument, is_state, aliases, self.collections)
        )

    def scan_calls(self, definition: Definition, bound: frozenset[str] | None = None) -> dict[int, tuple[str, int]]:
        """Calls made once per item of a loop or comprehension over a library
        state collection in this definition: {id(call): (collection, loop line)}."""
        if not self.collections:
            return {}
        is_state = self._state_predicate(definition)
        aliases = self.aliases(definition, is_state, bound)
        found: dict[int, tuple[str, int]] = {}
        for item in _own_nodes(definition):
            if isinstance(item, (ast.For, ast.AsyncFor)):
                sources, bodies = [item.iter], [item.body]
            elif isinstance(item, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                sources = [item.generators[0].iter]
                bodies = [
                    *([item.key, item.value] if isinstance(item, ast.DictComp) else [item.elt]),
                    *(condition for generator in item.generators for condition in generator.ifs),
                    *(generator.iter for generator in item.generators[1:]),
                ]
            else:
                continue
            collection = _library_collection(sources[0], is_state, aliases, self.collections)
            if not collection:
                continue
            # A block that leaves the function (`return`, `raise`) or ends the
            # scan (`break` outside a nested loop) runs at most once per scan.
            pending = [(body, False) for body in bodies]
            while pending:
                node, nested_loop = pending.pop()
                if isinstance(node, list):
                    last = node[-1] if node else None
                    if isinstance(last, (ast.Return, ast.Raise)) or (isinstance(last, ast.Break) and not nested_loop):
                        continue
                    pending.extend((child, nested_loop) for child in node)
                    continue
                if isinstance(node, (*NESTED_SCOPES, ast.Lambda)):
                    continue
                if isinstance(node, ast.Call):
                    found.setdefault(id(node), (collection, sources[0].lineno))
                inner = nested_loop or isinstance(node, LOOP_NODES)
                for name in node._fields:
                    value = getattr(node, name, None)
                    if isinstance(value, list):
                        pending.append(([child for child in value if isinstance(child, ast.AST)], inner))
                    elif isinstance(value, ast.AST):
                        pending.append((value, inner))
        return found


# Per-item work that turns a scan of the whole library state into library-sized
# I/O: a filesystem or media probe, or a database call, for every cached item.
SCAN_IO_FAMILIES = frozenset({"filesystem", "media", "database"})


def _local_callable_bindings(definition: Definition, name: str) -> list[ast.AST]:
    """The callables a local name is bound to, when every binding in the
    definition names one (`respond = _cover_response`), else none: a local
    bound to a call result or a parameter is not followed."""
    values = _simple_assignments(definition, name)
    if not values or not all(isinstance(value, (ast.Name, ast.Attribute)) for value in values):
        return []
    return values


def _accepts_call(method: Definition, call: ast.Call) -> bool:
    """Whether a method call's arguments can bind the method's parameters
    (its receiver excluded): no required parameter left unfilled and no
    surplus positional argument. Unpacked arguments may fill anything."""
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(keyword.arg is None for keyword in call.keywords):
        return True
    arguments = method.node.args
    positional = [*arguments.posonlyargs, *arguments.args]
    if positional and positional[0].arg in {"self", "cls"}:
        positional = positional[1:]
    if len(call.args) > len(positional) and arguments.vararg is None:
        return False
    named = {keyword.arg for keyword in call.keywords}
    required = positional[: len(positional) - len(arguments.defaults)]
    if any(parameter.arg not in named for parameter in required[len(call.args):]):
        return False
    return all(
        parameter.arg in named
        for parameter, default in zip(arguments.kwonlyargs, arguments.kw_defaults)
        if default is None
    )


def _visible_nested(definition: Definition) -> dict[str, Definition]:
    """Nested functions a definition can call by name: its own, then those of
    the functions it is nested in (a sibling closure such as `resolved_cover`
    called from `cover_identity`), innermost first."""
    visible: dict[str, Definition] = {}
    current: Definition | None = definition
    while current is not None:
        for name, nested in _facts(current).nested.items():
            visible.setdefault(name, nested)
        current = _PARENTS.get(id(current.node))
    return visible


def _resolver(definition: Definition, index: Index):
    nested = _visible_nested(definition)

    def resolve(target: ast.AST | None, seen: frozenset[str] = frozenset(), call: ast.Call | None = None) -> list[Definition]:
        if target is None:
            return []
        if isinstance(target, ast.Name) and target.id in nested:
            return [nested[target.id]]
        found = index.resolve(target, definition, call)
        if found or not isinstance(target, ast.Name) or target.id in seen:
            return found
        # A local alias of one or more functions (`respond = _legacy_cover_response`).
        return [
            item
            for value in _local_callable_bindings(definition, target.id)
            for item in resolve(value, seen | {target.id})
        ]

    return resolve


def _lambda_calls(node: ast.Lambda) -> list[ast.Call]:
    """The calls a lambda's body makes when it runs (not those of a nested lambda)."""
    found = []
    pending = [node.body]
    while pending:
        item = pending.pop()
        if isinstance(item, ast.Lambda):
            continue
        if isinstance(item, ast.Call):
            found.append(item)
        pending.extend(ast.iter_child_nodes(item))
    return found


def _invoked_arguments(node: ast.Call, targets: list[Definition], definition: Definition) -> list[ast.AST]:
    """Callable arguments a call runs before it returns: one passed for a
    parameter the callee calls (`_post_commit_value(warnings, stage, callback)`
    calling `callback()`), or one passed to a local bound to a lambda that
    calls its own parameter (`guard = run_guard or (lambda action: action())`)."""
    arguments = []
    for target in targets:
        called = _called_parameters(target)
        # Sorted here and below: a set's order follows the hash seed, and the discovery must not change between runs.
        for parameter in sorted(called):
            argument = _argument_for(node, target, parameter)
            if argument is not None:
                arguments.append(argument)
        options = _CALLED_OPTIONS.get(id(target.node), {})
        arguments.extend(_option_arguments(node, target, definition, called, options)[0])
    if not targets and isinstance(node.func, ast.Name):
        for assignment in _own_nodes(definition):
            if not (isinstance(assignment, ast.Assign) and len(assignment.targets) == 1
                    and isinstance(assignment.targets[0], ast.Name) and assignment.targets[0].id == node.func.id):
                continue
            for guard in (item for item in ast.walk(assignment.value) if isinstance(item, ast.Lambda)):
                called = {call.func.id for call in _lambda_calls(guard) if isinstance(call.func, ast.Name)}
                for position, parameter in enumerate(guard.args.args):
                    if parameter.arg in called and position < len(node.args):
                        arguments.append(node.args[position])
    return arguments


def _callees(definition: Definition, index: Index) -> list[tuple[Definition, bool, int, ast.Call]]:
    """What each call runs, with whether it runs per loop item, its line and
    the call. A callable the call itself runs (see `_invoked_arguments`) is
    followed too: a lambda through its body (`_post_commit_value(..., lambda:
    guard(refresh_runtime_state), ...)` runs `refresh_runtime_state` here), and
    a nested or module function passed by name (`expand(url,
    log_event=log_app_event)` runs `log_app_event` wherever `expand` calls
    `log_event`)."""
    found = []
    resolve = _resolver(definition, index)
    pending = deque(_facts(definition).calls)
    seen: set[int] = set()
    while pending:
        node, in_loop = pending.popleft()
        if id(node) in seen:
            continue
        seen.add(id(node))
        targets = resolve(node.func, call=node)
        found.extend((target, in_loop, node.lineno, node) for target in targets)
        _, name = _call_name(node)
        position = SYNCHRONOUS_DISPATCH.get(name)
        dispatched = _context_run_target(node.args, position) if position is not None and len(node.args) > position else None
        submit = _awaited_submit(node)
        if submit is not None and submit.args:
            dispatched = _context_run_target(submit.args, 0)
        if dispatched is not None:
            found.extend((target, in_loop, node.lineno, node) for target in resolve(_callable_target(dispatched)))
        for argument in _invoked_arguments(node, targets, definition):
            if isinstance(argument, ast.Lambda):
                pending.extend((call, in_loop) for call in _lambda_calls(argument))
            else:
                found.extend((target, in_loop, node.lineno, node) for target in resolve(_callable_target(argument)))
        found.extend((method, in_loop, node.lineno, node) for method in _dispatched_by_name(node, targets, index))
    return found


def _getattr_parameters(definition: Definition) -> set[str]:
    """Parameters the function looks a method up by (`method = getattr(service, method_name, None)`)."""
    parameters = set(_parameter_names(definition))
    return {
        item.args[1].id for item in _own_nodes(definition)
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id == "getattr"
        and len(item.args) >= 2 and isinstance(item.args[1], ast.Name) and item.args[1].id in parameters
    }


def _dispatched_by_name(node: ast.Call, targets: list[Definition], index: Index) -> list[Definition]:
    """A method a call names by string for a callee that looks it up with `getattr`
    (`_call_service(request, "list_present_artist_review")`): the app method of that name runs (audit 2026-12-09:
    without this, a route reaching SQL through a name-dispatched service was never walked)."""
    found = []
    for target in targets:
        for parameter in _getattr_parameters(target):
            argument = _argument_for(node, target, parameter)
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str) and argument.value not in PROTOCOL_METHODS:
                found.extend(index.methods_by_name.get(argument.value, []))
    return found


def _loop_calls(definition: Definition, index: Index) -> list[tuple[ast.Call, list[Definition]]]:
    """Calls that run on the caller's thread, each with the definitions it runs.

    A callable handed to a thread (`run_in_threadpool`, `asyncio.to_thread`,
    `anyio.to_thread.run_sync`, `loop.run_in_executor`, `executor.submit`) runs
    elsewhere: neither it nor a lambda passed with it is followed, unless
    `.result()` waits for the submitted work.
    """
    resolve = _resolver(definition, index)
    calls = [node for node, _ in _facts(definition).calls]
    waited = {id(submit): submit for node in calls if (submit := _awaited_submit(node)) is not None and submit.args}
    offloaded: set[int] = set()
    for node in calls:
        if _call_name(node)[1] in OFFLOADING_CALLS and id(node) not in waited:
            offloaded.add(id(node))
            for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
                if isinstance(argument, ast.Lambda):
                    offloaded.update(id(item) for item in ast.walk(argument.body) if isinstance(item, ast.Call))
    found = []
    for node in calls:
        if id(node) in offloaded:
            continue
        targets = resolve(node.func, call=node)
        # A callable argument the callee calls through its parameter
        # (`revert(config, load_keys=load_ignored_keys)`) runs here too.
        for target in list(targets):
            for parameter in sorted(_called_parameters(target)):
                argument = _argument_for(node, target, parameter)
                if argument is not None:
                    targets.extend(resolve(_callable_target(argument)))
        found.append((node, targets))
    found.extend((submit, resolve(_callable_target(_context_run_target(submit.args, 0)))) for submit in waited.values())
    return found


def _directly_called_parameters(definition: Definition) -> set[str]:
    parameters = set(_parameter_names(definition))
    return {node.func.id for node, _ in _facts(definition).calls if isinstance(node.func, ast.Name) and node.func.id in parameters}


def _called_parameters(definition: Definition) -> set[str]:
    """Parameters the definition calls, itself or through a helper it passes
    them to (`outer(action)` handing `action` to `inner`, which calls it)."""
    found = _CALLED_PARAMETERS.get(id(definition.node))
    return found if found is not None else _directly_called_parameters(definition)


def _option_sources(
    mapping: ast.AST, definition: Definition, key: str, seen: set[tuple[int, str]]
) -> tuple[list[ast.AST], list[tuple[Definition, str]]]:
    """What a mapping can hold under `key`: the values written for it, and the parameters, each with
    its definition, that the mapping is built from. A closure reads the local of the function around it."""
    values: list[ast.AST] = []
    parameters: list[tuple[Definition, str]] = []
    parts: list[tuple[ast.AST, Definition]] = []
    if isinstance(mapping, ast.Dict):
        for name, value in zip(mapping.keys, mapping.values):
            if name is None:
                parts.append((value, definition))
            elif isinstance(name, ast.Constant) and name.value == key:
                values.extend([value.body, value.orelse] if isinstance(value, ast.IfExp) else [value])
    elif isinstance(mapping, ast.IfExp):
        parts.extend([(mapping.body, definition), (mapping.orelse, definition)])
    elif isinstance(mapping, ast.BinOp) and isinstance(mapping.op, ast.BitOr):
        parts.extend([(mapping.left, definition), (mapping.right, definition)])
    elif isinstance(mapping, ast.Name):
        owner: Definition | None = definition
        while owner is not None and (id(owner.node), mapping.id) not in seen:
            seen.add((id(owner.node), mapping.id))
            kwarg = owner.node.args.kwarg
            bound = mapping.id in _parameter_names(owner) or (kwarg is not None and kwarg.arg == mapping.id)
            if bound:
                parameters.append((owner, mapping.id))
            for node in _own_nodes(owner):
                if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                    continue
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(target, ast.Name) and target.id == mapping.id:
                        bound = True
                        parts.append((node.value, owner))
                    elif (
                        isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                        and target.value.id == mapping.id
                        and isinstance(target.slice, ast.Constant) and target.slice.value == key
                    ):
                        values.append(node.value)
            if bound:
                break
            owner = _PARENTS.get(id(owner.node))
    for part, owner in parts:
        more_values, more_parameters = _option_sources(part, owner, key, seen)
        values.extend(more_values)
        parameters.extend(more_parameters)
    return values, parameters


def _option_arguments(
    node: ast.Call, target: Definition, definition: Definition, called: set[str], options: dict[str, set[str]]
) -> tuple[list[ast.AST], list[tuple[Definition, str, str]]]:
    """The callables a call hands over inside mappings for the target to call (`run(**options)`,
    `run(options)` where run unpacks it), and the caller's (parameter, key) pairs they can come from."""
    unpacked = [keyword.value for keyword in node.keywords if keyword.arg is None]
    sought = [
        (mapping, parameter)
        for parameter in sorted(called)
        if parameter in _parameter_names(target) and _argument_for(node, target, parameter) is None
        for mapping in unpacked
    ]
    values: list[ast.AST] = []
    kwarg = target.node.args.kwarg
    for parameter, keys in options.items():
        if kwarg is not None and parameter == kwarg.arg:
            for key in sorted(keys):
                named = [keyword.value for keyword in node.keywords if keyword.arg == key]
                values.extend(named)
                if not named:
                    sought.extend((mapping, key) for mapping in unpacked)
        elif (argument := _argument_for(node, target, parameter)) is not None:
            sought.extend((argument, key) for key in sorted(keys))
    parameters: list[tuple[Definition, str, str]] = []
    for mapping, key in sought:
        found, sources = _option_sources(mapping, definition, key, set())
        values.extend(found)
        parameters.extend((owner, name, key) for owner, name in sources)
    return values, parameters


def _compute_called_parameters(modules: list[Module], index: Index) -> None:
    """`_called_parameters` and `_CALLED_OPTIONS` for every definition, to a fixpoint."""
    definitions = list(_all_definitions(modules))
    called = {id(definition.node): _directly_called_parameters(definition) for definition in definitions}
    options: dict[int, dict[str, set[str]]] = {}
    changed = True
    while changed:
        changed = False
        for definition in definitions:
            parameters = set(_parameter_names(definition))
            own = called[id(definition.node)]
            resolve = _resolver(definition, index)
            for node, _ in _facts(definition).calls:
                for target in resolve(node.func, call=node):
                    for parameter in sorted(called.get(id(target.node), ())):
                        argument = _argument_for(node, target, parameter)
                        if isinstance(argument, ast.Name) and argument.id in parameters and argument.id not in own:
                            own.add(argument.id)
                            changed = True
                    values, sources = _option_arguments(
                        node, target, definition,
                        set(called.get(id(target.node), ())), dict(options.get(id(target.node), {})),
                    )
                    for value in values:
                        if isinstance(value, ast.Name) and value.id in parameters and value.id not in own:
                            own.add(value.id)
                            changed = True
                    for owner, name, key in sources:
                        keys = options.setdefault(id(owner.node), {}).setdefault(name, set())
                        if key not in keys:
                            keys.add(key)
                            changed = True
    _CALLED_PARAMETERS.update(called)
    _CALLED_OPTIONS.update(options)


def _awaited_call_ids(definition: Definition) -> set[int]:
    pending = list(ast.iter_child_nodes(definition.node))
    awaited = set()
    while pending:
        node = pending.pop()
        if isinstance(node, NESTED_SCOPES):
            continue
        if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
            awaited.add(id(node.value))
        pending.extend(ast.iter_child_nodes(node))
    return awaited


class EventLoopAnalysis:
    """Blocking work an `async def` runs on the event loop (BI-08).

    Uvicorn runs every `async def` route, websocket and middleware on the one
    event-loop thread, so a synchronous call made there (not awaited and not
    handed to a thread) stalls every other request until it returns. The chain
    of such calls is followed through sync helpers to a blocking operation: a
    database connection or DB-API call, filesystem or media I/O (changes
    included), a subprocess, `time.sleep` or a wait on a thread, event, queue
    or future, synchronous HTTP, a PIL image open, formatting a traceback (a
    logger's `exc_info`, `stack_info` or `exception()`, or the `traceback`
    module's formatters, which read every frame's source file), or registered
    library-scale work. A coroutine called from the chain runs on the loop too
    and is followed as part of it.
    """

    def __init__(self, index: Index, library_scale: set[str]):
        self.index = index
        self.library_scale = library_scale
        self._witnesses: dict[int, tuple[str, str, str, int, list[str]] | None] = {}

    def _direct_operation(self, definition: Definition) -> tuple[str, str, int] | None:
        if definition.key in self.library_scale:
            return "library-scale", definition.key, definition.node.lineno
        module = self.index.modules[definition.module]
        blocking = [
            (*found, node.lineno) for node, _ in _facts(definition).calls
            if (found := _blocking_operation(node, module, definition)) is not None
        ]
        blocking += [("wait", operation, line) for operation, line in _lock_waits(definition, module)]
        return min(blocking, key=lambda item: item[2]) if blocking else None

    def witness(self, start: Definition) -> tuple[str, str, str, int, list[str]] | None:
        """The nearest blocking operation a synchronous call of `start` runs:
        (family, operation, path, line, chain of definitions after `start`)."""
        if id(start.node) in self._witnesses:
            return self._witnesses[id(start.node)]
        queue = deque([(start, [])])
        seen = {id(start.node)}
        found = None
        while queue:
            current, via = queue.popleft()
            direct = self._direct_operation(current)
            if direct is not None:
                found = (direct[0], direct[1], current.path, direct[2], via)
                break
            for _, targets in _loop_calls(current, self.index):
                for target in targets:
                    if isinstance(target.node, ast.AsyncFunctionDef) or id(target.node) in seen:
                        continue
                    seen.add(id(target.node))
                    queue.append((target, [*via, target.qualname]))
        self._witnesses[id(start.node)] = found
        return found

    def find_locks_held_across_io(self, modules: list[Module]) -> None:
        """Records each thread lock some `with lock:` body holds across
        blocking work (I/O, or taking another such lock; not waiting on an
        event or condition, which releases nothing it holds): taking that
        lock may wait for the whole I/O. Repeated until no new lock is found,
        since holding one such lock while taking another holds across it too."""
        definitions = list(_all_definitions(modules))
        while True:
            self._witnesses.clear()
            found = False
            for definition in definitions:
                module = self.index.modules[definition.module]
                resolve = _resolver(definition, self.index)
                for statement, _kind, key in _lock_blocks(definition, module):
                    if key is None or key in _LOCKS_HELD_ACROSS_IO:
                        continue
                    witness = self._held_work(statement, definition, module, resolve)
                    if witness is not None:
                        _LOCKS_HELD_ACROSS_IO[key] = witness
                        found = True
            if not found:
                self._witnesses.clear()
                return

    def _held_work(self, statement: ast.With, definition: Definition, module: Module, resolve) -> str | None:
        calls = []
        pending = list(statement.body)
        while pending:
            node = pending.pop()
            if isinstance(node, (*NESTED_SCOPES, ast.Lambda)):
                continue
            if isinstance(node, ast.Call):
                calls.append(node)
            pending.extend(ast.iter_child_nodes(node))
        for node in sorted(calls, key=lambda item: (item.lineno, item.col_offset)):
            direct = _blocking_operation(node, module, definition)
            if direct is not None and (direct[0] != "wait" or direct[1].endswith(".acquire")):
                return f"{direct[1]}@{definition.path}:{node.lineno}"
            for target in resolve(node.func, call=node):
                if isinstance(target.node, ast.AsyncFunctionDef):
                    continue
                witness = self.witness(target)
                if witness is not None and (witness[0] != "wait" or witness[1].endswith(".acquire")):
                    return f"{witness[1]}@{witness[2]}:{witness[3]}"
        return None

    def hazards(self, entry: dict[str, object], root: Definition) -> list[dict[str, object]]:
        if not isinstance(root.node, ast.AsyncFunctionDef):
            return []
        found = []
        queue = deque([(root, [])])
        seen = {id(root.node)}
        while queue:
            current, via = queue.popleft()
            awaited = _awaited_call_ids(current)
            module = self.index.modules[current.module]
            # `with lock:` on a thread lock waits on the loop thread itself.
            for operation, line in _lock_waits(current, module):
                found.append({
                    "rule": "BI-08",
                    "operation": f"event-loop-blocking:wait:{operation}@{current.path}:{line}",
                    "path": current.path,
                    "function": current.qualname,
                    "line": line,
                    "entrypoint": entry["key"],
                    "depth": "indirect" if via else "direct",
                    "via": list(via),
                    "reject": True,
                })
            for node, targets in _loop_calls(current, self.index):
                blocking = []
                if id(node) not in awaited and (direct := _blocking_operation(node, module, current)) is not None:
                    blocking.append((*direct, current.path, node.lineno, []))
                if id(node) in awaited and any(isinstance(target.node, ast.AsyncFunctionDef) for target in targets):
                    # An awaited call resolved by name (`await stream.decoder.finish()`) runs a coroutine
                    # function: a synchronous method of the same name elsewhere is not what it awaits.
                    targets = [target for target in targets if isinstance(target.node, ast.AsyncFunctionDef)]
                for target in targets:
                    if isinstance(target.node, ast.AsyncFunctionDef):
                        if id(target.node) not in seen:
                            seen.add(id(target.node))
                            queue.append((target, [*via, target.qualname]))
                    elif (witness := self.witness(target)) is not None:
                        family, operation, path, line, chain = witness
                        blocking.append((family, operation, path, line, [target.qualname, *chain]))
                for family, operation, path, line, chain in blocking[:1]:
                    found.append({
                        "rule": "BI-08",
                        "operation": f"event-loop-blocking:{family}:{operation}@{path}:{line}",
                        "path": current.path,
                        "function": current.qualname,
                        "line": node.lineno,
                        "entrypoint": entry["key"],
                        "depth": "indirect" if via or chain else "direct",
                        "via": [*via, *chain],
                        "reject": True,
                    })
        return found


def _all_definitions(modules: list[Module]):
    """Every function and method, nested definitions included."""
    pending = [
        definition
        for module in modules
        for definition in [*module.functions.values(), *(item for methods in module.methods.values() for item in methods.values())]
    ]
    while pending:
        definition = pending.pop()
        yield definition
        pending.extend(_facts(definition).nested.values())


def _parameter_names(definition: Definition) -> list[str]:
    arguments = definition.node.args
    return [argument.arg for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]]


def _argument_for(node: ast.Call, definition: Definition, parameter: str) -> ast.AST | None:
    """The argument a call passes for one parameter of the called definition."""
    for keyword in node.keywords:
        if keyword.arg == parameter:
            return keyword.value
    names = _parameter_names(definition)
    positional = [*definition.node.args.posonlyargs, *definition.node.args.args]
    # `self.method(x)` and `cls.method(x)` bind the receiver to the first parameter.
    offset = 1 if definition.class_name and positional and positional[0].arg in {"self", "cls"} and isinstance(node.func, ast.Attribute) else 0
    position = names.index(parameter) - offset if parameter in names[: len(positional)] else -1
    if 0 <= position < len(node.args) and not any(isinstance(arg, ast.Starred) for arg in node.args[: position + 1]):
        return node.args[position]
    return None


def _bound_arguments(node: ast.Call, definition: Definition) -> list[tuple[str, ast.AST]]:
    """(parameter, argument) for each argument a call binds; a keyword the
    definition does not name lands in its `**kwargs` as `**<keyword>`."""
    names = _parameter_names(definition)
    bound = [(name, argument) for name in names if (argument := _argument_for(node, definition, name)) is not None]
    if definition.node.args.kwarg is not None:
        bound.extend((f"**{item.arg}", item.value) for item in node.keywords if item.arg is not None and item.arg not in names)
    return bound


def _launcher_parameters(modules: list[Module], index: Index) -> dict[int, dict[str, str]]:
    """Helpers that launch one of their own parameters in the background
    (`_queue(config, key, action)` submitting `action` to an executor), to a
    fixpoint: a helper that passes its parameter to another launcher launches it
    too. Maps each helper's node id to {parameter: trigger}."""
    definitions = list(_all_definitions(modules))
    launchers: dict[int, dict[str, str]] = {}
    changed = True
    while changed:
        changed = False
        for definition in definitions:
            parameters = set(_parameter_names(definition))
            facts = _facts(definition)
            resolve = _resolver(definition, index)
            awaited = {id(submit) for node, _ in facts.calls if (submit := _awaited_submit(node)) is not None}
            for node, _ in facts.calls:
                handed: list[tuple[str, ast.AST]] = []
                launched = None if id(node) in awaited else _launched_callable(node)
                if launched is not None:
                    handed.append(launched)
                for callee in resolve(node.func, call=node):
                    for parameter, trigger in launchers.get(id(callee.node), {}).items():
                        argument = _argument_for(node, callee, parameter)
                        if argument is not None:
                            handed.append((trigger, argument))
                for trigger, argument in handed:
                    if isinstance(argument, ast.Name) and argument.id in parameters:
                        own = launchers.setdefault(id(definition.node), {})
                        if argument.id not in own:
                            own[argument.id] = trigger
                            changed = True
    return launchers


def _launched_entrypoints(module: Module, index: Index, launchers: dict[int, dict[str, str]]) -> list[tuple[str, Definition]]:
    """Background entrypoints found by how they start: thread and executor
    targets, including a lambda, `partial`, or function passed to a helper that
    launches that parameter, and coroutine functions with a `while` loop started
    as event-loop tasks."""
    found = []
    for definition in _all_definitions([module]):
        facts = _facts(definition)
        resolve = _resolver(definition, index)
        awaited = {id(submit) for node, _ in facts.calls if (submit := _awaited_submit(node)) is not None}
        for node, _ in facts.calls:
            launched = None if id(node) in awaited else _launched_callable(node)
            handed = [launched] if launched is not None else []
            for callee in resolve(node.func, call=node):
                for parameter, trigger in launchers.get(id(callee.node), {}).items():
                    argument = _argument_for(node, callee, parameter)
                    if argument is not None:
                        handed.append((trigger, argument))
            for trigger, target in handed:
                found.extend(
                    (trigger, callee) for callee in resolve(_callable_target(target))
                    # A task is an entrypoint of its own when it loops: a one-shot task a route
                    # starts is judged as part of that route.
                    if trigger != "task" or (
                        isinstance(callee.node, ast.AsyncFunctionDef) and _facts(callee).has_while
                    )
                )
    return found


def _route_triggers(node: ast.AST) -> list[str]:
    triggers = []
    for decorator in getattr(node, "decorator_list", []):
        if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
            continue
        method = decorator.func.attr
        if not decorator.args or not isinstance(decorator.args[0], ast.Constant) or not isinstance(decorator.args[0].value, str):
            continue
        route = decorator.args[0].value
        if method in ROUTE_METHODS:
            triggers.append(f"{method.upper()} {route}")
        elif method == "websocket":
            triggers.append(f"WEBSOCKET {route}")
        elif method == "middleware":
            triggers.append(f"MIDDLEWARE {route}")
        elif method == "api_route":
            methods = ["GET"]
            for keyword in decorator.keywords:
                if keyword.arg == "methods" and isinstance(keyword.value, (ast.List, ast.Tuple)):
                    methods = [str(item.value) for item in keyword.value.elts if isinstance(item, ast.Constant)]
            triggers.append(f"{'|'.join(methods)} {route}")
    return triggers


def _background_kind(name: str) -> str | None:
    lowered = name.lower()
    for term, kind in BACKGROUND_TERMS:
        if term in lowered:
            return kind
    return None


def _middleware_class_triggers(definition: Definition, module: Module) -> list[str]:
    """`dispatch` of a `BaseHTTPMiddleware` subclass, or an ASGI middleware's
    `async def __call__(self, scope, receive, send)`."""
    if not definition.class_name or not isinstance(definition.node, ast.AsyncFunctionDef):
        return []
    name = definition.node.name
    if name == "__call__" and _parameter_names(definition)[1:4] == ["scope", "receive", "send"]:
        return ["MIDDLEWARE asgi"]
    if name == "dispatch":
        bases = module.class_bases.get(definition.class_name, [])
        if "BaseHTTPMiddleware" in bases:
            return ["MIDDLEWARE dispatch"]
    return []


def _entrypoints(module: Module) -> list[tuple[dict[str, object], Definition]]:
    """Decorated routes, websockets and middleware at any nesting (an app
    factory installs them as closures), and, in route and service modules,
    background owners found by name among top-level functions and methods."""
    found = []
    top_level = {
        id(definition.node)
        for definition in [*module.functions.values(), *(item for methods in module.methods.values() for item in methods.values())]
    }
    for definition in _all_definitions([module]):
        node = definition.node
        triggers = [*_route_triggers(node), *_middleware_class_triggers(definition, module)]
        for trigger in triggers:
            kind = "middleware" if trigger.startswith("MIDDLEWARE ") else "route"
            found.append((_entry(definition, kind, trigger, node.lineno), definition))
        if triggers or id(node) not in top_level or not module.path.startswith(ENTRYPOINT_ROOTS):
            continue
        kind = _background_kind(node.name)
        if kind is None:
            continue
        if _facts(definition).has_while:
            found.append((_entry(definition, "background", "while", node.lineno), definition))
        else:
            found.append((_entry(definition, kind, "name", node.lineno), definition))
    return found


def _string_constant(node: ast.AST | None, module: Module, index: Index) -> str | None:
    """A string literal, or a module-level name bound once to one, here or in the module it is imported from
    (`JobKind(CATCH_UP_JOB_KIND, ...)`)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if not isinstance(node, ast.Name):
        return None
    source, name = module, node.id
    imported = module.imports.get(node.id)
    if imported and imported[1] is not None:
        source, name = index.modules.get(imported[0]), imported[1]
    values = source.assignments.get(name, []) if source is not None else []
    if len(values) == 1 and isinstance(values[0], ast.Constant) and isinstance(values[0].value, str):
        return values[0].value
    return None


def _job_handlers(modules: list[Module], index: Index) -> list[tuple[str, Definition]]:
    """Every handler registered as `JobKind(kind, lane, handler)` (or with `handler=`), with its kind."""
    found = []
    for definition in _all_definitions(modules):
        resolve = _resolver(definition, index)
        module = index.modules[definition.module]
        for node, _ in _facts(definition).calls:
            # By its imported name, so `from music_app.worker.runner import JobKind as _Kind` counts too.
            name = _qualified_name(node.func, module) or _call_name(node)[1]
            if name.rsplit(".", 1)[-1] != JOB_KIND_CONSTRUCTOR:
                continue
            arguments = {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}
            kind = arguments.get("kind", node.args[0] if node.args else None)
            handler = arguments.get("handler", node.args[2] if len(node.args) > 2 else None)
            label = _string_constant(kind, module, index) or "dynamic"
            found.extend((label, callee) for callee in resolve(_callable_target(handler)))
    return found


def _all_entrypoints(modules: list[Module], index: Index) -> list[tuple[dict[str, object], Definition]]:
    """Routes and name-matched background owners, every registered job handler, plus any thread or executor
    target not already discovered under its own name (a lane of the background runner in `music_app/worker`)."""
    found = [item for module in modules if module.path.startswith(DECORATED_ENTRYPOINT_ROOTS) for item in _entrypoints(module)]
    known = {id(definition.node) for _, definition in found}
    for label, definition in _job_handlers(modules, index):
        if id(definition.node) in known:
            continue
        known.add(id(definition.node))
        found.append((_entry(definition, "worker:job", f"job {label}", definition.node.lineno), definition))
    launchers = _launcher_parameters(modules, index)
    for module in modules:
        for trigger, definition in _launched_entrypoints(module, index, launchers):
            if id(definition.node) in known:
                continue
            known.add(id(definition.node))
            kind = "worker:lane" if definition.path.startswith(WORKER_PACKAGE) else "background"
            found.append((_entry(definition, kind, trigger, definition.node.lineno), definition))
    return found


def _entry(definition: Definition, kind: str, trigger: str, line: int) -> dict[str, object]:
    return {
        "key": f"{definition.key}:{kind}:{trigger}",
        "language": "python",
        "path": definition.path,
        "owner": definition.qualname,
        "kind": kind,
        "trigger": trigger,
        "line": line,
    }


# Structured file store: app data kept in a file the app parses and rewrites whole. Unlike the
# reachability rules it judges every runtime module, module level and import time included, because
# such a store does its damage wherever it runs. `scripts/` and tests are out of scope: one-time
# legacy loaders live there. The id is one constant so it can be renumbered in merge order.
STRUCTURED_FILE_STORE_RULE = "BI-16"
RUNTIME_FILES = ("app.py", "config.py")
# Text codecs: rejected next to file I/O in the same function (or module or class body).
STRUCTURED_TEXT_CODECS = frozenset({
    "json.loads", "json.dumps", "yaml.safe_load", "yaml.load", "yaml.safe_dump", "yaml.dump",
    "tomllib.loads", "toml.loads", "toml.dumps", "tomli_w.dumps",
})
# Codecs given a file object.
STRUCTURED_FILE_CODECS = frozenset({
    "json.load", "json.dump", "tomllib.load", "toml.load", "toml.dump", "tomli_w.dump",
})
# Stores that are files by nature: every use is rejected.
STRUCTURED_STORE_MODULES = frozenset({"pickle", "shelve", "dbm", "marshal", "sqlite3"})
# foobar2000's own databases: files another program owns, which an account names in its settings. The app reads
# them and, with backward sync on, adds the account's plays to them; nothing of the app's own is kept there.
# sqlite3 is allowed in these two modules only.
FOREIGN_SQLITE_MODULES = frozenset({"music_app.services.foobar_database", "music_app.services.foobar_write_back"})
CSV_WRITERS = frozenset({"csv.writer", "csv.DictWriter"})
STRUCTURED_MODULE_NAMES = re.compile(r"\b(json|yaml|toml|tomllib|tomli_w|csv|pickle|shelve|dbm|marshal|sqlite3)\b")
FILE_TEXT_IO_METHODS = {"read_text": "read", "read_bytes": "read", "write_text": "write", "write_bytes": "write"}
FILE_OPENS = frozenset({
    "open", "io.open", "codecs.open", "os.fdopen", "gzip.open", "bz2.open", "lzma.open",
})
TEMP_FILES = frozenset({
    "tempfile.NamedTemporaryFile", "tempfile.TemporaryFile", "tempfile.SpooledTemporaryFile", "tempfile.mkstemp",
})
IN_MEMORY_FILES = frozenset({"io.StringIO", "io.BytesIO"})
HTTP_RESPONSES = frozenset({
    "urllib.request.urlopen", "urllib.request.Request", "music_app.services.public_http.open_public_url",
    "music_app.services.kept_connections.open_url",
})
# `<receiver>.open(...)` that is not a file: images are bytes, URLs are HTTP.
NON_FILE_OPEN_RECEIVERS = ("PIL.", "webbrowser", "urllib.")
# The build manifest (the Android sandbox build index): a file the deployment synchronizer writes and
# the app only reads. Its parse is allowed in one definition, `read_build_manifest` in the module
# that owns the manifest, and only while that function reads a bounded amount and writes nothing.
# Any app write to the manifest is rejected: every file write in that module, and anywhere a write
# whose path comes from `index_path`, `INDEX_ENV` or the manifest's environment variable.
BUILD_MANIFEST_MODULE = "music_app.services.android_sandbox_builds"
BUILD_MANIFEST_READER = "read_build_manifest"
BUILD_MANIFEST_SOURCES = frozenset({f"{BUILD_MANIFEST_MODULE}.index_path", f"{BUILD_MANIFEST_MODULE}.INDEX_ENV"})
BUILD_MANIFEST_ENV = "ALBUM_HAVEN_ANDROID_SANDBOX_INDEX"
BUILD_MANIFEST_NAMES = re.compile(r"\b(android_sandbox_builds|index_path|INDEX_ENV|ALBUM_HAVEN_ANDROID_SANDBOX_INDEX)\b")


def _runtime_sources(root: Path, overrides: dict[str, str]) -> dict[str, str]:
    """Every runtime module by repository path, with overridden or added sources."""
    paths = {relative for _, relative in _iter_python_files(root, SCAN_ROOT)}
    paths |= {name for name in RUNTIME_FILES if (root / name).exists()}
    paths |= {
        relative
        for relative in overrides
        if relative.endswith(".py") and (relative.startswith(f"{SCAN_ROOT}/") or relative in RUNTIME_FILES)
        and "/tests/" not in f"/{relative}"
    }
    return {
        relative: overrides[relative] if relative in overrides else (root / relative).read_text(encoding="utf-8")
        for relative in sorted(paths)
    }


def _structured_scopes(tree: ast.Module):
    """(qualified name, own nodes) for the module body, each class body and each function."""
    pending: list[tuple[str, ast.AST]] = [("<module>", tree)]
    while pending:
        name, scope = pending.pop()
        nodes, stack = [], list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            if isinstance(node, NESTED_SCOPES):
                prefix = "" if name == "<module>" else f"{name}."
                pending.append((f"{prefix}{node.name}", node))
                # Decorators and defaults run in the enclosing scope.
                stack.extend([*getattr(node, "decorator_list", ()), *getattr(node, "bases", ())])
                if not isinstance(node, ast.ClassDef):
                    stack.extend([*node.args.defaults, *(item for item in node.args.kw_defaults if item)])
                continue
            nodes.append(node)
            stack.extend(ast.iter_child_nodes(node))
        yield name, nodes


class _StructuredScope:
    """The bindings and file I/O of one scope, read for the structured-file-store rule."""

    def __init__(self, nodes: list[ast.AST], module: Module, module_bindings: dict[str, list[ast.AST]]):
        self.module = module
        self.bindings: dict[str, list[ast.AST]] = {}
        for node in nodes:
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            self.bindings.setdefault(name.id, []).append(node.value)
            elif isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name):
                self.bindings.setdefault(node.optional_vars.id, []).append(node.context_expr)
        for name, values in module_bindings.items():
            self.bindings.setdefault(name, values)

    def name(self, call: ast.Call) -> str:
        return self.qualified(call.func)

    def qualified(self, node: ast.AST) -> str:
        """`_qualified_name`, with the manifest module's own top-level names qualified by it."""
        name = _qualified_name(node, self.module)
        if self.module.name == BUILD_MANIFEST_MODULE and name and "." not in name:
            return f"{BUILD_MANIFEST_MODULE}.{name}"
        return name

    def manifest_path(self, node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        """The path comes from the build manifest's location: `index_path`, `INDEX_ENV` or its variable."""
        for item in ast.walk(node):
            if isinstance(item, ast.Constant) and item.value == BUILD_MANIFEST_ENV:
                return True
            if isinstance(item, (ast.Name, ast.Attribute)) and self.qualified(item) in BUILD_MANIFEST_SOURCES:
                return True
            if isinstance(item, ast.Name) and item.id in self.bindings and item.id not in seen:
                if any(self.manifest_path(value, seen | {item.id}) for value in self.bindings[item.id]):
                    return True
        return False

    def manifest_write(self, call: ast.Call, io: tuple[str, str, ast.AST | None] | None) -> str | None:
        """The write operation, for a call that writes or moves the build manifest."""
        name = self.name(call)
        method = call.func.attr if isinstance(call.func, ast.Attribute) else ""
        if io is not None and io[1] == "write":
            operation, targets = io[0], [io[2]] if io[2] is not None else []
        elif name in FILESYSTEM_MUTATORS:
            operation, targets = name, list(call.args)
        elif method in FILESYSTEM_WRITE_METHODS or method in PATH_ONLY_WRITE_METHODS:
            operation, targets = f"Path.{method}", [call.func.value, *call.args]
            if self.module.name == BUILD_MANIFEST_MODULE and method in PATH_ONLY_WRITE_METHODS:
                # `str.replace` shares the name: in the module it counts only on a manifest path.
                return operation if any(self.manifest_path(target) for target in targets) else None
        else:
            return None
        if self.module.name == BUILD_MANIFEST_MODULE or any(self.manifest_path(target) for target in targets):
            return operation
        return None

    def values(self, node: ast.AST, seen: frozenset[str] = frozenset()) -> list[ast.AST]:
        """What an expression may be: itself, or every value its name was bound to."""
        if isinstance(node, ast.Name) and node.id in self.bindings and node.id not in seen:
            return [found for value in self.bindings[node.id] for found in self.values(value, seen | {node.id})]
        return [node]

    def from_package_file(self, node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        """The path is derived from `Path(__file__)`: a package asset or template."""
        for item in ast.walk(node):
            if isinstance(item, ast.Name) and item.id == "__file__":
                return True
            if isinstance(item, ast.Name) and item.id in self.bindings and item.id not in seen:
                if any(self.from_package_file(value, seen | {item.id}) for value in self.bindings[item.id]):
                    return True
        return False

    def produced_by(self, node: ast.AST, names: frozenset[str]) -> bool:
        values = self.values(node)
        return bool(values) and all(
            isinstance(value, ast.Call) and self.name(value) in names
            for value in values
        )

    def file_io(self, call: ast.Call) -> tuple[str, str, ast.AST | None] | None:
        """(operation, read or write, path) for a call that reads or writes a file."""
        name = self.name(call)
        method = call.func.attr if isinstance(call.func, ast.Attribute) else ""
        if method in FILE_TEXT_IO_METHODS:
            return f"Path.{method}", FILE_TEXT_IO_METHODS[method], call.func.value
        if name in TEMP_FILES:
            return name, "write", None
        if name in FILE_OPENS or (method == "open" and not name.startswith(NON_FILE_OPEN_RECEIVERS)):
            path = call.func.value if method == "open" and name not in FILE_OPENS else (call.args[0] if call.args else None)
            mode_args = call.args[0 if method == "open" and name not in FILE_OPENS else 1:]
            mode = next((keyword.value for keyword in call.keywords if keyword.arg == "mode"), mode_args[0] if mode_args else None)
            text = mode.value if isinstance(mode, ast.Constant) and isinstance(mode.value, str) else "r"
            return name if name in FILE_OPENS else "Path.open", "write" if set(text) & set("wax+") else "read", path
        return None

    def temporary_path(self, node: ast.AST) -> bool:
        return any(re.search(r"te?mp", ast.unparse(value), re.I) for value in [node, *self.values(node)])

    def path_replace(self, call: ast.Call) -> bool:
        """`Path.replace(target)` or `Path.rename(target)` on a receiver evidently a path."""
        if not (isinstance(call.func, ast.Attribute) and call.func.attr in PATH_ONLY_WRITE_METHODS and len(call.args) == 1):
            return False
        return any(
            isinstance(value, ast.Call) and (
                _qualified_name(value.func, self.module).rsplit(".", 1)[-1] in PATH_CONSTRUCTORS
                or (isinstance(value.func, ast.Attribute) and value.func.attr in PATH_VALUED_METHODS)
            )
            for value in self.values(call.func.value)
        )

    def package_read(self, io: tuple[str, str, ast.AST | None]) -> bool:
        _, kind, path = io
        return kind == "read" and path is not None and self.from_package_file(path)

    def file_object_allowed(self, node: ast.AST) -> bool:
        """A file object that is not a stored file: an HTTP response, an in-memory buffer, or a
        package asset opened for reading."""
        if self.produced_by(node, HTTP_RESPONSES | IN_MEMORY_FILES):
            return True
        values = self.values(node)
        return all(
            isinstance(value, ast.Call) and (io := self.file_io(value)) is not None and self.package_read(io)
            for value in values
        )


def _structured_file_store_findings(
    scope: _StructuredScope, function: str, nodes: list[ast.AST]
) -> list[tuple[str, int, str]]:
    """(operation, line, witness) for each structured file store in one scope."""
    findings: list[tuple[str, int, str]] = []
    codecs: list[tuple[str, int]] = []
    file_io: list[tuple[str, int]] = []
    temp_file = replaced = False
    # The build manifest reader: reads go through `read(limit)`, never a whole-file read.
    bounded = unbounded = False
    for call in sorted((node for node in nodes if isinstance(node, ast.Call)), key=lambda node: (node.lineno, node.col_offset)):
        name = scope.name(call)
        root = name.split(".")[0]
        if root in STRUCTURED_STORE_MODULES:
            if root != "sqlite3" or scope.module.name not in FOREIGN_SQLITE_MODULES:
                findings.append((root, call.lineno, name))
        elif name in STRUCTURED_FILE_CODECS:
            stream = call.args[0] if name.endswith("load") else (call.args[1] if len(call.args) > 1 else None)
            stream = next((keyword.value for keyword in call.keywords if keyword.arg in {"fp", "stream"}), stream)
            if stream is None or not scope.file_object_allowed(stream):
                findings.append((f"{name.split('.')[0]}-file-object", call.lineno, name))
        elif name in {"yaml.dump", "yaml.safe_dump", "yaml.dump_all"} and (
            len(call.args) > 1 or any(keyword.arg == "stream" for keyword in call.keywords)
        ):
            findings.append(("yaml-file-object", call.lineno, name))
        elif name in CSV_WRITERS:
            if not call.args or not scope.produced_by(call.args[0], IN_MEMORY_FILES):
                findings.append(("csv-file-writer", call.lineno, name))
        if name in STRUCTURED_TEXT_CODECS:
            codecs.append((name, call.lineno))
        io = scope.file_io(call)
        if io is not None and not scope.package_read(io):
            file_io.append((io[0], call.lineno))
            temp_file = temp_file or io[0] in TEMP_FILES or (io[2] is not None and scope.temporary_path(io[2]))
        replaced = replaced or name in {"os.replace", "os.rename"} or scope.path_replace(call)
        if (write := scope.manifest_write(call, io)) is not None:
            findings.append(("build-manifest-write", call.lineno, write))
        method = call.func.attr if isinstance(call.func, ast.Attribute) else ""
        bounded = bounded or (method == "read" and len(call.args) == 1)
        unbounded = unbounded or (method == "read" and not call.args) or (io is not None and io[0] in {"Path.read_text", "Path.read_bytes"})
    reader = scope.module.name == BUILD_MANIFEST_MODULE and function == BUILD_MANIFEST_READER
    if reader and bounded and not unbounded and not findings:
        return findings
    if codecs and file_io:
        codec = codecs[0][0].split(".")[0]
        operation = f"{codec}-temp-file-replace" if temp_file and replaced else f"{codec}-with-file-io"
        findings.append((operation, codecs[0][1], f"{codecs[0][0]} with {file_io[0][0]}@{file_io[0][1]}"))
    return findings


def _structured_file_store_hazards(root: Path, overrides: dict[str, str] | None) -> list[dict[str, object]]:
    hazards = []
    for relative, source in _runtime_sources(root, overrides or {}).items():
        # Every finding names a structured codec or store, which the module must import by name,
        # or the build manifest.
        if not STRUCTURED_MODULE_NAMES.search(source) and not BUILD_MANIFEST_NAMES.search(source):
            continue
        tree = ast.parse(source, filename=relative)
        module = Module(path=relative, name=_module_name(relative))
        _record_imports(module, tree, module.name.rsplit(".", 1)[0] if "." in module.name else module.name)
        module_bindings: dict[str, list[ast.AST]] = {}
        structured = {
            alias for alias, (imported, symbol) in module.imports.items()
            if STRUCTURED_MODULE_NAMES.fullmatch(imported.split(".")[0])
            or f"{imported}.{symbol}" in {*BUILD_MANIFEST_SOURCES, BUILD_MANIFEST_MODULE} or imported == BUILD_MANIFEST_MODULE
        }
        manifest_module = module.name == BUILD_MANIFEST_MODULE
        for function, nodes in _structured_scopes(tree):
            if function != "<module>" and not manifest_module and not any(
                (isinstance(node, ast.Name) and node.id in structured)
                or (isinstance(node, ast.Constant) and node.value == BUILD_MANIFEST_ENV)
                for node in nodes
            ):
                continue
            scope = _StructuredScope(nodes, module, module_bindings)
            if function == "<module>":
                module_bindings.update(scope.bindings)
            for operation, line, witness in _structured_file_store_findings(scope, function, nodes):
                hazards.append({
                    "rule": STRUCTURED_FILE_STORE_RULE,
                    "operation": f"structured-file-store:{operation}",
                    "witness": witness,
                    "path": relative,
                    "function": function,
                    "line": line,
                    "entrypoint": f"py:{relative}#{function}",
                    "depth": "direct",
                    "via": [],
                    "reject": True,
                })
    return hazards


# Fenced set join: a subquery closed by `offset 0`, which the planner can neither flatten nor size, joined as a
# set to another relation. Such a join can turn a seconds-long statement into minutes when the planner
# under-estimates it (measured: 2.6 s plain, cancelled at 120 s fenced, for 563 albums and 5,886 tracks). Like the
# structured file store it is judged in every runtime module, reachable or not. A fenced subquery passes when it is
#   - opened by `lateral`, or nested inside one: keyed by the outer row, so bounded per row;
#   - not a FROM item (an `exists`, a scalar subquery, a member of a union), or the only item of its FROM;
#   - a FROM item whose every join partner is a lateral.
# It cannot see: a fence that reaches the text through an interpolation, `str.replace` or `str.format` (an
# interpolation reads as `x`); a fence spelled otherwise than `offset 0`; whether a subquery that passes is
# small, which only a measured contract shows; SQL outside the runtime's Python.
FENCED_SET_JOIN_RULE = "BI-21"
FENCED_SET_JOIN_CURES = (
    'an "offset 0" subquery joined as a set: key it by the outer row in a lateral, '
    "or compute it once in a materialized CTE"
)
_SQL_FENCE = re.compile(r"offset\s+0\s*\)", re.IGNORECASE)
_SQL_COMMENT = re.compile(r"--[^\n]*")
_SQL_CLAUSE = re.compile(
    r"\b(select|from|where|having|group|order|limit|window|returning|union|intersect|except|set|values)\b",
    re.IGNORECASE,
)
_SQL_FROM_END = re.compile(
    r"\b(where|having|group|order|limit|window|returning|union|intersect|except|for)\b", re.IGNORECASE)
_SQL_PLAIN_JOIN = re.compile(r"\bjoin\b(?!\s+lateral\b)|,", re.IGNORECASE)
_SQL_LATERAL_BEFORE = re.compile(r"\blateral\s*$", re.IGNORECASE)


def _sql_literal(node: ast.AST) -> str:
    """The text a string expression spells without resolving a name: an interpolation reads as `x`."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else "x"
    if isinstance(node, ast.JoinedStr):
        return "".join(_sql_literal(part) if isinstance(part, ast.Constant) else "x" for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _sql_literal(node.left) + _sql_literal(node.right)
    return "x"


def _sql_opening(text: str, close: int) -> int:
    """The index of the parenthesis that `close` closes, or -1."""
    depth = 0
    for index in range(close, -1, -1):
        if text[index] == ")":
            depth += 1
        elif text[index] == "(":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _sql_same_level(text: str, start: int, step: int) -> str:
    """The text from `start` in direction `step` at the parenthesis level of `start`, nested groups left out."""
    kept, depth, index = [], 0, start
    while 0 <= index < len(text):
        char = text[index]
        if char == ("(" if step > 0 else ")"):
            depth += 1
        elif char == (")" if step > 0 else "("):
            if depth == 0:
                break
            depth -= 1
        elif depth == 0:
            kept.append(char)
        index += step
    return "".join(kept if step > 0 else reversed(kept))


def _fenced_set_joins(text: str) -> list[int]:
    """Offsets in `text` of the `offset 0` of each fenced subquery joined as a set."""
    text = _SQL_COMMENT.sub(lambda match: " " * len(match.group()), text)
    found = []
    for fence in _SQL_FENCE.finditer(text):
        close = fence.end() - 1
        opening = enclosing = _sql_opening(text, close)
        keyed = False
        while enclosing >= 0 and not keyed:
            keyed = bool(_SQL_LATERAL_BEFORE.search(text[:enclosing]))
            enclosing = _sql_opening(text, enclosing - 1) if enclosing > 0 else -1
        if keyed or opening < 0:
            continue
        before = _sql_same_level(text, opening - 1, -1)
        clauses = list(_SQL_CLAUSE.finditer(before))
        if not clauses or clauses[-1].group().lower() != "from":
            continue
        partners_before = before[clauses[-1].end():].strip()
        after = _sql_same_level(text, close + 1, 1)
        end = _SQL_FROM_END.search(after)
        if partners_before or _SQL_PLAIN_JOIN.search(after[: end.start() if end else len(after)]):
            found.append(fence.start())
    return found


def _fenced_set_join_hazards(root: Path, overrides: dict[str, str] | None) -> list[dict[str, object]]:
    hazards = []
    for relative, source in _runtime_sources(root, overrides or {}).items():
        if not _SQL_FENCE.search(source):
            continue
        tree = ast.parse(source, filename=relative)
        lines = source.splitlines(keepends=True)
        # Each whole string expression once: a part of an f-string or of a concatenation is read with its whole.
        parts = {
            id(child)
            for node in ast.walk(tree)
            if isinstance(node, ast.JoinedStr) or (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add))
            for child in ast.iter_child_nodes(node)
        }
        owners = {
            id(node): name
            for name, nodes in _structured_scopes(tree)
            for node in nodes
        }
        for node in ast.walk(tree):
            if id(node) in parts or not isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                continue
            text = _sql_literal(node)
            if not _SQL_FENCE.search(text):
                continue
            # The line is counted in the source, where the n-th fence of the expression is the n-th of its text.
            segment = "".join([
                lines[node.lineno - 1].encode("utf-8")[node.col_offset:].decode("utf-8", "replace"),
                *lines[node.lineno:node.end_lineno],
            ])
            written = [match.start() for match in _SQL_FENCE.finditer(_SQL_COMMENT.sub(
                lambda match: " " * len(match.group()), segment))]
            spelled = [match.start() for match in _SQL_FENCE.finditer(_SQL_COMMENT.sub(
                lambda match: " " * len(match.group()), text))]
            function = owners.get(id(node), "<module>")
            for offset in _fenced_set_joins(text):
                place = spelled.index(offset)
                line = node.lineno + (segment.count("\n", 0, written[place]) if place < len(written) else 0)
                hazards.append({
                    "rule": FENCED_SET_JOIN_RULE,
                    "operation": "fenced-set-join",
                    "witness": FENCED_SET_JOIN_CURES,
                    "path": relative,
                    "function": function,
                    "line": line,
                    "entrypoint": f"py:{relative}#{function}",
                    "depth": "direct",
                    "via": [],
                    "reject": True,
                })
    return hazards


def load_modules(root: Path, overrides: dict[str, str] | None = None) -> list[Module]:
    overrides = overrides or {}
    return [
        _load_module(path, relative, overrides)
        for path, relative in _iter_python_files(root, SCAN_ROOT)
    ]


def analyze_python_repository(
    root: Path,
    *,
    library_scale_operations: list[str] | tuple[str, ...] = (),
    library_state_collections: list[str] | tuple[str, ...] = (),
    library_sql_tables: list[str] | tuple[str, ...] = (),
    forbidden_work: dict[str, set[str]] | None = None,
    overrides: dict[str, str] | None = None,
) -> dict[str, list[dict[str, object]]]:
    _FACTS.clear()
    _OWN_NODES.clear()
    _SIMPLE_ASSIGNMENTS.clear()
    _BINDING_VALUES.clear()
    _WALK_BINDINGS.clear()
    _WALK_ASSIGNMENTS.clear()
    _PARENTS.clear()
    _MODULES.clear()
    _CALLED_PARAMETERS.clear()
    _CALLED_OPTIONS.clear()
    _LOCKS_HELD_ACROSS_IO.clear()
    modules = load_modules(root, overrides)
    index = Index(modules)
    _MODULES.update(index.modules)
    _compute_called_parameters(modules, index)
    library_scale = set(library_scale_operations)
    definition_keys = {definition.key for definition in _all_definitions(modules)}
    collections = set(library_state_collections)
    library_tables = frozenset(table.casefold() for table in library_sql_tables)
    entrypoints: list[dict[str, object]] = []
    hazards: list[dict[str, object]] = []
    hazard_cache: dict[tuple[int, bool], list[dict[str, object]]] = {}
    callee_cache: dict[int, list[tuple[Definition, bool, int, ast.Call]]] = {}
    scan_cache: dict[tuple[int, frozenset[str] | None], dict[int, tuple[str, int]]] = {}
    event_loop = EventLoopAnalysis(index, library_scale)
    event_loop.find_locks_held_across_io(modules)
    library_state = LibraryStateEvidence(modules, index, collections)
    job_handlers = {definition.key for _, definition in _job_handlers(modules, index)}
    roots = _all_entrypoints(modules, index)
    for entry, definition in roots:
        entrypoints.append(entry)
        interactive = entry["kind"] in {"route", "middleware"}
        pooled_entry = entry["kind"] in POOLED_ENTRY_KINDS
        forbidden = (forbidden_work or {}).get(entry["key"], frozenset())
        # The walk matches exact keys, so a misnamed target would forbid nothing.
        for target in sorted(set(forbidden) - definition_keys - {"library-state-scan"}):
            hazards.append({
                "rule": "BI-04",
                "operation": f"unknown-forbidden-work:{target}",
                "path": entry["path"],
                "function": entry["owner"],
                "line": entry["line"],
                "entrypoint": entry["key"],
                "depth": "direct",
                "via": [],
                "reject": True,
            })
        hazards.extend(event_loop.hazards(entry, definition))
        queue = deque([(definition, [], None, None, None)])
        seen = set()
        while queue:
            # `loop` is the call site (path, line, function), inside a loop
            # body, through which the current definition runs once per item
            # (None outside any loop). `scan` is the loop over a library-state
            # collection, (collection, path, line, function), that runs it
            # once per cached item.
            # `bound` is the parameters the followed call passed a library-state
            # collection for (None when that is not known).
            current, via, loop, scan, bound = queue.popleft()
            looped = loop is not None
            visit = (id(current.node), looped, scan is not None, bound)
            if visit in seen:
                continue
            seen.add(visit)
            depth = "direct" if not via else "indirect"
            # A request only enqueues background work; running a job's handler puts the work back on it.
            if interactive and current.key in job_handlers:
                hazards.append({
                    "rule": JOB_HANDLER_RULE,
                    "operation": f"job-handler:{current.key}",
                    "path": current.path,
                    "function": current.qualname,
                    "line": current.node.lineno,
                    "entrypoint": entry["key"],
                    "depth": depth,
                    "via": via,
                    "reject": True,
                })
                continue
            # A route never reaches library-scale work; a background entrypoint
            # may, but only under a contract proving its batching, coalescing,
            # and convergence.
            if current.key in forbidden or current.key in library_scale:
                family = "forbidden-work" if current.key in forbidden else "library-scale"
                hazards.append({
                    "rule": "BI-04",
                    "operation": f"{family}:{current.key}",
                    "path": current.path,
                    "function": current.qualname,
                    "line": current.node.lineno,
                    "entrypoint": entry["key"],
                    "depth": depth,
                    "via": via,
                    "reject": interactive or current.key in forbidden,
                })
                continue
            cache_key = (id(current.node), looped, bound)
            if cache_key not in hazard_cache:
                hazard_cache[cache_key] = [
                    *_direct_hazards(current, looped, index.modules[current.module]),
                    *library_state.scans(current, bound),
                    *_library_sql_hazards(current, index.modules[current.module], index.modules, library_tables),
                ]
            for hazard in hazard_cache[cache_key]:
                if hazard.get("library_sql"):
                    # Only a request waits on it: background work is bounded by its own contracts.
                    if interactive:
                        hazards.append({
                            **{key: value for key, value in hazard.items() if key not in {"enumeration", "library_sql"}},
                            "entrypoint": entry["key"],
                            "depth": depth,
                            "via": via,
                            "reject": False,
                            "librarySql": True,
                        })
                    continue
                if hazard.get("whole_alias_map"):
                    if interactive:
                        hazards.append({
                            **{key: value for key, value in hazard.items() if key not in {"enumeration", "whole_alias_map"}},
                            "entrypoint": entry["key"],
                            "depth": depth,
                            "via": via,
                            "reject": True,
                        })
                    continue
                if hazard.get("fresh_connect"):
                    if pooled_entry:
                        hazards.append({
                            **{key: value for key, value in hazard.items() if key not in {"enumeration", "fresh_connect"}},
                            "entrypoint": entry["key"],
                            "depth": depth,
                            "via": via,
                            "reject": True,
                        })
                    continue
                record = {key: value for key, value in hazard.items() if key not in {"enumeration", "per_item_connect"}}
                if hazard.get("per_item_connect"):
                    # Reported at the loop that repeats the connection: the
                    # place to load once and pass the result down.
                    loop_path, loop_line, loop_function = loop or (hazard["path"], hazard["line"], hazard["function"])
                    record.update({
                        "operation": f"{hazard['operation']}@{hazard['path']}:{hazard['line']}",
                        "path": loop_path,
                        "line": loop_line,
                        "function": loop_function,
                    })
                # A route rejects direct enumeration, and a connection opened per
                # item at any depth: one request must not open N connections.
                rejected = (depth == "direct" and bool(hazard["enumeration"])) or bool(hazard.get("per_item_connect"))
                hazards.append({
                    **record,
                    "entrypoint": entry["key"],
                    "depth": depth,
                    "via": via,
                    # A route or middleware never walks or copies the whole in-memory library at any depth
                    # (audit 2026-12-09, H24/H25): it reads what it shows by key from Postgres. Elsewhere an
                    # entry rejects the scan only where it forbids it itself.
                    "reject": (interactive and rejected) or (
                        (interactive or "library-state-scan" in forbidden)
                        and hazard["operation"].startswith("library-state-scan:")
                    ),
                })
            if (id(current.node), bound) not in scan_cache:
                scan_cache[(id(current.node), bound)] = library_state.scan_calls(current, bound)
            scanned = scan_cache[(id(current.node), bound)]

            def scan_of(call: ast.Call):
                local = scanned.get(id(call))
                return scan or (local and (local[0], current.path, local[1], current.qualname))

            # Per-item I/O inside a scan of the whole library state: library-sized
            # I/O on one interaction. Reported at the scan, the place to bound;
            # the validator rejects it for a background entry whose registered
            # work class is narrower than background-batch, and a route needs a
            # contract for it like for any reachable hazard.
            module = index.modules[current.module]
            for node, _ in _facts(current).calls:
                site = scan_of(node)
                io = site and _blocking_operation(node, module, current)
                if io and io[0] in SCAN_IO_FAMILIES:
                    collection, scan_path, scan_line, scan_function = site
                    hazards.append({
                        "rule": "BI-04",
                        "operation": f"library-state-scan-io:{collection}",
                        "witness": f"{io[1]}@{current.path}:{node.lineno}",
                        "path": scan_path,
                        "function": scan_function,
                        "line": scan_line,
                        "entrypoint": entry["key"],
                        "depth": depth,
                        "via": via,
                        "scanIo": True,
                        # Judged by the validator against the entry's work class.
                        "reject": False,
                    })
            if id(current.node) not in callee_cache:
                callee_cache[id(current.node)] = _callees(current, index)
            for callee, call_in_loop, line, call in callee_cache[id(current.node)]:
                callee_loop = loop or ((current.path, line, current.qualname) if call_in_loop else None)
                callee_bound = library_state.bound_collections(current, bound, call, callee)
                queue.append((callee, [*via, callee.qualname], callee_loop, scan_of(call), callee_bound))
        if forbidden:
            hazards.extend(_forbidden_work_below_library_scale(entry, definition, forbidden, index, callee_cache))
    hazards.extend(_session_state_hazards(modules))
    hazards.extend(_structured_file_store_hazards(root, overrides))
    hazards.extend(_fenced_set_join_hazards(root, overrides))
    sql_text, reached_files = _change_reach(modules, index, roots, callee_cache)
    unique: dict[str, dict[str, object]] = {}
    for hazard in hazards:
        site = f"{hazard['path']}#{hazard['function']}"
        if hazard["rule"] == "BI-05":
            # One N+1 per loop, whichever connection it reaches first.
            hazard["key"] = f"{hazard['entrypoint']}:BI-05:database-connect-per-item@{site}:{hazard['line']}"
        else:
            hazard["key"] = f"{hazard['entrypoint']}:{hazard['rule']}:{hazard['operation']}@{site}"
        if hazard["rule"] == "BI-08":
            # Each blocking call site is its own fix.
            hazard["key"] += f":{hazard['line']}"
        unique.setdefault(hazard["key"], hazard)
    entrypoints.sort(key=lambda item: (item["key"], item["line"]))
    deduped: dict[str, dict[str, object]] = {}
    for item in entrypoints:
        deduped.setdefault(str(item["key"]), item)
    return {
        "entrypoints": list(deduped.values()),
        "hazards": sorted(unique.values(), key=lambda item: (item["key"], item["line"])),
        "sqlText": sql_text,
        "reached": reached_files,
    }


def _forbidden_work_below_library_scale(entry, definition, forbidden, index, callee_cache) -> list[dict[str, object]]:
    """An entry's forbidden work, also where it sits below a library-scale operation.

    The main walk stops at a library-scale operation, which the entry's contract covers. A scan entry is itself
    registered library-scale, so that walk never looked inside it and its list forbade nothing (U6.3a: a skipped
    scan rebuilding every relation inline). This walk follows every call and reports only forbidden work; a
    forbidden target the main walk also reached is the same hazard key and is reported once.
    """
    found: list[dict[str, object]] = []
    queue = deque([(definition, [])])
    seen: set[int] = set()
    while queue:
        current, via = queue.popleft()
        if id(current.node) in seen:
            continue
        seen.add(id(current.node))
        if current.key in forbidden:
            found.append({
                "rule": "BI-04",
                "operation": f"forbidden-work:{current.key}",
                "path": current.path,
                "function": current.qualname,
                "line": current.node.lineno,
                "entrypoint": entry["key"],
                "depth": "direct" if not via else "indirect",
                "via": via,
                "reject": True,
            })
            continue
        if id(current.node) not in callee_cache:
            callee_cache[id(current.node)] = _callees(current, index)
        for callee, _call_in_loop, _line, _call in callee_cache[id(current.node)]:
            queue.append((callee, [*via, callee.qualname]))
    return found


def discover_python_entrypoints(root: Path) -> list[dict[str, object]]:
    return analyze_python_repository(root)["entrypoints"]


def find_python_hazards(path: Path) -> list[dict[str, object]]:
    relative = path.name
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hazards = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            hazards.extend(_direct_hazards(Definition(relative, node.name, node, ""), looped=True))
    return sorted(hazards, key=lambda item: item["line"])


def _registry_names(registry_path: Path | None, key: str, field: str) -> list[str]:
    if registry_path is None or not registry_path.exists():
        return []
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    return [str(item[field]) for item in registry.get(key, [])]


def _forbidden_work(registry_path: Path | None) -> dict[str, set[str]]:
    """What each entry forbids itself, by entrypoint.

    A list covers only what that entry's own static walk reaches. Work handed
    to a thread or executor starts an entry of its own, and a callback the walk
    cannot resolve is not followed: launched work needs its own entry's list,
    as the watcher cover-refresh drain has. A target is the exact qualified
    name of a definition; any other name is rejected.
    """
    if registry_path is None or not registry_path.exists():
        return {}
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    return {
        key: set(item["forbiddenWork"])
        for item in registry.get("interactions", [])
        if item.get("forbiddenWork")
        for key in item["entrypoints"]
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--analysis", action="store_true", help="print entrypoints, hazards and what each entrypoint reaches as one JSON document")
    parser.add_argument("--overrides", type=Path, help="JSON object mapping repository paths to replacement source")
    args = parser.parse_args(argv)
    overrides = json.loads(args.overrides.read_text(encoding="utf-8")) if args.overrides else None
    try:
        analysis = analyze_python_repository(
            args.root,
            library_scale_operations=_registry_names(args.registry, "libraryScaleOperations", "operation"),
            library_state_collections=_registry_names(args.registry, "libraryStateCollections", "collection"),
            library_sql_tables=_registry_names(args.registry, "librarySqlTables", "table"),
            forbidden_work=_forbidden_work(args.registry),
            overrides=overrides,
        )
    except (OSError, SyntaxError, UnicodeDecodeError) as error:
        print(f"bounded interaction discovery failed: {error}", file=sys.stderr)
        return 1
    if args.analysis:
        json.dump(analysis, sys.stdout, sort_keys=True)
        sys.stdout.write("\n")
    else:
        for entry in analysis["entrypoints"]:
            print(json.dumps(entry, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
