"""What the Recycle Bin helper (scripts/recycle_bin_helper.py) may ask of the app: the old files that wait, and to
say what became of one. Each route takes the helper's own key (recycle_bin_helper_key) and nothing else: a signed-in
session opens neither, and the key opens no other route. File paths are only in the answer's body, never in an
address, a log line or an error."""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from music_app.routes.musicbrainz_corrections_writer_asgi import file_writes_enabled
from music_app.services import old_files_waiting, replaced_files_postgres
from music_app.services.recycle_bin_helper_key import HEADER, library_for_key

router = APIRouter(prefix="/api/recycle-bin")
_NO_STORE = {"Cache-Control": "no-store"}
_LARGEST_STEP = 2 ** 63 - 1
# How long a question with nothing to answer is held for a file recorded meanwhile.
_HELD_SECONDS = 25.0


def _connection(config):
    from music_app.services.postgres_connections import leased_connection

    return leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))


def _library(connection, request: Request) -> int:
    library_id = library_for_key(connection, request.headers.get(HEADER))
    if library_id is None:
        raise HTTPException(401, "The Recycle Bin helper's key is needed.", headers=_NO_STORE)
    return library_id


@router.get("/files")
async def list_waiting_files(request: Request, after: int = 0, again: bool = False, wait: bool = False):
    """A few of the files waiting for the bin after step ``after``; ``again``: also the ones that were in use. With
    ``wait`` a question that finds none is held on the event loop, with no thread and no connection, until a file is
    recorded, for ``_HELD_SECONDS`` or until this server stops."""
    seen = old_files_waiting.recorded()
    found = await run_in_threadpool(_look, request, after, again)
    if found["files"] or found["next_after"] is not None or not wait:
        return JSONResponse(found, headers=_NO_STORE)

    async def held():
        # The answer has begun: a held question is not a request in progress that background work steps aside for.
        answer, known, until = found, seen, time.monotonic() + _HELD_SECONDS
        while not answer["files"] and await old_files_waiting.wait_for_more(known, until - time.monotonic()):
            known = old_files_waiting.recorded()
            answer = await run_in_threadpool(_look, request, after, again)
        yield json.dumps(answer)

    return StreamingResponse(held(), media_type="application/json", headers=_NO_STORE)


def _look(request: Request, after: int, again: bool) -> dict[str, object]:
    config = request.app.state.config
    with _connection(config) as connection:
        library_id = _library(connection, request)
        if not 0 <= after <= _LARGEST_STEP:
            raise HTTPException(400, "Invalid request.", headers=_NO_STORE)
        may_write = file_writes_enabled(config)
        if may_write and replaced_files_postgres.cannot_be_handed(config) is None:
            old_files_waiting.note_helper()
        found = replaced_files_postgres.page(connection, config, library_id, may_write=may_write, after=after,
                                             again=again)
    return {"files": found["files"], "next_after": found["next_after"]}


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
