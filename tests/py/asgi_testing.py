from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import gc
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs
from urllib.parse import urlencode
from urllib.parse import urlsplit

from fastapi.routing import iter_route_contexts

from tests.py.runtime_testing import configure_test_app_paths


EVENT_LOOP_STALL_LIMIT_SECONDS = 0.25
# The watchdog's own sampler. It records where the loop thread is without
# reading source lines: formatting a stack reads files and holds the GIL in
# turns with the loop thread, which is the observer's work, never the
# request's, so lines are read only for a stall that is reported.
WATCHDOG_SAMPLER_THREAD_NAME = "asgi-event-loop-watchdog"
_HEARTBEAT_SECONDS = 0.01
_SAMPLE_SECONDS = 0.02


class EventLoopStall(AssertionError):
    """A request blocked the event loop, so every other request would have waited."""


# The import system itself (`<frozen importlib._bootstrap>`, or its source
# file), not other `importlib` packages: reading package metadata or resources
# (`importlib.metadata`, `importlib.resources`) is request work.
_IMPORT_MACHINERY = ("importlib._bootstrap", "_bootstrap.py", "_bootstrap_external.py")
# The Windows proactor event loop of this interpreter's own asyncio package.
_PROACTOR_FILE = os.path.normcase(os.path.join(os.path.dirname(asyncio.__file__), "windows_events.py"))
# Why a sample is not request work: inside import machinery, or the loop idle
# in the proactor's wait. None is request work.
_IMPORTING = "importing"
_IDLE = "idle"


def _importing(frame) -> bool:
    """Whether the stack is inside import machinery (a first import of a module)."""
    while frame is not None:
        filename = frame.f_code.co_filename
        if filename.endswith(_IMPORT_MACHINERY[1:]) and "importlib" in filename or _IMPORT_MACHINERY[0] in filename:
            return True
        frame = frame.f_back
    return False


def _idle_in_proactor_poll(frame) -> bool:
    """Whether the loop thread is waiting in the Windows proactor for its next
    event (`IocpProactor.select` -> `_poll`, in `GetQueuedCompletionStatus`):
    the loop is idle there, so a stall the sampler caught only there is the
    operating system not scheduling the loop thread, not request work."""
    if frame is None or frame.f_back is None:
        return False
    caller = frame.f_back
    return (
        frame.f_code.co_name == "_poll"
        and caller.f_code.co_name == "select"
        and all(os.path.normcase(each.f_code.co_filename) == _PROACTOR_FILE for each in (frame, caller))
    )


def _light_stack(frame) -> traceback.StackSummary:
    """The stack's file, line and function names only, read from frame objects:
    no file is stat'ed or read until the summary is formatted."""
    entries = []
    while frame is not None:
        entries.append(traceback.FrameSummary(
            frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name, lookup_line=False,
        ))
        frame = frame.f_back
    entries.reverse()
    return traceback.StackSummary.from_list(entries)


def _loop_thread_sample(frame) -> tuple[traceback.StackSummary, str | None]:
    """The sampled stack and why it is not request work (`_IMPORTING`, `_IDLE`), or None."""
    reason = _IMPORTING if _importing(frame) else _IDLE if _idle_in_proactor_poll(frame) else None
    return _light_stack(frame), reason


def _describe_sampler(lateness: list[float]) -> str:
    """How the sampler kept time during a stall. Woken on time while the loop was late, the machine ran the
    process and the loop thread itself waited (a blocking call, such as a file read); woken about as late as the
    loop, the operating system scheduled neither. Reported only: the rules above decide what counts."""
    if not lateness:
        return "sampler: no pass while overdue"
    return (f"sampler: {len(lateness)} passes, woke at most {max(lateness) * 1000:.0f} ms late "
            f"(total {sum(lateness) * 1000:.0f} ms)")


def _innermost(stack: traceback.StackSummary) -> str:
    if not stack:
        return "<empty>"
    frame = stack[-1]
    return f"{frame.name} ({os.path.basename(frame.filename)}:{frame.lineno})"


def _describe_frames(frames: list[str]) -> str:
    """Each distinct innermost frame of a stall's samples, in first-seen order, with how many samples had it."""
    counts: dict[str, int] = {}
    for frame in frames:
        counts[frame] = counts.get(frame, 0) + 1
    return ", ".join(f"{frame} x{count}" for frame, count in counts.items()) or "none"


def _describe_reasons(reasons: list[str | None]) -> str:
    """How many samples of a stall were request work, importing or idle."""
    if not reasons:
        return "none taken"
    counts = {label: sum(1 for reason in reasons if reason == kind)
              for label, kind in (("request work", None), (_IMPORTING, _IMPORTING), (_IDLE, _IDLE))}
    return ", ".join(f"{count} {label}" for label, count in counts.items() if count)


class _StackSampler:
    """One process-wide thread samples the loop thread's stack for every active
    watchdog. A thread per request would make concurrent requests start and
    contend with their own observers, so a burst of requests on the loop would
    be measured as a stall the watchdogs themselves caused."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = threading.Condition(self._lock)
        self._watchdogs: set[EventLoopWatchdog] = set()
        self._thread: threading.Thread | None = None

    def add(self, watchdog: EventLoopWatchdog) -> None:
        with self._lock:
            self._watchdogs.add(watchdog)
            self._active.notify()
            start = self._thread is None
            if start:
                self._thread = threading.Thread(target=self._run, name=WATCHDOG_SAMPLER_THREAD_NAME, daemon=True)
        if start:
            self._thread.start()

    def remove(self, watchdog: EventLoopWatchdog) -> None:
        """Returns once no sampling pass can still record for `watchdog`."""
        with self._lock:
            self._watchdogs.discard(watchdog)

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._watchdogs:
                    self._active.wait()
            asleep = time.monotonic()
            time.sleep(_SAMPLE_SECONDS)
            # How late this thread woke: a starved machine delays it as much as the loop thread, a blocked loop not.
            lateness = max(0.0, time.monotonic() - asleep - _SAMPLE_SECONDS)
            with self._lock:
                stacks: dict[int, tuple[traceback.StackSummary, str | None] | None] = {}
                for watchdog in self._watchdogs:
                    watchdog._sample(stacks, lateness)


class EventLoopWatchdog:
    """Fails a request during which the event loop is blocked for over 250 ms.

    A heartbeat task records how late the loop runs it. A shared sampler thread
    reads the loop thread's stack through `sys._current_frames()` while the heartbeat
    is overdue, so the failure names the blocking call. A stall every sample of
    which is inside import machinery is a test process's first import of a
    module, not request work, and is not counted. Nor is a stall every sample
    of which is the loop idle in the Windows proactor's wait for its next event
    while the loop thread spent under the limit in CPU time: the loop was ready
    and the operating system did not schedule it. A stall the sampler could not
    sample means the sampler thread did not run either: either the loop thread
    held the GIL (a long C call, which spends the loop thread's own CPU time and
    is counted) or the operating system did not schedule it (machine load,
    which spends almost none of it and is not counted). Only the loop thread's
    CPU time counts: worker threads busy while the loop thread waits for the
    processor never make a scheduling delay look like a block. Garbage
    collection, on the loop thread or on any thread holding the GIL, is not
    request work either: its wall time, and the loop thread's own CPU time in it,
    are taken out of the stall and of the loop thread's CPU before either
    is compared with the limit, and a failure reports how much was taken out.
    A test that needs to wait must `await asyncio.sleep(...)`, never block the loop.
    """

    def __init__(self) -> None:
        self._loop_thread = threading.get_ident()
        self._last_beat = time.monotonic()
        self._last_beat_cpu = time.thread_time()
        self._last_beat_collections = _LOOP_COLLECTIONS.totals(self._loop_thread)
        self._worst_stall = 0.0
        self._worst_stall_collection = 0.0
        # The worst stall's loop-thread CPU (garbage collection taken out) and its samples' reasons.
        self._worst_stall_cpu = 0.0
        self._worst_stall_reasons: list[str | None] = []
        # The worst stall's samples: the sampler's own wake lateness and each sample's innermost frame.
        self._worst_stall_lateness: list[float] = []
        self._worst_stall_frames: list[str] = []
        self._stack: traceback.StackSummary | None = None
        # The stacks sampled during each stall, keyed by the beat it started at,
        # each with why it is not request work (`_IMPORTING`, `_IDLE`) or None.
        self._samples: dict[float, list[tuple[traceback.StackSummary, str | None]]] = {}
        self._lateness: dict[float, list[float]] = {}
        self._samples_lock = threading.Lock()
        self._heartbeat: asyncio.Task | None = None

    async def __aenter__(self) -> EventLoopWatchdog:
        _LOOP_COLLECTIONS.watch(self._loop_thread)
        self._last_beat_collections = _LOOP_COLLECTIONS.totals(self._loop_thread)
        self._last_beat = time.monotonic()
        self._last_beat_cpu = time.thread_time()
        self._heartbeat = asyncio.get_running_loop().create_task(self._beat())
        _SAMPLER.add(self)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        _SAMPLER.remove(self)
        self._observe()
        _LOOP_COLLECTIONS.unwatch(self._loop_thread)
        self._heartbeat.cancel()
        await asyncio.gather(self._heartbeat, return_exceptions=True)
        if exc_type is None and self._worst_stall > EVENT_LOOP_STALL_LIMIT_SECONDS:
            # Off the loop: writing the stack out reads its source files, which would stall the other requests.
            stack = await asyncio.to_thread(self._stack.format) if self._stack else ["<not sampled>"]
            raise EventLoopStall(
                f"the request blocked the event loop for {self._worst_stall * 1000:.0f} ms "
                f"(limit {EVENT_LOOP_STALL_LIMIT_SECONDS * 1000:.0f} ms; "
                f"{self._worst_stall_collection * 1000:.0f} ms of garbage collection on the loop thread "
                f"not counted); loop thread CPU {self._worst_stall_cpu * 1000:.0f} ms; "
                f"samples: {_describe_reasons(self._worst_stall_reasons)}; "
                f"{_describe_sampler(self._worst_stall_lateness)}; "
                f"innermost frames: {_describe_frames(self._worst_stall_frames)}; loop thread stack while blocked:\n"
                f"{''.join(stack)}"
            )
        return False

    def _observe(self) -> None:
        now = time.monotonic()
        now_cpu = time.thread_time()
        collections = _LOOP_COLLECTIONS.totals(self._loop_thread)
        collection_wall = collections[0] - self._last_beat_collections[0]
        collection_cpu = collections[1] - self._last_beat_collections[1]
        stall = now - self._last_beat - _HEARTBEAT_SECONDS - collection_wall
        with self._samples_lock:
            samples = self._samples.pop(self._last_beat, [])
            lateness = self._lateness.pop(self._last_beat, [])
        loop_cpu = now_cpu - self._last_beat_cpu - collection_cpu
        if stall > EVENT_LOOP_STALL_LIMIT_SECONDS:
            reasons = {reason for _stack, reason in samples}
            loop_cpu_under_limit = loop_cpu < EVENT_LOOP_STALL_LIMIT_SECONDS
            if reasons == {_IMPORTING}:
                stall = 0.0
            elif (not samples or reasons == {_IDLE}) and loop_cpu_under_limit:
                stall = 0.0
        if stall > self._worst_stall:
            self._worst_stall = stall
            self._worst_stall_collection = collection_wall
            self._worst_stall_cpu = loop_cpu
            self._worst_stall_reasons = [reason for _stack, reason in samples]
            self._worst_stall_lateness = lateness
            self._worst_stall_frames = [_innermost(stack) for stack, _reason in samples]
            reported = [stack for stack, reason in samples if reason is None] or [
                stack for stack, reason in samples if reason == _IDLE
            ]
            # Where most samples were: the last one can fall just after the blocking call, in what came next.
            frames = Counter(map(_innermost, reported))
            self._stack = max(reversed(reported), key=lambda stack: frames[_innermost(stack)], default=None)
        self._last_beat = now
        self._last_beat_cpu = now_cpu
        self._last_beat_collections = collections

    async def _beat(self) -> None:
        while True:
            self._observe()
            await asyncio.sleep(_HEARTBEAT_SECONDS)

    def _sample(
        self, stacks: dict[int, tuple[traceback.StackSummary, str | None] | None], lateness: float = 0.0,
    ) -> None:
        """Records the loop thread's stack if the heartbeat is overdue, and how late the sampler woke for it;
        `stacks` shares one stack per thread across a sampling pass."""
        beat = self._last_beat
        if time.monotonic() - beat < EVENT_LOOP_STALL_LIMIT_SECONDS / 2:
            return
        if self._loop_thread not in stacks:
            frame = sys._current_frames().get(self._loop_thread)
            stacks[self._loop_thread] = None if frame is None else _loop_thread_sample(frame)
        sample = stacks[self._loop_thread]
        with self._samples_lock:
            self._lateness.setdefault(beat, []).append(lateness)
            if sample is not None:
                self._samples.setdefault(beat, []).append(sample)


_SAMPLER = _StackSampler()


class _LoopThreadCollections:
    """Time the garbage collector stops a watched loop thread: the wall time of
    every collection while a loop is watched, and the CPU time of the loop
    thread's own. A collection holds the GIL on whichever thread allocated, the
    watchdog's sampler or a worker among them, so the loop thread waits for it
    as long, for as long as the whole test process's heap takes, not the
    request's code: it is measured and taken out of a stall instead of being
    charged to the request (hosted Python Tests 1/3, run 46829023508: a
    collection on another thread was charged as a 396 ms stall). The callback
    runs inside the collector, holding the GIL, and takes no lock; each thread
    writes only its own start."""

    def __init__(self) -> None:
        self._watchers: dict[int, int] = {}
        self._started: dict[int, tuple[float, float]] = {}
        self._wall = 0.0
        self._cpu: dict[int, float] = {}
        gc.callbacks.append(self._on_collection)

    def watch(self, thread: int) -> None:
        self._watchers[thread] = self._watchers.get(thread, 0) + 1

    def unwatch(self, thread: int) -> None:
        remaining = self._watchers.get(thread, 0) - 1
        if remaining > 0:
            self._watchers[thread] = remaining
        else:
            self._watchers.pop(thread, None)
            self._started.pop(thread, None)

    def totals(self, thread: int) -> tuple[float, float]:
        """(wall seconds of collection on any thread, CPU seconds of collection on `thread`) so far."""
        return self._wall, self._cpu.get(thread, 0.0)

    def _on_collection(self, phase: str, _info: dict) -> None:
        if not self._watchers:
            return
        thread = threading.get_ident()
        if phase == "start":
            self._started[thread] = (time.monotonic(), time.thread_time())
        elif (started := self._started.pop(thread, None)) is not None:
            self._wall += time.monotonic() - started[0]
            if thread in self._watchers:
                self._cpu[thread] = self._cpu.get(thread, 0.0) + time.thread_time() - started[1]


_LOOP_COLLECTIONS = _LoopThreadCollections()


class _BootstrapOwnerResolver:
    def resolve(self, _raw_token):
        from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship

        return CurrentActor(
            state=ActorState.ACTIVE,
            account_id=1,
            session_id=1,
            username_display="Rendref",
            is_bootstrap_owner=True,
            current_library_id=1,
            library_relationships=(LibraryRelationship(1, "owner", True),),
        )


class InMemoryCoverReferences:
    """Test double of `CoverReferenceStore` for route units without Postgres.

    References are deterministic, so a test can name a cover before or after the app does.
    """

    def __init__(self):
        self.named: dict[tuple[int, str], tuple[str, str]] = {}

    @staticmethod
    def reference(path) -> str:
        import base64
        import hashlib

        return base64.urlsafe_b64encode(hashlib.sha256(str(path).encode("utf-8")).digest()).decode("ascii")[:22]

    def references_for(self, library_id, wanted):
        for path, kind in wanted.items():
            current = self.named.get((library_id, path))
            if current is None or (current[1] == "candidate" and kind == "cover"):
                self.named[(library_id, path)] = (self.reference(path), kind)
        return {path: self.named[(library_id, path)][0] for path in wanted}

    def resolve(self, library_id, reference, *, refresh=False):
        return next(
            ((path, kind) for (library, path), (named, kind) in self.named.items()
             if library == library_id and named == reference),
            None,
        )

    def paths_for(self, library_id, references):
        return {reference: hit[0] for reference in set(references) if (hit := self.resolve(library_id, reference))}

    def is_named_cover(self, library_id, path):
        return self.named.get((library_id, str(path)), ("", ""))[1] == "cover"


class InMemoryTrackReferences:
    """Test double of `TrackReferenceStore`: a file is a track of a library once `add`ed, as if scanned.

    By default every track file a response names counts as scanned, as route tests hold their
    library in memory; a test of unscanned files passes `names_every_track=False`.
    """

    def __init__(self, *, names_every_track: bool = True):
        self.files: set[tuple[int, str]] = set()
        self.moved: dict[tuple[int, str], str] = {}  # A moved file's old path: the file its track has now.
        self.names_every_track = names_every_track

    def add(self, library_id: int, *paths) -> None:
        self.files.update((library_id, str(path)) for path in paths)

    @staticmethod
    def reference(path, library_id: int = 1) -> str:
        # As in Postgres, one file named in two libraries has two references.
        return InMemoryCoverReferences.reference(f"track:{library_id}:{path}")

    def references_for(self, library_id, paths):
        if self.names_every_track:
            self.add(library_id, *paths)
        return {path: self.reference(path, library_id) for path in paths if (library_id, path) in self.files}

    def paths_for(self, library_id, references):
        return {self.reference(path, library): path for library, path in self.files
                if library == library_id and self.reference(path, library) in set(references)}

    def is_track_file(self, library_id, path):
        return (library_id, str(path)) in self.files

    def moved_path(self, library_id, path):
        return self.moved.get((library_id, str(path)))


def name_track_file(asgi_app, path, library_id: int = 1) -> str:
    """Make `path` a track file of the test library and return its reference."""
    configure_test_bootstrap_actor(asgi_app)
    store = asgi_app.state.track_reference_store
    store.add(library_id, path)
    return store.reference(str(path), library_id)


def cover_reference_url(asgi_app, path, library_id: int = 1) -> str:
    """Name `path` as a cover of the test library and return its `/cover/<reference>` route."""
    configure_test_bootstrap_actor(asgi_app)
    store = asgi_app.state.cover_reference_store
    return f"/cover/{store.references_for(library_id, {str(path): 'cover'})[str(path)]}"


def configure_test_bootstrap_actor(asgi_app) -> None:
    """Authenticate legacy route-unit requests through the production boundary."""

    if not hasattr(asgi_app.state, "current_actor_resolver"):
        asgi_app.state.current_actor_resolver = _BootstrapOwnerResolver()
        # The fixture's default owner also owns its media host. Configure this
        # only when installing the default resolver, not on every request: tests
        # may deliberately clear the host or supply another actor afterward.
        if getattr(asgi_app.state, "media_host_library_id", None) is None:
            asgi_app.state.media_host_library_id = 1
    if getattr(asgi_app.state, "cover_reference_store", None) is None:
        asgi_app.state.cover_reference_store = InMemoryCoverReferences()
    if getattr(asgi_app.state, "track_reference_store", None) is None:
        asgi_app.state.track_reference_store = InMemoryTrackReferences()
    if not hasattr(asgi_app.state, "auth_policy_config"):
        asgi_app.state.auth_policy_config = {
            "hmac": {
                "secret": "test-only-policy-origin-key-32-bytes-minimum",
                "key_version": 1,
            }
        }


def create_test_asgi_app(tmp_path: Path, monkeypatch):
    configure_test_app_paths(tmp_path, monkeypatch)

    from music_app import create_asgi_app

    asgi_app = create_asgi_app()
    asgi_app.state.config["TESTING"] = True
    configure_test_bootstrap_actor(asgi_app)
    asgi_app.state.media_host_library_id = 1
    return asgi_app


def runtime_app_from_asgi_app(asgi_app):
    return SimpleNamespace(
        config=asgi_app.state.config,
        library_state=asgi_app.state.library_state,
        logger=asgi_app.state.logger,
    )


class TestQueryArgs:
    def __init__(self, values: dict[str, list[str]]):
        self._values = values

    def get(self, key: str, default=None):
        values = self._values.get(key)
        if not values:
            return default
        return values[0]

    def getlist(self, key: str) -> list[str]:
        return list(self._values.get(key, []))


def query_args_from_url(url: str) -> TestQueryArgs:
    return TestQueryArgs(parse_qs(urlsplit(url).query, keep_blank_values=True))


def _route_path(route: object) -> str:
    for attr_name in ("path", "path_format"):
        path = getattr(route, attr_name, None)
        if isinstance(path, str) and path:
            return path
    return ""


def _join_route_paths(prefix: str, path: str) -> str:
    normalized_prefix = str(prefix or "").strip()
    normalized_path = str(path or "").strip()
    if not normalized_prefix:
        return normalized_path or "/"
    if not normalized_path or normalized_path == "/":
        return normalized_prefix
    if normalized_path.startswith(normalized_prefix + "/"):
        return normalized_path
    return normalized_prefix.rstrip("/") + "/" + normalized_path.lstrip("/")


def _iter_route_nodes(root: object) -> Iterable[tuple[object, str]]:
    visited: dict[int, object] = {}

    def walk(node: object, prefix: str = ""):
        node_id = id(node)
        if node_id in visited:
            return
        visited[node_id] = node  # Kept, so no later node reuses the id.

        path = _route_path(node)
        joined_path = _join_route_paths(prefix, path) if path else prefix
        yield node, joined_path

        child_containers = (
            getattr(node, "routes", None),
            getattr(getattr(node, "router", None), "routes", None),
            getattr(getattr(node, "app", None), "routes", None),
            getattr(getattr(getattr(node, "app", None), "router", None), "routes", None),
        )
        child_prefix = joined_path if path else prefix
        for child_routes in child_containers:
            if not isinstance(child_routes, Iterable) or isinstance(child_routes, (str, bytes, bytearray)):
                continue
            # An included router is one entry of `routes`; its contexts are the routes themselves.
            for child in iter_route_contexts(child_routes):
                yield from walk(child, child_prefix)

    yield from walk(root)


def collect_route_paths(app) -> list[str]:
    paths: list[str] = []
    seen_paths: set[str] = set()
    for _route, path in _iter_route_nodes(app):
        if path and path not in seen_paths:
            seen_paths.add(path)
            paths.append(path)
    return paths


def collect_route_methods(app) -> dict[str, set[str]]:
    route_methods: dict[str, set[str]] = {}
    for route, path in _iter_route_nodes(app):
        methods = getattr(route, "methods", None)
        if path and methods:
            route_methods[path] = {str(method) for method in methods}
    return route_methods


async def run_asgi_request_async(
    app,
    method: str,
    path: str,
    *,
    query: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    body: bytes = b"",
    client_host: str = "testclient",
    server_host: str = "testserver",
    stays_connected: bool = False,
    leaving: Callable[[], Awaitable[None]] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """[stays_connected]: the client waits for the whole response, as a server's client does; by default it
    is gone once its body is sent. [leaving]: awaited before the server reads that it is gone, as a loaded
    server reads a disconnect late."""
    if hasattr(getattr(app, "state", None), "runtime_asset_version"):
        configure_test_bootstrap_actor(app)
    query_string = urlencode(query or {}, doseq=True).encode("ascii")
    request_body = body
    request_headers = [(b"host", server_host.encode("ascii"))]
    for key, value in (headers or {}).items():
        request_headers.append((key.lower().encode("latin1"), value.encode("latin1")))
    if hasattr(getattr(app, "state", None), "runtime_asset_version"):
        from music_app.services.auth_session_csrf import issue_session_csrf

        session = "s" * 43
        csrf = issue_session_csrf(session, app.state.auth_policy_config)
        present = {key for key, _value in request_headers}
        if b"cookie" not in present:
            request_headers.append(
                (
                    b"cookie",
                    (
                        f"__Host-album_haven_session={session}; "
                        f"__Host-album_haven_csrf={csrf}"
                    ).encode("ascii"),
                )
            )
        if method.upper() not in {"GET", "HEAD", "OPTIONS"} and b"origin" not in present:
            request_headers.append((b"origin", f"http://{server_host}".encode("ascii")))
        if method.upper() not in {"GET", "HEAD", "OPTIONS"} and b"x-album-haven-csrf" not in present:
            request_headers.append((b"x-album-haven-csrf", csrf.encode("ascii")))
    if json_body is not None:
        request_body = json.dumps(json_body).encode("utf-8")
        request_headers.append((b"content-type", b"application/json"))
        request_headers.append((b"content-length", str(len(request_body)).encode("ascii")))
    elif body:
        request_headers.append((b"content-length", str(len(request_body)).encode("ascii")))

    messages: list[dict[str, object]] = []
    request_sent = False
    responded = asyncio.Event()

    async def receive() -> dict[str, object]:
        nonlocal request_sent
        if request_sent:
            if stays_connected:
                await responded.wait()
            elif leaving is not None:
                await leaving()
            return {"type": "http.disconnect"}
        request_sent = True
        return {"type": "http.request", "body": request_body, "more_body": False}

    async def send(message: dict[str, object]) -> None:
        messages.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body"):
            responded.set()

    async with EventLoopWatchdog():
        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("ascii"),
                "query_string": query_string,
                "headers": request_headers,
                "client": (client_host, 50000),
                "server": (server_host, 80),
            },
            receive,
            send,
        )

    start = next(message for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    response_headers = {
        key.decode("latin1").lower(): value.decode("latin1")
        for key, value in start.get("headers", [])
    }
    return int(start["status"]), response_headers, response_body


# Threadpool workers started with each test's loop, before its first request,
# as a running server already has them: a request then never waits for the
# operating system to start a thread. Requests needing more at once (a burst
# of concurrent handlers) grow the pool as a server's pool grows.
_WARM_THREADPOOL_WORKERS = 4


async def _start_threadpool_workers(count: int) -> None:
    import anyio.to_thread

    started = threading.Barrier(count)
    await asyncio.gather(*(anyio.to_thread.run_sync(started.wait) for _ in range(count)))


# The loop's default executor, which `asyncio.to_thread` uses, at its full size. A
# server's loop keeps every thread that executor ever started and never drops an idle
# one, up to ThreadPoolExecutor's own default size, min(32, CPUs + 4), which asyncio
# uses. A fresh executor instead starts a thread on the loop for each early call and
# waits for the operating system to run it (run 51309807004: 381 ms in Thread.start
# on a busy runner), which no running server's request waits for.
def _default_executor_size() -> int:
    cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    return min(32, cpus + 4)


async def _start_default_executor_threads(loop: asyncio.AbstractEventLoop) -> None:
    size = _default_executor_size()
    loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=size, thread_name_prefix="asyncio"))
    # Each call blocks its thread until all are running, so every call needs a thread of its own.
    started = threading.Barrier(size, timeout=30)
    await asyncio.gather(*(loop.run_in_executor(None, started.wait) for _ in range(size)))


class _ServerLoop:
    """One event loop on its own thread, which every request of a test runs on,
    as a server keeps one loop for all its requests.

    The loop runs a long-lived root task the way `asyncio.run(server.serve())`
    does, so AnyIO ties its threadpool workers to that root task and reuses
    them across requests instead of starting (and waiting for) a fresh thread
    for each one. A request runs in a copy of the caller's context, as
    `asyncio.run` ran it. `close()` ends the root task, stops the workers,
    and closes the loop and its thread."""

    def __init__(self) -> None:
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._run, name="asgi-test-server-loop", daemon=True)
        self._thread.start()
        self._ready.wait()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def serve() -> None:
            self._stop = asyncio.Event()
            self._loop = loop
            await _start_threadpool_workers(_WARM_THREADPOOL_WORKERS)
            await _start_default_executor_threads(loop)
            self._ready.set()
            await self._stop.wait()

        try:
            loop.run_until_complete(serve())
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())
        finally:
            asyncio.set_event_loop(None)
            loop.close()
            self._ready.set()

    def run(self, coroutine):
        context = contextvars.copy_context()
        outcome: concurrent.futures.Future = concurrent.futures.Future()

        def start() -> None:
            task = context.run(self._loop.create_task, coroutine)

            def finish(done: asyncio.Task) -> None:
                if done.cancelled():
                    outcome.cancel()
                elif done.exception() is not None:
                    outcome.set_exception(done.exception())
                else:
                    outcome.set_result(done.result())

            task.add_done_callback(finish)

        self._loop.call_soon_threadsafe(start)
        return outcome.result()

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join()


_SERVER_LOOP_LOCK = threading.Lock()
_SERVER_LOOP: _ServerLoop | None = None


def close_server_loop() -> None:
    """Ends the shared request loop, if a test started one; the next request
    starts a new one. Called after every test, so no loop, thread or worker
    outlives the test that used it."""
    global _SERVER_LOOP
    with _SERVER_LOOP_LOCK:
        server_loop, _SERVER_LOOP = _SERVER_LOOP, None
    if server_loop is not None:
        server_loop.close()


def run_asgi_request(
    app,
    method: str,
    path: str,
    **kwargs,
) -> tuple[int, dict[str, str], bytes]:
    global _SERVER_LOOP
    with _SERVER_LOOP_LOCK:
        if _SERVER_LOOP is None:
            _SERVER_LOOP = _ServerLoop()
        server_loop = _SERVER_LOOP
    return server_loop.run(run_asgi_request_async(app, method, path, **kwargs))


def decode_json(body: bytes) -> Any:
    return json.loads(body.decode("utf-8"))
