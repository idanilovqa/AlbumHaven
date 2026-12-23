from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from music_app.services import musicbrainz_problem_labels
from music_app.services.current_actor_asgi import current_actor_from_request
from music_app.services.musicbrainz_enrichment_postgres import (
    APP_PROBLEM_LABELS,
    MUSICBRAINZ_HAS_NO_INFO_LABEL,
    MusicBrainzEnrichmentPostgresRepository,
)
from music_app.services.musicbrainz_lookup_queue_postgres import MusicBrainzLookupQueuePostgresRepository


router = APIRouter(prefix="/api/musicbrainz/artists")

_ARTIST_FIELDS = (
    "local_artist_id",
    "local_artist_name",
    "match_state",
    "artist_mbid",
    "canonical_name",
    "native_name",
    "country",
    "genres",
    "confidence",
    "evidence_summary",
    "unresolved_reason",
    "musicbrainz_url",
    "disambiguation",
    "artist_kind",
    "problem_occurrence_id",
    "problem_reason_code",
    "local_album_count",
    "last_checked_at",
    "last_attempt_at",
    "next_attempt_at",
    "gallery_artist",
)
_CANDIDATE_FIELDS = (
    "artist_mbid",
    "canonical_name",
    "native_name",
    "disambiguation",
    "artist_kind",
    "country",
    "genres",
    "confidence",
    "evidence_summary",
    "musicbrainz_url",
)
_STATUS_FIELDS = (
    "local_artist_id",
    "local_artist_name",
    "gallery_artist",
    "match_state",
    "problem_occurrence_id",
    "unresolved_reason",
)
_REVIEW_PAGE_SIZE = 100
_STATUS_PAGE_SIZE = 200
_MAX_PAGE_SIZE = 500
_UNAVAILABLE = "MusicBrainz enrichment is unavailable."
_NOT_FOUND = "Artist was not found."


@router.get("/review")
async def list_artist_review(
    request: Request,
    limit: int = Query(default=_REVIEW_PAGE_SIZE, ge=1, le=_MAX_PAGE_SIZE),
    cursor: str = Query(default="", max_length=32),
):
    """One keyset page of the review list in name order; ``next_cursor`` names the next page."""
    await _require_current_library_owner(request)
    after_id = artist_page_cursor(cursor)
    if after_id is None:
        raise HTTPException(422, "Invalid MusicBrainz artist review cursor.")
    rows = await _call_service(request, "list_present_artist_review", limit=limit + 1, after_id=after_id)
    if not isinstance(rows, (list, tuple)):
        raise _unavailable()
    page = [_project_artist(row) for row in rows[:limit]]
    if len(rows) > limit:
        return {"artists": page, "next_cursor": str(page[-1]["local_artist_id"])}
    return {"artists": page}


# RFC 3229 delta: a poller that names this instance manipulation with its held revision gets
# 226 and only the artists whose status changed since that revision.
_STATUS_DELTA = "artist-status-delta"


@router.get("/status")
async def list_artist_status(
    request: Request,
    cursor: str = Query(default="", max_length=200),
):
    """The owner's artist status, one page at a time (``next_cursor``). A request holding the
    current revision (``If-None-Match``) gets a bodiless 304 after one keyed read."""
    await _require_current_library_owner(request)
    since = next(iter(sorted(_if_none_match_revisions(request))), "").strip('"')
    status = await _call_service(
        request, "artist_status", since=since, cursor=cursor, limit=_STATUS_PAGE_SIZE,
        # A poller that cannot apply changes reads the whole list when anything changed.
        changes=_STATUS_DELTA in {value.strip() for value in request.headers.get("a-im", "").split(",")},
    )
    if not isinstance(status, Mapping):
        raise _unavailable()
    headers = {"ETag": f'"{status.get("revision") or since}"', "Cache-Control": "private, no-store"}
    if status.get("unchanged"):
        return Response(status_code=304, headers=headers)
    payload = {"artists": [_status_row(row) for row in status.get("artists") or () if isinstance(row, Mapping)]}
    if status.get("next_cursor"):
        payload["next_cursor"] = status["next_cursor"]
    if status.get("indexing"):
        payload["indexing"] = status["indexing"]
    if status.get("delta"):
        return JSONResponse(payload, status_code=226, headers={**headers, "IM": _STATUS_DELTA})
    return JSONResponse(payload, headers=headers)


def _status_row(row: Mapping[str, object]) -> dict[str, object]:
    return {
        **{field: row.get(field) for field in _STATUS_FIELDS},
        # The Gallery uses app wording, which differs from Problematic Files for pending metadata.
        "unresolved_reason": APP_PROBLEM_LABELS.get(row.get("problem_reason_code"), row.get("unresolved_reason")),
    }


def artist_page_cursor(cursor: str) -> int | None:
    """The artist id a list page ends after (0 for the first page), or None for a malformed cursor."""
    text = str(cursor or "").strip()
    if not text:
        return 0
    return int(text) if text.isdigit() and len(text) <= 19 else None


def _if_none_match_revisions(request: Request) -> set[str]:
    return {
        candidate.strip().removeprefix("W/")
        for candidate in request.headers.get("if-none-match", "").split(",")
        if candidate.strip()
    }


@router.get("/romanized-names")
async def list_romanized_artist_names(request: Request):
    """Original-script artist names and their Latin forms for the tree and gallery (J3), each
    form's language for Settings "Exclude languages" (D2 row 21), plus the split same-name groups'
    qualifiers ("Twin Name (Poland)": "Poland", D2 S2), which are dimmed the same way. Display only;
    a failure shows the names alone."""
    forms = await _display_names(request, "list_romanized_artist_forms", "Romanized artist names")
    split_artists = await _display_names(request, "list_split_artist_qualifiers", "Split artist qualifiers")
    languages = forms.get("languages") or {}
    return {"names": forms.get("names") or {}, **({"languages": languages} if languages else {}),
            **({"split_artists": split_artists} if split_artists else {})}


async def _display_names(request: Request, method_name: str, label: str) -> dict[str, str]:
    try:
        return await run_in_threadpool(
            getattr(MusicBrainzEnrichmentPostgresRepository(request.app.state.config), method_name))
    except Exception:
        logger = getattr(request.app.state, "logger", logging.getLogger(__name__))
        logger.warning("%s were unavailable.", label)
        return {}


@router.get("/sync")
async def read_artist_sync(request: Request):
    """The owner's sync progress: one keyed read."""
    await _require_current_library_owner(request)
    return _sync_progress(await _call_service(request, "read_artist_sync"))


@router.get("/{local_artist_id}")
async def get_artist_problem(local_artist_id: int, request: Request):
    await _require_current_library_owner(request)
    service = getattr(request.app.state, "musicbrainz_enrichment_api_service", None)
    if callable(getattr(service, "get_artist_problem", None)):
        row = await _call_service(
            request,
            "get_artist_problem",
            local_artist_id=local_artist_id,
        )
    else:
        try:
            row = await run_in_threadpool(
                MusicBrainzEnrichmentPostgresRepository(
                    request.app.state.config
                ).get_artist_problem,
                local_artist_id=local_artist_id,
            )
        except Exception:
            logger = getattr(request.app.state, "logger", logging.getLogger(__name__))
            logger.warning("MusicBrainz artist problem details were unavailable.")
            raise _unavailable() from None
    if not isinstance(row, Mapping):
        raise _not_found()
    artist = _project_artist(row, include_candidates=True)
    artist["actions_available"] = all(
        callable(getattr(service, method_name, None))
        for method_name in ("enqueue_artist", "validate_manual_artist", "assign_manual_match")
    )
    return {"artist": artist}


@router.post("/sync")
async def sync_artists(request: Request):
    """Starts the owner's sync: one keyed row; a background batch enqueues the artists. A sync that is
    still running is joined, not restarted. The client follows its progress at GET /sync."""
    await _require_current_library_owner(request)
    if await _request_object(request) != {}:
        raise HTTPException(400, "Invalid MusicBrainz sync request.")
    progress = _sync_progress(await _call_service(request, "request_artist_sync", reason="library_menu_sync"))
    worker = getattr(request.app.state, "musicbrainz_artist_sync", None)
    if worker is not None:
        worker.wake()
    return JSONResponse(progress, status_code=202)


def _sync_progress(result: object) -> dict[str, object]:
    count = result.get("enqueued_count") if isinstance(result, Mapping) else None
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise _unavailable()
    return {"enqueued_count": count, "completed": result.get("completed") is True}


@router.post("/{local_artist_id}/retry")
async def retry_artist(local_artist_id: int, request: Request):
    await _require_current_library_owner(request)
    if await _request_object(request) != {}:
        raise HTTPException(400, "Invalid MusicBrainz retry request.")
    result = await _call_service(
        request,
        "enqueue_artist",
        local_artist_id=local_artist_id,
        reason="authorized_retry",
    )
    enqueued = result.get("enqueued") if isinstance(result, Mapping) else None
    if enqueued is not True:
        raise _not_found()
    return JSONResponse({"enqueued": True}, status_code=202)


@router.post("/{local_artist_id}/validate")
async def validate_artist(local_artist_id: int, request: Request):
    await _require_current_library_owner(request)
    body = await _request_object(request)
    if body is None or set(body) != {"artist_reference"}:
        raise HTTPException(400, "Enter a valid MusicBrainz artist URL or MBID.")
    artist_reference = body.get("artist_reference")
    if _artist_mbid(artist_reference) is None:
        raise HTTPException(400, "Enter a valid MusicBrainz artist URL or MBID.")
    candidate = await _call_service(
        request,
        "validate_manual_artist",
        local_artist_id=local_artist_id,
        artist_reference=artist_reference,
    )
    if not isinstance(candidate, Mapping):
        raise _not_found()
    return {"candidate": _project_candidate(candidate)}


@router.put("/{local_artist_id}/match")
async def assign_artist_match(local_artist_id: int, request: Request):
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    if body is None or set(body) != {"artist_mbid", "evidence_summary"}:
        raise HTTPException(400, "Invalid MusicBrainz match request.")
    artist_mbid = _artist_mbid(body.get("artist_mbid"))
    evidence_summary = body.get("evidence_summary")
    if (
        artist_mbid is None
        or not isinstance(evidence_summary, str)
        or not evidence_summary.strip()
        or len(evidence_summary) > 2048
    ):
        raise HTTPException(400, "Invalid MusicBrainz match request.")
    result = await _call_service(
        request,
        "assign_manual_match",
        local_artist_id=local_artist_id,
        actor_account_id=actor.account_id,
        artist_mbid=artist_mbid,
        evidence_summary=evidence_summary.strip(),
        request_ref=uuid4().hex,
    )
    assigned = result.get("assigned") if isinstance(result, Mapping) else result
    if assigned is not True:
        raise _not_found()
    return {"assigned": True}


def _is_current_library_owner(actor: object) -> bool:
    library_id = getattr(actor, "current_library_id", None)
    return (
        getattr(actor, "account_id", None) is not None
        and library_id is not None
        and any(
            relationship.library_id == library_id and relationship.is_primary_owner
            for relationship in getattr(actor, "library_relationships", ())
        )
    )


async def _require_current_library_owner(request: Request):
    actor = await current_actor_from_request(request)
    if not _is_current_library_owner(actor):
        raise HTTPException(403, "Action not permitted.")
    return actor


def load_problematic_artist_items(request: Request, *, limit: int, after_id: int = 0) -> list[dict[str, object]]:
    """The primary owner's unresolved artist identities as Problematic Files ``Artist`` rows, in
    name order: one SQL page of ``limit`` of them after the artist ``after_id``.

    Owner-only, so they are added per request and never cached with the
    library-wide projection. A failure yields no rows.
    """
    if not _is_current_library_owner(getattr(request.state, "current_actor", None)):
        return []
    service = getattr(request.app.state, "musicbrainz_enrichment_api_service", None)
    list_attention = getattr(service, "list_artist_attention", None)
    page = {"limit": limit, "after_id": after_id, "problems_only": True}
    try:
        rows = (
            list_attention(include_gallery_artist=False, **page)
            if callable(list_attention)
            else MusicBrainzEnrichmentPostgresRepository(
                request.app.state.config
            ).list_artist_attention(**page)
        )
    except Exception:
        logger = getattr(request.app.state, "logger", logging.getLogger(__name__))
        logger.warning("MusicBrainz artist problems were unavailable for Problematic Files.")
        return []
    return [
        _problematic_artist_item(row)
        for row in rows if isinstance(row, Mapping)
        and row.get("unresolved_reason") and row.get("problem_occurrence_id") is not None
    ]


def project_artist_problems_into_problematic_files(
    payload: object,
    artist_items: list[dict[str, object]],
) -> object:
    """Merge one page of the owner's ``Artist`` rows (``load_problematic_artist_items``) into the
    first Problematic Files page, so their filters are ready with the album filters."""
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return payload
    if artist_items:
        # Stable sort by name keeps the existing Album/Folder order intact.
        payload["items"] = sorted(
            [*payload["items"], *artist_items],
            key=lambda item: str(item.get("name") or "").lower(),
        )
        payload["count"] = len(payload["items"])
    return payload


def load_problematic_album_items(request: Request, *, album_key: str | None = None) -> list[dict[str, object]]:
    """The primary owner's albums MusicBrainz has no info on (S5) or whose artist is
    undecided, as Problematic Files rows, owner-only like the artist rows. A failure yields no rows."""
    if not _is_current_library_owner(getattr(request.state, "current_actor", None)):
        return []
    service = getattr(request.app.state, "musicbrainz_enrichment_api_service", None)
    list_attention = getattr(service, "list_album_attention", None)
    try:
        rows = (list_attention if callable(list_attention) else MusicBrainzEnrichmentPostgresRepository(
            request.app.state.config).list_album_attention)(album_key=album_key)
    except Exception:
        logger = getattr(request.app.state, "logger", logging.getLogger(__name__))
        logger.warning("MusicBrainz album problems were unavailable for Problematic Files.")
        return []
    return [musicbrainz_problem_labels.album_item(row) for row in rows
            if isinstance(row, Mapping) and row.get("album_key")]


def project_album_problems_into_problematic_files(
    request: Request,
    payload: object,
    album_items: list[dict[str, object]] | None = None,
) -> object:
    """An album already listed gains its MusicBrainz labels, with their lookups or artists;
    any other flagged album is added as a row of its own, by name."""
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return payload
    if album_items is None:
        album_items = load_problematic_album_items(request)
    by_key = {item["musicbrainz_album_key"]: item for item in album_items}
    initial_detail = payload.get("initial_detail")
    if isinstance(initial_detail, dict):
        # The client spreads it over its summary row, so it carries the same labels.
        flagged = by_key.get(_problematic_album_key(initial_detail.get("key")))
        if flagged is not None:
            _label_flagged_album(initial_detail, flagged)
    for item in payload["items"]:
        flagged = by_key.pop(_problematic_album_key(item.get("key")), None)
        if flagged is not None:
            _label_flagged_album(item, flagged)
    if by_key:
        payload["items"] = sorted([*payload["items"], *by_key.values()],
                                  key=lambda item: str(item.get("name") or "").lower())
        payload["count"] = len(payload["items"])
    return payload


def project_album_problem_into_problematic_detail(request: Request, payload: object) -> object:
    """A loaded album detail keeps the label its summary row carried."""
    if isinstance(payload, dict) and payload.get("key"):
        album_key = _problematic_album_key(payload["key"])
        for flagged in load_problematic_album_items(request, album_key=album_key):
            _label_flagged_album(payload, flagged)
    return payload


def _problematic_album_key(key: object) -> str:
    # Problematic Files keys a separate release by its year.
    return re.sub(r"::year::\d{4}$", "", str(key or ""))


def _label_flagged_album(item: dict[str, object], flagged: Mapping[str, object]) -> None:
    reasons = list(item.get("problem_reasons") or [])
    item["problem_reasons"] = [*reasons, *(label for label in flagged["problem_reasons"] if label not in reasons)]
    item["musicbrainz_album_key"] = flagged["musicbrainz_album_key"]
    if flagged.get("musicbrainz_artist_undecided"):
        item["musicbrainz_artist_undecided"] = flagged["musicbrainz_artist_undecided"]


def _problematic_artist_item(row: Mapping[str, object]) -> dict[str, object]:
    name = str(row.get("local_artist_name") or "").strip() or "Unknown Artist"
    return {
        "key": f"musicbrainz-artist:{int(row['local_artist_id'])}",
        "entity_kind": "artist",
        "local_artist_id": int(row["local_artist_id"]),
        "musicbrainz_occurrence_id": str(row["problem_occurrence_id"]),
        "name": name,
        "album_artist": name,
        "problem_reasons": [str(row["unresolved_reason"]),
                            *([MUSICBRAINZ_HAS_NO_INFO_LABEL] if row.get("musicbrainz_has_no_info") else [])],
        "local_album_count": row.get("local_album_count"),
        # A summary row like every other; its detail comes from the MusicBrainz API.
        "detail_loaded": False,
    }


async def _request_object(request: Request) -> dict[str, object] | None:
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return body if isinstance(body, dict) else None


class _StoredLookups:
    """The stored lookup queue while the enrichment service is not running: nothing would run a new lookup, so
    it only reads the queue and removes a waiting lookup (the Look Up tab and its notifications)."""

    def __init__(self, config: Mapping[str, object]) -> None:
        self._lookups = MusicBrainzLookupQueuePostgresRepository(config)

    def list_lookups(self, **page: object) -> dict[str, object]:
        return {**self._lookups.list_lookups(**page), "queue_available": False}

    def get_lookup_batch(self, *, batch_id: int):
        return self._lookups.get_batch(batch_id=batch_id)

    def lookup_target(self, *, album_key: str):
        return self._lookups.target_status(album_key=album_key)

    def remove_queued_lookup(self, *, request_id: int) -> dict[str, bool]:
        return {"removed": self._lookups.remove_queued(request_id=request_id)}


async def _call_service(request: Request, method_name: str, **kwargs):
    logger = getattr(request.app.state, "logger", logging.getLogger(__name__))
    service = getattr(request.app.state, "musicbrainz_enrichment_api_service", None)
    try:
        if service is None and callable(getattr(_StoredLookups, method_name, None)):
            service = _StoredLookups(request.app.state.config)
        method = getattr(service, method_name, None)
        if not callable(method):
            logger.warning("MusicBrainz enrichment request is unavailable: the service is not running.")
            raise _unavailable()
        return await run_in_threadpool(method, **kwargs)
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("MusicBrainz enrichment request failed safely (%s).", type(error).__name__)
        raise _unavailable() from None


def _artist_mbid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    prefix = "https://musicbrainz.org/artist/"
    if text.startswith(prefix):
        text = text.removeprefix(prefix).removesuffix("/")
    elif "://" in text or "/" in text:
        return None
    try:
        parsed = UUID(text)
    except ValueError:
        return None
    normalized = str(parsed)
    return normalized if parsed.int != 0 and text.lower() == normalized else None


def _project_artist(
    row: object,
    *,
    include_candidates: bool = False,
) -> dict[str, object]:
    source = row if isinstance(row, Mapping) else {}
    projected = {field: source.get(field) for field in _ARTIST_FIELDS}
    if include_candidates:
        candidates = source.get("candidates")
        projected["candidates"] = (
            [
                _project_candidate(candidate)
                for candidate in candidates
                if isinstance(candidate, Mapping)
            ]
            if isinstance(candidates, (list, tuple))
            else []
        )
    return projected


def _project_candidate(row: Mapping[str, object]) -> dict[str, object]:
    return {field: row.get(field) for field in _CANDIDATE_FIELDS}


def _not_found() -> HTTPException:
    return HTTPException(404, _NOT_FOUND)


def _unavailable() -> HTTPException:
    return HTTPException(503, _UNAVAILABLE)


# The library owner's manual MusicBrainz lookups (Delivery 2, S5): queue or search one artist or
# album, list the waiting queue and the batch notification cards, open and dismiss a batch.
lookup_router = APIRouter(prefix="/api/musicbrainz/lookups")

_LOOKUP_TARGET_KINDS = {"artist", "album"}
_LOOKUP_MODES = {"queue", "search"}
_QUEUED_FIELDS = (
    "request_id", "target_kind", "local_artist_id", "artist_name", "album_key", "album_title", "year",
    "requested_at",
)
_BATCH_FIELDS = (
    "batch_id", "started_at", "finished_at", "total", "matched", "not_matched", "artists", "albums",
    "single_title", "single_artist_name", "single_target_kind", "single_outcome", "single_problem_label",
)
_BATCH_ITEM_FIELDS = (
    "request_id", "target_kind", "local_artist_id", "artist_name", "album_key", "album_title", "year", "state",
    "outcome", "result_mbid", "result_entity", "problem_label", "problem_occurrence_id",
)
_TARGET_FIELDS = ("album_key", "local_artist_id", "artist_name", "artist_has_mbid", "album_has_mbid")


@lookup_router.post("")
async def request_lookup(request: Request):
    actor = await _require_current_library_owner(request)
    body = await _request_object(request)
    target = _lookup_target(body)
    if target is None:
        raise HTTPException(400, "Invalid MusicBrainz lookup request.")
    result = await _call_service(request, "request_lookup", actor_account_id=actor.account_id, **target)
    if not isinstance(result, Mapping):
        raise HTTPException(404, "Artist or album was not found.")
    return JSONResponse(
        {field: result.get(field) for field in ("request_id", "state", "batch_id")}, status_code=202)


@lookup_router.get("")
async def list_lookups(request: Request, after: str = Query(default="", max_length=100)):
    """The notification cards with the first page of the waiting lookups, or the page after ``queued_next``."""
    await _require_current_library_owner(request)
    page = {}
    if after:
        page["after"] = _queued_cursor(after)
        if page["after"] is None:
            raise HTTPException(400, "Invalid page.")
    result = await _call_service(request, "list_lookups", **page)
    if not isinstance(result, Mapping):
        raise _unavailable()
    queued_next = result.get("queued_next")
    more = {"queued_next": f"{queued_next[1]} {queued_next[0].isoformat()}"} if queued_next else {}
    if after:
        return {"queued": [_fields(row, _QUEUED_FIELDS) for row in result.get("queued") or ()], **more}
    return {
        **more,
        "queued": [_fields(row, _QUEUED_FIELDS) for row in result.get("queued") or ()],
        "queue_starts_at": result.get("queue_starts_at"),
        "batches": [_fields(row, _BATCH_FIELDS) for row in result.get("batches") or ()],
        # False while no lookup can be queued (the enrichment service is not running): the menus offer none.
        "queue_available": result.get("queue_available") is not False,
        # The Edits Queue's Write to files run shares the MusicBrainz notification cards.
        "write_run": _write_run(request),
        # So does the matcher's notification for changes waiting for approval.
        "matcher_notice": await _matcher_notice(request),
    }


def _queued_cursor(after: str) -> tuple[datetime, int] | None:
    """A ``queued_next`` ("<request id> <time>") as (requested_at, request_id), or None when malformed."""
    request_id, _space, requested_at = after.partition(" ")
    try:
        moment = datetime.fromisoformat(requested_at)
    except ValueError:
        return None
    return (moment, int(request_id)) if request_id.isdigit() and moment.tzinfo is not None else None


async def _matcher_notice(request: Request):
    from music_app.routes.musicbrainz_corrections_asgi import matcher_notice

    return await matcher_notice(request)


def _write_run(request: Request):
    from music_app.routes.musicbrainz_corrections_writer_asgi import corrections_writer

    writer = corrections_writer(request.app)
    return writer.progress() if writer is not None else None


@lookup_router.get("/target")
async def lookup_target(album_key: str, request: Request):
    await _require_current_library_owner(request)
    row = await _call_service(request, "lookup_target", album_key=album_key)
    if not isinstance(row, Mapping):
        raise HTTPException(404, "Album was not found.")
    # The menu's MusicBrainz Info item asks the evaluator its route uses (refused on TV).
    from music_app.services.policy_asgi import allowed_actions_for_request

    editable = "library.album_identity.edit" in allowed_actions_for_request(
        request, ("library.album_identity.edit",)).keys
    return {"target": {**_fields(row, _TARGET_FIELDS), "identity_editable": editable}}


@lookup_router.get("/batches/{batch_id}")
async def get_lookup_batch(batch_id: int, request: Request):
    await _require_current_library_owner(request)
    batch = await _call_service(request, "get_lookup_batch", batch_id=batch_id)
    if not isinstance(batch, Mapping):
        raise HTTPException(404, "Lookup was not found.")
    return {"batch": {**_fields(batch, _BATCH_FIELDS),
                      "items": [_fields(item, _BATCH_ITEM_FIELDS) for item in batch.get("items") or ()]}}


@lookup_router.post("/batches/{batch_id}/dismiss")
async def dismiss_lookup_batch(batch_id: int, request: Request):
    await _require_current_library_owner(request)
    if await _request_object(request) != {}:
        raise HTTPException(400, "Invalid MusicBrainz lookup request.")
    result = await _call_service(request, "dismiss_lookup_batch", batch_id=batch_id)
    if not isinstance(result, Mapping) or result.get("dismissed") is not True:
        raise HTTPException(404, "Lookup was not found.")
    return {"dismissed": True}


@lookup_router.delete("/{request_id}")
async def remove_queued_lookup(request_id: int, request: Request):
    """Settings → Edits Queue removes a lookup still waiting in the queue (S4)."""
    await _require_current_library_owner(request)
    result = await _call_service(request, "remove_queued_lookup", request_id=request_id)
    if not isinstance(result, Mapping) or result.get("removed") is not True:
        raise HTTPException(404, "Lookup was not found.")
    return {"removed": True}


def _lookup_target(body: object) -> dict[str, object] | None:
    """Exactly one artist (by id or by one of its albums) or one album (by key)."""
    if not isinstance(body, Mapping):
        return None
    target_kind, mode = body.get("target_kind"), body.get("mode")
    named = set(body) - {"target_kind", "mode"}
    if target_kind not in _LOOKUP_TARGET_KINDS or mode not in _LOOKUP_MODES or len(named) != 1:
        return None
    (name,) = named
    value = body[name]
    if name == "album_key" and isinstance(value, str) and 0 < len(value.strip()) <= 1024:
        return {"target_kind": target_kind, "mode": mode, "album_key": value}
    if (name == "local_artist_id" and target_kind == "artist" and isinstance(value, int)
            and not isinstance(value, bool) and value > 0):
        return {"target_kind": target_kind, "mode": mode, "local_artist_id": value}
    return None


def _fields(row: object, fields: tuple[str, ...]) -> dict[str, object]:
    source = row if isinstance(row, Mapping) else {}
    return {field: source.get(field) for field in fields}
