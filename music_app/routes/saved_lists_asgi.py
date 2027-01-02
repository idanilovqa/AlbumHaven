"""Playlists and Album Tops: each account's own lists, and the import of a local playlist file."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from music_app.routes.api_read_asgi_routes import _project_album_payload_for_request
from music_app.services import album_top_updates, playlist_import, saved_lists
from music_app.services.log_history import history_scope_for_request
from music_app.services.playlist_files import MAX_PLAYLIST_BYTES, PlaylistFileError
from music_app.services.saved_lists import ALBUM_TOP, PLAYLIST, SavedListError

logger = logging.getLogger(__name__)
router = APIRouter()
_GONE = "This list no longer exists."


class _NotFound(Exception):
    pass


class _ReaderLeft(Exception):
    pass


async def _own_work(request: Request, work: Callable[..., dict[str, object]]) -> Callable[..., dict[str, object]]:
    """One piece of work on the reader's own lists, in one transaction. To be run on a thread, with what else the
    work takes."""
    from music_app.services.postgres_connections import leased_connection

    scope = await history_scope_for_request(request)
    database_url = str(request.app.state.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")

    def run(*more: object) -> dict[str, object]:
        with leased_connection(database_url) as connection:
            answer = work(connection, scope.account_id, scope.library_id, *more)
            connection.commit()
            return answer

    return run


async def _answer(request: Request, work: Callable[[Any, int, int], dict[str, object]]) -> JSONResponse:
    """Runs one piece of work on the reader's own lists and answers with what it says."""
    run = await _own_work(request, work)
    try:
        return JSONResponse({"ok": True, **await run_in_threadpool(run)})
    except _NotFound:
        return JSONResponse({"ok": False, "error": _GONE}, status_code=404)
    except (SavedListError, PlaylistFileError) as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=400)


async def _progress_lines(run: Callable[[Callable[[float], None]], dict[str, object]]) -> AsyncIterator[bytes]:
    """Runs the work on a thread. A JSON line for each percent reached, then one with the answer or the error: by
    then the response's status is sent. Work whose reader has left stops at its next step and keeps nothing."""
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[dict[str, object] | None] = asyncio.Queue()
    left = threading.Event()
    reached = 0

    def progress(done: float) -> None:
        nonlocal reached
        if left.is_set():
            raise _ReaderLeft
        percent = int(done * 100)
        if percent > reached:
            reached = percent
            loop.call_soon_threadsafe(lines.put_nowait, {"progress": percent})

    def work() -> None:
        try:
            last = {"ok": True, **run(progress)}
        except _ReaderLeft:
            return
        except (SavedListError, PlaylistFileError) as error:
            last = {"ok": False, "error": str(error)}
        except Exception:
            logger.exception("Reading a playlist file failed.")
            last = {"ok": False, "error": "This file could not be read. Please try again."}
        loop.call_soon_threadsafe(lines.put_nowait, last)

    working = asyncio.create_task(run_in_threadpool(work))
    working.add_done_callback(lambda _task: lines.put_nowait(None))
    try:
        while (line := await lines.get()) is not None:
            yield (json.dumps(line) + "\n").encode()
    finally:
        left.set()


async def _read_limited_body(request: Request, *, max_bytes: int) -> tuple[bytes, bool]:
    """The request's body, or that it is larger than allowed: reading stops there."""
    content_length = str(request.headers.get("content-length") or "").strip()
    if content_length:
        try:
            if int(content_length) > max_bytes:
                return b"", True
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return b"", True
        chunks.append(chunk)
    return b"".join(chunks), False


async def _body(request: Request) -> dict[str, object]:
    try:
        body = await request.json()
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {}


def _ids(body: dict[str, object], name: str) -> list[int]:
    values = body.get(name)
    return [value for value in values if type(value) is int and 0 < value < 2 ** 63] if isinstance(values, list) else []


def _songs(connection: Any, library_id: int, values: object) -> list[int]:
    """The songs a request names, in its order: by id, or by file (the page's track reference, which the reference
    boundary turned into the file's path on the way in)."""
    values = values if isinstance(values, list) else []
    of_files = saved_lists.songs_of_files(connection, library_id, [value for value in values if isinstance(value, str)])
    return _ids({"songs": [of_files.get(value) if isinstance(value, str) else value for value in values]}, "songs")


def _own_list(connection: Any, account_id: int, library_id: int, kind: str, ref: str, *, lock: bool = False) -> Any:
    saved = saved_lists.find_list(connection, account_id, library_id, kind, ref, lock=lock)
    if saved is None:
        raise _NotFound
    return saved


def _shown(saved: Any) -> dict[str, object]:
    return {"ref": saved["ref"], "title": saved["title"], "count": saved["count"]}


def _top_settings(body: dict[str, object]) -> dict[str, object]:
    """What a request says about an Album Top's order and switches."""
    settings = {name: body[name] for name in ("order", *saved_lists.SWITCHES) if name in body}
    return {**settings, "album_ids": _ids(body, "album_ids")} if "album_ids" in body else settings


async def _lists(request: Request, kind: str) -> JSONResponse:
    return await _answer(request, lambda connection, account, library: {
        "lists": saved_lists.read_lists(connection, account, library, kind)})


async def _create(request: Request, kind: str) -> JSONResponse:
    body = await _body(request)
    return await _answer(request, lambda connection, account, library: {
        "list": _shown(saved_lists.create_list(connection, account, library, kind, body.get("title"),
                                               _top_settings(body)))})


async def _change(request: Request, kind: str, ref: str,
                  change: Callable[[Any, Any], object]) -> JSONResponse:
    def work(connection: Any, account: int, library: int) -> dict[str, object]:
        saved = _own_list(connection, account, library, kind, ref, lock=True)
        changed = change(connection, saved)
        left = saved_lists.find_list(connection, account, library, kind, ref)
        # How many entries were added or taken out: none when the list already held them all.
        return {"list": _shown(left) if left else None, **({} if changed is None else {"changed": changed})}

    return await _answer(request, work)


async def _edit(request: Request, kind: str, ref: str) -> JSONResponse:
    """A new name; for an Album Top also its settings and its albums' order. What is not sent stays as it is."""
    body = await _body(request)
    settings = _top_settings(body) if kind == ALBUM_TOP else {}

    def change(connection: Any, saved: Any) -> None:
        if "title" in body or not settings:
            saved_lists.rename_list(connection, saved, body.get("title"))
        if settings:
            saved_lists.change_top(connection, saved, settings)

    return await _change(request, kind, ref, change)


async def _change_items(request: Request, kind: str, ref: str, change: Callable[[Any, Any, list[int]], int]) -> JSONResponse:
    body = await _body(request)
    albums = _ids(body, "album_ids")
    return await _change(request, kind, ref, lambda connection, saved: change(
        connection, saved, _songs(connection, saved["library_id"], body.get("track_ids"))
        + saved_lists.songs_of_albums(connection, saved["library_id"], albums)))


@router.get("/playlists")
async def playlists(request: Request) -> JSONResponse:
    return await _lists(request, PLAYLIST)


@router.post("/playlists")
async def playlist_create(request: Request) -> JSONResponse:
    return await _create(request, PLAYLIST)


@router.patch("/playlists/{playlist_ref}")
async def playlist_rename(request: Request, playlist_ref: str) -> JSONResponse:
    return await _edit(request, PLAYLIST, playlist_ref)


@router.delete("/playlists/{playlist_ref}")
async def playlist_delete(request: Request, playlist_ref: str) -> JSONResponse:
    return await _change(request, PLAYLIST, playlist_ref, saved_lists.delete_list)


@router.post("/playlists/{playlist_ref}/items")
async def playlist_items_add(request: Request, playlist_ref: str) -> JSONResponse:
    return await _change_items(request, PLAYLIST, playlist_ref, saved_lists.add_songs)


@router.delete("/playlists/{playlist_ref}/items")
async def playlist_items_remove(request: Request, playlist_ref: str) -> JSONResponse:
    return await _change_items(request, PLAYLIST, playlist_ref, saved_lists.remove_songs)


@router.post("/playlists/{playlist_ref}/items/reorder")
async def playlist_song_move(request: Request, playlist_ref: str) -> JSONResponse:
    """Moves `track_id` right after `after_id`, or to the start without one."""
    body = await _body(request)
    songs = _ids({"songs": [body.get("track_id")]}, "songs")
    after = _ids({"songs": [body.get("after_id")]}, "songs")
    if not songs or (body.get("after_id") is not None and not after):
        return JSONResponse({"ok": False, "error": "Choose a song to move."}, status_code=400)
    return await _change(request, PLAYLIST, playlist_ref, lambda connection, saved: saved_lists.move_song(
        connection, saved, songs[0], after[0] if after else None))


@router.get("/playlists/{playlist_ref}/songs")
async def playlist_songs(request: Request, playlist_ref: str, after: int = 0, through: str = "") -> JSONResponse:
    """One page of the playlist, as rows of the Loose Tracks table; it goes on to the song of the file `through`."""
    def work(connection: Any, account: int, library: int) -> dict[str, object]:
        saved = _own_list(connection, account, library, PLAYLIST, playlist_ref)
        if not after:
            playlist_import.relink(connection, saved["id"], library)
        reached = _songs(connection, library, [through]) if through else []
        songs, following = saved_lists.read_songs(connection, saved, after=after, through=next(iter(reached), None))
        # `song_id`: on its way out a row's `track_id` becomes its file's reference.
        rows = [{**song, "song_id": song["track_id"], "tag_artist": song["artist"], "genre": "", "exception_type": "",
                 "year_label": str(song["year"] or "Unknown")} for song in songs]
        # The key names the row type: the reader's own plays, ratings and loves are laid over these rows.
        return _project_album_payload_for_request(request, {
            "list": _shown(saved), "library_non_album_tracks": rows, "after": following,
            **({} if after else {"duration_seconds": saved["playing_seconds"]})})

    return await _answer(request, work)


@router.get("/album-tops")
async def album_tops(request: Request) -> JSONResponse:
    return await _lists(request, ALBUM_TOP)


@router.post("/album-tops")
async def album_top_create(request: Request) -> JSONResponse:
    return await _create(request, ALBUM_TOP)


@router.patch("/album-tops/{album_top_ref}")
async def album_top_edit(request: Request, album_top_ref: str) -> JSONResponse:
    return await _edit(request, ALBUM_TOP, album_top_ref)


@router.delete("/album-tops/{album_top_ref}")
async def album_top_delete(request: Request, album_top_ref: str) -> JSONResponse:
    return await _change(request, ALBUM_TOP, album_top_ref, saved_lists.delete_list)


@router.get("/album-tops/{album_top_ref}/albums")
async def album_top_albums(request: Request, album_top_ref: str, newer: bool = False) -> JSONResponse:
    """Every album of the top by name, for editing it and for arranging it by hand. `newer` asks also for its artists'
    newer albums, which the Edit window adds when loading new albums is turned on."""
    def work(connection: Any, account: int, library: int) -> dict[str, object]:
        saved = _own_list(connection, account, library, ALBUM_TOP, album_top_ref)
        return {"albums": saved_lists.read_albums(connection, saved),
                **({"newer": album_top_updates.newer_albums(connection, saved)} if newer else {})}

    return await _answer(request, work)


@router.post("/album-tops/{album_top_ref}/items")
async def album_top_items_add(request: Request, album_top_ref: str) -> JSONResponse:
    return await _change_items(request, ALBUM_TOP, album_top_ref, saved_lists.add_songs)


@router.delete("/album-tops/{album_top_ref}/items")
async def album_top_items_remove(request: Request, album_top_ref: str) -> JSONResponse:
    return await _change_items(request, ALBUM_TOP, album_top_ref, saved_lists.remove_songs)


@router.get("/library/list-search")
async def list_search(request: Request, q: str = "", kind: str = PLAYLIST) -> JSONResponse:
    """Library songs, or albums for an Album Top, to add to a list."""
    return await _answer(request, lambda connection, _account, library: {
        "found": saved_lists.search_library(connection, library, q, kind)})


@router.post("/utilities/imports/local-playlists/analyze")
async def playlist_file_read(request: Request, filename: str = "") -> Response:
    """Reads a playlist file (the request's body) for its preview, telling how far it is. Nothing is added before it
    is imported."""
    data, too_large = await _read_limited_body(request, max_bytes=MAX_PLAYLIST_BYTES)
    if too_large:
        return JSONResponse({"ok": False, "error": f"This playlist is larger than {MAX_PLAYLIST_BYTES >> 20} MB."},
                            status_code=413)
    run = await _own_work(request, lambda connection, account, library, progress: {
        "preview": playlist_import.preview(connection, account, library, filename, data, progress)})
    return StreamingResponse(_progress_lines(run), media_type="application/x-ndjson")


@router.get("/utilities/imports/local-playlists/entries")
async def playlist_file_entries(request: Request, ref: str = "", kind: str = PLAYLIST) -> JSONResponse:
    """What a read file would import, for its preview."""
    return await _answer(request, lambda connection, account, library: dict(zip(
        ("entries", "others"), playlist_import.read_import(connection, account, library, ref, kind))))


@router.post("/utilities/imports/local-playlists/import")
async def playlist_file_import(request: Request) -> JSONResponse:
    """Makes the list; `added` and `dropped` are the changes its owner made to it in the preview, songs or albums."""
    body = await _body(request)
    kind = body.get("kind")
    if kind not in saved_lists.KINDS:
        return JSONResponse({"ok": False, "error": "Choose Playlist or Album Top."}, status_code=400)

    def work(connection: Any, account: int, library: int) -> dict[str, object]:
        added, dropped = (_ids(body, name) if kind == PLAYLIST else
                          saved_lists.songs_of_albums(connection, library, _ids(body, name)) for name in ("added", "dropped"))
        return {"kind": kind, "list": _shown(saved_lists.finish_import(
            connection, account, library, body.get("ref"), kind, body.get("title"),
            _top_settings({name: body[name] for name in ("order", "album_ids") if name in body}),
            added=added, dropped=dropped))}

    return await _answer(request, work)
