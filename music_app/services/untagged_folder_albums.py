"""The songs of a folder without artist and album tags are grouped as one album: the one its folders and file names
give (folder_named_albums, "album_from_names"), else the release they are as a whole (0952, "album_from_folder").

This is the one place that makes such a folder an album: ``with_folder_albums`` remembers that album with a song's scan
entry, and ``in_its_folders_album`` reads the entry with it. Without the former the songs stay loose tracks. An album
by its names is matched as any other, and its key stays while a match corrects what is shown. The entry's own tags are
kept as they were read, and one of the song's own always comes first.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from typing import Any

from music_app.services.folder_named_albums import album_folder, folder_named_songs

BY_NAMES, BY_MATCH = "album_from_names", "album_from_folder"
# In a song's BY_NAMES: the artist is that of the songs beside it (``_artist_beside``), not its folder's names' album.
BESIDE = "from_songs_beside"
# In a song's BY_MATCH: its place on the release, where its own tags give none.
_PLACE = ("track_number", "disc_number")
_ROOTS_SQL = "select root_path from library.library_roots where root_path is not null"

# Each file by its path, then its folder's match by the folder's key: the folder it is in, or the one around its disc
# folder. Nothing else is read, however many files the library has.
_FOLDER_ALBUMS_SQL = """
    select files.private_path, folders.album, folders.album_artist, folders.release_year, song ->> 'title' as title,
           song ->> 'artist' as artist, (song ->> 'number')::integer as track_number,
           -- A release of one disc numbers none.
           case when folders.reason = 'box' or folders.songs @? '$[*] ? (@.disc > 1)'
             then (song ->> 'disc')::integer end as disc_number
    from unnest(%(paths)s::text[]) as asked(path)
    join lateral (select files.id, files.private_path, files.library_root_id, files.scan_physical_parent
                  from library.local_track_files files where files.private_path = asked.path offset 0) files on true
    join library.library_roots roots on roots.id = files.library_root_id
    cross join lateral (values (files.scan_physical_parent),
                               (regexp_replace(files.scan_physical_parent, '/[^/]*$', ''))) as around(folder)
    join lateral (select folders.* from library.untagged_folder_matches folders
                  where folders.library_id = roots.library_id and folders.root_id = roots.id
                    and folders.folder = around.folder and folders.applies offset 0) folders on true
    cross join lateral jsonb_array_elements(folders.songs) as songs(song)
    where (song ->> 'track_file_id')::bigint = files.id
"""


def held_album(entry: Mapping[str, object]) -> Mapping[str, object] | None:
    return entry.get(BY_NAMES) or entry.get(BY_MATCH)


def held_after_edit(by: str, album: Mapping[str, object] | None, previous: Mapping[str, object],
                    updated: Mapping[str, object]) -> dict[str, object] | None:
    """The folder's album of a song whose tags were just edited, without what the edit set."""
    if by == BY_NAMES:
        album = _where_missing(updated, album or {})
    return {field: value for field, value in (album or {}).items()
            if field not in ("title", "track_number", "disc_number", "year")
            or updated.get(field) == previous.get(field)} or None


def in_its_folders_album(entry: Mapping[str, object]) -> Mapping[str, object]:
    """The entry as the app groups it: with its folder's album where its own tags name neither artist nor album, and
    with that album's artist, and the song's place on it, where its own tags are that album's and name none."""
    from music_app.services.album_local_membership import artist_tag_missing, untagged

    held = held_album(entry)
    if not held:
        return entry
    if entry.get(BY_NAMES):
        names = {field: value for field, value in _where_missing(entry, held).items() if field != BESIDE}
        return {**entry, **names, **({"artists": [names["artist"]]} if "artist" in names else {})}
    if untagged(entry):
        return {**entry, **held, "artists": [held["artist"]]}
    if same_name(entry.get("album"), held["album"]):
        artist = {"album_artist": held["album_artist"]} if artist_tag_missing(entry.get("album_artist")) else {}
        return {**entry, **{field: held[field] for field in _PLACE if field in held}, **artist}
    return entry


def _where_missing(entry: Mapping[str, object], names: Mapping[str, object]) -> dict[str, object]:
    """What of its folder's names a song's own tags leave to them: the artist, the album or both; nothing with both
    tags."""
    from music_app.services.album_local_membership import identity_tags_missing

    artist_missing, album_missing = identity_tags_missing(entry)
    own = {*(() if artist_missing else ("artist", "album_artist")), *(() if album_missing else ("album",))}
    return {field: value for field, value in names.items() if field not in own} if len(own) < 3 else {}


def in_their_folders_albums(file_cache: dict[str, dict[str, object]]) -> dict[str, dict[str, object]]:
    if not any(isinstance(entry, dict) and held_album(entry) for entry in file_cache.values()):
        return file_cache
    return {key: in_its_folders_album(entry) if isinstance(entry, dict) else entry
            for key, entry in file_cache.items()}


def with_folder_albums(connection: Any, file_cache: dict[str, dict[str, object]], *,
                       stored: Mapping[str, Mapping[str, object]] | None = None) -> dict[str, dict[str, object]]:
    """The entries with the album each untagged song's folder gives it now, and without one that no longer does. A song
    that has its folder's album in its own tags stays with it, and one that lacks only the artist takes the one the
    songs beside it and its folders name (``folder_album_identities``). Nothing is asked where no entry is such a song.
    ``stored``: the entries as they were, where ``file_cache`` holds some just read again."""
    from music_app.services.album_local_membership import folder_album_identities, identity_tags_missing, untagged
    from music_app.services.filename_evidence import title_missing
    from music_app.services.metadata import normalize_exception_value

    before = file_cache if stored is None else stored
    asked = [key for key, entry in file_cache.items() if isinstance(entry, dict)
             and (held_album(entry) or identity_tags_missing(entry)[0] or (before.get(key) or {}).get(BY_NAMES))
             and not normalize_exception_value(entry.get("exception_type"))]
    named = names_from_folders(connection, file_cache, among=asked, stored=before) if asked else {}
    lacking = [key for key in asked if key not in named and identity_tags_missing(file_cache[key]) == (True, False)]
    beside = folder_album_identities(file_cache.values()) if lacking else {}
    for key in lacking:
        if found := beside.get(str(file_cache[key].get("path") or key)):
            named[key] = _artist_beside(file_cache[key], found)
    paths = {str(file_cache[key].get("path") or key): key for key in asked if key not in named}
    found = {}
    for row in connection.execute(_FOLDER_ALBUMS_SQL, {"paths": sorted(paths)}).fetchall() if paths else ():
        entry = file_cache[key := paths[row["private_path"]]]
        if not untagged(entry) and not same_name(entry.get("album"), row["album"]):
            continue
        found[key] = {"album": row["album"], "album_artist": row["album_artist"], "artist": row["artist"],
                      **({"year": row["release_year"]} if row["release_year"] and not entry.get("year") else {}),
                      **{field: row[field] for field in _PLACE if row[field] and not entry.get(field)},
                      **({"title": row["title"]} if title_missing(entry.get("title"), row["private_path"]) else {})}
    return {key: _held(entry, {BY_NAMES: named.get(key), BY_MATCH: found.get(key)}) if isinstance(entry, dict) else entry
            for key, entry in file_cache.items()} if asked else file_cache


def _artist_beside(entry: Mapping[str, object], album: Mapping[str, object]) -> dict[str, object]:
    """What a song that lacks its artist tag takes from its album: the artist, and the year where its own differs."""
    fields = ("album_artist", "artist", *(("year", "release_date") if entry.get("year") != album["year"] else ()))
    return {**{field: album[field] for field in fields if album[field]}, BESIDE: True}


def _held(entry: dict[str, object], albums: Mapping[str, dict[str, object] | None]) -> dict[str, object]:
    if all(entry.get(by) == album for by, album in albums.items()):
        return entry
    return {**{key: value for key, value in entry.items() if key not in albums},
            **{by: album for by, album in albums.items() if album}}


def names_from_folders(connection: Any, file_cache: Mapping[str, Mapping[str, object]], *,
                       among: Collection[str] | None = None,
                       stored: Mapping[str, Mapping[str, object]] | None = None) -> dict[str, dict[str, object]]:
    """{key: the album its folder's names give it}. Songs take it where they are more than half of their folder's, or
    where the folder is that album already and songs beside them got tags. A song that has them keeps the artist or the
    album where only the other was tagged since. A file whose length can't be read takes no names."""
    from music_app.services.album_local_membership import identity_tags_missing
    from music_app.services.metadata import normalize_exception_value

    stored = file_cache if stored is None else stored
    folders = defaultdict(dict)
    for key in file_cache if among is None else among:
        entry = file_cache[key]
        if not isinstance(entry, dict) or not float(entry.get("duration_seconds") or 0) > 0:
            continue
        missing = identity_tags_missing(entry)
        if (all(missing) or any(missing) and _named_before(stored.get(key))) \
                and not normalize_exception_value(entry.get("exception_type")):
            folders[album_folder(_directory(entry, key))][key] = entry
    if not folders:
        return {}
    # A folder is judged by all its files, so what it is does not change as its songs get tags one after another.
    files = defaultdict(list)
    for key, entry in file_cache.items():
        if isinstance(entry, dict) and (folder := album_folder(_directory(entry, key))) in folders:
            files[folder].append(entry if entry.get("path") else {**entry, "path": key})
    roots = sorted((str(row["root_path"]).replace("\\", "/").rstrip("/") for row in
                    connection.execute(_ROOTS_SQL).fetchall()), key=len, reverse=True)
    found = {}
    for folder, songs in folders.items():
        root = next((root for root in roots if folder.casefold().startswith(f"{root.casefold()}/")), None)
        if root is None:
            continue
        names = folder_named_songs(folder[len(root) + 1:], files[folder])
        if not names:
            continue
        if len(songs) * 2 > len(files[folder]) or any(_named_before(stored.get(key)) for key in songs):
            found.update((key, _where_missing(entry, names[str(entry.get("path") or key)])) for key, entry in songs.items())
    return found


def _named_before(entry: Mapping[str, object] | None) -> bool:
    """Whether the song's folder and file names gave it its album; the artist of the songs beside it is none of theirs."""
    names = (entry or {}).get(BY_NAMES)
    return bool(names) and BESIDE not in names


def _directory(entry: Mapping[str, object], key: str) -> str:
    return str(entry.get("path") or key).replace("\\", "/").rpartition("/")[0]


def same_name(value: object, other: object) -> bool:
    return " ".join(str(value or "").casefold().split()) == " ".join(str(other or "").casefold().split())
