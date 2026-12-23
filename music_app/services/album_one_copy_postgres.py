"""An album's songs from one copy of it: the one reading for everything that compares an album with a release or a page.

An album may be in the library twice (two folders, two formats). Compared with every copy it holds twice the songs, so
only one copy's list counts, and what is found for a song goes to that song's file in every copy (``copies``).

The app has already told the copies apart: ``library.album_duplicate_results`` (0268) lists each copy with its files. The
Problematic Files index keeps it current: ``problematic_index.queue_maintenance`` runs the pass that evaluates the albums
changed since (``library.problematic_index_dirty_albums``) and replaces their rows, and a tag save writes its own albums' rows
(``saved_duplicate_results``). An album still marked there, or a library whose results are not filled for this version,
waits for that pass (``waits``, with no tracks). The wait ends: a day after the caller first found the album waiting, or
at once when the pass has parked (``problematic_index.parked_backfill``), the copies are told apart from the album's own
files. This module reads stored rows of the albums asked for, and never works duplicates out across the library.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from music_app.services.filename_evidence import is_placeholder
from music_app.services.musicbrainz_evidence import GUEST, part_numbers
from music_app.services.musicbrainz_release_identity import fold_copies
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.musicbrainz_track_order import same_track_title

LONGEST_WAIT = timedelta(days=1)
# Copies of one song differ by a few seconds at most, unless their titles say they are one song.
_COPY_SECONDS = 5

_ALBUMS_SQL = f"""
    with asked as materialized (
      select albums.id, albums.library_id, albums.album_key, albums.title from library.local_albums albums
      where albums.library_id = %(library_id)s and albums.id = any(%(album_ids)s::bigint[])
    )
    select asked.id, asked.album_key, asked.title,
           exists (select 1 from library.problematic_index_dirty_albums marks
                   where marks.library_id = asked.library_id and marks.album_id = asked.id)
           or not exists (select 1 from library.album_duplicate_results_state state
                          where state.library_id = asked.library_id and state.version = %(version)s and state.status = 'ready')
             as out_of_date,
           held.tracks
    from asked
    left join library.album_duplicate_results results on results.library_id = asked.library_id and results.album_id = asked.id
    -- Which copy each listed file is of, by its path.
    cross join lateral (
      select jsonb_object_agg(track.value ->> 'path', source.ordinality order by source.ordinality desc) as copies
      from jsonb_array_elements(coalesce(results.result -> 'duplicate_sources', '[]'::jsonb)) with ordinality as source(value, ordinality)
      cross join lateral jsonb_array_elements(coalesce(source.value -> 'tracks', '[]'::jsonb)) as track(value)
      where track.value ->> 'path' is not null
    ) listed
    cross join lateral (
      select coalesce(json_agg(json_build_object(
               'id', tracks.id, 'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
               'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number, 'artist', artists.name,
               'folder', file.folder, 'image', coalesce(file.image, false), 'format', file.format, 'copy', file.copy)
               order by tracks.id), '[]'::json) as tracks
      from library.local_tracks tracks
      left join library.local_artists artists on artists.library_id = tracks.library_id and artists.id = tracks.artist_id
      -- Its folder under the library root, never a full path; a whole-disc image is a CUE sheet's source or an ".iso" rip.
      left join lateral (
        select coalesce(nullif(regexp_replace(substr(replace(files.private_path, chr(92), '/'),
                                                     char_length(rtrim(replace(roots.root_path, chr(92), '/'), '/')) + 2),
                                              '/?[^/]*$', ''), ''), '.') as folder,
               lower(substring(files.private_path from '[.]([[:alnum:]]+)$')) as format,
               (listed.copies ->> files.private_path)::integer as copy,
               files.private_path ~* '[.]iso([.][[:alnum:]]+)?$' or exists (
                 select 1 from library.cue_media_sources sources
                 where sources.library_id = tracks.library_id and sources.private_path = files.private_path) as image
        from library.local_track_files files
        join library.library_roots roots on roots.id = files.library_root_id
        where files.track_id = tracks.id and files.scan_cache_stale is false
        order by copy nulls last, files.id
        limit 1
      ) file on true
      where tracks.library_id = asked.library_id and tracks.album_id = asked.id and {COMPARED_TRACK_SQL}
    ) held
"""


def read_one_copy(connection: Any, library_id: int, album_ids: Iterable[int], *, now: datetime,
                  waiting_since: Mapping[int, datetime], refresh_failed: bool) -> dict[int, dict[str, object]]:
    """Each album asked for, by id: ``{id, album_key, title, waits, tracks, copies, unpaired}``, in one statement.

    ``tracks``: one copy's songs, in order, each with its id, title, ``duration_seconds``, ``disc_number``,
    ``track_number``, artist, folder, format and ``image``. ``copies``: a pair for each file of another copy, (that
    file, its song in ``tracks``), as ``fold_copies`` gives them. ``unpaired``: files of another copy that are no song
    of the one kept, and a file of the whole album beside its songs.

    ``waiting_since``: when the caller first found an album waiting, for those it did. It keeps that time, as nothing
    stored says how old a mark is. ``refresh_failed``: the pass that would end the wait has parked."""
    # Here, not above: that module's labels read album research, which reads this.
    from music_app.services.problematic_index import DUPLICATE_RESULTS_VERSION

    rows = connection.execute(_ALBUMS_SQL, {
        "library_id": library_id, "album_ids": sorted(set(album_ids)), "version": DUPLICATE_RESULTS_VERSION}).fetchall()
    albums = {}
    for row in rows:
        album_id, out_of_date = int(row["id"]), bool(row["out_of_date"])
        since = waiting_since.get(album_id)
        waits = out_of_date and not refresh_failed and (since is None or now - since < LONGEST_WAIT)
        album = {"id": album_id, "album_key": row["album_key"], "title": row["title"], "waits": waits}
        albums[album_id] = {**album, "tracks": [], "copies": [], "unpaired": []} if waits else \
            one_copy({**album, "tracks": row["tracks"]}, stored=not out_of_date)
    return albums


def one_copy(album: Mapping[str, object], *, stored: bool) -> dict[str, object]:
    """``album`` with one copy's ``tracks``. ``stored``: each track's ``copy`` is the current stored result's, or None
    for a file of no copy; otherwise it is not looked at. The copy kept is the one with the most songs, then the most
    filled tags, then the first by the stored order or by folder and format."""
    copies: dict[object, list[dict[str, object]]] = {}
    free = []
    for track in album["tracks"]:
        if stored and track.get("copy") is not None:
            copies.setdefault(track["copy"], []).append(track)
        else:
            free.append(track)
    for name in [name for name, files in copies.items() if len(copies) > 1 and len(files) == 1 and _is_numbered_among(files[0], album["tracks"])]:
        free += copies.pop(name)  # The stored result takes a long title track for an image of the whole album.
    kept, *others = _ranked(copies) or [[]]
    pairs, unpaired = _paired(others, kept)

    # What the stored result does not cover: files of one song at one place, then whole folders or formats.
    groups: dict[object, list[dict[str, object]]] = {}
    for track in free:
        groups.setdefault((str(track.get("folder") or ""), str(track.get("format") or "")), []).append(track)
    parts = [part for part in [kept, *_ranked(groups)] if part]
    files = [track for part in parts for track in part]
    folded = fold_copies({"title": album.get("title"), "tracks": files})
    if any(_is_numbered_among(track, files) for track in _lost(folded, files)):
        folded = fold_copies({"title": None, "tracks": files})
    pairs += folded.get("copies") or []
    songs = folded["tracks"]
    unpaired += _lost(folded, files)
    if len(songs) == len(files):
        songs = []
        for part in parts:
            if songs and _is_copy(part, songs):
                more, rest = _paired([part], songs)
                pairs, unpaired = pairs + more, unpaired + rest
            else:
                songs = songs + part
    # A song kept above may itself be another's copy, which its copies then follow, or a file of the whole album.
    into, held = {id(track): song for track, song in pairs}, {id(song) for song in songs}
    pairs = [(track, into.get(id(song), song)) for track, song in pairs]
    unpaired += [track for track, song in pairs if id(song) not in held]
    return {**album, "tracks": sorted(songs, key=_order), "copies": [pair for pair in pairs if id(pair[1]) in held],
            "unpaired": sorted(unpaired, key=_order)}


def _ranked(copies: Mapping[Any, list[dict[str, object]]]) -> list[list[dict[str, object]]]:
    def filled(track):
        return sum((not is_placeholder("title", str(track.get("title") or "")), bool(track.get("track_number")),
                    bool(track.get("disc_number")), bool(track.get("duration_seconds")), bool(track.get("artist"))))
    return [copies[name] for name in sorted(copies, key=lambda name: (
        -len(copies[name]), -sum(map(filled, copies[name])), name))]


def _paired(copies: list[list[dict[str, object]]], songs: list[dict[str, object]]
            ) -> tuple[list[tuple[dict[str, object], dict[str, object]]], list[dict[str, object]]]:
    """Each file of ``copies`` with its song: the same title at the same place, else the one song of that title, else
    the same place and length. And the files with none."""
    pairs, unpaired = [], []
    for copy in copies:
        left, open_files = list(songs), list(copy)
        for fits in (lambda track, song: _place(track) == _place(song) and _same_song(track, song), _same_song,
                     lambda track, song: _place(track) == _place(song)
                     and abs(_seconds(track) - _seconds(song)) <= _COPY_SECONDS):
            for track in list(open_files):
                found = [song for song in left if fits(track, song)]
                if len(found) == 1:
                    pairs.append((track, found[0]))
                    left = [song for song in left if song is not found[0]]
                    open_files = [other for other in open_files if other is not track]
        unpaired += open_files
    return pairs, unpaired


def _lost(folded: Mapping[str, object], files: list[dict[str, object]]) -> list[dict[str, object]]:
    """The file ``fold_copies`` sets aside as the whole album, which it names nowhere."""
    known = {id(track) for track in folded["tracks"]} | {id(track) for track, _song in folded.get("copies") or []}
    return [track for track in files if id(track) not in known]


def _is_numbered_among(whole: Mapping[str, object], files: list[dict[str, object]]) -> bool:
    """Whether a file as long as the album's other songs is one of them: a title track that fills a side of a record
    is numbered among the songs beside it or alone on a later disc, a file of the whole album is not."""
    disc = _place(whole)[0]
    numbers = sorted(_place(track)[1] for track in files if _place(track)[0] == disc and (disc > 1 or track.get("folder") == whole.get("folder")))
    return (len(numbers) > 1 or disc > 1) and numbers == list(range(1, len(numbers) + 1))


def _is_copy(part: list[dict[str, object]], songs: list[dict[str, object]]) -> bool:
    """Whether a folder's files are a copy of songs of ``songs``: at least half have the title of the song at their
    place, or all of three or more its length to two seconds, however the titles are written."""
    at = {_place(song): song for song in songs}
    placed = [(track, at[_place(track)]) for track in part if _place(track) in at]
    return 2 * sum(_same_song(*pair) for pair in placed) >= len(part) or len(placed) == len(part) >= 3 and all(
        _seconds(track) and abs(_seconds(track) - _seconds(song)) <= 2 for track, song in placed)


def _place(track: Mapping[str, object]) -> tuple[int, int]:
    return int(track.get("disc_number") or 1), int(track.get("track_number") or 0)


def _order(track: Mapping[str, object]) -> tuple[object, ...]:
    return *_place(track), str(track.get("title") or ""), int(track.get("id") or 0)


def _seconds(track: Mapping[str, object]) -> float:
    return float(track.get("duration_seconds") or 0)


def _same_song(track: Mapping[str, object], song: Mapping[str, object]) -> bool:
    titles = [GUEST.sub("", str(item.get("title") or "")) for item in (track, song)]
    return same_track_title(*titles) and part_numbers(titles[0]) == part_numbers(titles[1])
