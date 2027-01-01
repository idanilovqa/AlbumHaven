"""The foobar2000 files an account can choose: what a file is, where this computer keeps the same file, and the copy
the browser sends of a file this computer does not have."""
from __future__ import annotations

import base64
import binascii
import ctypes
import hashlib
import os
import shutil
import sqlite3
import string
import tempfile
from collections.abc import Iterator
from contextlib import closing, suppress
from pathlib import Path

from music_app.services.foobar_database import STATISTICS_TABLE, open_read_only
from music_app.services.foobar_statistics import PLAY_TIMES_ID, STATISTICS_ID, FoobarFormatError

METADB, CUSTOMDB = DATABASE_FILES = ("metadb.sqlite", "customdb_sqlite.db")
EXPORT_KINDS = {".xml": "xml", ".tsv": "text", ".txt": "text", ".csv": "text"}
INDEX_FILES = {STATISTICS_ID, PLAY_TIMES_ID}
DATABASE, STATISTICS = "database", "statistics"
# The browser sends this many bytes from the start, the middle and the end of the file it chose.
SAMPLE_BYTES = 1024
UPLOAD_PART_BYTES = 8 * 1024 * 1024
UPLOAD_LIMIT_BYTES = 4 * 1024**3
_SQLITE_START = b"SQLite format 3\0"


class FoobarSourceError(ValueError):
    """The chosen file cannot be used; the message is for the page."""


def database_kind(location: Path) -> tuple[str, Path]:
    """What a chosen database is and where it is read: foobar2000's own database by its folder, whose
    customdb_sqlite.db adds the loved songs, or that second database alone."""
    if location.is_dir():
        location = location / METADB
        if not location.is_file():
            raise FoobarSourceError("This folder holds no foobar2000 database (metadb.sqlite).")
    if not location.is_file():
        raise FoobarSourceError("This database file was not found.")
    with location.open("rb") as file:
        if file.read(len(_SQLITE_START)) != _SQLITE_START:
            raise FoobarSourceError(
                "This is not a foobar2000 database. Choose metadb.sqlite, or give an export as playback statistics.")
    try:
        with closing(open_read_only(location)) as connection:
            tables = {name for name, in connection.execute("select name from sqlite_master where type = 'table'")}
    except (sqlite3.DatabaseError, FoobarFormatError) as error:
        raise FoobarSourceError("This database could not be opened.") from error
    if f"{STATISTICS_TABLE}_data" in tables:
        if location.name.lower() != METADB:
            raise FoobarSourceError(f"foobar2000's database is named {METADB}; this file has another name.")
        return "folder", location.parent
    if "quicktag" in tables:
        return "customdb", location
    raise FoobarSourceError("This database holds no foobar2000 plays, ratings or loved songs.")


def statistics_kind(location: Path) -> tuple[str, Path]:
    if not location.is_file():
        raise FoobarSourceError("This playback statistics file was not found.")
    if location.name.upper() in INDEX_FILES:
        return "index", location
    kind = EXPORT_KINDS.get(location.suffix.lower())
    if kind is None:
        raise FoobarSourceError("Playback statistics are an XML export, a Text Tools text file (.tsv, .txt, .csv) "
                                "or foobar2000 1.x's own statistics file from its index-data folder.")
    return kind, location


def _fixed_drives() -> list[Path]:
    if os.name != "nt":
        return []
    return [Path(f"{letter}:\\") for letter in string.ascii_uppercase
            if ctypes.windll.kernel32.GetDriveTypeW(f"{letter}:\\") == 3]


def _folders(parent: Path) -> list[Path]:
    try:
        return [Path(entry.path) for entry in os.scandir(parent) if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def profile_folders(known: list[Path]) -> Iterator[Path]:
    """Where foobar2000 keeps its files: the folders already chosen, a normal installation's, and a portable one's
    up to two folders deep on this computer's own drives."""
    yield from known
    for name in ("APPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(name):
            for folder in ("foobar2000-v2", "foobar2000"):
                yield Path(os.environ[name]) / folder
                yield Path(os.environ[name]) / folder / "profile"
    for drive in _fixed_drives():
        for top in _folders(drive):
            for folder in [top, *(_folders(top) if top.name.lower() != "windows" else ())]:
                if "foobar" in folder.name.lower():
                    yield folder
                    yield folder / "profile"


def locate(name: str, size: int, samples: list[str], known: list[Path]) -> Path | None:
    """The file on this computer that the browser's file is: the same name, size and bytes at three places."""
    if Path(name).name != name or not (name.lower() in DATABASE_FILES or name.upper() in INDEX_FILES
                                       or Path(name).suffix.lower() in EXPORT_KINDS):
        return None
    try:
        expected = [base64.b64decode(sample, validate=True) for sample in samples]
    except (binascii.Error, ValueError):
        return None
    for folder in profile_folders(known):
        for file in (folder / name, folder / "index-data" / name):
            try:
                if file.is_file() and file.stat().st_size == size and _samples(file, size) == expected:
                    return file
            except OSError:
                continue
    return None


def _samples(path: Path, size: int) -> list[bytes]:
    with path.open("rb") as file:
        samples = []
        for start in (0, size // 2, max(0, size - SAMPLE_BYTES)):
            file.seek(start)
            samples.append(file.read(SAMPLE_BYTES))
        return samples


def upload_folder(database_url: str, account_id: int) -> Path:
    """The account's uploaded files until their import is accepted. Instances on one computer have other databases."""
    instance = hashlib.sha256(database_url.encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "album-haven-foobar" / instance / str(account_id)


def uploaded_file(folder: Path, name: str) -> tuple[str, Path]:
    """Which of the two files an uploaded one is, and the name it is kept under."""
    if name.lower() in DATABASE_FILES:
        return DATABASE, folder / DATABASE / name.lower()
    if name.upper() in INDEX_FILES:
        return STATISTICS, folder / STATISTICS / name.upper()
    suffix = Path(name).suffix.lower()
    if suffix in EXPORT_KINDS:
        return STATISTICS, folder / STATISTICS / f"statistics{suffix}"
    raise FoobarSourceError("Album Haven cannot read this kind of file. Choose metadb.sqlite, customdb_sqlite.db, "
                            "or a playback statistics file.")


def save_part(folder: Path, name: str, offset: int, part: bytes) -> None:
    """Adds one part of an uploaded file. The first part starts the file again."""
    _role, file = uploaded_file(folder, name)
    if offset == 0:
        file.parent.mkdir(parents=True, exist_ok=True)
    elif not file.is_file() or file.stat().st_size != offset:
        raise FoobarSourceError("The upload was interrupted. Choose the file again.")
    if offset + len(part) > UPLOAD_LIMIT_BYTES:
        raise FoobarSourceError("This file is too large.")
    with file.open("ab" if offset else "wb") as target:
        target.write(part)


def clear_uploads(folder: Path, role: str = "") -> None:
    shutil.rmtree(folder / role if role else folder, ignore_errors=True)
    with suppress(OSError):  # the other role's file may still be there
        folder.rmdir()
