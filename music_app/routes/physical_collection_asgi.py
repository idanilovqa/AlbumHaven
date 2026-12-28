"""The signed-in user's physical collection and want list. The account always comes from the session."""
from __future__ import annotations

from datetime import datetime
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from music_app.routes.auth_asgi import _policy_config
from music_app.routes.bounded_json import JSONBodyTooLarge, read_bounded_body, read_bounded_json_object
from music_app.routes.discogs_account_asgi import send_waiting_later
from music_app.services.physical_collection_discogs import DiscogsUnavailable, album_match_key, shared_discogs_editions
from music_app.services.physical_collection_postgres import (
    MEDIA_CONDITIONS, MOST_ALBUM_KEYS, SLEEVE_CONDITIONS, AlreadyOwned, FolderExists, PostgresPhysicalCollection,
)
from music_app.services.record_photo import MOST_PHOTO_BYTES, PhotoReadingUnavailable, PhotoUnreadable, RecordPhotoReader

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store, max-age=0"}


def _answer(payload: dict[str, object], status: int = 200, background=None) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=_NO_STORE, background=background)


def _error(code: str, status: int) -> JSONResponse:
    return _answer({"error": code}, status)


def _repository(request: Request):
    return getattr(request.app.state, "physical_collection_repository", None) or PostgresPhysicalCollection(_policy_config(request))


def _discogs(request: Request):
    return getattr(request.app.state, "physical_collection_discogs", None) or shared_discogs_editions()


def _number(value: object) -> int | None:
    text = str(value if value is not None else "").strip()
    return int(text) if text.isdigit() and 0 < int(text) < 2**62 else None


def _folder(value: object) -> int | None:
    """A folder choice: 0 is no folder, None is not given. Anything else unreadable is None too."""
    if type(value) is bool:
        return None
    text = str(value if value is not None else "").strip()
    return int(text) if text.isdigit() and int(text) < 2**62 else None


def _cursor(value: object) -> tuple[str, int] | None:
    time_text, _, id_text = str(value or "").partition("|")
    number = _number(id_text)
    try:
        datetime.fromisoformat(time_text)
    except ValueError:
        return None
    return (time_text, number) if number else None


async def _body(request: Request, max_bytes: int = 16_384) -> dict | JSONResponse:
    try:
        payload = await read_bounded_json_object(request, max_bytes=max_bytes)
    except JSONBodyTooLarge:
        return _error("payload_too_large", 413)
    return payload if isinstance(payload, dict) else _error("invalid_request", 400)


@router.get("/api/physical-collection")
async def physical_collection_page(request: Request) -> JSONResponse:
    actor, repository, query = request.state.current_actor, _repository(request), request.query_params
    owner = actor.account_id
    try:
        if query.get("member"):
            owner = _number(query.get("member"))
            members = await run_in_threadpool(repository.members, account_id=actor.account_id, library_id=actor.current_library_id)
            if owner not in {member["account_id"] for member in members}:
                return _error("member_not_found", 404)
        page = await run_in_threadpool(
            repository.load_page, owner_account_id=owner, wants=query.get("list") == "wants", own=owner == actor.account_id,
            library_id=actor.current_library_id, search=query.get("q") or "", cursor=_cursor(query.get("cursor")),
            folder=_folder(query.get("folder")))
        # The folder list comes with a list's first page; later pages do not repeat it.
        folders = None if query.get("cursor") else await run_in_threadpool(repository.folders, owner_account_id=owner)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({**page, "own": owner == actor.account_id, **({} if folders is None else {"folders": folders})})


async def _folder_name(request: Request) -> str | JSONResponse:
    payload = await _body(request)
    if isinstance(payload, JSONResponse):
        return payload
    name = " ".join(payload.get("name").split()) if isinstance(payload.get("name"), str) else ""
    if set(payload) != {"name"} or not name or len(name) > 100 or name.casefold() in {"all", "uncategorized"}:
        return _error("invalid_request", 400)
    return name


@router.post("/api/physical-collection/folders")
async def add_physical_folder(request: Request) -> JSONResponse:
    name = await _folder_name(request)
    if isinstance(name, JSONResponse):
        return name
    try:
        folder_id = await run_in_threadpool(_repository(request).create_folder, account_id=request.state.current_actor.account_id, name=name)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"id": folder_id, "name": name}, 201)


@router.patch("/api/physical-collection/folders/{folder_id}")
async def rename_physical_folder(request: Request, folder_id: str) -> JSONResponse:
    number, name = _number(folder_id), await _folder_name(request)
    if isinstance(name, JSONResponse):
        return name
    if number is None:
        return _error("invalid_request", 400)
    try:
        found = await run_in_threadpool(
            _repository(request).rename_folder, account_id=request.state.current_actor.account_id, folder_id=number, name=name)
    except FolderExists:
        return _error("folder_exists", 409)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"id": number, "name": name}, background=send_waiting_later(request)) if found else _error("folder_not_found", 404)


@router.delete("/api/physical-collection/folders/{folder_id}")
async def delete_physical_folder(request: Request, folder_id: str) -> JSONResponse:
    """The folder goes; its records stay in the collection, in no folder."""
    number = _number(folder_id)
    if number is None:
        return _error("invalid_request", 400)
    try:
        found = await run_in_threadpool(_repository(request).delete_folder, account_id=request.state.current_actor.account_id, folder_id=number)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"id": number}, background=send_waiting_later(request)) if found else _error("folder_not_found", 404)


@router.get("/api/physical-collection/members")
async def physical_collection_members(request: Request) -> JSONResponse:
    actor = request.state.current_actor
    try:
        members = await run_in_threadpool(_repository(request).members, account_id=actor.account_id, library_id=actor.current_library_id)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"members": members})


async def _with_marks(request: Request, editions: list[dict[str, object]], choices: dict[str, object] | None = None) -> JSONResponse:
    marks = await run_in_threadpool(
        _repository(request).marks, account_id=request.state.current_actor.account_id, release_ids=[row["release_id"] for row in editions])
    owned, wanted = set(marks["owned"]), set(marks["wanted"])
    marked = [{**row, "owned": row["release_id"] in owned, "wanted": row["release_id"] in wanted} for row in editions]
    return _answer({"editions": marked} if choices is None else {"editions": marked, "choices": choices})


def _filters(request: Request) -> dict[str, str]:
    query = request.query_params
    return {"format": query.get("format") or "", "country": query.get("country") or "", "year": query.get("year") or ""}


@router.get("/api/physical-collection/editions/search")
async def physical_collection_search(request: Request) -> JSONResponse:
    try:
        editions = await run_in_threadpool(lambda: _discogs(request).search(request.query_params.get("q") or "", **_filters(request)))
        return await _with_marks(request, editions)
    except DiscogsUnavailable as error:
        return _error(f"discogs_{error}", 503)
    except Exception:
        return _error("physical_collection_unavailable", 503)


@router.get("/api/physical-collection/editions/for-album")
async def physical_collection_album_editions(request: Request) -> JSONResponse:
    artist, title = ((request.query_params.get(name) or "").strip() for name in ("artist", "title"))
    if not title or len(artist) > 300 or len(title) > 300:
        return _error("invalid_request", 400)
    try:
        found = await run_in_threadpool(lambda: _discogs(request).album_editions(artist, title, **_filters(request)))
        # The editions of this album the user already has lead the list, whatever the filters and Discogs' page hold.
        owned = await run_in_threadpool(
            _repository(request).owned_editions, account_id=request.state.current_actor.account_id, match_key=album_match_key(artist, title))
        first = {row["release_id"] for row in owned}
        return await _with_marks(request, owned + [row for row in found["editions"] if row["release_id"] not in first], found["choices"])
    except DiscogsUnavailable as error:
        return _error(f"discogs_{error}", 503)
    except Exception:
        return _error("physical_collection_unavailable", 503)


async def _edition_to_store(request: Request, release_id: int) -> dict[str, object] | None:
    """An edition's facts from Discogs. When Discogs cannot answer, facts stored by an earlier add are enough."""
    try:
        return await run_in_threadpool(_discogs(request).release, release_id)
    except DiscogsUnavailable:
        if await run_in_threadpool(_repository(request).stored_edition, release_id):
            return None
        raise


@router.post("/api/physical-collection/copies")
async def add_physical_copy(request: Request) -> JSONResponse:
    payload = await _body(request)
    if isinstance(payload, JSONResponse):
        return payload
    release_id = _number(payload.get("release_id"))
    folder = _folder(payload["folder"]) if "folder" in payload else 0
    if (release_id is None or not set(payload) <= {"release_id", "second_copy", "folder"} or type(payload.get("second_copy", False)) is not bool
            or folder is None):
        return _error("invalid_request", 400)
    try:
        edition = await _edition_to_store(request, release_id)
        copy = await run_in_threadpool(
            _repository(request).add_copy, account_id=request.state.current_actor.account_id, release_id=release_id,
            edition=edition, second_copy=payload.get("second_copy", False), folder_id=folder or None)
    except AlreadyOwned:
        return _error("already_owned", 409)
    except DiscogsUnavailable as error:
        return _error(f"discogs_{error}", 503)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer(copy, 201, send_waiting_later(request))


@router.patch("/api/physical-collection/copies/{copy_id}")
async def update_physical_copy(request: Request, copy_id: str) -> JSONResponse:
    payload = await _body(request)
    if isinstance(payload, JSONResponse):
        return payload
    number, media, sleeve, notes = _number(copy_id), payload.get("media"), payload.get("sleeve"), payload.get("notes")
    folder = _folder(payload["folder"]) if "folder" in payload else None
    rating = payload.get("rating")
    if (number is None or set(payload) - {"folder", "rating"} != {"media", "sleeve", "notes"} or media not in MEDIA_CONDITIONS
            or ("folder" in payload and folder is None) or ("rating" in payload and (type(rating) is not int or not 0 <= rating <= 5))
            or sleeve not in SLEEVE_CONDITIONS or not isinstance(notes, str) or len(notes) > 2000):
        return _error("invalid_request", 400)
    try:
        found = await run_in_threadpool(
            _repository(request).update_copy, account_id=request.state.current_actor.account_id, copy_id=number,
            media=media, sleeve=sleeve, notes=notes.strip(), folder=folder, rating=rating)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"copy_id": number}, background=send_waiting_later(request)) if found else _error("copy_not_found", 404)


@router.delete("/api/physical-collection/copies/{copy_id}")
async def remove_physical_copy(request: Request, copy_id: str) -> JSONResponse:
    number = _number(copy_id)
    if number is None:
        return _error("invalid_request", 400)
    try:
        found = await run_in_threadpool(_repository(request).remove_copy, account_id=request.state.current_actor.account_id, copy_id=number)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"copy_id": number}, background=send_waiting_later(request)) if found else _error("copy_not_found", 404)


@router.put("/api/physical-collection/copies/{copy_id}/edition")
async def replace_physical_edition(request: Request, copy_id: str) -> JSONResponse:
    """Another edition takes the place of a copy, which keeps its grades, rating, notes and folder."""
    payload = await _body(request)
    if isinstance(payload, JSONResponse):
        return payload
    number, release_id = _number(copy_id), _number(payload.get("release_id"))
    if number is None or release_id is None or set(payload) != {"release_id"}:
        return _error("invalid_request", 400)
    try:
        edition = await _edition_to_store(request, release_id)
        new_id = await run_in_threadpool(
            _repository(request).replace_edition, account_id=request.state.current_actor.account_id, copy_id=number, release_id=release_id, edition=edition)
    except DiscogsUnavailable as error:
        return _error(f"discogs_{error}", 503)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"copy_id": new_id, "release_id": release_id}, background=send_waiting_later(request)) if new_id else _error("copy_not_found", 404)


def _photo_reader(request: Request):
    return getattr(request.app.state, "record_photo_reader", None) or RecordPhotoReader(_policy_config(request))


def _photo_reading_available(request: Request) -> bool:
    try:
        return _photo_reader(request).available()
    except Exception:
        return False  # Typing and barcodes work without it.


@router.get("/api/physical-collection/scans")
async def physical_scans(request: Request) -> JSONResponse:
    try:
        scans = await run_in_threadpool(_repository(request).scans, account_id=request.state.current_actor.account_id)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"scans": scans, "reads_photos": await run_in_threadpool(_photo_reading_available, request)})


async def _save_scan(request: Request, kind: str, query: str, search) -> JSONResponse:
    """The scan is kept even when Discogs does not answer; it can be searched again from the list."""
    try:
        editions = await run_in_threadpool(search)
    except DiscogsUnavailable:
        editions = None
    scan = await run_in_threadpool(
        _repository(request).save_scan, account_id=request.state.current_actor.account_id, kind=kind, query=query, editions=editions)
    return _answer({"scan": scan}, 201)


@router.post("/api/physical-collection/scans")
async def add_physical_scan(request: Request) -> JSONResponse:
    """A scanned barcode, or the text of an entry Discogs did not answer for."""
    payload = await _body(request)
    if isinstance(payload, JSONResponse):
        return payload
    text = " ".join(payload["text"].split()) if set(payload) == {"text"} and isinstance(payload["text"], str) else ""
    if not text or len(text) > 200:
        return _error("invalid_request", 400)
    try:
        return await _save_scan(request, "barcode" if re.fullmatch(r"\d{8,14}", text) else "photo", text, lambda: _discogs(request).search(text))
    except Exception:
        return _error("physical_collection_unavailable", 503)


@router.post("/api/physical-collection/scans/photo")
async def read_physical_photo(request: Request) -> JSONResponse:
    """The user's own photo of a record without a readable barcode. It is read and dropped, never stored."""
    if request.headers.get("content-type", "").partition(";")[0].strip() != "image/jpeg":
        return _error("invalid_request", 400)
    try:
        photo = await read_bounded_body(request, max_bytes=MOST_PHOTO_BYTES)
    except JSONBodyTooLarge:
        return _error("payload_too_large", 413)
    if not photo:
        return _error("invalid_request", 400)
    try:
        facts = await run_in_threadpool(_photo_reader(request).read, photo)
        text = facts["barcode"] or " ".join(facts[name] for name in ("artist", "title", "label", "catalog_number") if facts[name])[:200].strip()
        return await _save_scan(request, "photo", text, lambda: _discogs(request).search_printed(facts))
    except PhotoUnreadable:
        return _error("photo_unreadable", 422)
    except PhotoReadingUnavailable:
        return _error("photo_reading_unavailable", 503)
    except Exception:
        return _error("physical_collection_unavailable", 503)


@router.delete("/api/physical-collection/scans/{scan_id}")
async def remove_physical_scan(request: Request, scan_id: str) -> JSONResponse:
    number = _number(scan_id)
    if number is None:
        return _error("invalid_request", 400)
    try:
        found = await run_in_threadpool(_repository(request).remove_scan, account_id=request.state.current_actor.account_id, scan_id=number)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"scan_id": number}) if found else _error("scan_not_found", 404)


@router.put("/api/physical-collection/wants/{release_id}")
async def add_physical_want(request: Request, release_id: str) -> JSONResponse:
    number = _number(release_id)
    if number is None:
        return _error("invalid_request", 400)
    try:
        edition = await _edition_to_store(request, number)
        await run_in_threadpool(_repository(request).add_want, account_id=request.state.current_actor.account_id, release_id=number, edition=edition)
    except DiscogsUnavailable as error:
        return _error(f"discogs_{error}", 503)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"release_id": number}, background=send_waiting_later(request))


@router.delete("/api/physical-collection/wants/{release_id}")
async def remove_physical_want(request: Request, release_id: str) -> JSONResponse:
    number = _number(release_id)
    if number is None:
        return _error("invalid_request", 400)
    try:
        await run_in_threadpool(_repository(request).remove_want, account_id=request.state.current_actor.account_id, release_id=number)
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"release_id": number}, background=send_waiting_later(request))


def _album(value: object) -> tuple[str, str] | None:
    if not isinstance(value, dict) or set(value) != {"key", "artist", "title"} or not all(isinstance(part, str) and len(part) <= 600 for part in value.values()):
        return None
    return value["key"], album_match_key(value["artist"], value["title"])


@router.post("/api/physical-collection/owned-albums")
async def physical_collection_owned_albums(request: Request) -> JSONResponse:
    """Which of the albums on screen have an owned edition. The page names each album; no library read is needed."""
    payload = await _body(request, max_bytes=65_536)  # 100 albums, each a key, an artist and a title
    if isinstance(payload, JSONResponse):
        return payload
    albums = payload.get("albums")
    named = [_album(album) for album in albums] if set(payload) == {"albums"} and isinstance(albums, list) and len(albums) <= MOST_ALBUM_KEYS else [None]
    if None in named:
        return _error("invalid_request", 400)
    try:
        owned = await run_in_threadpool(
            _repository(request).owned_match_keys, account_id=request.state.current_actor.account_id, match_keys=[match_key for _key, match_key in named])
    except Exception:
        return _error("physical_collection_unavailable", 503)
    return _answer({"owned_album_keys": sorted({key for key, match_key in named if match_key in owned})})
