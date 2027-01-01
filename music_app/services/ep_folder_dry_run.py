"""A read-only list of the folders a possible "a folder of its own numbering is its own release" rule would catch.

The rule is not built. This lists, from stored data only, every folder that holds songs of an album whose main
folder is another one, when the folder is numbered 1..n without gaps and at least one of its songs sits at
another position than on the album. For each it gives the album, the folder's songs with both positions, and
whether a stored MusicBrainz release (by the album's matched artist) or a stored Discogs release has exactly
those songs, by title and by length (within ``LENGTH_TOLERANCE_SECONDS``). Folder names only, never a path.

It reads the library's albums in keyed batches by album id and the stored releases once, writes nothing, and
runs only from ``scripts/ep_folders_dry_run.py``.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
import re
import unicodedata

LENGTH_TOLERANCE_SECONDS = 3.0
BATCH_ALBUMS = 500

_LIBRARY_SQL = """
    select libraries.id as library_id from app.bootstrap_owners owners
    join library.libraries libraries on libraries.owner_account_id = owners.account_id
    where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
      and libraries.library_kind = 'local'
    limit 1
"""
_ALBUMS_SQL = """
    select albums.id, albums.album_key, albums.title, artists.name as artist, matched.artist_mbid::text as artist_mbid
    from library.local_albums albums
    left join library.local_artists artists on artists.id = albums.artist_id
    left join library.local_album_musicbrainz_releases matched
      on matched.library_id = albums.library_id and matched.album_key = albums.album_key
    where albums.library_id = %(library_id)s and albums.id > %(after)s
    order by albums.id limit %(limit)s
"""
_TRACKS_SQL = """
    select tracks.album_id, tracks.title, tracks.disc_number, tracks.track_number, tracks.duration_seconds,
           files.private_path
    from library.local_tracks tracks
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    where tracks.library_id = %(library_id)s and tracks.album_id = any(%(album_ids)s::bigint[])
"""
# The stored releases of these artists, by containment on their credits: one read for the whole list.
_MUSICBRAINZ_SQL = """
    select releases.mbid::text as mbid, releases.title, releases.media, credit ->> 'artist_mbid' as artist_mbid
    from integration.musicbrainz_releases releases
    cross join lateral jsonb_array_elements(releases.artist_credit) credit
    where credit ->> 'artist_mbid' = any(%(artist_mbids)s::text[])
"""
# A track with no position is a heading (a side or a part): it is not counted.
_DISCOGS_SQL = """
    select id, title, tracks from integration.discogs_releases
    where (select count(*) from jsonb_array_elements(tracks) track
           where btrim(coalesce(track ->> 'position', '')) <> '') = any(%(counts)s::int[])
"""


def _folder(path: object) -> str:
    """The file's folder, as a key (never shown)."""
    return re.split(r"[\\/][^\\/]*$", str(path or "").replace("\\", "/"))[0].casefold()


def _name(path: object) -> str:
    """The name of the file's folder, as shown."""
    parts = str(path or "").replace("\\", "/").split("/")
    return parts[-2] if len(parts) > 1 else ""


def _title_key(title: object) -> str:
    folded = unicodedata.normalize("NFKD", str(title or "")).casefold()
    return "".join(character for character in folded if character.isalnum())


def _seconds(length: object) -> float | None:
    """A stored length as seconds: MusicBrainz milliseconds, or Discogs "m:ss" / "h:mm:ss"."""
    if isinstance(length, (int, float)):
        return float(length) / 1000.0
    text = str(length or "").strip()
    if re.fullmatch(r"\d+", text):
        return float(text) / 1000.0
    if re.fullmatch(r"\d+(:\d{1,2}){1,2}", text):
        seconds = 0
        for part in text.split(":"):
            seconds = seconds * 60 + int(part)
        return float(seconds)
    return None


def caught_folders(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """The album's folders the numbering condition catches: not its main folder (the one with the most songs,
    then the first by name), numbered 1..n without gaps, and holding a song of the main folder at another
    position."""
    by_folder: dict[str, list[Mapping[str, object]]] = {}
    for track in tracks:
        by_folder.setdefault(_folder(track["private_path"]), []).append(track)
    if len(by_folder) < 2:
        return []
    main = min(by_folder, key=lambda name: (-len(by_folder[name]), name))
    album_positions = {_title_key(track["title"]): int(track["track_number"] or 0) for track in by_folder[main]}
    caught = []
    for name, songs in sorted(by_folder.items()):
        numbers = sorted(int(song["track_number"] or 0) for song in songs)
        if name == main or numbers != list(range(1, len(songs) + 1)):
            continue
        listed = [{"title": str(song["title"]), "position": int(song["track_number"]),
                   "album_position": album_positions.get(_title_key(song["title"])),
                   "seconds": float(song["duration_seconds"]) if song["duration_seconds"] is not None else None}
                  for song in sorted(songs, key=lambda song: int(song["track_number"]))]
        if any(song["album_position"] not in (None, song["position"]) for song in listed):
            caught.append({"album_id": int(album["id"]), "album_key": str(album["album_key"]),
                           "album": str(album["title"]), "artist": str(album.get("artist") or ""),
                           "artist_mbid": album.get("artist_mbid"), "folder": _name(songs[0]["private_path"]),
                           "main_folder": _name(by_folder[main][0]["private_path"]), "songs": listed})
    return caught


def _same_songs(songs: Sequence[Mapping[str, object]], release_tracks: Sequence[Mapping[str, object]]) -> str | None:
    """'exact' when the release holds exactly these songs by title and length, 'titles' when only the titles
    agree (a length missing or off), else None."""
    if len(songs) != len(release_tracks):
        return None
    # By title, then length, a missing length last: two songs of one title never compare None with a length.
    order = lambda pair: (pair[0], pair[1] is None, pair[1] or 0.0)
    wanted = sorted(((_title_key(song["title"]), song["seconds"]) for song in songs), key=order)
    found = sorted(((_title_key(track.get("title")), _seconds(track.get("length"))) for track in release_tracks),
                   key=order)
    if [title for title, _ in wanted] != [title for title, _ in found]:
        return None
    lengths_agree = all(mine is not None and theirs is not None and abs(mine - theirs) <= LENGTH_TOLERANCE_SECONDS
                        for (_, mine), (_, theirs) in zip(wanted, found))
    return "exact" if lengths_agree else "titles"


def _verdict(folder: Mapping[str, object], musicbrainz: Iterable[Mapping[str, object]],
             discogs: Iterable[Mapping[str, object]]) -> str:
    titles_only = []
    for release in musicbrainz:
        tracks = [track for medium in release["media"] or [] for track in (medium.get("tracks") or [])]
        match = _same_songs(folder["songs"], tracks)
        if match == "exact":
            return f'MusicBrainz release "{release["title"]}" ({release["mbid"]})'
        if match:
            titles_only.append(f'MusicBrainz "{release["title"]}" ({release["mbid"]})')
    for release in discogs:
        match = _same_songs(folder["songs"], [track for track in release["tracks"] or []
                                              if str(track.get("position") or "").strip()])
        if match == "exact":
            return f'Discogs release "{release["title"]}" ({release["id"]})'
        if match:
            titles_only.append(f'Discogs "{release["title"]}" ({release["id"]})')
    return ("titles only, lengths differ or missing: " + "; ".join(titles_only)) if titles_only else "none"


def describe(folder: Mapping[str, object]) -> str:
    songs = "; ".join(f'{song["position"]} "{song["title"]}" (album {song["album_position"] or "-"})'
                      for song in folder["songs"])
    return (f'{folder["artist"]} - {folder["album"]}: folder "{folder["folder"]}" beside "{folder["main_folder"]}"'
            f': {songs} | stored release: {folder["verdict"]}')


def dry_run(connection, *, report: Callable[[str], None], batch_albums: int = BATCH_ALBUMS) -> list[dict[str, object]]:
    library = connection.execute(_LIBRARY_SQL).fetchone()
    if library is None:
        report("The library is not set up yet.")
        return []
    library_id = int(library["library_id"])
    caught: list[dict[str, object]] = []
    after, read = 0, 0
    while True:
        albums = connection.execute(_ALBUMS_SQL, {"library_id": library_id, "after": after,
                                                  "limit": batch_albums}).fetchall()
        if not albums:
            break
        tracks: dict[int, list[Mapping[str, object]]] = {}
        for row in connection.execute(_TRACKS_SQL, {"library_id": library_id,
                                                    "album_ids": [int(album["id"]) for album in albums]}).fetchall():
            tracks.setdefault(int(row["album_id"]), []).append(row)
        for album in albums:
            caught.extend(caught_folders(album, tracks.get(int(album["id"]), [])))
        after, read = int(albums[-1]["id"]), read + len(albums)
        report(f"Read {read} albums; {len(caught)} folders caught so far")
    artists = sorted({str(folder["artist_mbid"]) for folder in caught if folder["artist_mbid"]})
    releases_by_artist: dict[str, list[Mapping[str, object]]] = {}
    if artists:
        for release in connection.execute(_MUSICBRAINZ_SQL, {"artist_mbids": artists}).fetchall():
            releases_by_artist.setdefault(str(release["artist_mbid"]), []).append(release)
    counts = sorted({len(folder["songs"]) for folder in caught})
    discogs = connection.execute(_DISCOGS_SQL, {"counts": counts}).fetchall() if counts else []
    for folder in caught:
        folder["verdict"] = _verdict(folder, releases_by_artist.get(str(folder["artist_mbid"]), []), discogs)
        report(describe(folder))
    exact = sum(1 for folder in caught if not folder["verdict"].startswith(("none", "titles only")))
    report(f"Folders caught: {len(caught)}; with a stored release of exactly those songs: {exact}")
    connection.rollback()
    return caught
