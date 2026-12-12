"""The functional jobs' write guard (P9-CI-033): which rows an invocation changed, and whose they are.

``fingerprint`` runs when the golden image freezes a variant. It writes, outside the database, one file
per application table under ``<guard root>/<variant>/``: each row's primary key, a hash of the row,
and the columns ``tests/ci/functional-ownership-resolvers.json`` names as its owner. Nothing is
written into the image, so the app and every schema, migration, backup or export check never see it.

``writes`` runs after an invocation, before the next restore. It re-reads only the tables that changed
since the clone (write counters, or a new relfilenode after a truncate), diffs them by primary key
against the variant's files, and resolves each changed row to its owner:

* ``folders``: media-root-relative folders, through the row's album, track, track file, artist or
  path (an artist or album key reference resolves to every album it names, ``match: any``);
* ``account``: the worker account (the bootstrap owner, shared by every case), an account the
  invocation created, or another account of the image;
* ``kind``: aggregate, append, ephemeral or global rows (see the catalog), and unclassified tables.

The runner (validate-functional-shards.cjs) charges those owners to the invocation's cases. The guard
only reads: SELECT, COPY ... TO STDOUT and the statistics views.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from psycopg import sql

CATALOG_PATH = Path(__file__).resolve().parents[2] / "tests" / "ci" / "functional-ownership-resolvers.json"
APPLICATION_SCHEMAS = ("app", "integration", "library", "ops")
OWNER_REFERENCES = ("album", "album_key", "track", "track_file", "artist", "path", "folder")
KINDS = ("aggregate", "append", "ephemeral", "global")
# The rows that resolve the owner references to folders, read from the image and the live database.
RESOLUTION_TABLES = {
    "library.local_albums": ("id", "album_key", "artist_id"),
    "library.local_tracks": ("id", "album_id"),
    "library.local_track_files": ("id", "track_id", "private_path"),
    "app.bootstrap_owners": ("account_id",),
    "app.accounts": ("id",),
}
SAMPLES = 3
# With detail, a write group lists every changed row's key up to this many, so an allowlist entry
# limited to keys can tell the whole group is in it; a longer group is never allowed by key.
GROUP_KEYS = 64


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, dict[str, Any]]:
    tables = json.loads(path.read_text(encoding="utf-8"))["tables"]
    for name, entry in tables.items():
        owner = entry.get("owner") or []
        if any(len(pair) != 2 or pair[1] not in OWNER_REFERENCES for pair in owner):
            raise ValueError(f"{name}: owner references must be [column, {'|'.join(OWNER_REFERENCES)}] pairs")
        if not owner and not entry.get("account") and entry.get("kind") not in KINDS:
            raise ValueError(f"{name}: needs an owner, an account column or a kind ({', '.join(KINDS)})")
    return tables


def _table_shapes(connection: Any) -> dict[str, dict[str, Any]]:
    """Every application table's columns, primary key and relfilenode."""
    shapes: dict[str, dict[str, Any]] = {}
    for schema, table, relfilenode in connection.execute(
        "select n.nspname, c.relname, c.relfilenode from pg_catalog.pg_class c "
        "join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
        "where c.relkind in ('r', 'p') and n.nspname = any(%s) order by 1, 2",
        (list(APPLICATION_SCHEMAS),),
    ).fetchall():
        shapes[f"{schema}.{table}"] = {"relfilenode": int(relfilenode), "columns": [], "primary_key": []}
    for schema, table, column in connection.execute(
        "select table_schema, table_name, column_name from information_schema.columns "
        "where table_schema = any(%s) order by table_schema, table_name, ordinal_position",
        (list(APPLICATION_SCHEMAS),),
    ).fetchall():
        if f"{schema}.{table}" in shapes:
            shapes[f"{schema}.{table}"]["columns"].append(str(column))
    for schema, table, column in connection.execute(
        "select n.nspname, c.relname, a.attname from pg_catalog.pg_index i "
        "join pg_catalog.pg_class c on c.oid = i.indrelid "
        "join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
        "join lateral unnest(i.indkey) with ordinality as k(attnum, position) on true "
        "join pg_catalog.pg_attribute a on a.attrelid = c.oid and a.attnum = k.attnum "
        "where i.indisprimary and n.nspname = any(%s) order by 1, 2, k.position",
        (list(APPLICATION_SCHEMAS),),
    ).fetchall():
        if f"{schema}.{table}" in shapes:
            shapes[f"{schema}.{table}"]["primary_key"].append(str(column))
    return shapes


def catalog_problems(shapes: dict[str, dict[str, Any]], catalog: dict[str, dict[str, Any]]) -> list[str]:
    """Tables the catalog misses or names wrongly; the completeness test fails on any."""
    problems = [f"unclassified table {name}" for name in sorted(set(shapes) - set(catalog))]
    problems += [f"catalog names missing table {name}" for name in sorted(set(catalog) - set(shapes))]
    for name in sorted(set(shapes) & set(catalog)):
        columns = set(shapes[name]["columns"])
        for column in _owner_columns(catalog[name]):
            if column not in columns:
                problems.append(f"{name}: catalog column {column} does not exist")
    return problems


def _owner_columns(entry: dict[str, Any]) -> list[str]:
    columns = [column for column, _reference in entry.get("owner") or []]
    if entry.get("account"):
        columns.append(str(entry["account"]))
    return columns


def _columns_for(name: str, entry: dict[str, Any] | None) -> list[str]:
    columns = _owner_columns(entry or {})
    for column in RESOLUTION_TABLES.get(name, ()):
        if column not in columns:
            columns.append(column)
    return columns


def _key(shape: dict[str, Any]) -> sql.Composable:
    return (
        sql.SQL("concat_ws(E'\\x1f', {})").format(
            sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(column)) for column in shape["primary_key"])
        )
        if shape["primary_key"]
        # No primary key: the row itself is its key, so a change reads as a delete and an insert.
        else sql.SQL("md5(t::text)")
    )


def _select(name: str, shape: dict[str, Any], columns: list[str]) -> sql.Composed:
    schema, table = name.split(".", 1)
    selected = [_key(shape), sql.SQL("pg_catalog.hashtextextended(t::text, 0)::text")]
    selected += [sql.SQL("{}::text").format(sql.Identifier(column)) for column in columns]
    return sql.SQL("copy (select {} from {}.{} as t) to stdout").format(
        sql.SQL(", ").join(selected), sql.Identifier(schema), sql.Identifier(table)
    )


def _select_rows(name: str, shape: dict[str, Any]) -> sql.Composed:
    """Each row's key and its whole value as JSON: kept for the start probe's column-level detail."""
    schema, table = name.split(".", 1)
    return sql.SQL("copy (select {}, pg_catalog.row_to_json(t)::text from {}.{} as t) to stdout").format(
        _key(shape), sql.Identifier(schema), sql.Identifier(table)
    )


def _copy_rows(connection: Any, statement: sql.Composed) -> bytes:
    chunks: list[bytes] = []
    with connection.cursor().copy(statement) as copy:
        for chunk in copy:
            chunks.append(bytes(chunk))
    return b"".join(chunks)


_ESCAPE = re.compile(r"\\(.)")
_UNESCAPED = {"t": "\t", "n": "\n", "r": "\r"}


def _field(value: str) -> str | None:
    if value == "\\N":
        return None
    return _ESCAPE.sub(lambda match: _UNESCAPED.get(match.group(1), match.group(1)), value) if "\\" in value else value


def _parse(data: bytes) -> dict[str, tuple[str, str]]:
    """Each row's key and hash, with its owner columns still encoded: only changed rows decode them."""
    rows: dict[str, tuple[str, str]] = {}
    for line in data.decode("utf-8").split("\n"):
        if line:
            key, row_hash, *tail = line.split("\t", 2)
            rows[str(_field(key))] = (row_hash, tail[0] if tail else "")
    return rows


def _values(columns: list[str], tail: str) -> dict[str, str | None]:
    return dict(zip(columns, (_field(value) for value in tail.split("\t")))) if columns else {}


def _set_checksum_session(connection: Any) -> None:
    # Row text, and so its hash, depends on these settings (as in the image inventory).
    for name, value in (("TimeZone", "UTC"), ("DateStyle", "ISO, YMD"), ("IntervalStyle", "postgres"),
                        ("extra_float_digits", "3")):
        connection.execute("select pg_catalog.set_config(%s, %s, false)", (name, value))


def fingerprint(connection: Any, guard_root: Path, variant: str,
                catalog: dict[str, dict[str, Any]] | None = None, *, keep_rows: bool = False) -> dict[str, Any]:
    """Writes the variant's row fingerprints next to the image (never into it); with ``keep_rows``, each
    row's whole value too, for ``writes(detail=True)``."""
    started = time.perf_counter()
    catalog = load_catalog() if catalog is None else catalog
    _set_checksum_session(connection)
    shapes = _table_shapes(connection)
    target = guard_root / variant
    target.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"tables": {}, "problems": catalog_problems(shapes, catalog)}
    total_rows = total_bytes = 0
    for name, shape in shapes.items():
        columns = [column for column in _columns_for(name, catalog.get(name)) if column in shape["columns"]]
        data = _copy_rows(connection, _select(name, shape, columns))
        (target / f"{name}.tsv").write_bytes(data)
        if keep_rows:
            (target / f"{name}.rows.tsv").write_bytes(_copy_rows(connection, _select_rows(name, shape)))
        rows = data.count(b"\n")
        manifest["tables"][name] = {"relfilenode": shape["relfilenode"], "columns": columns, "rows": rows}
        total_rows += rows
        total_bytes += len(data)
    (target / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    return {"variant": variant, "tables": len(shapes), "rows": total_rows, "bytes": total_bytes,
            "fingerprint_ms": round((time.perf_counter() - started) * 1000)}


def _changed_tables(connection: Any, shapes: dict[str, dict[str, Any]], manifest: dict[str, Any]) -> list[str]:
    counted = {
        f"{schema}.{table}"
        for schema, table in connection.execute(
            "select schemaname, relname from pg_catalog.pg_stat_user_tables "
            "where schemaname = any(%s) and n_tup_ins + n_tup_upd + n_tup_del > 0",
            (list(APPLICATION_SCHEMAS),),
        ).fetchall()
    }
    known = manifest["tables"]
    return sorted(
        name for name, shape in shapes.items()
        if name in counted or name not in known or known[name]["relfilenode"] != shape["relfilenode"]
    )


class _Lazy:
    """Builds the wrapped object on its first attribute access."""

    def __init__(self, build):
        self._build = build
        self._value = None

    def __getattr__(self, name: str) -> Any:
        if self._value is None:
            self._value = self._build()
        return getattr(self._value, name)


class _Resolver:
    """Resolves owner references to media-root-relative folders from the image's and the live rows."""

    def __init__(self, media_root: str, image: dict[str, dict], live: dict[str, dict],
                 columns: dict[str, list[str]]):
        self.media_root = _media_root(media_root)
        merged = {
            name: {
                key: (row_hash, _values(columns.get(name, []), tail))
                for key, (row_hash, tail) in {**image.get(name, {}), **live.get(name, {})}.items()
            }
            for name in RESOLUTION_TABLES
        }
        files_by_track: dict[str, set[str]] = defaultdict(set)
        for _hash, values in merged["library.local_track_files"].values():
            folders = _path_folders(self.media_root, "path", values.get("private_path"))
            if folders and values.get("track_id"):
                files_by_track[str(values["track_id"])] |= folders
        self.track_folders = files_by_track
        self.file_folders = {
            str(values["id"]): files_by_track.get(str(values.get("track_id")), set())
            for _hash, values in merged["library.local_track_files"].values() if values.get("id")
        }
        album_folders: dict[str, set[str]] = defaultdict(set)
        for _hash, values in merged["library.local_tracks"].values():
            if values.get("album_id"):
                album_folders[str(values["album_id"])] |= files_by_track.get(str(values.get("id")), set())
        self.album_folders = album_folders
        self.track_album = {
            str(values["id"]): str(values.get("album_id")) for _hash, values in merged["library.local_tracks"].values()
        }
        key_albums: dict[str, set[str]] = defaultdict(set)
        artist_albums: dict[str, set[str]] = defaultdict(set)
        for _hash, values in merged["library.local_albums"].values():
            if values.get("album_key"):
                key_albums[str(values["album_key"])].add(str(values["id"]))
            if values.get("artist_id"):
                artist_albums[str(values["artist_id"])].add(str(values["id"]))
        self.key_albums = key_albums
        self.artist_albums = artist_albums

    def folders(self, reference: str, value: str) -> tuple[set[str] | None, str]:
        """The folders a reference names, and whether all of them ('all') or any ('any') must be owned."""
        if reference in ("path", "folder"):
            return _path_folders(self.media_root, reference, value), "all"
        if reference == "track_file":
            return self.file_folders.get(value) or None, "all"
        if reference == "track":
            return self.track_folders.get(value) or self.album_folders.get(self.track_album.get(value, "")) or None, "all"
        if reference == "album":
            return self.album_folders.get(value) or None, "all"
        albums = self.key_albums.get(value, set()) if reference == "album_key" else self.artist_albums.get(value, set())
        folders = set().union(*(self.album_folders.get(album, set()) for album in albums)) if albums else set()
        return folders or None, "any"



# The current files of each referenced track, album, album key or artist, for the live database.
_LIVE_FILES = {
    "track_file": "select f.id::text, f.private_path from library.local_track_files f "
                  "join unnest(%s::text[]) as v(value) on f.id::text = v.value",
    "track": "select f.track_id::text, f.private_path from library.local_track_files f "
             "join unnest(%s::text[]) as v(value) on f.track_id::text = v.value",
    "album": "select t.album_id::text, f.private_path from library.local_tracks t "
             "join library.local_track_files f on f.track_id = t.id "
             "join unnest(%s::text[]) as v(value) on t.album_id::text = v.value",
    "album_key": "select a.album_key, f.private_path from library.local_albums a "
                 "join library.local_tracks t on t.album_id = a.id "
                 "join library.local_track_files f on f.track_id = t.id "
                 "join unnest(%s::text[]) as v(value) on a.album_key = v.value",
    "artist": "select a.artist_id::text, f.private_path from library.local_albums a "
              "join library.local_tracks t on t.album_id = a.id "
              "join library.local_track_files f on f.track_id = t.id "
              "join unnest(%s::text[]) as v(value) on a.artist_id::text = v.value",
}


class _LiveResolver:
    """Resolves the changed rows' references in a few bulk queries on the live database; a reference
    the live rows no longer name (a deleted track or album) falls back to the image's fingerprints."""

    def __init__(self, connection: Any, media_root: str, image: Any, worker_accounts: set[str],
                 image_accounts: set[str]):
        self.connection = connection
        self.media_root = _media_root(media_root)
        self.image = image
        self.worker_accounts = worker_accounts
        self.image_accounts = image_accounts
        self.live: dict[tuple[str, str], set[str]] = {}

    def prefetch(self, references: dict[str, set[str]]) -> None:
        for reference, values in references.items():
            if reference not in _LIVE_FILES or not values:
                continue
            for value, private_path in self.connection.execute(_LIVE_FILES[reference], (sorted(values),)).fetchall():
                folders = _path_folders(self.media_root, "path", private_path)
                if folders:
                    self.live.setdefault((reference, str(value)), set()).update(folders)

    def folders(self, reference: str, value: str) -> tuple[set[str] | None, str]:
        if reference in ("path", "folder"):
            return _path_folders(self.media_root, reference, value), "all"
        found = self.live.get((reference, value))
        if found:
            return set(found), "any" if reference in ("album_key", "artist") else "all"
        return self.image.folders(reference, value)

    def account(self, value: str) -> str:
        if value in self.worker_accounts:
            return "worker"
        return "image" if value in self.image_accounts else "created"


def _normalized(value: str) -> str:
    return str(value).replace("\\", "/")


def _media_root(media_root: str) -> str:
    return _normalized(media_root).rstrip("/") + "/" if media_root else ""


def _path_folders(media_root: str, reference: str, value: str | None) -> set[str] | None:
    """The media-root-relative folder a path names: a file's folder ('path') or the folder itself."""
    if not value or not media_root:
        return None
    normalized = _normalized(value)
    if not normalized.lower().startswith(media_root.lower()):
        return None
    relative = normalized[len(media_root):].strip("/")
    if reference == "path":
        relative = relative.rsplit("/", 1)[0] if "/" in relative else ""
    return {relative} if relative else None


def _reference(entry: dict[str, Any] | None, values: dict[str, str | None]) -> tuple[str, str, str] | None:
    """The row's first non-null owner reference: (column, reference, value)."""
    for column, reference in (entry or {}).get("owner") or []:
        if values.get(column) is not None:
            return column, reference, str(values[column])
    return None


def _owner(entry: dict[str, Any] | None, values: dict[str, str | None], resolver: Any) -> tuple:
    if entry is None:
        return ("kind", "unclassified")
    found = _reference(entry, values)
    if found is not None:
        column, reference, value = found
        folders, match = resolver.folders(reference, value)
        if folders is None:
            return ("unresolved", f"{reference}:{column}")
        return ("folders", match, tuple(sorted(folders)))
    if entry.get("account") and values.get(entry["account"]) is not None:
        return ("account", resolver.account(str(values[entry["account"]])))
    if entry.get("owner") and not entry.get("kind"):
        return ("unresolved", "no owner reference set")
    return ("kind", entry.get("kind") or "global")


def writes(connection: Any, guard_root: Path, variant: str, media_root: str,
           catalog: dict[str, dict[str, Any]] | None = None, *, detail: bool = False) -> dict[str, Any]:
    """The rows changed since the clone of ``variant``, grouped by table, operation and owner. With
    ``detail`` (a variant fingerprinted with ``keep_rows``), also which columns each update changed."""
    started = time.perf_counter()
    catalog = load_catalog() if catalog is None else catalog
    base = guard_root / variant
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    _set_checksum_session(connection)
    shapes = _table_shapes(connection)
    changed = _changed_tables(connection, shapes, manifest)
    image: dict[str, dict] = {}
    live: dict[str, dict] = {}
    columns = {name: known["columns"] for name, known in manifest["tables"].items()}

    def image_rows(name: str) -> dict:
        if name not in image:
            image[name] = _parse((base / f"{name}.tsv").read_bytes()) if name in manifest["tables"] else {}
        return image[name]

    for name in changed:
        shape = shapes[name]
        columns.setdefault(name, [
            column for column in _columns_for(name, catalog.get(name)) if column in shape["columns"]
        ])
        live[name] = _parse(_copy_rows(connection, _select(name, shape, columns[name])))
    # Built only when a reference is missing from the live rows (a deleted track or album), and for
    # the account sets (a few rows).
    image_resolver = _Lazy(lambda: _Resolver(
        media_root, {name: image_rows(name) for name in RESOLUTION_TABLES}, live, columns,
    ))
    # The worker account is the bootstrap owner, in the image or created by the app's start.
    worker_accounts = {
        str(_values(columns["app.bootstrap_owners"], tail).get("account_id"))
        for _hash, tail in image_rows("app.bootstrap_owners").values()
    } | {str(row[0]) for row in connection.execute("select account_id from app.bootstrap_owners").fetchall()}
    resolver = _LiveResolver(connection, media_root, image_resolver, worker_accounts, set(image_rows("app.accounts")))
    changes: list[tuple[str, str, str, dict, dict | None]] = []
    scanned_rows = 0
    for name in changed:
        before = image_rows(name)
        after = live[name]
        scanned_rows += len(before) + len(after)
        decode = lambda tail, table=name: _values(columns[table], tail)  # noqa: E731
        for key, (row_hash, tail) in after.items():
            previous = before.get(key)
            if previous is None:
                changes.append((name, "insert", key, decode(tail), None))
            elif previous[0] != row_hash:
                changes.append((name, "update", key, decode(tail), decode(previous[1])))
        for key, (_hash, tail) in before.items():
            if key not in after:
                changes.append((name, "delete", key, decode(tail), None))
    references: dict[str, set[str]] = defaultdict(set)
    for name, _op, _key, values, former in changes:
        for row in (values, former):
            found = _reference(catalog.get(name), row) if row is not None else None
            if found is not None:
                references[found[1]].add(found[2])
    resolver.prefetch(references)
    details, row_columns = _details(connection, base, shapes, changes) if detail else (None, {})
    groups: dict[tuple, dict[str, Any]] = {}

    def add(name: str, op: str, key: str, owner: tuple) -> None:
        # Rows that need all their folders owned merge into one folder -> rows map per table and
        # operation: a whole-library rescan stays one group per table.
        merged = owner[0] == "folders" and owner[1] == "all"
        # With detail, updates group by the columns each row changed, so an allowlist entry limited to
        # columns is judged per row: a row that changed any other column lands in a group of its own.
        row_changed = tuple(row_columns.get((name, key), ())) if detail and op == "update" else ()
        group = groups.setdefault((name, op, ("folders", "all") if merged else owner, row_changed),
                                  {"rows": 0, "samples": [], **({"folder_rows": {}} if merged else {})})
        group["rows"] += 1
        for folder in owner[2] if merged else ():
            group["folder_rows"][folder] = group["folder_rows"].get(folder, 0) + 1
        if len(group["samples"]) < SAMPLES:
            group["samples"].append(key.replace("\x1f", "/"))
        if detail:
            keys = group.setdefault("keys", [])
            group["keys_complete"] = group["rows"] <= GROUP_KEYS
            if len(keys) < GROUP_KEYS:
                keys.append(key.replace("\x1f", "/"))
            if op == "update":
                group.setdefault("columns", set()).update(row_columns.get((name, key), ()))

    for name, op, key, values, former in changes:
        entry = catalog.get(name)
        owner = _owner(entry, values, resolver)
        if former is not None:
            previous = _owner(entry, former, resolver)
            owner = owner if owner == previous else ("moved", previous, owner)
        add(name, op, key, owner)
    return {
        **({"details": details} if details is not None else {}),
        "golden_image": "writes",
        "variant": variant,
        "changed_tables": len(changed),
        "scanned_rows": scanned_rows,
        "writes": [
            {"table": name, "op": op, "owner": _group_owner_json(owner, group), "rows": group["rows"],
             "samples": group["samples"],
             **{field: group[field] for field in ("keys", "keys_complete") if field in group},
             **({"columns": sorted(group["columns"])} if "columns" in group else {})}
            for (name, op, owner, _changed), group in sorted(
                groups.items(), key=lambda item: (item[0][0], item[0][1], str(item[0][2]), item[0][3]))
        ],
        "catalog_problems": manifest.get("problems", []),
        "writes_ms": round((time.perf_counter() - started) * 1000),
    }


DETAIL_VALUE_CHARS = 80
# Changed key paths reported per JSON column, and how deep: enough to tell which part of a library-wide
# metadata or settings document a case changed, since the values themselves are cut short.
JSON_PATH_DEPTH = 2
JSON_PATHS = 32


def _json_paths(before: Any, after: Any, prefix: str = "", depth: int = JSON_PATH_DEPTH) -> set[str]:
    """The key paths (to ``depth``) at which two JSON objects differ."""
    if not (isinstance(before, dict) and isinstance(after, dict)) or depth == 0:
        return {prefix} if prefix and before != after else set()
    paths: set[str] = set()
    for key in set(before) | set(after):
        if before.get(key) != after.get(key):
            path = f"{prefix}.{key}" if prefix else str(key)
            paths |= _json_paths(before.get(key), after.get(key), path, depth - 1) or {path}
    return paths


def _short(value: Any) -> Any:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, (dict, list)) else value
    return text[:DETAIL_VALUE_CHARS] + "..." if isinstance(text, str) and len(text) > DETAIL_VALUE_CHARS else text


def _details(connection: Any, base: Path, shapes: dict[str, dict[str, Any]],
             changes: list[tuple[str, str, str, dict, dict | None]]) -> tuple[dict[str, Any], dict]:
    """Per table and operation: the columns updates changed, and a few rows as column -> [before, after]
    (inserts and deletes show their row). Values are cut short; the fixture is synthetic. Also each
    updated row's changed columns, by (table, key)."""
    keys: dict[str, set[str]] = defaultdict(set)
    for name, _op, key, _row, _former in changes:
        keys[name].add(key)

    def whole_rows(data: bytes, wanted: set[str]) -> dict[str, dict[str, Any]]:
        rows = {}
        for line in data.decode("utf-8").split("\n"):
            if line:
                key, value = line.split("\t", 1)
                if str(_field(key)) in wanted:
                    rows[str(_field(key))] = json.loads(str(_field(value)))
        return rows

    rows: dict[str, tuple[dict, dict]] = {}
    for name, wanted in keys.items():
        stored = base / f"{name}.rows.tsv"
        rows[name] = (
            whole_rows(stored.read_bytes(), wanted) if stored.exists() else {},
            whole_rows(_copy_rows(connection, _select_rows(name, shapes[name])), wanted),
        )
    details: dict[str, Any] = {}
    row_columns: dict[tuple[str, str], list[str]] = {}
    for name, op, key, _row, _former in changes:
        before = rows[name][0].get(key) or {}
        after = rows[name][1].get(key) or {}
        entry = details.setdefault(name, {}).setdefault(op, {"columns": [], "samples": []})
        if op == "update":
            changed = sorted(column for column in set(before) | set(after) if before.get(column) != after.get(column))
            entry["columns"] = sorted(set(entry["columns"]) | set(changed))
            row_columns[(name, key)] = changed
            for column in changed:
                found = _json_paths(before.get(column), after.get(column))
                if found:
                    known = entry.setdefault("json_paths", {}).setdefault(column, [])
                    known[:] = sorted(set(known) | found)[:JSON_PATHS]
            sample = {column: [_short(before.get(column)), _short(after.get(column))] for column in changed}
        else:
            sample = {column: _short(value) for column, value in (after or before).items()}
        if len(entry["samples"]) < SAMPLES:
            entry["samples"].append({"key": key.replace("\x1f", "/"), **sample})
    return details, row_columns


def _group_owner_json(owner: tuple, group: dict[str, Any]) -> dict[str, Any]:
    if owner == ("folders", "all"):
        return {"folders": dict(sorted(group["folder_rows"].items())), "match": "all"}
    return _owner_json(owner)


def _owner_json(owner: tuple) -> dict[str, Any]:
    if owner[0] == "folders":
        return {"folders": list(owner[2]), "match": owner[1]}
    if owner[0] == "account":
        return {"account": owner[1]}
    if owner[0] == "moved":
        return {"moved": {"from": _owner_json(owner[1]), "to": _owner_json(owner[2])}}
    if owner[0] == "unresolved":
        return {"unresolved": owner[1]}
    return {"kind": owner[1]}


def media_root_from_env() -> str:
    return str(os.environ.get("ALBUM_HAVEN_MEDIA_ROOT") or "")

