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
OWNER_REFERENCES = ("album", "album_key", "track", "track_file", "artist", "path")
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


def _select(name: str, shape: dict[str, Any], columns: list[str]) -> sql.Composed:
    schema, table = name.split(".", 1)
    key = (
        sql.SQL("concat_ws(E'\\x1f', {})").format(
            sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(column)) for column in shape["primary_key"])
        )
        if shape["primary_key"]
        # No primary key: the row itself is its key, so a change reads as a delete and an insert.
        else sql.SQL("md5(t::text)")
    )
    selected = [key, sql.SQL("pg_catalog.hashtextextended(t::text, 0)::text")]
    selected += [sql.SQL("{}::text").format(sql.Identifier(column)) for column in columns]
    return sql.SQL("copy (select {} from {}.{} as t) to stdout").format(
        sql.SQL(", ").join(selected), sql.Identifier(schema), sql.Identifier(table)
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
                catalog: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Writes the variant's row fingerprints next to the image (never into it)."""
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
        self.media_root = _normalized(media_root).rstrip("/") + "/" if media_root else ""
        merged = {
            name: {
                key: (row_hash, _values(columns.get(name, []), tail))
                for key, (row_hash, tail) in {**image.get(name, {}), **live.get(name, {})}.items()
            }
            for name in RESOLUTION_TABLES
        }
        files_by_track: dict[str, set[str]] = defaultdict(set)
        for _hash, values in merged["library.local_track_files"].values():
            folder = self.path(values.get("private_path"))
            if folder is not None and values.get("track_id"):
                files_by_track[str(values["track_id"])].add(folder.rsplit("/", 1)[0] if "/" in folder else folder)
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
        self.worker_accounts = {
            str(values.get("account_id")) for _hash, values in merged["app.bootstrap_owners"].values()
        }
        self.image_accounts = {str(key) for key in image.get("app.accounts", {})}

    def path(self, value: str | None) -> str | None:
        if not value or not self.media_root:
            return None
        normalized = _normalized(value)
        if not normalized.lower().startswith(self.media_root.lower()):
            return None
        return normalized[len(self.media_root):].strip("/")

    def folders(self, reference: str, value: str) -> tuple[set[str] | None, str]:
        """The folders a reference names, and whether all of them ('all') or any ('any') must be owned."""
        if reference == "path":
            folder = self.path(value)
            return ({folder} if folder else None), "all"
        if reference == "track_file":
            return self.file_folders.get(value) or None, "all"
        if reference == "track":
            return self.track_folders.get(value) or self.album_folders.get(self.track_album.get(value, "")) or None, "all"
        if reference == "album":
            return self.album_folders.get(value) or None, "all"
        albums = self.key_albums.get(value, set()) if reference == "album_key" else self.artist_albums.get(value, set())
        folders = set().union(*(self.album_folders.get(album, set()) for album in albums)) if albums else set()
        return folders or None, "any"

    def account(self, value: str) -> str:
        if value in self.worker_accounts:
            return "worker"
        return "image" if value in self.image_accounts else "created"


def _normalized(value: str) -> str:
    return str(value).replace("\\", "/")


def _owner(entry: dict[str, Any] | None, values: dict[str, str | None], resolver: _Resolver) -> tuple:
    if entry is None:
        return ("kind", "unclassified")
    for column, reference in entry.get("owner") or []:
        value = values.get(column)
        if value is None:
            continue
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
           catalog: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """The rows changed since the clone of ``variant``, grouped by table, operation and owner."""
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
    # Built on the first owner lookup: an invocation that changed no owned row never reads the album files.
    resolver = _Lazy(lambda: _Resolver(
        media_root, {name: image_rows(name) for name in RESOLUTION_TABLES}, live, columns,
    ))
    groups: dict[tuple, dict[str, Any]] = {}

    def add(name: str, op: str, key: str, owner: tuple) -> None:
        group = groups.setdefault((name, op, owner), {"rows": 0, "samples": []})
        group["rows"] += 1
        if len(group["samples"]) < SAMPLES:
            group["samples"].append(key.replace("\x1f", "/"))

    scanned_rows = 0
    for name in changed:
        before = image_rows(name)
        after = live[name]
        scanned_rows += len(before) + len(after)
        entry = catalog.get(name)
        decode = lambda tail, table=name: _values(columns[table], tail)  # noqa: E731
        for key, (row_hash, tail) in after.items():
            previous = before.get(key)
            if previous is None:
                add(name, "insert", key, _owner(entry, decode(tail), resolver))
            elif previous[0] != row_hash:
                owner = _owner(entry, decode(tail), resolver)
                former = _owner(entry, decode(previous[1]), resolver)
                add(name, "update", key, owner if owner == former else ("moved", former, owner))
        for key, (_hash, tail) in before.items():
            if key not in after:
                add(name, "delete", key, _owner(entry, decode(tail), resolver))
    return {
        "golden_image": "writes",
        "variant": variant,
        "changed_tables": len(changed),
        "scanned_rows": scanned_rows,
        "writes": [
            {"table": name, "op": op, "owner": _owner_json(owner), **group}
            for (name, op, owner), group in sorted(groups.items(), key=lambda item: (item[0][0], item[0][1], str(item[0][2])))
        ],
        "catalog_problems": manifest.get("problems", []),
        "writes_ms": round((time.perf_counter() - started) * 1000),
    }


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

