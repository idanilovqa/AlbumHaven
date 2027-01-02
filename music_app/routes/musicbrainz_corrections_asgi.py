"""MusicBrainz data corrections in Problematic Files and the Edits Queue (Delivery 2, S4).

Owner-only, like every MusicBrainz action.
Problematic Files labels an album "Data Correction Needed" and shows its changes; Settings →
Edits Queue lists the automatic ones ("Applied automatically", Undo) and those waiting for
approval, decided row by row, as a selection or all at once. Write to files hands the applied and approved rows
to the corrections writer (musicbrainz_corrections_writer_asgi), which writes only with its switch on.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from collections.abc import Mapping

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from music_app.routes.musicbrainz_enrichment_asgi import (
    _is_current_library_owner,
    _problematic_album_key,
    _request_object,
    _require_current_library_owner,
)
from music_app.routes.musicbrainz_correction_decisions_asgi import decision_runner
from music_app.routes.musicbrainz_corrections_writer_asgi import WRITES_OFF, corrections_writer, file_writes_enabled
from music_app.services.edits_queue_states import queue_filter
from music_app.services.musicbrainz_corrections import (
    DATA_CORRECTION_LABEL,
    ROW_ACTIONS,
    SECTIONS,
    build_musicbrainz_correction_service,
)
from music_app.services.musicbrainz_correction_kinds import SOUND_FIELD
from music_app.services.musicbrainz_corrections_search import QUERY_MAX_LENGTH, search_patterns
from music_app.services.musicbrainz_history_undo import NOT_RECORDED, HistoryUndo, parse_ref
from music_app.services.musicbrainz_write_runs import MusicBrainzWriteRuns, run_of
from music_app.services.musicbrainz_loose_track_edits import KEY_PREFIX as LOOSE_KEY_PREFIX
from music_app.services.musicbrainz_file_conversion import CONVERT_FIELD
from music_app.services.musicbrainz_corrections_write import BONUS_DISC_FIELD
from music_app.services.musicbrainz_one_file import CUE_FIELD, CUE_REPLACE_FIELD, SPLIT_FIELD
from music_app.services.musicbrainz_release_folders import FolderRefused, resolve_parent_folder
from music_app.services.move_planner import safe_path_name
from music_app.services.policy_asgi import allowed_actions_for_request
from music_app.services.sound_lookups import wake_sound_lookup_worker

router = APIRouter(prefix="/api/musicbrainz/corrections")

_UNAVAILABLE = "MusicBrainz corrections are unavailable."
_PAGE_LIMIT = 200
_ROW_FIELDS = ("field", "label", "disc_number", "track_number", "current_value", "proposed_value", "kind", "mode",
               "state", "source")
# An Edits Queue row also names its track; a found track's folder row, its track and the folder the user named.
_QUEUE_ROW_FIELDS = (*_ROW_FIELDS, "track_title", "local_track_id", "move_parent", "move_folder", "move_folder_custom")
# Only on a finished split or conversion: the format it made and what became of its old files.
_FINISHED_ROW_FIELDS = ("made", "old_file")
# Only on some rows: a change stored since the queue was read; one change of the album artist and its tracks' artists;
# why its last write left it as it was; the folder an album's outside files leave, and the path of the one they move to;
# what the songs' sound found: "sound" is an album's release and how many songs are on it, "found_by" a loose track's.
# "undo_ref": the write that wrote it, for its Undo; "shown": the app shows the change while it waits; "held": it waits
# because its write was taken back; "to_write": Write to files writes it next; "shown_only": it never does.
# "by_hand": an album title typed and kept against the match, which only an approval applies.
_OPTIONAL_ROW_FIELDS = (*_FINISHED_ROW_FIELDS, "undo_ref", "shown", "held", "to_write", "shown_only", "by_hand", "late", "artists_joined", "reason", "move_from", "move_home", "sound", "found_by")
# A picked row is named by its change; a decision names at most a page of them.
_PICKED_TEXT = ("album_key", "field", "current_value", "proposed_value")
_PICKED_NUMBERS = ("disc_number", "track_number")
_PICKED_LIMIT = 500
# A decision names at most this many kinds whose changes the page has not read to their end.
_RESTS_LIMIT = 100
_NOT_READY = "The changes are still being counted by state. Try again in a moment."
_REVIEW = "library.metadata_matches.review"
_MOVE = "library.files.move"
_WRITE_FILES = "library.files.edit_tags"


@router.get("")
async def get_album_correction(album_key: str, request: Request):
    """One album's full correction, compared now, for its Problematic Files detail."""
    await _require_current_library_owner(request)
    if not 0 < len(album_key.strip()) <= 1024:
        raise HTTPException(400, "Invalid data correction request.")
    album = await _call(request, "get_correction", album_key=album_key)
    if not isinstance(album, Mapping):
        raise HTTPException(404, "This album has no data correction.")
    return {"correction": _correction_payload(album)}


@router.get("/albums")
async def list_correction_albums(request: Request, offset: int = 0, limit: int = 100, after: str = "", query: str = ""):
    """A page of Problematic Files rows for albums needing a correction, in title order,
    for the "Data Correction Needed" filter: read by key after the previous page's ``next_after``; ``offset``
    counts the rows before it. With a ``query``, only the albums whose title,
    artist (the tags' or those the app shows) or year holds it, in any case."""
    await _require_current_library_owner(request)
    cursor = _page_cursor(after) if after else None
    holding = query.strip()
    if offset < 0 or not 1 <= limit <= _PAGE_LIMIT or (after and cursor is None) \
            or len(holding) > QUERY_MAX_LENGTH or "\x00" in holding:
        raise HTTPException(400, "Invalid page.")
    result = await _call(request, "list_correction_summaries", offset=offset, limit=limit,
                         **({"after": cursor} if cursor else {}), **({"holding": holding} if holding else {}))
    if not isinstance(result, Mapping):
        raise _unavailable()
    items = [_problematic_correction_item(row) for row in result.get("items") or () if isinstance(row, Mapping)]
    # A search and a page after the first say themselves whether more follow, and such a page names no total.
    total = int(result.get("total") or 0)
    more = bool(items) and (result["more"] is True if "more" in result else offset + len(items) < total)
    return {"items": items, **({"total": total} if "total" in result else {}),
            "next_offset": offset + len(items) if more else None,
            **({"next_after": _cursor_text(result["last"])} if more and result.get("last") else {})}


def _filtered(states: object, left: object, kinds: object) -> dict[str, object]:
    """The filter a request names, each part comma-separated or a list, as the service's ``wanted``: the stored states
    of the chosen choices, those of them listed also after they left the queue (``left``), and kinds. Empty with none."""
    parts = [[name for name in value.split(",") if name] if isinstance(value, str) and len(value) <= 4096 else value
             for value in (states, left, kinds)]
    if not all(isinstance(part, list) and len(part) <= _RESTS_LIMIT and all(
            isinstance(name, str) and 0 < len(name) <= 100 and "\x00" not in name for name in part) for part in parts):
        raise HTTPException(400, "Invalid filter.")
    try:
        return {"wanted": queue_filter(*parts)} if any(parts) else {}
    except ValueError:
        raise HTTPException(400, "Invalid filter.") from None


@router.get("/edits/filter")
async def get_edits_queue_filter(request: Request):
    """The Edits Queue's filter: its choices of state, each with the stored states it holds, and how many changes stand
    in each stored state and kind (``left_rows``: that left the queue and are still to be written). No counts until
    ``ready``."""
    await _require_current_library_owner(request)
    found = await _call(request, "queue_filter_counts")
    return {"ready": found["ready"] is True, "choices": found["choices"],
            "counts": [{field: row[field] for field in ("state", "kind", "rows", "left_rows")} for row in found["counts"]]}


@router.get("/edits")
async def get_edits_queue(request: Request, section: str = "applied", collapsed: str = "", query: str = "",
                          states: str = "", left: str = "", kinds: str = ""):
    """The Edits Queue's Data Correction tab in one read: each kind with its album and row counts, and the
    first page of each kind not ``collapsed`` (comma-separated kinds; those load when opened). With a ``query``
    (the search box), only the changes it finds, every one of them in this read whatever is ``collapsed``, and
    ``partial`` when it found more than it reads. With ``states`` or ``kinds`` (_filtered; the one-page queue
    only), of all that only the filter's changes."""
    await _require_current_library_owner(request)
    hidden = frozenset(kind for kind in collapsed.split(",") if kind) if len(collapsed) <= 1024 else None
    if (section not in SECTIONS and section != "all") or hidden is None or not _is_query(query):
        raise HTTPException(400, "Invalid Edits Queue section.")
    searched = {"query": query} if query.strip() else {}
    filtered = _filtered(states, left, kinds)
    if filtered and section != "all":
        raise HTTPException(400, "Invalid filter.")
    if section == "all":  # The one-page Edits Queue: both sections, waiting for approval first.
        result = await _call(request, "edits_queue_sections", collapsed=hidden, **searched, **filtered)
        if result is None:
            raise HTTPException(409, _NOT_READY)
        body = {"sections": {name: _queue_section(part) for name, part in (result.get("sections") or {}).items()}}
    else:
        result = await _call(request, "edits_queue", section=section, collapsed=hidden, **searched)
        body = _queue_section(result)
    settings = result.get("settings") or {}
    return {"section": section, **body, **({"partial": result.get("partial") is True} if searched else {}),
            "write_count": int(result.get("write_count") or 0),
            "settings": {"auto_submit_bulks": settings.get("auto_submit_bulks") is True,
                         "next_run_at": settings.get("next_run_at")},
            "flat_ready": result.get("flat_ready") is True, "states_ready": result.get("states_ready") is True,
            "choices": result.get("choices") or [],
            "refreshing": _queue_progress(result.get("refreshing")), "deciding": result.get("deciding"),
            **({"seen": _seen_text(result["seen"])} if result.get("seen") else {}), **_write_state(request)}


def _is_query(query: str) -> bool:
    """Whether the search box could have sent it: within its length and word count, and no NUL."""
    if "\x00" in query:
        return False
    try:
        search_patterns(query)
    except ValueError:
        return False
    return True


def _queue_progress(value: object) -> dict[str, int] | None:
    """How far a refresh of every compared album is: its checked and total albums only."""
    if not isinstance(value, Mapping) or not value.get("total"):
        return None
    return {"checked": int(value.get("checked") or 0), "total": int(value["total"])}


def _queue_section(result: Mapping[str, object]) -> dict[str, object]:
    """A section's kinds with their counts, and the first pages read with them."""
    return {"kinds": [{**{field: row.get(field) for field in ("kind", "albums", "rows")},
                       **({"in_both": row["in_both"]} if row.get("in_both") else {})} for row in result.get("kinds") or ()],
            "pages": {kind: _queue_page(page) for kind, page in (result.get("pages") or {}).items()}}


def _write_state(request: Request) -> dict[str, object]:
    """Whether Write to files can write here, and its latest run (the button's progress and its card)."""
    writer = corrections_writer(request.app)
    return {"writes_enabled": writer is not None and file_writes_enabled(request.app.state.config),
            "write_run": writer.progress() if writer is not None else None}


@router.post("/write")
async def write_to_files(request: Request):
    """Write to files: every applied and approved row ({"all": true}) or the picked ones ({"rows"}), one album
    at a time in the background, as this owner. 202 with the run; refused while writing is off or a run goes."""
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    rows = _picked_rows(body.get("rows")) if isinstance(body, Mapping) and set(body) == {"rows"} else None
    if rows is None and not (isinstance(body, Mapping) and body == {"all": True}):
        raise HTTPException(400, "Invalid Write to files request.")
    writer = corrections_writer(request.app)
    if writer is None or not file_writes_enabled(request.app.state.config):
        raise HTTPException(409, WRITES_OFF)
    if rows is None:
        total = await _call(request, "write_count")
    else:
        total = len(rows)
    if not total:
        raise HTTPException(409, "Nothing is waiting to be written.")
    run = writer.start_run(actor_account_id=actor.account_id, rows=rows, total_rows=total)
    if run is None:
        raise HTTPException(409, "Files are already being written.")
    return JSONResponse({"run": run}, status_code=202)


@router.get("/write")
async def get_write_run(request: Request):
    await _require_current_library_owner(request)
    return _write_state(request)


@router.post("/write/{run_id}/dismiss")
async def dismiss_write_run(run_id: str, request: Request):
    await _require_current_library_owner(request)
    writer = corrections_writer(request.app)
    if writer is None or not writer.dismiss(run_id):
        raise HTTPException(404, "This run was not found or is still writing.")
    return {"dismissed": True}


@router.post("/notice/dismiss")
async def dismiss_matcher_notice(request: Request):
    """The matcher's notification card's delete button: it stays away until a refresh finds a new change waiting."""
    await _require_current_library_owner(request)
    return {"dismissed": bool(await _call(request, "dismiss_matcher_notice"))}


async def matcher_notice(request: Request) -> dict[str, object] | None:
    """The matcher's notification for the Notifications drawer, to someone who reviews corrections. None when
    there is none or it cannot be read: the drawer's other cards still load."""
    if not allowed_actions_for_request(request, (_REVIEW,)).allows(_REVIEW):
        return None
    try:
        notice = await run_in_threadpool(_service(request).matcher_notice)
    except Exception:
        _logger(request).warning("The MusicBrainz corrections notification could not be read.")
        return None
    return {"raised_at": notice["raised_at"].isoformat(), "albums": int(notice["albums"])} if notice else None


@router.get("/flat")
async def get_edits_queue_flat_page(request: Request, after: str = "", limit: int = 50, through: str = "",
                                    states: str = "", left: str = "", kinds: str = ""):
    """A page of the Flat view: every kind's changes of at most ``limit`` albums and loose tracks (ending at about 50
    rows) in the stored order, each album once per section and kind; ``after`` is the previous page's ``next_after``.
    Read through an album (``through``, its key), the page says whether it ``reached`` it. Read only while the queue
    says ``flat_ready``. With ``states`` or ``kinds``, only the filter's changes."""
    await _require_current_library_owner(request)
    cursor = _flat_cursor(after) if after else None
    if not 1 <= limit <= _PAGE_LIMIT or (after and cursor is None) \
            or (through and not (through.strip() and len(through) <= 1024 and "\x00" not in through)):
        raise HTTPException(400, "Invalid page.")
    filtered = _filtered(states, left, kinds)
    page = await _call(request, "edits_queue_flat_page", after=cursor, limit=limit, through=through or None, **filtered)
    after_page = page["next"]
    return {"albums": [{**shown, "section": album["section"]}
                       for album, shown in zip(page["albums"], _queue_page(page)["albums"], strict=True)],
            "next_after": _cursor_text((*after_page["place"], after_page["moved_at"].isoformat(), after_page["moved_key"]))
            if after_page else None, **({"reached": page["reached"] is True} if through else {})}


def _flat_cursor(after: str) -> dict[str, object] | None:
    """Where a Flat page ended (artist, title, key) and the last moved album it knew (when, key)."""
    try:
        value = json.loads(after) if len(after) <= 8192 else None
        artist, title, key, moved_at, moved_key = value if isinstance(value, list) else ()
        moment = datetime.fromisoformat(moved_at)
    except (TypeError, ValueError):
        return None
    texts = (artist, title, key, moved_key)
    if not all(isinstance(text, str) and "\x00" not in text for text in texts) or moment.tzinfo is None:
        return None
    return {"place": (artist, title, key), "moved_at": moment, "moved_key": moved_key}


@router.get("/edits/{kind}")
async def get_edits_queue_page(kind: str, request: Request, section: str = "applied", after: str = "",
                               limit: int = 50, through: str = "", seen: str = "",
                               states: str = "", left: str = "", kinds: str = ""):
    """A page of albums of one kind (at most ``limit``, ending at about 50 rows), each with its rows; ``after`` is
    the previous page's ``next_after``. Read through an album (``through``, its key: the queue opened at its row),
    the page says whether it ``reached`` it, so no read goes past it. With ``seen`` (the queue's own read), a change
    stored after that read is marked ``late``. With ``states`` or ``kinds``, only the filter's changes."""
    await _require_current_library_owner(request)
    cursor = _page_cursor(after) if after else None
    place = _seen_place(seen) if seen else None
    if section not in SECTIONS or not 1 <= limit <= _PAGE_LIMIT or (after and cursor is None) \
            or (seen and place is None) or (through and not (through.strip() and len(through) <= 1024 and "\x00" not in through)):
        raise HTTPException(400, "Invalid page.")
    filtered = _filtered(states, left, kinds)
    page = await _call(request, "edits_queue_page", section=section, kind=kind, after=cursor, limit=limit, **filtered,
                       **({"through": through} if through else {}), **({"seen": place} if place else {}))
    return {**_queue_page(page), **({"reached": page["reached"] is True} if through else {})}


def _queue_page(page: Mapping[str, object]) -> dict[str, object]:
    """A kind's page: its albums, each with its rows, and the cursor of the next page (None at the end)."""
    albums = list(page.get("albums") or ())
    return {"albums": [{**{field: album.get(field) for field in ("album_key", "album_title", "artist_name", "year",
                                                                  "cover_path", "source", "release_mbid",
                                                                  "discogs_release_id", "track_count",
                                                                  "folder_name", "sort_title")},
                        "rows": _queue_rows(album.get("rows"))} for album in albums],
            "next_after": _cursor_text((albums[-1]["sort_title"], albums[-1]["album_key"]))
            if page.get("more") and albums else None}


def _cursor_text(place: tuple[object, ...]) -> str:
    return json.dumps(list(place), ensure_ascii=False)


def _seen_text(seen: tuple[int, datetime]) -> str:
    return json.dumps([seen[0], seen[1].isoformat()])


def _seen_place(text: object) -> tuple[int, datetime] | None:
    """What a read of the queue saw last (_seen_text): the newest change's id, and when it was read."""
    try:
        row_id, read_at = json.loads(text) if isinstance(text, str) and len(text) <= 100 else (None, None)
        moment = datetime.fromisoformat(read_at)
    except (TypeError, ValueError):
        return None
    return (row_id, moment) if type(row_id) is int and 0 <= row_id < 2 ** 63 and moment.tzinfo else None


def _page_cursor(after: str) -> tuple[str, str] | None:
    try:
        value = json.loads(after) if len(after) <= 4096 else None
    except ValueError:
        return None
    if isinstance(value, list) and len(value) == 2 and all(isinstance(part, str) and "\x00" not in part for part in value):
        return value[0], value[1]
    return None


@router.post("/rows/{action}")
async def decide_rows(action: str, request: Request):
    """Approve, unapprove, undo or redo the picked rows of one Edits Queue section ({"section", "rows"}), remembered; or,
    but for a Redo, every change of the queue this action is for ({"all": true}, or of one section with "section"), or a
    selection's changes the page has not read ({"rests": [{"section", "kind", "after", "before", "changes"}], "seen"}: of
    each kind what follows its last page read, a page's ``next_after`` or null for all of it, and how many of the kind the
    page knows before that place that the action still decides, and how many after it;
    ``seen`` as the queue's read gave it, nothing newer is decided): 202 with the run that decides them in the background, refused while one goes. Both also with the ``filter`` the page is read by
    ({"states", "left", "kinds"}): only its changes."""
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    filtered = {}
    if isinstance(body, Mapping) and "filter" in body and ("all" in body or "rests" in body):
        named = body["filter"]
        if not isinstance(named, Mapping) or set(named) != {"states", "left", "kinds"}:
            raise HTTPException(400, "Invalid filter.")
        filtered = _filtered(named["states"], named["left"], named["kinds"])
        body = {key: value for key, value in body.items() if key != "filter"}
    if action in ROW_ACTIONS and isinstance(body, Mapping) and set(body) == {"rests", "seen"}:
        rests, seen = _selected_rests(body["rests"], ROW_ACTIONS[action][1]), _seen_place(body["seen"])
        if rests is None or seen is None:
            raise HTTPException(400, "Invalid data correction request.")
        return await _start_decision_run(request, action, None, actor.account_id, rests=rests, seen=seen, **filtered)
    section = body.get("section") if isinstance(body, Mapping) and isinstance(body.get("section"), str) else None
    # An album in one file approved from its dialog also names the format the dialog showed ("split_format"); the
    # service keeps it only for a file that is converted, and only as one of the allowed formats.
    picking = isinstance(body, Mapping) and set(body) in ({"section", "rows"}, {"section", "rows", "split_format"})
    rows = _picked_rows(body.get("rows")) if picking else None
    chosen = body.get("split_format") if picking and isinstance(body.get("split_format"), str) else None
    everything = isinstance(body, Mapping) and set(body) <= {"section", "all"} and body.get("all") is True
    named = section in ROW_ACTIONS[action][1] if action in ROW_ACTIONS else False
    if action not in ROW_ACTIONS or not (named or (everything and "section" not in body)) \
            or (rows is None and not everything) or (everything and action == "redo"):
        raise HTTPException(400, "Invalid data correction request.")
    if everything:
        return await _start_decision_run(request, action, section, actor.account_id, **filtered)
    # Approving a split (alone, from its dialog) moves files, and a CUE sheet writes one: only where that is allowed.
    if action == "approve" and any(row["field"] == SPLIT_FIELD for row in rows) \
            and not allowed_actions_for_request(request, (_MOVE,)).allows(_MOVE):
        raise HTTPException(403, "Splitting files is not allowed here.")
    # A folder row and a bonus disc move files when written.
    if action == "approve" and any(row["field"] in ("folder", BONUS_DISC_FIELD) for row in rows) \
            and not allowed_actions_for_request(request, (_MOVE,)).allows(_MOVE):
        raise HTTPException(403, "Moving files is not allowed here.")
    # A conversion replaces files with new ones, as a split does.
    if action == "approve" and any(row["field"] == CONVERT_FIELD for row in rows) \
            and not allowed_actions_for_request(request, (_MOVE,)).allows(_MOVE):
        raise HTTPException(403, "Converting files is not allowed here.")
    sheets = {str(row["album_key"]): None for row in rows if row["field"] in (CUE_FIELD, CUE_REPLACE_FIELD)}
    if action in ("approve", "redo") and sheets and not allowed_actions_for_request(request, (_WRITE_FILES,)).allows(_WRITE_FILES):
        raise HTTPException(403, "Writing files is not allowed here.")
    decided = await _call(request, "decide_rows", action=action, section=section, rows=rows,
                          actor_account_id=actor.account_id, split_format=chosen)
    # An undone loose track whose title was written is owed its old title: the writer's own task puts it back.
    writer = corrections_writer(request.app)
    if action == "undo" and decided and writer is not None and any(
            str(row["album_key"]).startswith(LOOSE_KEY_PREFIX) for row in rows):
        writer.request_loose_put_backs(actor_account_id=actor.account_id)
    if action == "redo" and decided and sheets and writer is not None:
        writer.retry_sheets(list(sheets))
    if action in ("approve", "redo") and decided and any(row["field"] == SOUND_FIELD for row in rows):
        wake_sound_lookup_worker(request.app)
    return {"decided": decided}


def _selected_rests(value: object, sections: Mapping[str, object]) -> list[dict[str, object]] | None:
    """The kinds a selection covers past their last page read, each once with that page's place; None when any is not
    one of ``sections``' kinds."""
    if not isinstance(value, list) or not 0 < len(value) <= _RESTS_LIMIT:
        return None
    rests = []
    for rest in value:
        if not isinstance(rest, Mapping) or set(rest) != {"section", "kind", "after", "before", "changes"}:
            return None
        section, kind, after = rest["section"], rest["kind"], rest["after"]
        place = _page_cursor(after) if isinstance(after, str) else None
        if not isinstance(section, str) or section not in sections or not isinstance(kind, str) \
                or not 0 < len(kind) <= 100 or "\x00" in kind or (after is not None and place is None) \
                or any(type(rest[count]) is not int or not 0 <= rest[count] < 2 ** 31 for count in ("before", "changes")):
            return None
        rests.append({**rest, "after": place})
    return rests if len({(rest["section"], rest["kind"]) for rest in rests}) == len(rests) else None


async def _start_decision_run(request: Request, action: str, section: str | None, account_id: int, **selected):
    runner = decision_runner(request.app)
    if runner is None:
        raise _unavailable()
    # Approve all where moving files is not allowed approves the rest and passes the changes that move files by.
    if action == "approve" and not allowed_actions_for_request(request, (_MOVE,)).allows(_MOVE):
        selected["may_move_files"] = False
    run = await _call(request, "start_decision_run", action=action, section=section, actor_account_id=account_id,
                      **selected)
    if run is None:
        going = await _call(request, "decision_run")
        if going and going["running"]:
            raise HTTPException(409, "The changes are already being approved or undone.")
        return {"run": None}
    runner.wake()
    return JSONResponse({"run": run}, status_code=202)


@router.get("/rows/run")
async def get_decision_run(request: Request):
    """How far the newest Approve all or Undo all is."""
    await _require_current_library_owner(request)
    return {"run": await _call(request, "decision_run")}


@router.get("/split-plan")
async def get_split_plan(album_key: str, request: Request, part: int = 0):
    """The files a split of the album's one file makes ({file_name, parts: [{name, length_seconds}]}), for its Split
    dialog; of an album held as several files, the file of ``part`` (its row's track number)."""
    await _require_current_library_owner(request)
    if not 0 < len(album_key.strip()) <= 1024 or "\x00" in album_key or not 0 <= part <= 500:
        raise HTTPException(400, "Invalid data correction request.")
    plan = await _call(request, "split_plan", album_key=album_key, part=part)
    if not isinstance(plan, Mapping):
        raise HTTPException(404, "This album has no file to split.")
    return plan


@router.get("/convert-plan")
async def get_convert_plan(album_key: str, request: Request):
    """The files a file-by-file conversion of the album makes ({formats, format, dsd, files: [{name, new_name,
    length_seconds}]}), for its Convert dialog."""
    await _require_current_library_owner(request)
    if not 0 < len(album_key.strip()) <= 1024 or "\x00" in album_key:
        raise HTTPException(400, "Invalid data correction request.")
    plan = await _call(request, "conversion_plan", album_key=album_key)
    if not isinstance(plan, Mapping):
        raise HTTPException(404, "This album has no file to convert.")
    return plan


@router.post("/clear-applied")
async def clear_applied(request: Request):
    """Clear applied: the Edits Queue's applied, written and undone rows leave it; its waiting rows stay. Nothing is
    deleted: Undo and Log History keep what was written."""
    actor = await _require_current_library_owner(request)
    return {"cleared": await _call(request, "clear_applied", actor_account_id=actor.account_id)}


@router.post("/written-cue/undo")
async def undo_written_cue(request: Request):
    """Undo of a CUE sheet the app wrote ({album_key}; of an album held as several files the row's ``part``, its
    track number, and ``file``, the name of the file it shows): the sheet is removed while it is still as written,
    and the file is whole again. 409 with the reason it stayed."""
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    part = body.get("part", 0) if isinstance(body, Mapping) else None
    file = body.get("file") if isinstance(body, Mapping) else None
    if not isinstance(body, Mapping) or not {"album_key"} <= set(body) <= {"album_key", "part", "file"} \
            or not isinstance(body["album_key"], str) or not 0 < len(body["album_key"].strip()) <= 1024 \
            or "\x00" in body["album_key"] or type(part) is not int or not 0 <= part <= 500 \
            or not (file is None or isinstance(file, str) and 0 < len(file) <= 1024 and "\x00" not in file):
        raise HTTPException(400, "Invalid data correction request.")
    config = request.app.state.config
    if not file_writes_enabled(config):
        raise HTTPException(409, WRITES_OFF)
    reason = await run_in_threadpool(_undo_written_cue, config, body["album_key"], actor.account_id, part, file)
    if reason:
        raise HTTPException(409, reason)
    return {"undone": True}


def _history_undo_ref(value: object) -> str:
    if not isinstance(value, str) or (parse_ref(value) is None and run_of(value) is None):
        raise HTTPException(400, "Invalid data correction request.")
    return value


def _history_undo_refusal(request: Request, undo_ref: str, *, moves: bool = False) -> str | None:
    """Why this server or account cannot undo the write at all: moved files need Move, the rest Edit Tags, a whole
    write both when it moved or renamed files (``moves``). A bonus-only join's or a chosen release's Undo writes no
    file: the library owner's own check is enough."""
    kind = "run" if run_of(undo_ref) is not None else parse_ref(undo_ref)[0]
    if kind in {"bonus_join", "release_choice"}:
        return None
    if not file_writes_enabled(request.app.state.config):
        return WRITES_OFF
    if (kind == "steps" or moves) and not allowed_actions_for_request(request, (_MOVE,)).allows(_MOVE):
        return "Moving files is not allowed here."
    if kind == "steps":
        return None
    return None if allowed_actions_for_request(request, (_WRITE_FILES,)).allows(_WRITE_FILES) \
        else "Writing files is not allowed here."


@router.get("/history/undo")
async def get_history_undo(undo_ref: str, request: Request):
    """Undo of one Log History entry's write as its entry shows it on select ({"state": "ready", "questions"} |
    {"state": "undone"} | {"state": "refused", "reason"}), read from the write's record by its id; of a whole write
    also {"state": "undoing", "done", "total", "waits"?: why it stands still} while it goes back, and
    what it left as it was ("note")."""
    await _require_current_library_owner(request)
    undo_ref = _history_undo_ref(undo_ref)
    if run_of(undo_ref) is not None:
        return await _shown_run_undo(request, undo_ref)
    shown = await run_in_threadpool(HistoryUndo(request.app.state.config).assess, undo_ref)
    refusal = _history_undo_refusal(request, undo_ref)
    if shown.get("state") == "ready" and refusal:
        return {"state": "refused", "reason": refusal}
    return shown


async def _shown_run_undo(request: Request, undo_ref: str) -> dict[str, object]:
    shown = await run_in_threadpool(MusicBrainzWriteRuns(request.app.state.config).shown, run_of(undo_ref))
    if shown is None:
        return {"state": "refused", "reason": NOT_RECORDED}
    moves = shown.pop("moves", False)
    if shown["state"] == "ready" and (refusal := _history_undo_refusal(request, undo_ref, moves=moves)):
        return {"state": "refused", "reason": refusal}
    writer = corrections_writer(request.app)
    if shown["state"] == "undoing" and writer is not None and (waits := writer.undo_waits()):
        shown["waits"] = waits
    return shown


async def _undo_run(request: Request, undo_ref: str, actor_account_id: int | None) -> dict[str, object]:
    """Ask for the Undo of a whole write: the corrections writer makes it, and the answer is how far it is. Asked for
    twice, or from two devices, it is one Undo."""
    shown = await _shown_run_undo(request, undo_ref)
    if shown["state"] == "refused":
        raise HTTPException(409, shown["reason"])
    writer = corrections_writer(request.app)
    if writer is None:
        raise HTTPException(409, WRITES_OFF)
    if shown["state"] == "ready":
        runs = MusicBrainzWriteRuns(request.app.state.config)
        await run_in_threadpool(runs.ask_undo, run_of(undo_ref), account_id=actor_account_id,
                                now=datetime.now(timezone.utc))
        writer.request_run_undo()
        shown = await _shown_run_undo(request, undo_ref)
    return shown


@router.post("/history/undo")
async def undo_history_write(request: Request):
    """Undo one Log History entry's write ({undo_ref, confirm?}): {"undone": true}; {"ask": {questions, token}}
    while a later change needs the user's answer (sent again as ``confirm``); 409 with the reason it cannot be done.
    Of an album's tag write also only the Edits Queue's ``rows`` it wrote; with ``held`` their files alone go back, and
    they wait for approval again. A whole write goes back in the background: the answer is its state, as GET gives it."""
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    rows = _picked_rows(body["rows"]) if isinstance(body, Mapping) and "rows" in body else None
    if not isinstance(body, Mapping) or not {"undo_ref"} <= set(body) <= {"undo_ref", "confirm", "rows", "held"} \
            or ("rows" in body) is not (rows is not None) or not isinstance(body.get("held", False), bool) \
            or (body.get("held") and rows is None) \
            or not (body.get("confirm") is None or (isinstance(body["confirm"], str)
                                                    and len(body["confirm"]) == 64)):
        raise HTTPException(400, "Invalid data correction request.")
    undo_ref = _history_undo_ref(body["undo_ref"])
    if run_of(undo_ref) is not None:
        if set(body) != {"undo_ref"}:
            raise HTTPException(400, "Invalid data correction request.")
        return await _undo_run(request, undo_ref, actor.account_id)
    if rows is not None and parse_ref(undo_ref)[0] != "tags":
        raise HTTPException(400, "Invalid data correction request.")
    refusal = _history_undo_refusal(request, undo_ref)
    if refusal:
        raise HTTPException(409, refusal)
    writer = corrections_writer(request.app)
    result = await HistoryUndo(request.app.state.config,
                               write_tags=writer.put_back_tags if writer is not None else None).undo(
        undo_ref, actor_account_id=actor.account_id, confirm=body.get("confirm"), rows=rows,
        held=body.get("held", False))
    if "refused" in result:
        raise HTTPException(409, result["refused"])
    return result


def _undo_written_cue(config, album_key: str, actor_account_id: int, part: int = 0,
                      file: str | None = None) -> str | None:
    from music_app.services.musicbrainz_one_file_steps import OneFileSteps

    return OneFileSteps(config).undo_cue(album_key=album_key, actor_account_id=actor_account_id, part=part,
                                         file=file)


def _picked_rows(value: object) -> list[dict[str, object]] | None:
    if not isinstance(value, list) or not 0 < len(value) <= _PICKED_LIMIT:
        return None
    picked = []
    for row in value:
        if not isinstance(row, Mapping) or set(row) != {*_PICKED_TEXT, *_PICKED_NUMBERS} \
                or not all(isinstance(row[name], str) and len(row[name]) <= 4096 and "\x00" not in row[name]
                           for name in _PICKED_TEXT) \
                or not all(type(row[name]) is int and 0 <= row[name] <= 9999 for name in _PICKED_NUMBERS) \
                or not row["album_key"].strip():
            return None
        picked.append(dict(row))
    return picked


@router.put("/move-target")
async def save_move_target(request: Request):
    """The folder a user named to hold a found track's own album folder ({album_key, local_track_id, parent_path,
    folder_name, folder_name_custom}); an empty parent clears it. The parent must be a folder inside a library
    root; a refusal says why. The album folder's name is made safe for the file system."""
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    if not isinstance(body, Mapping) or set(body) != _MOVE_TARGET_FIELDS \
            or not all(isinstance(body[name], str) and len(body[name]) <= 4096 and "\x00" not in body[name]
                       for name in ("album_key", "parent_path", "folder_name")) \
            or not body["album_key"].strip() or type(body["local_track_id"]) is not int \
            or body["local_track_id"] <= 0 or not isinstance(body["folder_name_custom"], bool):
        raise HTTPException(400, "Invalid data correction request.")
    parent, name = body["parent_path"].strip(), ""
    if parent:
        if not body["folder_name"].strip():
            raise HTTPException(400, "Invalid data correction request.")
        name = safe_path_name(body["folder_name"])
        try:
            await run_in_threadpool(_check_parent_folder, request.app.state.config, parent)
        except FolderRefused as refused:
            raise HTTPException(400, str(refused)) from None
    saved = await _call(request, "save_move_target", album_key=body["album_key"],
                        local_track_id=body["local_track_id"], parent_path=parent, folder_name=name,
                        folder_name_custom=body["folder_name_custom"] if parent else False,
                        actor_account_id=actor.account_id)
    if not saved:
        raise HTTPException(404, "Invalid data correction request.")
    return {"saved": True, "folder_name": name}


_MOVE_TARGET_FIELDS = {"album_key", "local_track_id", "parent_path", "folder_name", "folder_name_custom"}


def _check_parent_folder(config: Mapping[str, object], parent: str) -> None:
    """``parent`` resolved inside a configured library root, or ``FolderRefused`` says why."""
    from music_app.services.library_roots import get_library_roots

    resolve_parent_folder(parent, get_library_roots(dict(config)))


@router.put("/settings")
async def save_correction_settings(request: Request):
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    if not isinstance(body, Mapping) or set(body) != {"auto_submit_bulks"} \
            or not isinstance(body["auto_submit_bulks"], bool):
        raise HTTPException(400, "Invalid Edits Queue settings.")
    settings = await _call(request, "save_queue_settings", auto_submit_bulks=body["auto_submit_bulks"],
                           actor_account_id=actor.account_id)
    if not isinstance(settings, Mapping):
        raise _unavailable()
    return {"settings": {"auto_submit_bulks": settings.get("auto_submit_bulks") is True,
                         "next_run_at": settings.get("next_run_at")}}


def project_correction_problems_into_problematic_files(request: Request, payload: object) -> object:
    """Albums already listed gain the label from the stored counts, and the payload says how
    many albums need a correction in all (the filter offers it). Albums listed only for a
    correction are never part of this response: GET /api/musicbrainz/corrections/albums
    pages them when the filter asks. Owner-only; a failure leaves the payload unchanged."""
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list) \
            or not _is_current_library_owner(getattr(request.state, "current_actor", None)):
        return payload
    initial_detail = payload.get("initial_detail")
    albums = [item for item in [*payload["items"], *([initial_detail] if isinstance(initial_detail, dict) else [])]
              if item.get("entity_kind") is None]
    try:
        summaries = _service(request).list_correction_summaries(
            album_keys=[_problematic_album_key(item.get("key")) for item in albums])
    except Exception:
        _logger(request).warning("MusicBrainz data corrections were unavailable for Problematic Files.")
        return payload
    by_key = {str(row["album_key"]): row for row in summaries.get("items") or () if isinstance(row, Mapping)}
    for item in albums:
        summary = by_key.get(_problematic_album_key(item.get("key")))
        if summary is not None:
            _label(item, _correction_payload(summary))
    payload["musicbrainz_correction_album_count"] = int(summaries.get("total") or 0)
    return payload


def project_correction_into_problematic_detail(request: Request, payload: object) -> object:
    """A loaded album detail carries its label and its stored rows when a change waits for
    approval or was undone; automatic changes alone are listed in the Edits Queue only."""
    if not isinstance(payload, dict) or not payload.get("key") \
            or not _is_current_library_owner(getattr(request.state, "current_actor", None)):
        return payload
    try:
        album = _service(request).get_correction(album_key=_problematic_album_key(payload["key"]))
    except Exception:
        _logger(request).warning("MusicBrainz data correction was unavailable for an album detail.")
        return payload
    if isinstance(album, Mapping) and any(
            isinstance(row, Mapping) and (row.get("mode") == "review" or row.get("state") == "undone")
            for row in album.get("corrections") or ()):
        _label(payload, _correction_payload(album))
    return payload


def _label(item: dict[str, object], correction: dict[str, object]) -> None:
    reasons = list(item.get("problem_reasons") or [])
    if DATA_CORRECTION_LABEL not in reasons:
        item["problem_reasons"] = [*reasons, DATA_CORRECTION_LABEL]
    item["musicbrainz_correction"] = correction


def _correction_payload(album: Mapping[str, object]) -> dict[str, object]:
    """The correction a row carries: its counts always, its rows once the album is opened."""
    payload = {"album_key": str(album["album_key"]),
               **{field: album.get(field) for field in ("correction_count", "auto_count", "review_count",
                                                        "review_whole", "writes_automatic") if field in album}}
    if "corrections" in album:
        payload["corrections"] = _rows(album.get("corrections"))
        payload["correction_count"] = len(payload["corrections"])
    return payload


def _problematic_correction_item(album: Mapping[str, object]) -> dict[str, object]:
    # The names the app shows in place of the tags: the page's own filter finds the row by them, as its search does.
    corrected = "\n".join(str(album[name]) for name in ("corrected_title", "corrected_album_artist") if album.get(name))
    return {
        **({"search_text": corrected} if corrected else {}),
        "key": f"musicbrainz-correction:{album['album_key']}",
        "entity_kind": "musicbrainz_correction",
        "name": str(album.get("album_title") or "").strip() or "Unknown Album",
        "album_artist": str(album.get("artist_name") or "").strip() or "Unknown Artist",
        "year": album.get("year"),
        "cover_path": album.get("cover_path") or None,
        "problem_reasons": [DATA_CORRECTION_LABEL],
        "musicbrainz_correction": _correction_payload(album),
        # A summary row like every other; its correction loads when it is opened.
        "detail_loaded": False,
    }


def _rows(value: object, fields: tuple[str, ...] = _ROW_FIELDS) -> list[dict[str, object]]:
    return [{field: item.get(field) for field in fields}
            for item in value or () if isinstance(item, Mapping)] if isinstance(value, (list, tuple)) else []


def _queue_rows(value: object) -> list[dict[str, object]]:
    return [{**kept, **{field: row[field] for field in _OPTIONAL_ROW_FIELDS if row.get(field)}}
            for row, kept in zip(value or (), _rows(value, _QUEUE_ROW_FIELDS))]


def _service(request: Request):
    service = getattr(request.app.state, "musicbrainz_correction_service", None)
    return service if service is not None else build_musicbrainz_correction_service(request.app.state.config)


async def _call(request: Request, method_name: str, **kwargs):
    try:
        return await run_in_threadpool(getattr(_service(request), method_name), **kwargs)
    except Exception as error:
        _logger(request).warning("MusicBrainz correction request failed safely: %s in %s.", _failure(error), method_name)
        raise _unavailable() from None


def _failure(error: BaseException) -> str:
    """An error's class and SQLSTATE, the line that raised it and the app's own line it came through. Never its message,
    which can quote a statement or a tag."""
    raised = own = ""
    trace = error.__traceback__
    while trace is not None:
        module = str(trace.tb_frame.f_globals.get("__name__") or "?")
        raised = f"{module}:{trace.tb_lineno}"
        own = raised if module.startswith("music_app.") else own
        trace = trace.tb_next
    state = getattr(error, "sqlstate", None)
    return (type(error).__name__ + (f" ({state})" if state else "") + f" at {raised}"
            + (f", from {own}" if own and own != raised else ""))


def _logger(request: Request) -> logging.Logger:
    return getattr(request.app.state, "logger", logging.getLogger(__name__))


def _unavailable() -> HTTPException:
    return HTTPException(503, _UNAVAILABLE)
