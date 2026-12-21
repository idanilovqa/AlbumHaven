"""File-name evidence rows (migration 0285) for albums, refreshed per album on the caller's connection.

A refresh reads only the albums it is given (one statement, with their stored signatures) and writes only the
ones whose names or tags changed (or were parsed by an older parser): at most one upsert and one delete. It
never reads the whole library; the matcher queue calls it per album, and a one-time backfill goes through that
queue.

Each file counts on its own: a file whose name says nothing is unknown, never the whole album. A track's
place comes from its tag number when it has one, else from its name. A CUE sheet's tracks and the whole-disc
image behind it have no names to read.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import PureWindowsPath

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from music_app.services.filename_evidence import is_placeholder, parse_album_folder, parse_file_name, title_missing

_LOAD_SQL = """
select albums.id as album_id, albums.album_key, albums.title as album_title, artists.name as artist_name,
       tracks.id as track_id, tracks.title as track_title, tracks.disc_number, tracks.track_number,
       files.private_path, roots.root_path, evidence.names_signature,
       exists (select 1 from library.cue_media_sources sources
               where sources.library_id = albums.library_id and sources.private_path = files.private_path)
         as cue_source
from library.local_albums albums
left join library.local_artists artists
  on artists.library_id = albums.library_id and artists.id = albums.artist_id
left join library.local_tracks tracks
  on tracks.library_id = albums.library_id and tracks.album_id = albums.id
left join library.local_track_files files
  on files.track_id = tracks.id and files.scan_cache_stale is false
left join library.library_roots roots on roots.id = files.library_root_id
left join library.local_album_filename_evidence evidence
  on evidence.library_id = albums.library_id and evidence.subject_kind = 'album'
 and evidence.album_key = albums.album_key
where albums.library_id = %(library_id)s and {subject}
order by albums.id, files.private_path
"""

_UPSERT_SQL = """
insert into library.local_album_filename_evidence
  (library_id, subject_kind, album_key, state, reason, parsed_album, parsed_year, artist_hint, tracks,
   names_signature)
select %(library_id)s, 'album', row.album_key, row.state, row.reason, row.parsed_album, row.parsed_year, row.artist_hint,
       row.tracks, row.names_signature
from jsonb_to_recordset(%(rows)s) as row(album_key text, state text, reason text, parsed_album text,
                                          parsed_year integer, artist_hint text, tracks jsonb, names_signature text)
on conflict (library_id, album_key) where subject_kind = 'album' do update set
  state = excluded.state, reason = excluded.reason, parsed_album = excluded.parsed_album,
  parsed_year = excluded.parsed_year, artist_hint = excluded.artist_hint, tracks = excluded.tracks,
  names_signature = excluded.names_signature, updated_at = now()
"""

_DELETE_SQL = """
delete from library.local_album_filename_evidence
where library_id = %(library_id)s and subject_kind = 'album' and album_key = any(%(album_keys)s)
"""

_READ_SQL = """
select album_key, state, reason, parsed_album, parsed_year, artist_hint, tracks
from library.local_album_filename_evidence
where library_id = %(library_id)s and subject_kind = 'album' and album_key = any(%(album_keys)s)
"""


def _relative_folder(private_path: str, root_path: str | None) -> str:
    folder = PureWindowsPath(private_path).parent
    try:
        return str(folder.relative_to(PureWindowsPath(root_path))) if root_path else folder.name
    except ValueError:
        return folder.name


# Stored rows parsed by an older parser are parsed again. 2: per file, names without numbers, em dashes.
_PARSER_VERSION = 3


def _file_name(file: dict[str, object]) -> str:
    return PureWindowsPath(file["private_path"]).name


def _named_file(file: dict[str, object]) -> bool:
    """A file with a song's name: not a CUE track (its path is a "cue:" reference), nor a whole-disc image
    (the source of a CUE sheet, or a ".iso" rip)."""
    return not file["private_path"].startswith("cue:") and not file.get("cue_source") \
        and not PureWindowsPath(file["private_path"]).stem.casefold().endswith(".iso")


def _evidence(album: dict[str, object], files: list[dict[str, object]]) -> dict[str, object] | None:
    """The album's row, or None when its tags need nothing from its names."""
    named = [file for file in files if _named_file(file)]
    if not files or not (is_placeholder("album", album["album_title"]) or is_placeholder("artist", album["artist_name"])
                         or any(title_missing(file["track_title"], _file_name(file)) for file in named)
                         # Untagged numbers: the file names' own ("(03) - Title") are the order evidence.
                         or any(not file.get("track_number")
                                and (parse_file_name(_file_name(file)) or {}).get("number") for file in named)):
        return None
    folder = Counter(_relative_folder(file["private_path"], file["root_path"])
                     for file in named or files if not file["private_path"].startswith("cue:"))
    folders = parse_album_folder(folder.most_common(1)[0][0] if folder else "")
    known_artist = None if is_placeholder("artist", album["artist_name"]) else album["artist_name"]
    tracks = []
    for file in named:
        parsed = parse_file_name(_file_name(file), folder_artist=known_artist or folders["artist_hint"])
        if parsed:
            number = file.get("track_number") or parsed["number"]
            tracks.append({"track_id": file["track_id"], "file_name": _file_name(file),
                           **parsed, "number": number})
    usable = bool(tracks or folders["album"])
    return {"album_key": album["album_key"], "state": "parsed" if usable else "filename_unparsed",
            "reason": None if usable else "filename_unparsed", "parsed_album": folders["album"],
            "parsed_year": folders["year"], "artist_hint": folders["artist_hint"], "tracks": tracks}


def _signature(album: dict[str, object], files: list[dict[str, object]]) -> str:
    names = [_PARSER_VERSION, album["album_title"], album["artist_name"],
             [[file["track_id"], file["track_title"], file["private_path"], file.get("disc_number"),
               file.get("track_number"), bool(file.get("cue_source"))] for file in files]]
    return hashlib.sha256(json.dumps(names, ensure_ascii=False).encode("utf-8")).hexdigest()


def refresh_filename_evidence(connection, library_id: int, album_ids) -> tuple[str, ...]:
    """Store or drop the given albums' file-name evidence; returns the album keys that changed, sorted."""
    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return ()
    return _refresh(connection, _LOAD_SQL.format(subject="albums.id = any(%(album_ids)s)"),
                    {"library_id": library_id, "album_ids": ids})


def refresh_artist_filename_evidence(connection, library_id: int, local_artist_id: int) -> tuple[str, ...]:
    """The same for one local artist's albums: the matcher job's own albums, read in one statement."""
    return _refresh(connection, _LOAD_SQL.format(subject="albums.artist_id = %(artist_id)s"),
                    {"library_id": library_id, "artist_id": int(local_artist_id)})


def _refresh(connection, load_sql: str, params: dict[str, object]) -> tuple[str, ...]:
    library_id = params["library_id"]
    albums: dict[int, dict[str, object]] = {}
    files: dict[int, list[dict[str, object]]] = {}
    with connection.cursor(row_factory=dict_row) as cursor:
        for row in cursor.execute(load_sql, params).fetchall():
            albums.setdefault(row["album_id"], row)
            files.setdefault(row["album_id"], [])
            if row["private_path"]:
                files[row["album_id"]].append(row)
    upserts, deletes = [], []
    for album_id, album in albums.items():
        evidence = _evidence(album, files[album_id])
        if evidence is None:
            if album["names_signature"] is not None:
                deletes.append(album["album_key"])
            continue
        signature = _signature(album, files[album_id])
        if signature != album["names_signature"]:
            upserts.append({**evidence, "names_signature": signature})
    with connection.cursor() as cursor:
        if upserts:
            cursor.execute(_UPSERT_SQL, {"library_id": library_id, "rows": Jsonb(upserts)})
        if deletes:
            cursor.execute(_DELETE_SQL, {"library_id": library_id, "album_keys": deletes})
    return tuple(sorted([row["album_key"] for row in upserts] + deletes))


def filename_evidence(connection, library_id: int, album_keys) -> dict[str, dict[str, object]]:
    """Stored evidence by album key, for the given keys only."""
    keys = sorted({str(key) for key in album_keys})
    if not keys:
        return {}
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_READ_SQL, {"library_id": library_id, "album_keys": keys}).fetchall()
        return {row["album_key"]: row for row in rows}
