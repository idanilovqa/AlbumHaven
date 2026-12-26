"""What the Recycle Bin helper (scripts/recycle_bin_helper.py) may ask of the app: the old files that wait, and to
say what became of one. Each route takes the helper's own key (recycle_bin_helper_key) and nothing else: a signed-in
session opens neither, and the key opens no other route. File paths are only in the answer's body, never in an
address, a log line or an error."""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from music_app.routes.musicbrainz_corrections_writer_asgi import file_writes_enabled
from music_app.services import replaced_files_postgres
from music_app.services.recycle_bin_helper_key import HEADER, library_for_key

router = APIRouter(prefix="/api/recycle-bin")
_NO_STORE = {"Cache-Control": "no-store"}
_LARGEST_STEP = 2 ** 63 - 1


def _connection(config):
    from music_app.services.postgres_connections import leased_connection

    return leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))


def _library(connection, request: Request) -> int:
    library_id = library_for_key(connection, request.headers.get(HEADER))
    if library_id is None:
        raise HTTPException(401, "The Recycle Bin helper's key is needed.", headers=_NO_STORE)
    return library_id


@router.get("/files")
def list_waiting_files(request: Request, after: int = 0, again: bool = False):
    """A few of the files waiting for the bin after step ``after``; ``again``: also the ones that were in use. None
    while this server may not change files: a copy of a library names files that are not its own."""
    from music_app.services.library_roots import get_library_roots

    config = request.app.state.config
    with _connection(config) as connection:
        library_id = _library(connection, request)
        if not 0 <= after <= _LARGEST_STEP:
            raise HTTPException(400, "Invalid request.", headers=_NO_STORE)
        if not file_writes_enabled(config) or replaced_files_postgres.cannot_be_handed(config) is not None:
            return JSONResponse({"files": [], "next_after": None}, headers=_NO_STORE)
        found = replaced_files_postgres.waiting(connection, library_id, get_library_roots(dict(config)), after=after,
                                                again=again, config=config)
    files = [{**file, "object_id": None if file["object_id"] is None else int(file["object_id"])}
             for file in found["files"]]
    return JSONResponse({"files": files, "next_after": found["next_after"]}, headers=_NO_STORE)


@router.post("/results")
def report_result(request: Request, body: object = Body()):
    """What became of one file ({step_id, path, state, reason}); 409 when it does not fit what the app sees."""
    with _connection(request.app.state.config) as connection:
        library_id = _library(connection, request)
        if not isinstance(body, dict) or set(body) != {"step_id", "path", "state", "reason"} \
                or type(body["step_id"]) is not int or not 0 < body["step_id"] <= _LARGEST_STEP \
                or not isinstance(body["path"], str) or not 0 < len(body["path"]) <= 32768 or "\x00" in body["path"] \
                or not isinstance(body["state"], str) or not isinstance(body["reason"], (str, type(None))):
            raise HTTPException(400, "Invalid request.", headers=_NO_STORE)
        try:
            replaced_files_postgres.report(connection, library_id, body["step_id"], body["path"], body["state"],
                                           body["reason"])
        except replaced_files_postgres.ReportRefused as refused:
            raise HTTPException(409, f"Not recorded: {refused}.", headers=_NO_STORE) from None
    return JSONResponse({"recorded": True}, headers=_NO_STORE)
