"""The edge where local cover paths become opaque references and back, and tracks get theirs.

Server code keeps working with cover and track paths. Every JSON and HTML response leaves through
`publish_cover_references`, which renames each cover-path field to its reference field, turns
`data-cover-path` into `data-cover-ref`, and rewrites `/cover?path=` URLs to `/cover/<reference>`.
Every JSON request body passes through `resolve_cover_references`, the reverse mapping, so a
client can only name a cover the server named for it. A path the server cannot name for the
actor's library leaves as null (or an unavailable URL), never as itself.

Each track `path` that names a track file of the actor's library also leaves with its `track_id`
(`publish_track_references`), which the routes that play or open a track accept instead of the path.

Anyone who may not read library paths receives none (COL-07): every JSON string that is a library path
leaves as its track's member reference, or as "" when it names no track file of the actor's library
(`withhold_library_paths`). Member references in a query string or JSON body reach the routes as the
paths they name (`resolve_member_track_references`); the playback socket resolves its own controls.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from html import escape, unescape
import json
import logging
import re
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from music_app.services.cover_references import CANDIDATE, COVER, REFERENCE_PATTERN, cover_library_id
from music_app.services.current_actor_asgi import current_actor_from_request
from music_app.services.track_references import MEMBER_TRACK_PREFIX, member_track_reference, member_track_value

# Server field -> (client field, reference kind). Lookup candidates are the only `candidate`s.
OUTBOUND_FIELDS: Mapping[str, tuple[str, str]] = {
    "cover_path": ("cover_ref", COVER),
    "active_cover_path": ("active_cover_ref", COVER),
    "selected_cover_path": ("selected_cover_ref", COVER),
    "duplicate_of_cover_path": ("duplicate_of_cover_ref", COVER),
    "optimistic_cover_path": ("optimistic_cover_ref", COVER),
    "coverPath": ("coverRef", COVER),
    "candidate_cover_path": ("candidate_cover_ref", CANDIDATE),
    "selected_source_cover_path": ("selected_source_cover_ref", CANDIDATE),
    # Cover Look Up's pending-save prediction: the album folder's cover.jpg and the backup a save makes of it.
    "cover_jpg_cover_path": ("cover_jpg_ref", CANDIDATE),
    "cover_backup_cover_path": ("cover_backup_ref", CANDIDATE),
}
# Client field -> server field. `source_cover_ref` is the image a cover lookup action names.
INBOUND_FIELDS: Mapping[str, str] = {
    **{client: server for server, (client, _kind) in OUTBOUND_FIELDS.items()},
    "source_cover_ref": "source_path",
    # The card a lookup selects after deleting the selected one.
    "next_cover_ref": "next_cover_path",
}
UNAVAILABLE_COVER_URL = "/cover/unavailable"
_LOGGER = logging.getLogger(__name__)

_STRING_OR_NULL = r'("(?:[^"\\]|\\.)*"|null)'
_OUTBOUND_JSON = re.compile(r'"(%s)"(\s*:\s*)%s' % ("|".join(map(re.escape, OUTBOUND_FIELDS)), _STRING_OR_NULL))
_INBOUND_JSON = re.compile(r'"(%s)"(\s*:\s*)%s' % ("|".join(map(re.escape, INBOUND_FIELDS)), _STRING_OR_NULL))
_HTML_ATTRIBUTE = re.compile(r'data-cover-path="([^"]*)"')
# Paths in these URLs are percent-encoded; the next parameter follows as `&`, `&amp;` (HTML) or `\u0026` (tojson).
_LEGACY_URL = re.compile(r'/cover\?path=([^"\'\s<>&\\]*)(&amp;|&|\\u0026)?')
_MARKERS = tuple(f'"{field}"' for field in OUTBOUND_FIELDS) + ("data-cover-path=", "/cover?path=")
_INBOUND_MARKERS = tuple(f'"{field}"' for field in INBOUND_FIELDS)

_TRACK_PATH_JSON = re.compile(r'"path"(\s*:\s*)("(?:[^"\\]|\\.)*")')
_TRACK_MARKER = '"path"'

# `(library_id, {path: kind}) -> {path: reference}`; `(library_id, references) -> {reference: path}`.
NameCovers = Callable[[int, Mapping[str, str]], Mapping[str, str]]
ResolveCovers = Callable[[int, set[str]], Mapping[str, str]]
# `(library_id, paths) -> {path: reference}` for those that are track files of the library.
NameTracks = Callable[[int, set[str]], Mapping[str, str]]
# `(library_id, references) -> {reference: path}` for those of the library.
ResolveTracks = Callable[[int, set[str]], Mapping[str, str]]

_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
_WINDOWS_PATH = re.compile(r"[A-Za-z]:[\\/]|\\\\")
# A Windows drive or UNC path as JSON spells it (backslashes escaped).
_WINDOWS_PATH_MARKER = re.compile(r'[A-Za-z]:(?:\\\\|/)|\\\\\\\\')
_PATH_VALUE_BEFORE = re.compile(r'"path"\s*:\s*$')


def carries_cover_paths(text: str) -> bool:
    return any(marker in text for marker in _MARKERS)


def carries_cover_references(text: str) -> bool:
    return any(marker in text for marker in _INBOUND_MARKERS)


def _json_string(raw: str) -> str | None:
    value = json.loads(raw)
    return value.strip() or None if isinstance(value, str) else None


def publish_cover_references(text: str, library_id: int | None, name_covers: NameCovers) -> str:
    """`text` with every cover path replaced by its reference (one naming call per text)."""
    if not carries_cover_paths(text):
        return text
    wanted: dict[str, str] = {}

    def want(path: str | None, kind: str) -> None:
        if path and wanted.get(path) != COVER:
            wanted[path] = kind

    for match in _OUTBOUND_JSON.finditer(text):
        want(_json_string(match.group(3)), OUTBOUND_FIELDS[match.group(1)][1])
    for match in _HTML_ATTRIBUTE.finditer(text):
        want(unescape(match.group(1)).strip() or None, COVER)
    for match in _LEGACY_URL.finditer(text):
        want(unquote(match.group(1)).strip() or None, COVER)
    references = dict(name_covers(library_id, wanted)) if wanted and library_id is not None else {}

    def json_field(match: re.Match) -> str:
        path = _json_string(match.group(3))
        # An empty value stays as it was ("" or null); a path leaves only as its reference.
        value = json.dumps(references.get(path)) if path else match.group(3)
        return f'"{OUTBOUND_FIELDS[match.group(1)][0]}"{match.group(2)}{value}'

    def html_attribute(match: re.Match) -> str:
        return f'data-cover-ref="{escape(references.get(unescape(match.group(1)).strip(), ""))}"'

    def legacy_url(match: re.Match) -> str:
        reference = references.get(unquote(match.group(1)).strip())
        url = f"/cover/{reference}" if reference else UNAVAILABLE_COVER_URL
        return url + ("?" if match.group(2) else "")

    text = _OUTBOUND_JSON.sub(json_field, text)
    text = _HTML_ATTRIBUTE.sub(html_attribute, text)
    return _LEGACY_URL.sub(legacy_url, text)


def carries_track_paths(text: str) -> bool:
    return _TRACK_MARKER in text


def publish_track_references(text: str, library_id: int | None, name_tracks: NameTracks) -> str:
    """`text` with a `track_id` after every `path` that names a track file (one naming call per text).

    Track references are additive while paths still leave too: a store that cannot answer leaves
    the text as it was rather than failing a response the route already built.
    """
    if library_id is None:
        return text
    try:
        # HTML can hold "path": "..." strings that are not JSON; any such failure skips the naming.
        matches = [(match, _json_string(match.group(2))) for match in _TRACK_PATH_JSON.finditer(text)]
        paths = {path for _match, path in matches if path}
        references = dict(name_tracks(library_id, paths)) if paths else {}
    except Exception as error:
        _LOGGER.warning("track references: naming failed (%s); the response leaves without them", type(error).__name__)
        return text
    if not references:
        return text
    pieces, start = [], 0
    for match, path in matches:
        reference = references.get(path)
        if reference:
            pieces += [text[start:match.end()], f', "track_id"{match.group(1)}{json.dumps(reference)}']
            start = match.end()
    return "".join(pieces) + text[start:]


def _is_library_path(value: str, posix_roots: tuple[str, ...]) -> bool:
    if len(value) < 4:
        return False
    if _WINDOWS_PATH.match(value):
        return True
    return value.startswith("/") and any(
        value == root or value.startswith(root.rstrip("/") + "/") for root in posix_roots)


def withhold_library_paths(text: str, library_id: int | None, name_tracks: NameTracks, posix_roots: tuple[str, ...]) -> str:
    """For an actor who may not read paths: `text` with every JSON string that is a library path (a Windows
    drive or UNC path, or one under a POSIX library root) replaced by its track's member reference, or by ""
    when it names no track file of the actor's library, and each such `path` followed by its `track_id`.
    One naming call per text; a store that cannot answer withholds every path."""
    if _WINDOWS_PATH_MARKER.search(text) is None and not any(f'"{root}' in text for root in posix_roots):
        return text
    found = []
    for match in _JSON_STRING.finditer(text):
        literal = match.group(0)
        if "/" not in literal and "\\" not in literal:
            continue
        try:
            value = json.loads(literal)
        except ValueError:
            continue
        if isinstance(value, str) and _is_library_path(value, posix_roots):
            found.append((match, value))
    if not found:
        return text
    references: Mapping[str, str] = {}
    if library_id is not None:
        try:
            references = name_tracks(library_id, {value for _match, value in found})
        except Exception as error:
            _LOGGER.warning("track references: naming failed (%s); every path is withheld", type(error).__name__)
    pieces, start = [], 0
    for match, path in found:
        reference = references.get(path)
        pieces += [text[start:match.start()], json.dumps(member_track_value(reference, path) if reference else "")]
        if reference and _PATH_VALUE_BEFORE.search(text[max(0, match.start() - 16):match.start()]):
            pieces.append(f', "track_id": {json.dumps(reference)}')
        start = match.end()
    return "".join(pieces) + text[start:]


def resolve_member_track_references(text: str, library_id: int | None, resolve_tracks: ResolveTracks) -> str:
    """A JSON text with every member track reference replaced by the path it names in the actor's library;
    an unknown or foreign one stays as it was, so the route answers not found."""
    if MEMBER_TRACK_PREFIX not in text or library_id is None:
        return text
    found = []
    for match in _JSON_STRING.finditer(text):
        if MEMBER_TRACK_PREFIX not in match.group(0):
            continue
        try:
            reference = member_track_reference(json.loads(match.group(0)))
        except ValueError:
            continue
        if reference:
            found.append((match, reference))
    paths = _resolved_tracks(library_id, {reference for _match, reference in found}, resolve_tracks)
    if not paths:
        return text
    pieces, start = [], 0
    for match, reference in found:
        if reference in paths:
            pieces += [text[start:match.start()], json.dumps(paths[reference])]
            start = match.end()
    return "".join(pieces) + text[start:]


def resolve_member_track_query(query: bytes, library_id: int | None, resolve_tracks: ResolveTracks) -> bytes:
    """A query string with every member track reference replaced by the path it names, as above."""
    if MEMBER_TRACK_PREFIX.encode() not in query or library_id is None:
        return query
    pairs = parse_qsl(query.decode("latin-1"), keep_blank_values=True)
    paths = _resolved_tracks(library_id, {ref for _key, value in pairs if (ref := member_track_reference(value))}, resolve_tracks)
    if not paths:
        return query
    return urlencode([(key, paths.get(member_track_reference(value) or "", value)) for key, value in pairs]).encode("latin-1")


def _resolved_tracks(library_id: int, references: set[str], resolve_tracks: ResolveTracks) -> Mapping[str, str]:
    if not references:
        return {}
    try:
        return resolve_tracks(library_id, references)
    except Exception as error:
        _LOGGER.warning("track references: lookup failed (%s); answered not found", type(error).__name__)
        return {}


def resolve_cover_references(text: str, library_id: int | None, resolve_covers: ResolveCovers) -> str:
    """A JSON request body with every cover reference replaced by its path (or null)."""
    matches = list(_INBOUND_JSON.finditer(text))
    if not matches:
        return text
    wanted = {value for match in matches if (value := _json_string(match.group(3))) and REFERENCE_PATTERN.fullmatch(value)}
    paths = dict(resolve_covers(library_id, wanted)) if wanted and library_id is not None else {}

    def json_field(match: re.Match) -> str:
        reference = _json_string(match.group(3))
        value = json.dumps(paths.get(reference)) if reference else match.group(3)
        return f'"{INBOUND_FIELDS[match.group(1)]}"{match.group(2)}{value}'

    return _INBOUND_JSON.sub(json_field, text)


def _with_references(
    text: str, library_id: int | None, name_covers: NameCovers, name_tracks: NameTracks,
    withheld_under: tuple[str, ...] | None,
) -> str:
    """Covers named, then tracks: beside their paths for a path reader, else in their place
    (`withheld_under` holds the POSIX library roots of an actor who may not read paths)."""
    text = publish_cover_references(text, library_id, name_covers)
    if withheld_under is None:
        return publish_track_references(text, library_id, name_tracks)
    return withhold_library_paths(text, library_id, name_tracks, withheld_under)


_REWRITTEN_CONTENT_TYPES = ("application/json", "text/html")
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> str:
    return next((value.decode("latin-1") for key, value in headers if key.lower() == name), "")


def _with_length(headers: list[tuple[bytes, bytes]], length: int) -> list[tuple[bytes, bytes]]:
    return [(key, value) for key, value in headers if key.lower() != b"content-length"] + [
        (b"content-length", str(length).encode("latin-1"))
    ]


def _may_carry_library_paths(text: str) -> bool:
    return '"/' in text or _WINDOWS_PATH_MARKER.search(text) is not None


def _reads_paths(request: Request) -> bool:
    """Whether the request's (resolved) actor may read library paths; any failure reads none."""
    # Imported here: app_copy imports this module, and loading `config` early fixes MUSIC_DIR too soon.
    from music_app.services.policy_asgi import allowed_actions_for_request

    try:
        return bool(allowed_actions_for_request(request, ("library.paths.read",)).as_payload().get("library.paths.read"))
    except Exception:
        return False


def _posix_roots(config) -> tuple[str, ...]:
    from music_app.services.library_roots import configured_library_root_paths_snapshot

    try:
        roots = configured_library_root_paths_snapshot(config)
    except Exception:
        return ()
    return tuple(str(Path(root)).replace("\\", "/") for root in roots if str(root).startswith("/"))


class CoverReferenceBoundary:
    """Pure ASGI middleware over every HTTP response; installed inside the private route boundary."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        store = getattr(scope["app"].state, "cover_reference_store", None)
        track_store = getattr(scope["app"].state, "track_reference_store", None)

        async def actor():
            # The private boundary normally resolved the actor already; the lookup is cached.
            if state.get("current_actor") is None:
                try:
                    await current_actor_from_request(Request(scope))
                except Exception:
                    return None
            return state.get("current_actor")

        async def library_id() -> int | None:
            return cover_library_id(await actor())

        async def withheld_under() -> tuple[str, ...] | None:
            """None for a path reader; else the POSIX library roots its responses withhold paths under."""
            if await actor() is not None and _reads_paths(Request(scope)):
                return None
            return _posix_roots(scope["app"].state.config)

        def name_covers(library, wanted):
            return store.references_for(library, wanted) if store is not None else {}

        def resolve_covers(library, references):
            return store.paths_for(library, references) if store is not None else {}

        def name_tracks(library, paths):
            return track_store.references_for(library, paths) if track_store is not None else {}

        def resolve_tracks(library, references):
            return track_store.paths_for(library, references) if track_store is not None else {}

        query = scope.get("query_string") or b""
        if MEMBER_TRACK_PREFIX.encode() in query:
            resolved_query = await run_in_threadpool(resolve_member_track_query, query, await library_id(), resolve_tracks)
            scope = {**scope, "query_string": resolved_query}
        headers = list(scope.get("headers") or [])
        if scope["method"] in _BODY_METHODS and "application/json" in _header(headers, b"content-type").lower():
            request_chunks = []
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    break
                request_chunks.append(message.get("body", b""))
                if not message.get("more_body"):
                    break
            body = b"".join(request_chunks)
            text = body.decode("utf-8", errors="surrogateescape")
            rewritten = text
            if carries_cover_references(text):
                rewritten = await run_in_threadpool(resolve_cover_references, text, await library_id(), resolve_covers)
            if MEMBER_TRACK_PREFIX in rewritten:
                rewritten = await run_in_threadpool(
                    resolve_member_track_references, rewritten, await library_id(), resolve_tracks)
            if rewritten is not text:
                body = rewritten.encode("utf-8", errors="surrogateescape")
                scope = {**scope, "headers": _with_length(headers, len(body))}
            replayed = False
            client_receive = receive

            async def receive():
                # The (rewritten) body once, then the client's own events, such as its disconnect.
                nonlocal replayed
                if replayed:
                    return await client_receive()
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}

        start = None
        chunks: list[bytes] = []

        async def send_published(message):
            nonlocal start
            if message["type"] == "http.response.start":
                content_type = _header(list(message.get("headers") or []), b"content-type").lower()
                encoded = _header(list(message.get("headers") or []), b"content-encoding")
                if content_type.startswith(_REWRITTEN_CONTENT_TYPES) and not encoded:
                    start = message
                    return
                await send(message)
                return
            if start is None or message["type"] != "http.response.body":
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(chunks)
            text = body.decode("utf-8", errors="surrogateescape")
            headers = list(start.get("headers") or [])
            withheld = await withheld_under() if _may_carry_library_paths(text) else None
            if withheld is not None or carries_cover_paths(text) or carries_track_paths(text):
                published = await run_in_threadpool(
                    _with_references, text, await library_id(), name_covers, name_tracks, withheld)
                body = published.encode("utf-8", errors="surrogateescape")
                headers = _with_length(headers, len(body))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body, "more_body": False})

        await self.app(scope, receive, send_published)
