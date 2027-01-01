"""The edge where local cover paths become opaque references and back, and tracks get theirs.

Server code keeps working with cover and track paths. Every JSON and HTML response leaves through
`publish_cover_references`, which renames each cover-path field to its reference field, turns
`data-cover-path` into `data-cover-ref`, and rewrites `/cover?path=` URLs to `/cover/<reference>`.
Every JSON request body passes through `resolve_cover_references`, the reverse mapping, so a
client can only name a cover the server named for it. A path the server cannot name for the
actor's library leaves as null (or an unavailable URL), never as itself.

Track files get the same treatment without a field list: every track path in a response, under
any field, leaves as its opaque reference (`publish_track_references`), and every reference of the
actor's library in a request body or query string arrives at the route as its path again
(`resolve_track_references`, `resolve_track_query`). Fields that show real locations, or name the
folders to open, reach only actors with the capability `GATED_FIELDS` names for them.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
import hashlib
import hmac
from html import escape, unescape
import json
import logging
import re
import secrets
from time import perf_counter
from urllib.parse import parse_qsl, unquote, urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from music_app.services.album_local_membership import DISC_FOLDER as _DISC_FOLDER
from music_app.services.cover_references import CANDIDATE, COVER, REFERENCE_PATTERN, cover_library_id
from music_app.services.current_actor_asgi import current_actor_from_request
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS as _TRACK_EXTENSIONS
from music_app.services.policy_asgi import allowed_actions_for_request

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
    # The album file a save found holding the same artwork (owner 2026-12-06).
    "matched_cover_path": ("matched_cover_ref", CANDIDATE),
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
_TIMED_RESPONSE_CHARS = 200_000

_STRING_OR_NULL = r'("(?:[^"\\]|\\.)*"|null)'
_OUTBOUND_JSON = re.compile(r'"(%s)"(\s*:\s*)%s' % ("|".join(map(re.escape, OUTBOUND_FIELDS)), _STRING_OR_NULL))
_INBOUND_JSON = re.compile(r'"(%s)"(\s*:\s*)%s' % ("|".join(map(re.escape, INBOUND_FIELDS)), _STRING_OR_NULL))
_HTML_ATTRIBUTE = re.compile(r'data-cover-path="([^"]*)"')
# Paths in these URLs are percent-encoded; the next parameter follows as `&`, `&amp;` (HTML) or `\u0026` (tojson).
_LEGACY_URL = re.compile(r'/cover\?path=([^"\'\s<>&\\]*)(&amp;|&|\\u0026)?')
_MARKERS = tuple(f'"{field}"' for field in OUTBOUND_FIELDS) + ("data-cover-path=", "/cover?path=")
_INBOUND_MARKERS = tuple(f'"{field}"' for field in INBOUND_FIELDS)

_EXTENSION_PATTERN = "|".join(extension[1:] for extension in _TRACK_EXTENSIONS)
# A track extension that ends a JSON string or comes before its `::` suffix.
_TRACK_END = re.compile(r'\.(?:%s)(?="|::)' % _EXTENSION_PATTERN, re.I)
_HTML_TRACK_ATTRIBUTE = re.compile(r'(\s[\w:.-]+=")([^"<>]*?\.(?:%s)(?:::[^"<>]*)?)"' % _EXTENSION_PATTERN, re.I)
_HTML_SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.I | re.S)
_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
# A track path as the last parameter of a URL (`/track?path=`, `/album-details?track_path=`).
_PATH_PARAMETER = re.compile(r"([?&](?:track_)?path=)([^&#]*)$")
PATHS_READ = "library.paths.read"
# Field -> the capability an actor needs to receive it; anyone else gets null. The display fields
# hold real locations (owner surfaces); `open_directory_ref` names the folders to open.
GATED_FIELDS: Mapping[str, str] = {
    "display_path": PATHS_READ,
    "scan_current_path": PATHS_READ,
    "covers_current_folder": PATHS_READ,
    "open_directory_ref": "library.files.open_location",
}
_DISPLAY_FIELDS = sorted(field for field, action in GATED_FIELDS.items() if action == PATHS_READ)
_GATED_JSON = re.compile(
    r'"(%s)"(\s*:\s*)("(?:[^"\\]|\\.)*"|\[\s*(?:"(?:[^"\\]|\\.)*"\s*,?\s*)*\]|null)' % "|".join(GATED_FIELDS)
)
_KEY_LOOKBEHIND = 64
_KEY_AFTER = re.compile(r"\s*:")
_INBOUND_TRACK = re.compile(r'"([A-Za-z0-9_-]{22})((?:::(?:[^"\\]|\\.)*)?)"')
_INBOUND_QUERY_VALUE = re.compile(rb"=[A-Za-z0-9_-]{22}(?:&|$)")
# Owner surfaces whose payloads name tracks by `path` members (Problematic Files, moves, folder
# files): an actor who may read paths also gets each such track's location. The other owner
# surfaces (open location, log history, library roots) show folders, which no track rule touches.
# The album payloads Edit Tags opens from (the gallery's first page, its views, album details): an
# owner who may read paths keeps the editor's folder label and row tooltips (owner, 2026-12-01).
ALBUM_TRACK_ROUTES = frozenset({"/", "/bootstrap-data", "/view-data", "/album-details"})
OWNER_SURFACE_ROUTES = (
    "/utilities/problematic-files",
    "/utilities/move-album",
    "/utilities/rules/problem-ignores",
    "/utilities/tag-editor/folder-files",
)
# Folder names are keyed per server run; they never leave as anything a path can be recovered from.
_FOLDER_KEY = secrets.token_bytes(32)

# `(library_id, {path: kind}) -> {path: reference}`; `(library_id, references) -> {reference: path}`.
NameCovers = Callable[[int, Mapping[str, str]], Mapping[str, str]]
ResolveCovers = Callable[[int, set[str]], Mapping[str, str]]
# `(library_id, paths) -> {path: reference}` for those that are track files of the library.
NameTracks = Callable[[int, set[str]], Mapping[str, str]]
# `(library_id, references) -> {reference: path}` for those of the library.
ResolveTracks = Callable[[int, set[str]], Mapping[str, str]]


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
    return _TRACK_END.search(text) is not None


def carries_gated_fields(text: str) -> bool:
    return any(f'"{field}"' in text for field in GATED_FIELDS)


def withhold_gated_fields(text: str, allowed: Callable[[str], bool]) -> str:
    """`text` with each field of `GATED_FIELDS` the actor may not see set to null."""
    if all(allowed(action) for name, action in GATED_FIELDS.items() if f'"{name}"' in text):
        # Nothing to withhold: no pass over the whole body.
        return text

    def field(match: re.Match) -> str:
        if allowed(GATED_FIELDS[match.group(1)]) or match.group(3) == "null":
            return match.group(0)
        return f'"{match.group(1)}"{match.group(2)}null'

    return _GATED_JSON.sub(field, text)


def _escaped(text: str, index: int) -> bool:
    backslashes = 0
    while index - backslashes - 1 >= 0 and text[index - backslashes - 1] == "\\":
        backslashes += 1
    return backslashes % 2 == 1


def _quote_after(text: str, position: int, end: int) -> int:
    index = text.find('"', position, end)
    while index >= 0 and _escaped(text, index):
        index = text.find('"', index + 1, end)
    return index


def _quote_before(text: str, begin: int, position: int) -> int:
    index = text.rfind('"', begin, position)
    while index >= 0 and _escaped(text, index):
        index = text.rfind('"', begin, index)
    return index


def _track_strings(text: str, begin: int, end: int):
    """`(start, end)` of each JSON string (quotes included) in `text[begin:end]` with a track
    extension at its end or before a `::`. Found from the extensions, so a payload of names and
    numbers costs one scan in C, not a step per string."""
    covered = begin
    for match in _TRACK_END.finditer(text, begin, end):
        if match.start() < covered:
            continue
        close = _quote_after(text, match.end(), end)
        opening = _quote_before(text, covered, match.start())
        if close < 0 or opening < 0:
            continue
        covered = close + 1
        yield opening, covered


def _member_key(text: str, begin: int, start: int) -> str | None:
    """The key of the JSON member whose value starts at `start`, if it is one."""
    index = start - 1
    while index >= begin and text[index] in " \t\r\n":
        index -= 1
    if index < begin or text[index] != ":":
        return None
    index -= 1
    while index >= begin and text[index] in " \t\r\n":
        index -= 1
    if index < begin or text[index] != '"':
        return None
    opening = _quote_before(text, max(begin, index - _KEY_LOOKBEHIND), index)
    return text[opening + 1:index] if opening >= 0 else None


def _decoded_json_string(raw: str) -> str | None:
    if "\\" not in raw:
        return raw
    try:
        value = json.loads(f'"{raw}"')
    except ValueError:
        return None
    return value if isinstance(value, str) else None


def _track_path_in(value: str) -> tuple[str, str, str] | None:
    """`(prefix, path, suffix)` when `value` names a track by its absolute path: the whole value,
    the path with a `::...` suffix (row keys, `open_directory_ref`), or a URL whose last
    `path`/`track_path` parameter is the path (prefix: the URL up to it). Else None."""
    head, separator, tail = value.partition("::")
    url = _PATH_PARAMETER.search(head)
    prefix, path = (head[:url.start(2)], unquote(url.group(2))) if url else ("", head)
    if not _ABSOLUTE_PATH.match(path) or not path.lower().endswith(_TRACK_EXTENSIONS):
        return None
    return prefix, path, separator + tail


def _split_folder(path: str) -> tuple[str, str]:
    windows = "\\" in path or bool(_WINDOWS_DRIVE.match(path))
    index = max(path.rfind("\\"), path.rfind("/")) if windows else path.rfind("/")
    return (path[:index], path[index + 1:]) if index >= 0 else ("", path)


def album_folder(path: str) -> str:
    """The album folder holding a track file: its folder, or that folder's parent for a disc
    folder (`physical_album_root`, without pathlib: it runs once per track of a response)."""
    folder, _name = _split_folder(path)
    parent, folder_name = _split_folder(folder)
    if parent and _DISC_FOLDER.search(folder_name):
        folder = parent
    return folder.casefold() if "\\" in path or _WINDOWS_DRIVE.match(path) else folder


def folder_id(library_id: int, path: str) -> str:
    """An opaque name for the album folder holding `path` (disc folders count as their parent).
    Keyed per server run: compare it only between tracks of payloads from the same run."""
    message = f"{library_id}\0{album_folder(path)}".encode("utf-8")
    return base64.urlsafe_b64encode(hmac.new(_FOLDER_KEY, message, hashlib.sha256).digest()[:18]).decode("ascii")


def _track_fields(library_id: int, path: str, reference: str, display: bool, folders: dict[str, str]) -> str:
    folder, name = _split_folder(path)
    if folder not in folders:
        folders[folder] = folder_id(library_id, path)
    extension = name.rpartition(".")[2].lower()
    # References, folder ids and track extensions are plain ASCII; only names need escaping.
    fields = (
        f', "track_id": "{reference}", "file_name": {json.dumps(name)}, "file_format": "{extension}"'
        f', "folder_id": "{folders[folder]}"'
    )
    return fields + (f', "display_path": {json.dumps(path)}' if display else "")


def publish_track_references(
    text: str, library_id: int | None, name_tracks: NameTracks, *, html: bool = False, display_paths: bool = False
) -> str:
    """`text` with every track file path replaced by its reference (one naming call per text).

    A track path is an absolute path with a track extension, as a whole string or followed by a
    `::` suffix, or as the last parameter of a URL. In JSON it is a string anywhere, a value or a
    key; in HTML an attribute value or a string inside a script. A `"path"` member that names a
    track is followed by the track's `track_id`, `file_name`, `file_format` and `folder_id`, and by
    its `display_path` when `display_paths` (owner surfaces, for actors who may read paths). A path
    the store cannot name (another library's, a file not in the inventory, no actor library)
    leaves as null (`""` as a key or an attribute), never as itself. `GATED_FIELDS` are left as
    they are (`withhold_gated_fields` decides those). A store that cannot answer raises; the
    boundary then refuses the response rather than let a path leave.
    """
    if not carries_track_paths(text):
        return text
    regions = [(match.start(1), match.end(1)) for match in _HTML_SCRIPT.finditer(text)] if html else [(0, len(text))]
    found: list[tuple[int, int, str, str, str, str]] = []  # (start, end, path, context, prefix, suffix)
    parsed: dict[str, tuple[str, str, str] | None] = {}  # A track's path and key are the same string.
    for begin, end in regions:
        for start, stop in _track_strings(text, begin, end):
            raw = text[start + 1:stop - 1]
            if raw not in parsed:
                value = _decoded_json_string(raw)
                parsed[raw] = _track_path_in(value) if value is not None else None
            named = parsed[raw]
            if named is None:
                continue
            key = _member_key(text, begin, start)
            if key in _DISPLAY_FIELDS:
                continue
            if _KEY_AFTER.match(text, stop):
                context = "key"
            elif key == "path" and not named[0] and not named[2]:
                context = "path"
            else:
                context = "value"
            found.append((start, stop, named[1], context, named[0], named[2]))
    if html:
        for match in _HTML_TRACK_ATTRIBUTE.finditer(text):
            if any(begin <= match.start() < end for begin, end in regions):
                continue
            named = _track_path_in(unescape(match.group(2)))
            if named is not None:
                found.append((match.start(2), match.end(2), named[1], "attribute", named[0], named[2]))
    if not found:
        return text
    references = dict(name_tracks(library_id, {item[2] for item in found})) if library_id is not None else {}
    pieces, position, folders = [], 0, {}
    for start, end, path, context, prefix, suffix in sorted(found):
        reference = references.get(path)
        named = prefix + reference + suffix if reference else None
        if context == "attribute":
            replacement = escape(named or "")
        elif context == "key":
            replacement = json.dumps(named or "")
        else:
            replacement = json.dumps(named)
            if named and context == "path":
                replacement += _track_fields(library_id, path, reference, display_paths, folders)
        pieces += [text[position:start], replacement]
        position = end
    return "".join(pieces) + text[position:]


def resolve_track_references(text: str, library_id: int | None, resolve_tracks: ResolveTracks) -> str:
    """A JSON request body with every string that is a track reference of the actor's library
    (whole, or before a `::` suffix) replaced by its path, as a value or a key. Anything else, an
    unknown or another library's reference included, is left as it was: the route then finds no
    such track."""
    matches = list(_INBOUND_TRACK.finditer(text))
    if not matches or library_id is None:
        return text
    paths = dict(resolve_tracks(library_id, {match.group(1) for match in matches}))
    if not paths:
        return text

    def path(match: re.Match) -> str:
        found = paths.get(match.group(1))
        return json.dumps(found)[:-1] + match.group(2) + '"' if found else match.group(0)

    return _INBOUND_TRACK.sub(path, text)


def resolve_track_query(query_string: bytes, library_id: int | None, resolve_tracks: ResolveTracks) -> bytes:
    """A query string with each parameter value that is a track reference of the actor's library
    replaced by its path. `track` is left as it is: the routes that take it resolve it themselves."""
    pairs = parse_qsl(query_string.decode("latin-1"), keep_blank_values=True)
    wanted = {value for key, value in pairs if key != "track" and REFERENCE_PATTERN.fullmatch(value)}
    if not wanted or library_id is None:
        return query_string
    paths = dict(resolve_tracks(library_id, wanted))
    if not paths:
        return query_string
    return urlencode([(key, value if key == "track" else paths.get(value, value)) for key, value in pairs]).encode("ascii")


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
    text: str,
    library_id: int | None,
    name_covers: NameCovers,
    name_tracks: NameTracks,
    allowed: Callable[[str], bool],
    *,
    html: bool,
    owner_surface: bool,
) -> str:
    if carries_gated_fields(text):
        text = withhold_gated_fields(text, allowed)
    text = publish_cover_references(text, library_id, name_covers)
    if not carries_track_paths(text):
        return text
    display_paths = owner_surface and allowed(PATHS_READ)
    return publish_track_references(text, library_id, name_tracks, html=html, display_paths=display_paths)


def _with_paths(text: str, library_id: int | None, resolve_covers: ResolveCovers, resolve_tracks: ResolveTracks) -> str:
    if carries_cover_references(text):
        text = resolve_cover_references(text, library_id, resolve_covers)
    return resolve_track_references(text, library_id, resolve_tracks)


_REWRITTEN_CONTENT_TYPES = ("application/json", "text/html")
# Decoding and scanning are linear in the body: from this size they run in the threadpool, never on the event
# loop (#484 run 50491869801: 256 ms in `carries_cover_paths` on a 2.9 MB poll answer).
_OFF_LOOP_BODY_BYTES = _TIMED_RESPONSE_CHARS


def _request_text(body: bytes) -> tuple[str, bool]:
    """The request body as text, and whether it carries a reference to resolve."""
    text = body.decode("utf-8", errors="surrogateescape")
    return text, carries_cover_references(text) or _INBOUND_TRACK.search(text) is not None


def _response_text(body: bytes) -> tuple[str, bool]:
    """The response body as text, and whether it carries anything to publish."""
    text = body.decode("utf-8", errors="surrogateescape")
    return text, carries_cover_paths(text) or carries_track_paths(text) or carries_gated_fields(text)


async def _scanned(scan: Callable[[bytes], tuple[str, bool]], body: bytes) -> tuple[str, bool]:
    return await run_in_threadpool(scan, body) if len(body) >= _OFF_LOOP_BODY_BYTES else scan(body)


def _encoded(rewrite: Callable[..., str], *args, **kwargs) -> bytes:
    """A rewrite and its encoding, in one threadpool call."""
    return rewrite(*args, **kwargs).encode("utf-8", errors="surrogateescape")


_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# The largest JSON a page sends is a pasted 32 MB image, a third longer as base64.
MAX_JSON_BODY_BYTES = 48 * 1024 * 1024
_MAX_ANONYMOUS_BODY_BYTES = 64 * 1024


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> str:
    return next((value.decode("latin-1") for key, value in headers if key.lower() == name), "")


def _with_length(headers: list[tuple[bytes, bytes]], length: int) -> list[tuple[bytes, bytes]]:
    return [(key, value) for key, value in headers if key.lower() != b"content-length"] + [
        (b"content-length", str(length).encode("latin-1"))
    ]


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

        async def library_id() -> int | None:
            # The private boundary normally resolved the actor already; the lookup is cached.
            actor = state.get("current_actor")
            if actor is None:
                try:
                    actor = await current_actor_from_request(Request(scope))
                except Exception:
                    return None
            return cover_library_id(actor)

        def name_covers(library, wanted):
            return store.references_for(library, wanted) if store is not None else {}

        def resolve_covers(library, references):
            return store.paths_for(library, references) if store is not None else {}

        def name_tracks(library, paths):
            return track_store.references_for(library, paths) if track_store is not None else {}

        def resolve_tracks(library, references):
            return track_store.paths_for(library, references) if track_store is not None else {}

        decisions: dict[str, bool] = {}

        def allowed(action: str) -> bool:
            # The same evaluator as route authority; no actor (or no answer) allows nothing.
            if action not in decisions:
                try:
                    payload = allowed_actions_for_request(Request(scope), (action,)).as_payload()
                    decisions[action] = payload.get(action) is True
                except Exception:
                    decisions[action] = False
            return decisions[action]

        query_string = scope.get("query_string") or b""
        if _INBOUND_QUERY_VALUE.search(query_string):
            # Only a parameter that is a reference of the actor's library is replaced by its path.
            resolved_query = await run_in_threadpool(resolve_track_query, query_string, await library_id(), resolve_tracks)
            if resolved_query != query_string:
                scope = {**scope, "query_string": resolved_query}

        headers = list(scope.get("headers") or [])
        if scope["method"] in _BODY_METHODS and "application/json" in _header(headers, b"content-type").lower():
            # Before sign-in no route takes more than a short form.
            signed_in = getattr(state.get("current_actor"), "is_authenticated", False)
            body_limit = MAX_JSON_BODY_BYTES if signed_in else _MAX_ANONYMOUS_BODY_BYTES
            request_chunks = []
            received = 0
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    break
                request_chunks.append(message.get("body", b""))
                received += len(request_chunks[-1])
                if received > body_limit:
                    await JSONResponse({"detail": "Request body is too large."}, status_code=413)(scope, receive, send)
                    return
                if not message.get("more_body"):
                    break
            body = b"".join(request_chunks)
            text, carries_references = await _scanned(_request_text, body)
            if carries_references:
                body = await run_in_threadpool(
                    _encoded, _with_paths, text, await library_id(), resolve_covers, resolve_tracks,
                )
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
            text, publishable = await _scanned(_response_text, body)
            headers = list(start.get("headers") or [])
            status = start.get("status", 200)
            if publishable:
                html = _header(headers, b"content-type").lower().startswith("text/html")
                route = scope.get("path", "")
                owner_surface = route.startswith(OWNER_SURFACE_ROUTES) or route in ALBUM_TRACK_ROUTES
                naming_started_at = perf_counter()
                try:
                    body = await run_in_threadpool(
                        _encoded, _with_references, text, await library_id(), name_covers, name_tracks, allowed,
                        html=html, owner_surface=owner_surface,
                    )
                    if len(text) >= _TIMED_RESPONSE_CHARS:
                        # Large responses only, so the measurement never floods the log.
                        _LOGGER.info("references published %s", json.dumps({
                            "route": route, "chars": len(text),
                            "elapsed_ms": round((perf_counter() - naming_started_at) * 1000, 2),
                        }))
                except Exception as error:
                    # A track path never leaves as itself: without its reference there is no response.
                    _LOGGER.warning("track references: naming failed (%s); the response was refused", type(error).__name__)
                    status, body = 503, json.dumps({"ok": False, "error": "The library is busy. Try again."}).encode()
                    headers = [(key, value) for key, value in headers if key.lower() != b"content-type"]
                    headers.append((b"content-type", b"application/json"))
                headers = _with_length(headers, len(body))
            await send({**start, "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": body, "more_body": False})

        await self.app(scope, receive, send_published)
